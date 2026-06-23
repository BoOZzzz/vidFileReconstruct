#!/usr/bin/env python3

from pathlib import Path
import re
import shlex
import subprocess
import sys
import urllib.parse


REQUEST_LINE = re.compile(
    r"^([A-Za-z][A-Za-z0-9_-]*)\s+(\S+?)(?:\s+HTTP/\d+(?:\.\d+)?)?$"
)
BODY_METHODS = {"POST", "PUT", "PATCH"}
TRANSPORT_HEADERS = {
    "accept-encoding",
    "connection",
    "content-length",
    "host",
    "proxy-connection",
    "transfer-encoding",
}


def read_request() -> str:
    print(
        "Paste a curl command, raw HTTP request, or URL. "
        "Press Enter on a blank line when done:"
    )
    lines = []
    body_separator_seen = False
    while True:
        try:
            line = input()
        except EOFError:
            break
        if not line.strip() and _expects_http_body(lines) and not body_separator_seen:
            lines.append("")
            body_separator_seen = True
            continue
        if not line.strip():
            break
        lines.append(line)
    return "\n".join(lines).strip()


def _expects_http_body(lines: list[str]) -> bool:
    if not lines:
        return False
    match = REQUEST_LINE.fullmatch(lines[0].strip())
    if not match:
        return False
    method = match.group(1).upper()
    return method in BODY_METHODS or any(
        line.lower().startswith(("content-length:", "transfer-encoding:"))
        for line in lines[1:]
    )


def _raw_http_args(request: str) -> list[str] | None:
    lines = request.replace("\r\n", "\n").split("\n")
    match = REQUEST_LINE.fullmatch(lines[0].strip()) if lines else None
    if not match:
        return None

    method, target = match.groups()
    method = method.upper()
    headers: list[tuple[str, str]] = []
    body_lines: list[str] = []
    in_body = False

    for line in lines[1:]:
        if in_body:
            body_lines.append(line)
            continue
        if not line.strip():
            in_body = True
            continue
        if line[:1].isspace() and headers:
            name, value = headers[-1]
            headers[-1] = (name, f"{value} {line.strip()}")
            continue
        if ":" not in line:
            raise ValueError(f"Invalid HTTP header line: {line!r}")
        name, value = line.split(":", 1)
        headers.append((name.strip(), value.strip()))

    host = next((value for name, value in headers if name.lower() == "host"), None)
    parsed = urllib.parse.urlsplit(target)
    if not parsed.scheme:
        if target.startswith("//"):
            target = f"https:{target}"
        elif host:
            scheme = "http" if host.rsplit(":", 1)[-1] == "80" else "https"
            target = urllib.parse.urljoin(f"{scheme}://{host}", target)
        else:
            raise ValueError("A relative HTTP request target requires a Host header")

    args = ["--request", method, target]
    for name, value in headers:
        if name.lower() not in TRANSPORT_HEADERS:
            args.extend(("--header", f"{name}: {value}"))

    body = "\n".join(body_lines)
    if in_body and body:
        args.extend(("--data-binary", body))
    return args


def normalize_request(request: str) -> list[str]:
    request = request.strip()
    raw_http_args = _raw_http_args(request)
    if raw_http_args is not None:
        return raw_http_args

    if re.fullmatch(r"https?://\S+", request, re.IGNORECASE):
        return [request]

    normalized = re.sub(r"(?:\\|\^|`)\r?\n", " ", request)
    args = shlex.split(normalized, posix=True)
    if args and Path(args[0]).name.lower() in {"curl", "curl.exe"}:
        args = args[1:]
    if not args:
        raise ValueError("No request provided")
    return args


def create_trace_from_request(
    request: str, output_name: str, *, verbose: bool = True
) -> tuple[int, Path | None]:
    output_file = Path("input") / output_name
    output_file.parent.mkdir(parents=True, exist_ok=True)

    try:
        curl_args = normalize_request(request)
    except ValueError as exc:
        print(f"Invalid request: {exc}", file=sys.stderr)
        return 2, None
    command = ["curl", "--trace-ascii", str(output_file), *curl_args]
    output = None if verbose else subprocess.DEVNULL
    result = subprocess.run(command, stdout=output, stderr=output)
    return result.returncode, output_file if result.returncode == 0 else None


def create_trace(*, verbose: bool = True) -> tuple[int, Path | None]:
    request = read_request()
    if not request:
        print("No request provided.", file=sys.stderr)
        return 1, None

    output_name = input("Enter the output filename: ").strip()
    if not output_name:
        print("No output filename provided.", file=sys.stderr)
        return 1, None

    return create_trace_from_request(request, output_name, verbose=verbose)


def main() -> int:
    result, output_file = create_trace()
    if output_file is not None:
        print(f"Trace saved to {output_file}")
    return result


if __name__ == "__main__":
    raise SystemExit(main())
