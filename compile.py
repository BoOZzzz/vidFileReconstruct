from __future__ import annotations

import argparse
import contextlib
from pathlib import Path
import json
import os
import shutil
import subprocess
import sys

PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_INPUT_FOLDER = PROJECT_ROOT / "downloads"
WORK_ROOT = PROJECT_ROOT / "work"
OUTPUT_ROOT = PROJECT_ROOT / "output"
DEFAULT_FRAMERATE = "30"
SUPPORTED_EXTENSIONS = {
    "",
    ".image",
    ".bin",
    ".dat",
    ".chunk",
    ".ts",
    ".mp4",
    ".jpg",
    ".jpeg",
    ".png",
    ".mjpg",
    ".mjpeg",
    # Some downloaders disguise video chunks with web asset / subtitle extensions.
    ".css",
    ".svg",
    ".webp",
    ".xml",
    ".json",
    ".woff",
    ".woff2",
    ".txt",
    ".vtt",
    ".srt",
    ".js",
}


def prompt_for_input_folder() -> Path:
    raw = input(
        f"Enter folder containing downloaded segment files [{DEFAULT_INPUT_FOLDER}]: "
    ).strip().strip('"')
    return Path(raw) if raw else DEFAULT_INPUT_FOLDER


def resolve_paths(input_folder: Path | None = None) -> tuple[Path, Path, Path]:
    if input_folder is None:
        input_folder = Path(sys.argv[1]) if len(sys.argv) > 1 else prompt_for_input_folder()
    input_folder = input_folder.expanduser().resolve()

    if not input_folder.is_dir():
        raise FileNotFoundError(f"Input folder not found: {input_folder}")

    WORK_ROOT.mkdir(exist_ok=True)
    OUTPUT_ROOT.mkdir(exist_ok=True)
    work_folder = WORK_ROOT / input_folder.name
    if work_folder.exists():
        shutil.rmtree(work_folder)
    work_folder.mkdir()

    output_file = OUTPUT_ROOT / f"{input_folder.name}.mp4"
    return input_folder, work_folder, output_file


def run(cmd):
    cmd_str = " ".join(f'"{x}"' if " " in str(x) else str(x) for x in cmd)

    print("\nFFmpeg Command:")
    print(cmd_str)
    print()

    result = subprocess.run(cmd, stdout=sys.stdout, stderr=sys.stderr)

    if result.returncode != 0:
        raise RuntimeError("Command failed")


def find_payload_offset(data: bytes) -> int:
    # MPEG-TS sync byte pattern: 0x47 every 188 bytes
    for offset in range(0, min(len(data), 4096)):
        if all(
            offset + i * 188 < len(data) and data[offset + i * 188] == 0x47
            for i in range(5)
        ):
            return offset

    # MP4/fMP4 box signatures
    for sig in [b"ftyp", b"moof", b"mdat"]:
        pos = data.find(sig)
        if pos >= 4:
            return pos - 4

    # Raw H264/H265 Annex-B start codes
    for sig in [b"\x00\x00\x00\x01", b"\x00\x00\x01"]:
        pos = data.find(sig)
        if pos != -1:
            return pos

    # Raw MJPEG/JPEG frame start: 0xFFD8
    # Some sites wrap video bytes in .bin/.image files with junk bytes before the JPEG SOI.
    pos = data.find(b"\xff\xd8")
    if pos != -1:
        return pos

    return 0


def ffprobe_json(file_path: Path, input_format: str | None = None):
    cmd = ["ffprobe", "-v", "error"]

    if input_format:
        cmd.extend(["-f", input_format])

    cmd.extend(
        [
            "-show_entries",
            "format=format_name:stream=codec_type,codec_name,width,height,r_frame_rate",
            "-of",
            "json",
            str(file_path),
        ]
    )

    result = subprocess.run(cmd, capture_output=True, text=True)

    if result.returncode != 0:
        return None

    return json.loads(result.stdout)


