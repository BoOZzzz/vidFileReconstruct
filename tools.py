#!/usr/bin/env python3
"""Unified workspace utilities for downloading, extracting, and combining files."""

from __future__ import annotations

import argparse
import concurrent.futures
import http.client
import multiprocessing
import pathlib
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request


INPUT_DIR = pathlib.Path("input")
COMMANDS = {"download", "extract", "combine", "run-all"}


class ConsoleProgressBar:
    def __init__(self, label: str, *, enabled: bool = True, width: int = 30) -> None:
        self.label = label
        self.enabled = enabled
        self.width = width
        self.stream = sys.stdout
        self.in_place = self.stream.isatty()
        self.last_percent = -1
        self.last_length = 0

    def update(self, completed: int, total: int) -> None:
        if not self.enabled:
            return
        percent = min(100, int(completed * 100 / total)) if total else 100
        if percent == self.last_percent:
            return
        if not self.in_place and percent not in {0, 100} and percent // 10 == self.last_percent // 10:
            return
        self.last_percent = percent
        filled = self.width * percent // 100
        message = (
            f"{self.label} [{'#' * filled}{'-' * (self.width - filled)}] "
            f"{percent:3d}%"
        )
        padding = " " * max(0, self.last_length - len(message))
        prefix = "\r" if self.in_place else ""
        ending = "" if self.in_place else "\n"
        print(prefix + message + padding, end=ending, file=self.stream, flush=True)
        self.last_length = len(message)

    def finish(self, message: str) -> None:
        if not self.enabled:
            return
        padding = " " * max(0, self.last_length - len(message))
        prefix = "\r" if self.in_place else ""
        print(prefix + message + padding, file=self.stream, flush=True)


class BatchProgressDisplay:
    def __init__(
        self, rows: int, *, enabled: bool = True, width: int = 24
    ) -> None:
        self.rows = rows
        self.width = width
        self.stream = sys.stdout
        self.visible = enabled
        self.enabled = enabled and self.stream.isatty()
        self.slots: list[dict[str, object] | None] = [None] * rows
        self.job_slots: dict[int, int] = {}
        self.started = False

    def update(
        self,
        job: int,
        name: str,
        completed: int,
        total: int,
        stage: str,
        done: bool = False,
        success: bool = True,
    ) -> None:
        if not self.visible:
            return
        if not self.enabled:
            if done:
                status = "Completed" if success else "Failed"
                print(f"{status} {name}", flush=True)
            return

        slot = self.job_slots.get(job)
        if slot is None:
            slot = next(
                (
                    index
                    for index, value in enumerate(self.slots)
                    if value is None or bool(value.get("done"))
                ),
                0,
            )
            previous = self.slots[slot]
            if previous is not None:
                self.job_slots.pop(int(previous["job"]), None)
            self.job_slots[job] = slot

        percent = min(100, int(completed * 100 / total)) if total else 100
        self.slots[slot] = {
            "job": job,
            "name": name,
            "percent": percent,
            "stage": stage,
            "done": done,
            "success": success,
        }
        self.render()

    def render(self) -> None:
        if not self.enabled:
            return
        if self.started:
            self.stream.write(f"\x1b[{self.rows}F")
        else:
            self.started = True
        for value in self.slots:
            if value is None:
                message = ""
            else:
                percent = int(value["percent"])
                filled = self.width * percent // 100
                status = str(value["stage"])
                if bool(value["done"]):
                    status = "Completed" if bool(value["success"]) else "Failed"
                message = (
                    f"{value['name']} [{'#' * filled}{'-' * (self.width - filled)}] "
                    f"{percent:3d}% {status}"
                )
            self.stream.write(f"\x1b[2K{message}\n")
        self.stream.flush()


def positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def nonnegative_int(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("must be at least 0")
    return number


def input_file_path(value: str) -> pathlib.Path:
    path = pathlib.Path(value)
    if path.is_absolute() or (path.parts and path.parts[0].lower() == "input"):
        return path
    return INPUT_DIR / path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Workspace utilities for ordered downloads, fixed-header extraction, and ffmpeg segment combining."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    download_parser = subparsers.add_parser(
        "download",
        help="Download authorized URLs from a playlist or curl trace in order.",
    )
    download_parser.add_argument(
        "url_file",
        type=input_file_path,
        help="Filename under ./input containing a playlist, URL list, or curl --trace-ascii output.",
    )
    download_parser.add_argument(
        "-o",
        "--output-dir",
        type=pathlib.Path,
        default=None,
        help="Directory to write files into. Default: ./downloads/<input filename>",
    )
    download_parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite existing files instead of skipping them.",
    )
    download_parser.add_argument(
        "--no-compile",
        dest="compile_after",
        action="store_false",
        help="Only download files; do not compile them after a successful download.",
    )
    download_parser.set_defaults(compile_after=True)
    download_parser.add_argument(
        "--user-agent",
        default="Mozilla/5.0 (compatible; OrderedURLDownloader/1.0)",
        help="User-Agent header to send with requests.",
    )
    download_parser.add_argument(
        "--referer",
        default=None,
        help="Optional Referer header to send with requests.",
    )
    download_parser.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="Per-request timeout in seconds. Default: 30",
    )
    download_parser.add_argument(
        "--retries",
        type=int,
        default=5,
        help="Number of attempts per URL before giving up. Default: 5",
    )
    download_parser.add_argument(
        "--recovery-passes",
        type=nonnegative_int,
        default=1,
        help="Extra passes that retry only missing files. Default: 1",
    )
    download_parser.add_argument(
        "--chunk-size",
        type=int,
        default=1024 * 256,
        help="Bytes to read per chunk while downloading. Default: 262144",
    )
    download_parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Show per-download, compiler, and curl output.",
    )
    download_parser.set_defaults(func=run_download)

    extract_parser = subparsers.add_parser(
        "extract",
        help="Copy payload bytes after a fixed-size header.",
    )
    extract_parser.add_argument(
        "input_path",
        type=pathlib.Path,
        help="Input file or folder.",
    )
    extract_parser.add_argument(
        "output_path",
        type=pathlib.Path,
        help="Output file or folder.",
    )
    extract_parser.add_argument(
        "--pattern",
        default="*",
        help="Filename glob to use when input_path is a folder. Default: *",
    )
    extract_parser.add_argument(
        "--output-extension",
        default=".h264",
        help="Extension to use for extracted files in folder mode. Default: .h264",
    )
    extract_parser.set_defaults(prompt_for_header_size=True)
    extract_parser.set_defaults(func=run_extract)

    combine_parser = subparsers.add_parser(
        "combine",
        help="Combine ordered MP4 segment files with ffmpeg.",
    )
    combine_parser.add_argument(
        "--segments-dir",
        type=pathlib.Path,
        default=pathlib.Path("segments"),
        help="Folder containing ordered MP4 segment files. Default: ./segments",
    )
    combine_parser.add_argument(
        "--output",
        type=pathlib.Path,
        default=pathlib.Path("combined.mp4"),
        help="Output video path. Default: ./combined.mp4",
    )
    combine_parser.add_argument(
        "--ffmpeg",
        default="ffmpeg",
        help="ffmpeg executable to use. Default: ffmpeg",
    )
    combine_parser.add_argument(
        "--list-file",
        type=pathlib.Path,
        default=pathlib.Path("segments.txt"),
        help="Path to write the ffmpeg concat list. Default: ./segments.txt",
    )
    combine_parser.add_argument(
        "--extension",
        default=".mp4",
        help="Segment file extension to include. Default: .mp4",
    )
    combine_parser.set_defaults(prompt_for_cleanup=True)
    combine_parser.set_defaults(func=run_combine)

    run_all_parser = subparsers.add_parser(
        "run-all",
        help="Capture a request, download its segments, and compile the video.",
    )
    run_all_parser.add_argument(
        "-f",
        "--file",
        type=pathlib.Path,
        help="Run requests from this file through the full pipeline. Each request may be preceded by a filename on its own line; entries must be separated by blank lines.",
    )
    run_all_parser.add_argument(
        "-j",
        "--processes",
        type=positive_int,
        default=3,
        help="Maximum batch requests to process concurrently. Default: 3",
    )
    run_all_parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite existing downloaded files instead of skipping them.",
    )
    run_all_parser.add_argument(
        "--user-agent",
        default="Mozilla/5.0 (compatible; OrderedURLDownloader/1.0)",
        help="User-Agent header to send with download requests.",
    )
    run_all_parser.add_argument(
        "--referer",
        default=None,
        help="Optional Referer header to send with download requests.",
    )
    run_all_parser.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="Per-request timeout in seconds. Default: 30",
    )
    run_all_parser.add_argument(
        "--retries",
        type=int,
        default=5,
        help="Number of attempts per URL before giving up. Default: 5",
    )
    run_all_parser.add_argument(
        "--recovery-passes",
        type=nonnegative_int,
        default=1,
        help="Extra passes that retry only missing files. Default: 1",
    )
    run_all_parser.add_argument(
        "--chunk-size",
        type=int,
        default=1024 * 256,
        help="Bytes to read per chunk while downloading. Default: 262144",
    )
    run_all_parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Show curl, per-download, compiler, and ffmpeg output.",
    )
    run_all_parser.set_defaults(func=run_all)

    return parser


def is_absolute_url(value: str) -> bool:
    parsed = urllib.parse.urlparse(value)
    return bool(parsed.netloc and (parsed.scheme or value.startswith("//")))


def iter_urls(path: pathlib.Path) -> list[str]:
    urls: list[str] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.upper().startswith("HTTP/"):
            continue
        if any(character.isspace() for character in line):
            continue
        if ":" in line and not is_absolute_url(line):
            continue
        urls.append(line)
    return urls


def extract_trace_payloads(text: str) -> tuple[str, str]:
    lines = text.splitlines()
    request_data: list[str] = []
    response_data: list[str] = []
    section: str | None = None
    section_offset = 0
    section_length: int | None = None

    def finish_section() -> None:
        nonlocal section_offset, section_length
        if section_length is None or section_offset >= section_length:
            return
        padding = "." * (section_length - section_offset)
        if section == "request":
            request_data.append(padding)
        elif section == "response":
            response_data.append(padding)
        section_offset = section_length

    for line in lines:
        if line.startswith("=> Send header"):
            finish_section()
            section = "request"
            section_offset = 0
            length = re.search(r", (\d+) bytes", line)
            section_length = int(length.group(1)) if length else None
            continue
        if line.startswith("<= Recv data"):
            finish_section()
            section = "response"
            section_offset = 0
            length = re.search(r", (\d+) bytes", line)
            section_length = int(length.group(1)) if length else None
            continue
        if line.startswith(("=> ", "<= ", "* ")):
            finish_section()
            section = None
            section_length = None
            continue

        match = re.match(r"^([0-9a-fA-F]+): (.*)$", line)
        if not match:
            continue
        offset = int(match.group(1), 16)
        value = match.group(2)
        padding = "." * max(0, offset - section_offset)
        if section == "request":
            request_data.extend((padding, value))
        elif section == "response":
            response_data.extend((padding, value))
        section_offset = offset + len(value)

    finish_section()
    return "".join(request_data), "".join(response_data)