def detect_type(sample_payload: Path) -> str:
    data = sample_payload.read_bytes()

    # Incomplete browser-downloaded MP4/fMP4 segments often fail ffprobe because
    # they do not contain a final moov atom yet, but their box signatures are
    # still enough for us to route them through the MP4 combine path.
    has_mp4_signature = any(data.find(sig) >= 4 for sig in [b"ftyp", b"moof", b"mdat"])

    # MPEG-TS payloads can naturally contain JPEG marker byte pairs. Prefer the
    # much stronger five-packet sync pattern before considering MJPEG.
    has_mpegts_signature = any(
        all(
            offset + i * 188 < len(data) and data[offset + i * 188] == 0x47
            for i in range(5)
        )
        for offset in range(0, min(len(data), 4096))
    )
    if has_mpegts_signature:
        print("Detected format: mpegts (sync pattern)")
        print("Detected video codecs: unknown")
        return "mpegts"

    # MJPEG is just a sequence of JPEG frames. ffprobe sometimes needs a hint,
    # so detect the JPEG SOI marker directly before falling back to normal probing.
    if data.startswith(b"\xff\xd8") or b"\xff\xd8" in data[:4096]:
        hinted_info = ffprobe_json(sample_payload, "mjpeg")
        if hinted_info:
            print("Detected format:", hinted_info.get("format", {}).get("format_name", "mjpeg"))
            print(
                "Detected video codecs:",
                [
                    s.get("codec_name")
                    for s in hinted_info.get("streams", [])
                    if s.get("codec_type") == "video"
                ],
            )
        return "raw_mjpeg"

    info = ffprobe_json(sample_payload)

    if not info:
        if has_mp4_signature:
            print("Detected format: mp4 (signature fallback)")
            print("Detected video codecs: unknown")
            return "mp4"

        # Fall back to container signatures when probing fails on partial data.
        if any(
            data.find(sig) != -1 for sig in [b"\x00\x00\x00\x01", b"\x00\x00\x01"]
        ):
            print("Detected format: raw_h26x (signature fallback)")
            print("Detected video codecs: unknown")
            return "raw_h264"

        if any(
            offset + i * 188 < len(data) and data[offset + i * 188] == 0x47
            for offset in range(0, min(len(data), 4096))
            for i in [0]
        ):
            print("Detected format: mpegts (signature fallback)")
            print("Detected video codecs: unknown")
            return "mpegts"

        return "unknown"

    fmt = info.get("format", {}).get("format_name", "")
    streams = info.get("streams", [])

    video_codecs = [
        s.get("codec_name") for s in streams if s.get("codec_type") == "video"
    ]

    print("Detected format:", fmt)
    print("Detected video codecs:", video_codecs)

    if "mpegts" in fmt:
        return "mpegts"

    if "mov" in fmt or "mp4" in fmt or has_mp4_signature:
        return "mp4"

    if "h264" in fmt or "h264" in video_codecs:
        return "raw_h264"

    if "hevc" in fmt or "hevc" in video_codecs:
        return "raw_hevc"

    if "mjpeg" in fmt or "mjpeg" in video_codecs:
        return "raw_mjpeg"
    # PNG
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"

    # JPEG
    if data.startswith(b"\xff\xd8"):
        return "mjpeg"
    return "unknown"


def inspect_mp4_files(files: list[Path]) -> tuple[bool, bool, bool]:
    has_moov = False
    has_moof = False
    has_mdat = False

    for file_path in files:
        data = file_path.read_bytes()
        has_moov = has_moov or data.find(b"moov") >= 4
        has_moof = has_moof or data.find(b"moof") >= 4
        has_mdat = has_mdat or data.find(b"mdat") >= 4

    return has_moov, has_moof, has_mdat


def extract_segments(input_files, offset, segment_type, work_folder: Path):
    ext_map = {
        "mpegts": ".ts",
        "mp4": ".mp4",
        "raw_h264": ".h264",
        "raw_hevc": ".h265",
        "raw_mjpeg": ".mjpeg",
    }

    segment_folder = work_folder / "segments"
    segment_folder.mkdir()

    ext = ext_map.get(segment_type, ".bin")

    output_files = []

    for file_path in input_files:
        output_path = segment_folder / file_path.with_suffix(ext).name

        with open(file_path, "rb") as src:
            src.seek(offset)
            with open(output_path, "wb") as dst:
                shutil.copyfileobj(src, dst)

        output_files.append(output_path)
        print("Extracted:", output_path.name)

    return output_files


def binary_concat(files, output_path):
    with open(output_path, "wb") as out:
        for file in files:
            print("Adding:", file.name)
            with open(file, "rb") as f:
                shutil.copyfileobj(f, out)


def concat_list_file(files, list_path):
    with open(list_path, "w", encoding="utf-8") as f:
        for file in files:
            safe_path = str(file).replace("\\", "/")
            f.write(f"file '{safe_path}'\n")


def _process(input_folder: Path | None = None) -> Path:
    input_folder, work_folder, output_file = resolve_paths(input_folder)

    input_files = sorted(
        f
        for f in input_folder.iterdir()
        if f.is_file()
        and f.suffix.lower() in SUPPORTED_EXTENSIONS
        and f.stat().st_size > 0
    )

    if not input_files:
        raise FileNotFoundError(
            f"No supported video segment files found in {input_folder}"
        )

    sample = input_files[0]
    data = sample.read_bytes()

    offset = find_payload_offset(data)
    print("Input folder:", input_folder)
    print("Sample file:", sample.name)
    print("Detected payload offset:", offset)

    sample_payload = work_folder / "sample_payload.bin"
    sample_payload.write_bytes(data[offset:])

    segment_type = detect_type(sample_payload)
    print("Segment type:", segment_type)

    if segment_type == "unknown":
        raise RuntimeError("Could not detect segment type")

    extracted = extract_segments(input_files, offset, segment_type, work_folder)

    joined = work_folder / f"joined{extracted[0].suffix}"

    if segment_type == "mpegts":
        binary_concat(extracted, joined)

        run(
            [
                "ffmpeg",
                "-y",
                "-fflags",
                "+discardcorrupt+genpts",
                "-err_detect",
                "ignore_err",
                "-i",
                str(joined),
                "-map",
                "0:v:0",
                "-map",
                "0:a:0",
                "-c",
                "copy",
                "-bsf:a",
                "aac_adtstoasc",
                "-movflags",
                "+faststart",
                str(output_file),
            ]
        )

    elif segment_type == "raw_h264":
        binary_concat(extracted, joined)

        run(
            [
                "ffmpeg",
                "-y",
                "-f",
                "h264",
                "-r",
                DEFAULT_FRAMERATE,
                "-i",
                str(joined),
                "-c",
                "copy",
                str(output_file),
            ]
        )

    elif segment_type == "raw_hevc":
        binary_concat(extracted, joined)

        run(
            [
                "ffmpeg",
                "-y",
                "-f",
                "hevc",
                "-r",
                DEFAULT_FRAMERATE,
                "-i",
                str(joined),
                "-c",
                "copy",
                str(output_file),
            ]
        )


    elif segment_type == "raw_mjpeg":
        binary_concat(extracted, joined)

        # MP4 is not a great container for stream-copying MJPEG. Re-encode to H.264
        # so the final .mp4 opens normally in common players like Movies & TV/iPhone.
        run(
            [
                "ffmpeg",
                "-y",
                "-f",
                "mjpeg",
                "-framerate",
                DEFAULT_FRAMERATE,
                "-i",
                str(joined),
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                str(output_file),
            ]
        )

    elif segment_type == "mp4":
        has_moov, has_moof, has_mdat = inspect_mp4_files(extracted)

        if has_mdat and not has_moov and not has_moof:
            raise RuntimeError(
                "Detected MP4-family payload, but none of the downloaded files contain "
                "a moov or moof box. This usually means the init/metadata segment was "
                "not downloaded, so this video cannot be reconstructed from the current "
                "files alone."
            )

        if len(extracted) == 1 and has_moov:
            run(
                [
                    "ffmpeg",
                    "-y",
                    "-i",
                    str(extracted[0]),
                    "-map",
                    "0",
                    "-c",
                    "copy",
                    "-movflags",
                    "+faststart",
                    str(output_file),
                ]
            )
            print("\nDone:", output_file)
            return output_file

        list_path = work_folder / "segments.txt"
        concat_list_file(extracted, list_path)

        run(
            [
                "ffmpeg",
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(list_path),
                "-map",
                "0",
                "-c",
                "copy",
                "-movflags",
                "+faststart",
                str(output_file),
            ]
        )

    print("\nDone:", output_file)
    return output_file


def process(input_folder: Path | None = None, *, verbose: bool = True) -> Path:
    if verbose:
        return _process(input_folder)
    with open(os.devnull, "w", encoding="utf-8") as sink:
        with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            return _process(input_folder)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compile downloaded segment files into an MP4."
    )
    parser.add_argument(
        "input_folder",
        nargs="?",
        type=Path,
        help=f"Folder containing downloaded segment files. Default: {DEFAULT_INPUT_FOLDER}",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Show detection, extraction, and ffmpeg output.",
    )
    args = parser.parse_args(argv)

    try:
        output_file = process(args.input_folder, verbose=args.verbose)
    except Exception as exc:
        print(f"Compile failed: {exc}", file=sys.stderr)
        return 1

    if not args.verbose:
        print(f"Compiled output: {output_file.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