def parse_trace_request(
    request: str,
) -> tuple[str | None, str | None, list[tuple[str, str]]]:
    request_line = re.search(
        r"^(([A-Za-z][A-Za-z0-9_-]*)\s+(\S+?)\s+HTTP/\d+(?:\.\d+)?)",
        request,
        re.IGNORECASE,
    )
    method = request_line.group(2).upper() if request_line else None
    target = request_line.group(3) if request_line else None
    header_text = (request[request_line.end(1) :] if request_line else request).lstrip(".")
    headers = [
        (match.group(1), match.group(2).strip())
        for match in re.finditer(
            r"(?:^|\.{2,})([!#$%&'*+\-.^_`|~0-9A-Za-z]+):\s*(.*?)(?=(?:\.{2,}[!#$%&'*+\-.^_`|~0-9A-Za-z]+:)|\.{2,}$|$)",
            header_text,
            re.IGNORECASE,
        )
    ]
    host = next((value for name, value in headers if name.lower() == "host"), None)
    url = None
    if target and host:
        scheme = "http" if host.endswith(":80") else "https"
        url = urllib.parse.urljoin(f"{scheme}://{host}", target)
    elif target and is_absolute_url(target):
        url = target

    return method, url, headers


def parse_curl_trace(
    text: str,
) -> tuple[list[str], str | None, str | None, str | None]:
    """Extract playlist entries and request metadata from curl --trace-ascii output."""
    request, response = extract_trace_payloads(text)
    method, playlist_url, headers = parse_trace_request(request)
    referer = next(
        (value for name, value in headers if name.lower() == "referer"),
        None,
    )
    response_status = re.search(
        r"^[0-9a-fA-F]+:\s*HTTP/\d+(?:\.\d+)?\s+(\d{3})\b",
        text,
        re.IGNORECASE | re.MULTILINE,
    )
    content_type = re.search(
        r"^[0-9a-fA-F]+:\s*Content-Type:\s*([^\r\n]+)",
        text,
        re.IGNORECASE | re.MULTILINE,
    )

    payload = decode_chunked_trace_payload(response)
    entries = re.findall(r"#EXTINF:[^,]*,\.(.+?)\.(?=#EXT)", payload)
    direct_media_url = None
    content_type_value = content_type.group(1).strip().lower() if content_type else ""
    status_code = int(response_status.group(1)) if response_status else None
    if method == "GET" and playlist_url and not entries and status_code in {200, 206}:
        path = pathlib.PurePosixPath(urllib.parse.urlparse(playlist_url).path)
        suffix = path.suffix.lower()
        if content_type_value.startswith("video/mp4") or suffix == ".mp4":
            direct_media_url = playlist_url

    return (
        entries,
        playlist_url,
        referer,
        direct_media_url,
    )


def parse_m3u8_entries(payload: str) -> list[str]:
    entries: list[str] = []
    for raw_line in payload.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        entries.append(line)
    return entries


def parse_header_block(block: str) -> list[tuple[str, str]]:
    headers: list[tuple[str, str]] = []
    for raw_line in block.splitlines():
        line = raw_line.strip()
        if not line or ":" not in line:
            continue
        name, value = line.split(":", 1)
        headers.append((name.strip(), value.strip()))
    return headers


def parse_cdp_capture(
    text: str,
) -> tuple[list[str], str | None, str | None, str | None]:
    """Extract playlist entries from browser/CDP request-response captures."""
    if not re.search(r"^REQUEST\s*$", text, re.IGNORECASE | re.MULTILINE):
        return [], None, None, None

    for block in re.split(r"(?=^REQUEST\s*$)", text, flags=re.IGNORECASE | re.MULTILINE):
        if not block.strip():
            continue

        url_match = re.search(r"^URL:\s*(\S+)", block, re.IGNORECASE | re.MULTILINE)
        method_match = re.search(r"^Method:\s*(\S+)", block, re.IGNORECASE | re.MULTILINE)
        status_match = re.search(r"^Status:\s*(\d{3})\b", block, re.IGNORECASE | re.MULTILINE)
        content_type_match = re.search(
            r"^MIME type:\s*([^\r\n]+)", block, re.IGNORECASE | re.MULTILINE
        )
        request_headers_match = re.search(
            r"^Request headers:\s*\r?\n(.*?)(?=\r?\n\r?\n|^RESPONSE\s*$)",
            block,
            re.IGNORECASE | re.MULTILINE | re.DOTALL,
        )
        body_match = re.search(
            r"^Response body:\s*\r?\n(.*)$",
            block,
            re.IGNORECASE | re.MULTILINE | re.DOTALL,
        )

        url = url_match.group(1).strip() if url_match else None
        method = method_match.group(1).upper() if method_match else None
        status_code = int(status_match.group(1)) if status_match else None
        content_type = (
            content_type_match.group(1).strip().lower() if content_type_match else ""
        )
        headers = (
            parse_header_block(request_headers_match.group(1))
            if request_headers_match
            else []
        )
        referer = next(
            (value for name, value in headers if name.lower() == "referer"),
            None,
        )
        body = body_match.group(1).strip() if body_match else ""
        entries = parse_m3u8_entries(body)

        if entries:
            return entries, url, referer, None

        direct_media_url = None
        if method == "GET" and url and status_code in {200, 206}:
            path = pathlib.PurePosixPath(urllib.parse.urlparse(url).path)
            suffix = path.suffix.lower()
            if content_type.startswith("video/mp4") or suffix == ".mp4":
                direct_media_url = url
                return [], url, referer, direct_media_url

    return [], None, None, None


def decode_chunked_trace_payload(payload: str) -> str:
    """Remove HTTP chunk framing represented by dots in curl ASCII traces."""
    chunks: list[str] = []
    position = 0

    while position < len(payload):
        size_match = re.match(r"[0-9a-fA-F]+", payload[position:])
        if not size_match:
            return payload
        size_text = size_match.group(0)
        header_end = position + len(size_text)
        if payload[header_end : header_end + 2] != "..":
            return payload

        size = int(size_text, 16)
        position = header_end + 2
        if size == 0:
            return "".join(chunks)

        chunk_end = position + size
        if chunk_end > len(payload):
            return payload
        chunks.append(payload[position:chunk_end])
        position = chunk_end + 2

    return "".join(chunks) if chunks else payload


def prompt_for_base_url(url_file: pathlib.Path) -> str:
    while True:
        raw = input(
            f"No full links were found in {url_file.name}. Enter the full playlist URL to resolve relative links: "
        ).strip()
        if not raw:
            print("Please enter a full URL.", file=sys.stderr)
            continue
        if not is_absolute_url(raw):
            print(
                "Please enter a full URL such as https://example.com/path/v.m3u8",
                file=sys.stderr,
            )
            continue
        return raw


def resolve_urls(
    url_file: pathlib.Path,
) -> tuple[list[str], str | None, int, str | None]:
    text = url_file.read_text(encoding="utf-8")
    entries, trace_base_url, trace_referer, direct_media_url = parse_curl_trace(text)
    if not entries and not direct_media_url:
        entries, trace_base_url, trace_referer, direct_media_url = parse_cdp_capture(text)
    if not entries:
        entries = iter_urls(url_file)
    if not entries and direct_media_url:
        entries = [direct_media_url]
    if not entries:
        return [], None, 0, trace_referer

    base_url = trace_base_url or next(
        (entry for entry in entries if is_absolute_url(entry)), None
    )
    relative_count = sum(1 for entry in entries if not is_absolute_url(entry))

    if relative_count and base_url is None:
        base_url = prompt_for_base_url(url_file)

    resolved = [
        entry if is_absolute_url(entry) else urllib.parse.urljoin(base_url, entry)
        for entry in entries
    ]
    return resolved, base_url, relative_count, trace_referer


def filename_for_url(index: int, url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    basename = pathlib.PurePosixPath(parsed.path).name or "download.bin"
    return f"{index:05d}_{basename}"


def default_download_dir(url_file: pathlib.Path) -> pathlib.Path:
    return pathlib.Path("downloads") / url_file.stem


def download_coverage(
    trace_file: pathlib.Path, downloads_dir: pathlib.Path
) -> tuple[int, int]:
    urls = resolve_urls(trace_file)[0]
    missing = sum(
        not is_complete_download(downloads_dir / filename_for_url(index, url))
        for index, url in enumerate(urls, start=1)
    )
    return len(urls) - missing, len(urls)


def can_compile_partial_download(
    trace_file: pathlib.Path,
    downloads_dir: pathlib.Path,
    *,
    minimum_coverage: float = 0.99,
) -> tuple[bool, int, int]:
    present, total = download_coverage(trace_file, downloads_dir)
    return bool(total and present / total >= minimum_coverage), total - present, total


def is_complete_download(path: pathlib.Path) -> bool:
    return path.is_file() and path.stat().st_size > 0


def build_request_headers(user_agent: str, referer: str | None = None) -> dict[str, str]:
    headers = {
        "User-Agent": user_agent,
        "Accept": "*/*",
    }
    if referer:
        headers["Referer"] = referer
        parsed = urllib.parse.urlparse(referer)
        if parsed.scheme and parsed.netloc:
            headers["Origin"] = f"{parsed.scheme}://{parsed.netloc}"
    return headers


def download_file(
    url: str,
    destination: pathlib.Path,
    headers: dict[str, str],
    timeout: float,
    chunk_size: int,
) -> None:
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        with destination.open("wb") as handle:
            while True:
                chunk = response.read(chunk_size)
                if not chunk:
                    break
                handle.write(chunk)


def compile_after_download(output_dir: pathlib.Path, args: argparse.Namespace) -> int:
    if not getattr(args, "compile_after", True):
        return 0

    from compile import process as compile_downloads

    print(f"Compiling downloaded files from {output_dir.resolve()}...")
    try:
        output_file = compile_downloads(
            output_dir, verbose=getattr(args, "verbose", True)
        )
    except Exception as exc:
        print(f"Compile failed: {exc}", file=sys.stderr)
        return 1

    print(f"Compiled output: {output_file.resolve()}")
    return 0


def download_direct_mp4(trace_file: pathlib.Path, args: argparse.Namespace) -> int:
    text = trace_file.read_text(encoding="utf-8")
    request, _ = extract_trace_payloads(text)
    method, url, headers = parse_trace_request(request)
    if method != "GET" or not url:
        print("Could not reconstruct direct MP4 request from trace.", file=sys.stderr)
        return 1

    output_dir = args.output_dir or default_download_dir(trace_file)
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / filename_for_url(1, url)
    progress_callback = getattr(args, "progress_callback", None)

    if output_path.exists() and not args.overwrite and is_complete_download(output_path):
        if progress_callback:
            progress_callback(1, 1)
        print("Found 1/1 existing download(s).")
        print(f"All downloads completed successfully into {output_dir.resolve()}.")
        return compile_after_download(output_dir, args)

    temporary_path = output_path.with_name(f"{output_path.name}.part")
    if progress_callback:
        progress_callback(0, 1)

    command = ["curl", "--fail", "--location", "--output", str(temporary_path)]
    command.extend(["--request", method, url])
    for name, value in headers:
        command.extend(["--header", f"{name}: {value}"])

    print(f"[1/1] Replaying direct MP4 request {url}")
    output = None if getattr(args, "verbose", False) else subprocess.DEVNULL
    result = subprocess.run(command, stdout=output, stderr=output)
    if result.returncode != 0:
        if temporary_path.exists():
            temporary_path.unlink()
        print(
            f"Direct MP4 replay failed for {trace_file.name} (curl exit {result.returncode}).",
            file=sys.stderr,
        )
        return result.returncode

    temporary_path.replace(output_path)
    print(f"  Saved to {output_path}")
    print(f"All downloads completed successfully into {output_dir.resolve()}.")
    if progress_callback:
        progress_callback(1, 1)
    return compile_after_download(output_dir, args)


def run_download(args: argparse.Namespace) -> int:
    if not args.url_file.is_file():
        print(f"URL file not found: {args.url_file}", file=sys.stderr)
        return 1

    text = args.url_file.read_text(encoding="utf-8")
    _, _, _, direct_media_url = parse_curl_trace(text)
    if direct_media_url:
        return download_direct_mp4(args.url_file, args)

    urls, base_url, relative_count, trace_referer = resolve_urls(args.url_file)
    if not urls:
        print("No URLs found in input file.", file=sys.stderr)
        return 1
    args.resolved_urls = urls

    if not getattr(args, "referer", None) and trace_referer:
        args.referer = trace_referer
        print(f"Using Referer captured in trace: {trace_referer}")

    output_dir = args.output_dir or default_download_dir(args.url_file)
    output_dir.mkdir(parents=True, exist_ok=True)

    total = len(urls)
    if relative_count and base_url is not None:
        print(f"Resolved {relative_count} relative link(s) against {base_url}")

    referer_prompted = bool(getattr(args, "referer", None))
    progress_callback = getattr(args, "progress_callback", None)

    expected = [
        (index, url, output_dir / filename_for_url(index, url))
        for index, url in enumerate(urls, start=1)
    ]
    if args.overwrite:
        pending = expected
    else:
        pending = [item for item in expected if not is_complete_download(item[2])]

    completed = total - len(pending)
    if progress_callback:
        progress_callback(completed, total)
    if completed:
        print(f"Found {completed}/{total} existing download(s).")

    recovery_passes = getattr(args, "recovery_passes", 1)
    for pass_number in range(recovery_passes + 1):
        if not pending:
            break
        if pass_number:
            print(
                f"Recovery pass {pass_number}/{recovery_passes}: "
                f"retrying {len(pending)} missing file(s)."
            )
            time.sleep(min(pass_number * 2, 5))

        for index, url, output_path in pending:
            print(f"[{index}/{total}] Downloading {url}")
            temporary_path = output_path.with_name(f"{output_path.name}.part")
            success = False

            for attempt in range(1, args.retries + 1):
                try:
                    download_file(
                        url,
                        temporary_path,
                        build_request_headers(
                            args.user_agent, getattr(args, "referer", None)
                        ),
                        args.timeout,
                        args.chunk_size,
                    )
                    temporary_path.replace(output_path)
                except (
                    urllib.error.URLError,
                    http.client.HTTPException,
                    OSError,
                    UnicodeError,
                ) as exc:
                    if temporary_path.exists():
                        temporary_path.unlink()
                    if (
                        is_access_denied_error(exc)
                        and not getattr(args, "referer", None)
                        and not referer_prompted
                    ):
                        referer_prompted = True
                        referer = prompt_for_referer(url)
                        if referer:
                            args.referer = referer
                            print("  Retrying with Referer and Origin headers.")
                            continue
                    print(
                        f"  Attempt {attempt}/{args.retries} failed: {exc}",
                        file=sys.stderr,
                    )
                    if attempt < args.retries:
                        time.sleep(min(attempt, 3))
                else:
                    success = True
                    completed += 1
                    print(f"  Saved to {output_path}")
                    if progress_callback:
                        progress_callback(completed, total)
                    break

        pending = [item for item in expected if not is_complete_download(item[2])]

    if pending:
        print(f"Finished with {len(pending)} missing download(s).", file=sys.stderr)
        return 2

    print(f"All downloads completed successfully into {output_dir.resolve()}.")
    return compile_after_download(output_dir, args)


def extract_payload(input_path: pathlib.Path, output_path: pathlib.Path, header_size: int) -> None:
    data = input_path.read_bytes()
    if len(data) < header_size:
        raise ValueError(f"File is smaller than header size ({header_size} bytes).")
    payload = data[header_size:]
    output_path.write_bytes(payload)


def normalize_extension(value: str) -> str:
    return value if value.startswith(".") else f".{value}"


def default_combined_output(input_path: pathlib.Path) -> pathlib.Path:
    return pathlib.Path(f"{input_path.stem}.mp4")


def prompt_for_header_size(default: int = 64) -> int:
    while True:
        raw = input(
            f"Enter header size to remove in bytes (0 for none) [{default}]: "
        ).strip()
        if not raw:
            return default
        try:
            value = int(raw)
        except ValueError:
            print("Please enter a whole number.", file=sys.stderr)
            continue
        if value < 0:
            print("Header size must be zero or greater.", file=sys.stderr)
            continue
        return value


def prompt_for_referer(url: str) -> str | None:
    while True:
        raw = input(
            f"Access denied for {url}. Enter a Referer URL to retry, or press Enter to skip: "
        ).strip()
        if not raw:
            return None
        if not is_absolute_url(raw):
            print("Please enter a full URL such as https://example.com/page", file=sys.stderr)
            continue
        return raw


def prompt_yes_no(question: str, default: bool = False) -> bool:
    suffix = "[Y/n]" if default else "[y/N]"
    while True:
        raw = input(f"{question} {suffix}: ").strip().lower()
        if not raw:
            return default
        if raw in {"y", "yes"}:
            return True
        if raw in {"n", "no"}:
            return False
        print("Please answer yes or no.", file=sys.stderr)


def resolve_header_size(args: argparse.Namespace, default: int = 64) -> int:
    if getattr(args, "prompt_for_header_size", False):
        return prompt_for_header_size(default)

    header_size = getattr(args, "header_size", default)
    if header_size < 0:
        raise ValueError("Header size must be zero or greater.")
    return header_size


def is_access_denied_error(exc: BaseException) -> bool:
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in {401, 403}

    message = str(exc).lower()
    return any(token in message for token in ("401", "403", "forbidden", "access denied"))


def run_extract(args: argparse.Namespace) -> int:
    try:
        header_size = resolve_header_size(args)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1

    if args.input_path.is_file():
        if args.output_path.exists() and args.output_path.is_dir():
            print("Output path must be a file when input_path is a file.", file=sys.stderr)
            return 1
        try:
            extract_payload(args.input_path, args.output_path, header_size)
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 1
        print(f"Wrote payload to {args.output_path.resolve()}")
        return 0

    if not args.input_path.is_dir():
        print(f"Input path not found: {args.input_path}", file=sys.stderr)
        return 1

    output_extension = normalize_extension(args.output_extension)
    args.output_path.mkdir(parents=True, exist_ok=True)

    files = sorted(path for path in args.input_path.glob(args.pattern) if path.is_file())
    if not files:
        print("No matching files found for extraction.", file=sys.stderr)
        return 1

    failures = 0
    for input_file in files:
        output_file = args.output_path / f"{input_file.stem}{output_extension}"
        try:
            extract_payload(input_file, output_file, header_size)
        except ValueError as exc:
            failures += 1
            print(f"Skipping {input_file.name}: {exc}", file=sys.stderr)
            continue
        print(f"Extracted {input_file.name} -> {output_file.name}")

    if failures:
        print(f"Finished with {failures} skipped file(s).", file=sys.stderr)
        return 2

    return 0


def find_segments(segments_dir: pathlib.Path, extension: str) -> list[pathlib.Path]:
    if not segments_dir.is_dir():
        raise FileNotFoundError(f"Segments folder not found: {segments_dir}")

    normalized_extension = normalize_extension(extension).lower()
    segments = sorted(
        path
        for path in segments_dir.iterdir()
        if path.is_file() and path.suffix.lower() == normalized_extension
    )
    if not segments:
        raise FileNotFoundError(f"No {normalized_extension} files found in: {segments_dir}")

    return segments


def remove_files(paths: list[pathlib.Path]) -> int:
    removed = 0
    for path in paths:
        if path.exists() and path.is_file():
            path.unlink()
            removed += 1
    return removed


def remove_dir_if_empty(path: pathlib.Path) -> bool:
    if path.exists() and path.is_dir():
        try:
            next(path.iterdir())
        except StopIteration:
            path.rmdir()
            return True
    return False


def cleanup_combine_outputs(
    *,
    segments: list[pathlib.Path],
    list_file: pathlib.Path,
    segments_dir: pathlib.Path,
) -> None:
    removed_segments = remove_files(segments)
    removed_list = remove_files([list_file])
    removed_dir = remove_dir_if_empty(segments_dir)

    print(
        "Cleanup complete:"
        f" removed {removed_segments} segment file(s),"
        f" {removed_list} concat list file(s)"
        f"{', removed empty segments directory' if removed_dir else ''}."
    )


def cleanup_run_all_outputs(
    *,
    urls: list[str],
    downloads_dir: pathlib.Path,
    segments: list[pathlib.Path],
    segments_dir: pathlib.Path,
    list_file: pathlib.Path,
) -> None:
    download_files = [
        downloads_dir / filename_for_url(index, url)
        for index, url in enumerate(urls, start=1)
    ]

    removed_downloads = remove_files(download_files)
    removed_segments = remove_files(segments)
    removed_list = remove_files([list_file])
    removed_downloads_dir = remove_dir_if_empty(downloads_dir)
    removed_segments_dir = remove_dir_if_empty(segments_dir)

    print(
        "Cleanup complete:"
        f" removed {removed_downloads} downloaded file(s),"
        f" {removed_segments} extracted segment file(s),"
        f" {removed_list} concat list file(s)"
        f"{', removed empty downloads directory' if removed_downloads_dir else ''}"
        f"{', removed empty segments directory' if removed_segments_dir else ''}."
    )


def write_concat_list(list_file: pathlib.Path, segments: list[pathlib.Path]) -> None:
    lines = []
    for segment in segments:
        resolved = segment.resolve()
        escaped = str(resolved).replace("'", r"'\''")
        lines.append(f"file '{escaped}'")
    list_file.write_text("\n".join(lines) + "\n", encoding="utf-8")


def build_ffmpeg_command(
    ffmpeg: str,
    list_file: pathlib.Path,
    output: pathlib.Path,
) -> list[str]:
    command = [
        ffmpeg,
        "-y",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(list_file),
        "-c",
        "copy",
    ]

    command.append(str(output))
    return command


def run_combine(args: argparse.Namespace) -> int:
    try:
        segments = find_segments(args.segments_dir, args.extension)
    except FileNotFoundError as exc:
        print(exc, file=sys.stderr)
        return 1

    write_concat_list(args.list_file, segments)

    print(f"Found {len(segments)} segment files.")
    print(f"Wrote concat list to {args.list_file.resolve()}")

    command = build_ffmpeg_command(args.ffmpeg, args.list_file, args.output)
    print("Running:", " ".join(command))

    result = subprocess.run(command)
    if result.returncode != 0:
        print("ffmpeg copy concat failed.", file=sys.stderr)
        return result.returncode

    print(f"Created {args.output.resolve()}")
    cleanup_on_success = getattr(args, "cleanup_on_success", False)
    prompt_for_cleanup = getattr(args, "prompt_for_cleanup", False)
    if prompt_for_cleanup:
        cleanup_on_success = prompt_yes_no(
            "Combine finished successfully. Remove the segment files and concat list now?",
            default=False,
        )
    if cleanup_on_success:
        cleanup_combine_outputs(
            segments=segments,
            list_file=args.list_file,
            segments_dir=args.segments_dir,
        )
    return 0


def _clean_batch_name(candidate: str) -> str:
    candidate = candidate.strip()
    if candidate.lower().endswith(".txt"):
        candidate = candidate[:-4]
    return re.sub(r"[^A-Za-z0-9._-]+", "-", candidate).strip(".-")


def batch_request_names(
    requests: list[str], explicit_names: list[str | None] | None = None
) -> list[str]:
    names: list[str] = []
    counts: dict[str, int] = {}
    identifier_pattern = re.compile(
        r"(?<![A-Za-z0-9])([A-Za-z]{1,4}-[0-9]{1,3})(?![A-Za-z0-9])",
        re.IGNORECASE,
    )
    referer_pattern = re.compile(
        r"(?:referer\s*:\s*|(?:--referer|-e)\s+['\"]?)(https?://[^\s'\"]+)",
        re.IGNORECASE,
    )

    for index, request in enumerate(requests, start=1):
        candidate = ""
        if explicit_names and index <= len(explicit_names):
            candidate = _clean_batch_name(explicit_names[index - 1] or "")
        if not candidate:
            identifier = identifier_pattern.search(request)
            match = referer_pattern.search(request)
            candidate = identifier.group(1) if identifier else ""
            if not candidate and match:
                path_name = pathlib.PurePosixPath(
                    urllib.parse.urlparse(match.group(1)).path
                ).name
                candidate = urllib.parse.unquote(path_name)
            candidate = _clean_batch_name(candidate)
        base = candidate or f"request-{index:04d}"
        counts[base] = counts.get(base, 0) + 1
        suffix = f"-{counts[base]}" if counts[base] > 1 else ""
        names.append(f"{base}{suffix}")

    return names


def parse_batch_entries(text: str) -> list[tuple[str | None, str]]:
    blocks = [
        block.strip()
        for block in re.split(r"\r?\n[ \t]*\r?\n", text)
        if block.strip()
    ]
    if not any("\n" in block or "\r" in block for block in blocks):
        return [(None, line.strip()) for line in text.splitlines() if line.strip()]

    request_start = re.compile(
        r"^(?:curl(?:\.exe)?\s|https?://|(?:GET|HEAD|POST|PUT|PATCH|DELETE|CONNECT|OPTIONS|TRACE)\s+\S+(?:\s+HTTP/\d+(?:\.\d+)?)?$)",
        re.IGNORECASE,
    )
    entries: list[tuple[str | None, str]] = []
    for block in blocks:
        lines = block.splitlines()
        first_line = lines[0].strip()
        if request_start.match(first_line):
            entries.append((None, block))
        elif len(lines) > 1 and request_start.match(lines[1].strip()):
            entries.append((first_line, "\n".join(lines[1:]).strip()))
        elif not entries:
            entries.append((None, block))
        else:
            # A raw HTTP message separates its headers and payload with a blank line.
            name, request = entries[-1]
            entries[-1] = (name, f"{request}\n\n{block}")
    return entries


def parse_batch_requests(text: str) -> list[str]:
    return [request for _, request in parse_batch_entries(text)]


def run_batch_job(
    index: int,
    total: int,
    request: str,
    name: str,
    config: dict[str, object],
) -> tuple[str, int, str]:
    from compile import process as compile_downloads
    from download import download
    from input import create_trace_from_request

    config = dict(config)
    show_bar = bool(config.pop("show_progress", True))
    progress_events = config.pop("progress_queue", None)
    input_name = f"{name}.txt"
    progress = ConsoleProgressBar(f"Processing {input_name}", enabled=show_bar)

    def report(
        completed: int,
        count: int,
        stage: str,
        *,
        done: bool = False,
        success: bool = True,
    ) -> None:
        if progress_events is not None:
            progress_events.put(
                (index, input_name, completed, count, stage, done, success)
            )

    def show_progress(completed: int, count: int) -> None:
        progress.update(completed, count)
        report(completed, count, "Downloading")

    progress.update(0, 1)
    report(0, 1, "Capturing request")
    try:
        result, trace_file = create_trace_from_request(
            request, input_name, verbose=bool(config["verbose"])
        )
        if result != 0 or trace_file is None:
            progress.finish(f"Failed {input_name}")
            report(0, 1, "Request failed", done=True, success=False)
            return name, result or 1, "request failed"

        report(0, 1, "Downloading")
        result, downloads_dir = download(
            trace_file, progress_callback=show_progress, **config
        )
        missing_note = ""
        if result != 0:
            usable, missing, total_segments = can_compile_partial_download(
                trace_file, downloads_dir
            )
            if not usable:
                progress.finish(f"Failed {input_name}")
                report(0, 1, "Download failed", done=True, success=False)
                return name, result, f"download failed ({missing}/{total_segments} missing)"
            missing_note = f"; warning: {missing}/{total_segments} segments missing"

        report(1, 1, f"Compiling{missing_note}")
        output_file = compile_downloads(
            downloads_dir, verbose=bool(config["verbose"])
        )
        progress.finish(f"Completed {input_name} 100%")
        report(1, 1, "Completed", done=True)
        return name, 0, f"{output_file}{missing_note}"
    except Exception as exc:
        progress.finish(f"Failed {input_name}")
        report(0, 1, "Failed", done=True, success=False)
        return name, 1, str(exc)


def run_batch(args: argparse.Namespace) -> int:
    if not args.file.is_file():
        print(f"Batch file not found: {args.file}", file=sys.stderr)
        return 1

    entries = parse_batch_entries(args.file.read_text(encoding="utf-8-sig"))
    requests = [request for _, request in entries]
    if not requests:
        print(f"No requests found in {args.file}.", file=sys.stderr)
        return 1

    names = batch_request_names(requests, [name for name, _ in entries])
    config: dict[str, object] = {
        "overwrite": args.overwrite,
        "compile_after": False,
        "user_agent": args.user_agent,
        "referer": args.referer,
        "timeout": args.timeout,
        "retries": args.retries,
        "recovery_passes": args.recovery_passes,
        "chunk_size": args.chunk_size,
        "verbose": args.verbose,
    }
    worker_count = min(args.processes, len(requests))
    config["show_progress"] = worker_count == 1 and not args.verbose

    if worker_count == 1:
        jobs = [
            (index, len(requests), request, name, config)
            for index, (request, name) in enumerate(zip(requests, names), start=1)
        ]
        results = [run_batch_job(*job) for job in jobs]
    else:
        with multiprocessing.Manager() as manager:
            progress_queue = manager.Queue()
            config["progress_queue"] = progress_queue
            config["show_progress"] = False
            jobs = [
                (index, len(requests), request, name, config)
                for index, (request, name) in enumerate(zip(requests, names), start=1)
            ]
            display = BatchProgressDisplay(worker_count, enabled=not args.verbose)
            results = []
            with concurrent.futures.ProcessPoolExecutor(
                max_workers=worker_count
            ) as executor:
                pending = {
                    executor.submit(run_batch_job, *job) for job in jobs
                }
                while pending:
                    try:
                        display.update(*progress_queue.get(timeout=0.1))
                    except queue.Empty:
                        pass
                    finished = {future for future in pending if future.done()}
                    for future in finished:
                        results.append(future.result())
                    pending -= finished

                while True:
                    try:
                        display.update(*progress_queue.get_nowait())
                    except queue.Empty:
                        break

    failures = 0
    for name, result, detail in results:
        if args.verbose or result != 0 or "warning:" in detail:
            status = "OK" if result == 0 else "FAILED"
            print(f"{name}.txt: {status} - {detail}")
        failures += result != 0
    return 2 if failures else 0


def run_all(args: argparse.Namespace) -> int:
    if args.file is not None:
        return run_batch(args)

    from compile import process as compile_downloads
    from download import download
    from input import create_trace

    result, trace_file = create_trace(verbose=args.verbose)
    if result != 0 or trace_file is None:
        return result or 1

    progress = ConsoleProgressBar(
        f"Processing {trace_file.name}", enabled=not args.verbose
    )

    def show_progress(completed: int, count: int) -> None:
        progress.update(completed, count)

    show_progress(0, 1)
    result, downloads_dir = download(
        trace_file,
        overwrite=args.overwrite,
        compile_after=False,
        user_agent=args.user_agent,
        referer=args.referer,
        timeout=args.timeout,
        retries=args.retries,
        recovery_passes=args.recovery_passes,
        chunk_size=args.chunk_size,
        verbose=args.verbose,
        progress_callback=show_progress,
    )
    if result != 0:
        usable, missing, total_segments = can_compile_partial_download(
            trace_file, downloads_dir
        )
        if not usable:
            progress.finish(f"Failed {trace_file.name}")
            print(f"Failed {trace_file.name}", file=sys.stderr)
            return result
        print(
            f"Warning: compiling with {missing}/{total_segments} missing segments.",
            file=sys.stderr,
        )

    compile_downloads(downloads_dir, verbose=args.verbose)
    progress.finish(f"Completed {trace_file.name} 100%")
    if args.verbose:
        print(f"Completed {trace_file.name} 100%")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    arguments = sys.argv[1:] if argv is None else argv
    if not arguments or arguments[0] not in COMMANDS:
        arguments = ["run-all", *arguments]
    args = parser.parse_args(arguments)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
