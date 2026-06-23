from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass
from pathlib import Path
import re
import tempfile
from urllib.parse import quote, urljoin

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

BASE_URL = "https://missav.ws/en/search/"
START_HEADERS: dict[str, str] = {
    "Referer": "https://missav.ws/dm265/en",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36 Edg/149.0.0.0",
}
EDGE_EXECUTABLE_PATH = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
ADBLOCK_EXTENSION_PATH = r"C:\Users\wzeng\AppData\Local\Microsoft\Edge\User Data\Default\Extensions\odfafepnkmbhccpbejgmiehpchacaeak\2026.511.71.0_0"
FINAL_VISIBLE_CAPTURE_TIMEOUT_MS = 120000
M3U8_MATCH_TEXT = ".m3u8"
VIDEO_M3U8_MATCH_TEXT = "video.m3u8"


@dataclass
class CapturedRequest:
    url: str
    method: str = "GET"
    headers: dict[str, str] | None = None
    post_data: str | None = None
    resource_type: str = "unknown"
    source: str = "unknown"
    request_id: str | None = None
    response_status: int | None = None
    response_status_text: str | None = None
    response_headers: dict[str, str] | None = None
    mime_type: str | None = None
    encoded_data_length: int | None = None
    response_body: str | None = None
    response_body_base64_encoded: bool | None = None
    response_body_error: str | None = None


@dataclass
class RequestRecord:
    url: str
    method: str
    headers: dict[str, str]
    resource_type: str = "unknown"
    source: str = "unknown"
    request_id: str | None = None
    response_status: int | None = None
    response_status_text: str | None = None
    response_headers: dict[str, str] | None = None
    mime_type: str | None = None


class NetworkCapture:
    def __init__(self) -> None:
        self.all_request_urls: list[str] = []
        self.m3u8_candidate_urls: list[str] = []
        self.video_m3u8_requests: list[CapturedRequest] = []
        self.request_records: list[RequestRecord] = []
        self.seen_request_urls: set[str] = set()
        self.seen_candidate_urls: set[str] = set()
        self.video_m3u8_by_url: dict[str, CapturedRequest] = {}
        self.video_m3u8_by_request_id: dict[str, CapturedRequest] = {}


def resolve_browser_executable_path(playwright) -> str | None:
    chromium_path = playwright.chromium.executable_path
    if chromium_path and Path(chromium_path).exists():
        return chromium_path

    edge_path = Path(EDGE_EXECUTABLE_PATH)
    if edge_path.exists():
        return str(edge_path)

    return None


def write_response_file(response_body: str, output_path: Path) -> None:
    output_path.write_text(response_body, encoding="utf-8")


def write_lines_file(lines: list[str], output_path: Path) -> None:
    output_path.write_text("\n".join(lines), encoding="utf-8")


def ensure_directory_exists(directory_path: Path) -> None:
    directory_path.mkdir(parents=True, exist_ok=True)


def sanitize_file_name(value: str) -> str:
    sanitized = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(value or "").strip())
    sanitized = re.sub(r"\s+", "_", sanitized)
    sanitized = re.sub(r"_+", "_", sanitized)
    sanitized = sanitized.strip("_")
    return sanitized or "capture"


def format_headers(headers: dict[str, str] | None) -> str:
    entries = list((headers or {}).items())
    if not entries:
        return "none"
    return "\n".join(f"{name}: {value}" for name, value in entries)


def build_first_url(base_url: str, prompt: str) -> str:
    if "{prompt}" in base_url:
        return base_url.replace("{prompt}", quote(prompt))
    return urljoin(base_url.rstrip("/") + "/", quote(prompt))


def read_prompt_value() -> str:
    return input("\nEnter prompt value to append to BASE_URL: ").strip()


def print_captured_requests(requests: list[CapturedRequest]) -> None:
    if not requests:
        print("\nNo full requests containing 'video.m3u8' were captured.")
        return

    print("\nCaptured full requests containing 'video.m3u8':")
    for index, captured in enumerate(requests, start=1):
        print(f"\nRequest {index}:")
        print(f"  URL: {captured.url}")
        print(f"  Method: {captured.method}")
        print(f"  Source: {captured.source or 'unknown'}")
        print(f"  Resource type: {captured.resource_type or 'unknown'}")
        print(f"  Post data: {captured.post_data or 'none'}")
        print("  Headers:")
        for name, value in (captured.headers or {}).items():
            print(f"    {name}: {value}")


def print_m3u8_candidates(urls: list[str]) -> None:
    if not urls:
        print("\nNo .m3u8 candidate URLs were captured.")
        return

    print("\nCaptured .m3u8 candidate URLs:")
    for index, url in enumerate(urls, start=1):
        print(f"{index:03d}. {url}")


def print_all_request_urls(urls: list[str]) -> None:
    if not urls:
        print("\nNo request URLs were captured.")
        return

    print("\nCaptured request URLs:")
    for index, url in enumerate(urls, start=1):
        print(f"{index:04d}. {url}")


def print_headers(label: str, headers: dict[str, str]) -> None:
    if not headers:
        print(f"\n{label}: none")
        return

    print(f"\n{label}:")
    for name, value in headers.items():
        print(f"  {name}: {value}")


def write_video_m3u8_capture_file(captures: list[CapturedRequest], prompt_value: str) -> Path:
    input_directory = Path("input").resolve()
    ensure_directory_exists(input_directory)

    output_path = input_directory / f"{sanitize_file_name(prompt_value)}.txt"
    lines: list[str] = []

    for captured in captures:
        status = "unknown"
        if captured.response_status is not None:
            status = f"{captured.response_status} {captured.response_status_text or ''}".strip()

        encoded = (
            "unknown"
            if captured.response_body_base64_encoded is None
            else str(captured.response_body_base64_encoded)
        )

        lines.extend(
            [
                "REQUEST",
                f"URL: {captured.url}",
                f"Method: {captured.method or 'GET'}",
                f"Source: {captured.source or 'unknown'}",
                f"Resource type: {captured.resource_type or 'unknown'}",
                f"Request ID: {captured.request_id or 'unknown'}",
                f"Post data: {captured.post_data or 'none'}",
                "",
                "Request headers:",
                format_headers(captured.headers),
                "",
                "RESPONSE",
                f"Status: {status}",
                f"MIME type: {captured.mime_type or 'unknown'}",
                f"Encoded data length: {captured.encoded_data_length or 'unknown'}",
                f"Body base64 encoded by CDP: {encoded}",
                "",
                "Response headers:",
                format_headers(captured.response_headers),
                "",
                "Response body:",
            ]
        )

        if captured.response_body is not None:
            lines.append(captured.response_body)
        elif captured.response_body_error:
            lines.append(f"[Unable to read response body: {captured.response_body_error}]")
        else:
            lines.append("[Response body was not captured before timeout.]")

    output_path.write_text("\n".join(lines), encoding="utf-8")
    return output_path


def record_captured_request(capture: NetworkCapture, request_info: dict) -> CapturedRequest | None:
    url = request_info.get("url") or ""
    if not url:
        return None

    method = request_info.get("method") or "GET"
    headers = dict(request_info.get("headers") or {})
    post_data = request_info.get("post_data")
    resource_type = request_info.get("resource_type") or "unknown"
    source = request_info.get("source") or "unknown"
    request_id = request_info.get("request_id")
    response_status = request_info.get("response_status")
    response_status_text = request_info.get("response_status_text")
    response_headers = request_info.get("response_headers")
    mime_type = request_info.get("mime_type")

    capture.request_records.append(
        RequestRecord(
            url=url,
            method=method,
            headers=headers,
            resource_type=resource_type,
            source=source,
            request_id=request_id,
            response_status=response_status,
            response_status_text=response_status_text,
            response_headers=response_headers,
            mime_type=mime_type,
        )
    )

    if url not in capture.seen_request_urls:
        capture.seen_request_urls.add(url)
        capture.all_request_urls.append(url)

    if M3U8_MATCH_TEXT in url.lower() and url not in capture.seen_candidate_urls:
        capture.seen_candidate_urls.add(url)
        capture.m3u8_candidate_urls.append(url)
        print(f"Captured .m3u8 candidate from {source}: {url}")

    if VIDEO_M3U8_MATCH_TEXT not in url.lower():
        return None

    captured = capture.video_m3u8_by_url.get(url)
    if captured is None:
        captured = CapturedRequest(
            url=url,
            method=method,
            headers=headers,
            post_data=post_data,
            resource_type=resource_type,
            source=source,
            request_id=request_id,
            response_status=response_status,
            response_status_text=response_status_text,
            response_headers=dict(response_headers or {}) or None,
            mime_type=mime_type,
        )
        capture.video_m3u8_by_url[url] = captured
        capture.video_m3u8_requests.append(captured)
        print(f"Captured video.m3u8 match from {source}: {url}")

    captured.method = captured.method or method
    captured.headers = captured.headers or headers
    captured.post_data = captured.post_data or post_data
    captured.resource_type = resource_type or captured.resource_type
    captured.source = source or captured.source
    captured.request_id = captured.request_id or request_id
    captured.response_status = response_status or captured.response_status
    captured.response_status_text = response_status_text or captured.response_status_text
    captured.response_headers = dict(response_headers or {}) or captured.response_headers
    captured.mime_type = mime_type or captured.mime_type

    return captured


def attach_network_capture(page, context) -> NetworkCapture:
    capture = NetworkCapture()

    def on_request(request) -> None:
        record_captured_request(
            capture,
            {
                "url": request.url,
                "method": request.method,
                "headers": dict(request.headers),
                "post_data": request.post_data,
                "resource_type": request.resource_type,
                "source": "playwright",
            },
        )

    page.on("request", on_request)

    cdp_session = context.new_cdp_session(page)
    cdp_session.send("Network.enable")

    def on_request_will_be_sent(event) -> None:
        request = event.get("request") or {}
        captured = record_captured_request(
            capture,
            {
                "request_id": event.get("requestId"),
                "url": request.get("url"),
                "method": request.get("method"),
                "headers": request.get("headers"),
                "post_data": request.get("postData"),
                "resource_type": event.get("type"),
                "source": "cdp-request",
            },
        )
        if captured and event.get("requestId"):
            capture.video_m3u8_by_request_id[event["requestId"]] = captured

    def on_response_received(event) -> None:
        response = event.get("response") or {}
        captured = record_captured_request(
            capture,
            {
                "request_id": event.get("requestId"),
                "url": response.get("url"),
                "method": "GET",
                "headers": response.get("requestHeaders"),
                "response_status": response.get("status"),
                "response_status_text": response.get("statusText"),
                "response_headers": response.get("headers"),
                "mime_type": response.get("mimeType"),
                "resource_type": event.get("type"),
                "source": "cdp-response",
            },
        )
        if captured and event.get("requestId"):
            capture.video_m3u8_by_request_id[event["requestId"]] = captured

    def on_loading_finished(event) -> None:
        request_id = event.get("requestId")
        captured = capture.video_m3u8_by_request_id.get(request_id)
        if captured is None:
            return

        try:
            response_body = cdp_session.send("Network.getResponseBody", {"requestId": request_id})
            body = response_body.get("body")
            base64_encoded = bool(response_body.get("base64Encoded"))
            captured.response_body = (
                base64.b64decode(body).decode("utf-8", errors="replace")
                if base64_encoded and body is not None
                else body
            )
            captured.response_body_base64_encoded = base64_encoded
            captured.encoded_data_length = event.get("encodedDataLength")
            print(f"Captured response body for video.m3u8: {captured.url}")
        except Exception as exc:
            captured.response_body_error = str(exc)
            print(f"Could not capture response body for video.m3u8: {exc}")

    cdp_session.on("Network.requestWillBeSent", on_request_will_be_sent)
    cdp_session.on("Network.responseReceived", on_response_received)
    cdp_session.on("Network.loadingFinished", on_loading_finished)

    return capture


def create_session(playwright, start_headers: dict[str, str], headless: bool = False):
    executable_path = resolve_browser_executable_path(playwright)
    launch_args = ["--no-sandbox", "--disable-setuid-sandbox"]

    has_extension = bool(ADBLOCK_EXTENSION_PATH and Path(ADBLOCK_EXTENSION_PATH).exists())
    if not headless and has_extension:
        launch_args.append(f"--disable-extensions-except={ADBLOCK_EXTENSION_PATH}")
        launch_args.append(f"--load-extension={ADBLOCK_EXTENSION_PATH}")
        print(f"Loading extension: {ADBLOCK_EXTENSION_PATH}")
    elif not headless:
        print(f"Adblock extension not found at: {ADBLOCK_EXTENSION_PATH}")

    initial_headers = dict(start_headers or {})
    user_agent = initial_headers.pop("User-Agent", None) or initial_headers.pop("user-agent", None)

    temp_user_data_dir = None
    if not headless and has_extension:
        temp_user_data_dir = tempfile.TemporaryDirectory(prefix="sample-link-crawler-")
        context = playwright.chromium.launch_persistent_context(
            user_data_dir=temp_user_data_dir.name,
            headless=headless,
            executable_path=executable_path,
            args=launch_args,
            user_agent=user_agent,
            extra_http_headers=initial_headers,
            viewport={"width": 1366, "height": 900},
        )
        browser = context.browser
    else:
        browser = playwright.chromium.launch(
            headless=headless,
            executable_path=executable_path,
            args=launch_args,
        )
        context = browser.new_context(
            user_agent=user_agent,
            extra_http_headers=initial_headers,
            viewport={"width": 1366, "height": 900},
        )

    page = context.new_page()
    capture = attach_network_capture(page, context)
    return browser, context, page, capture, temp_user_data_dir


def wait_for_video_m3u8_capture(
    page,
    capture: NetworkCapture,
    timeout_ms: int = FINAL_VISIBLE_CAPTURE_TIMEOUT_MS,
    poll_ms: int = 500,
) -> tuple[bool, int, CapturedRequest | None]:
    elapsed_ms = 0
    while elapsed_ms < timeout_ms:
        completed_capture = next(
            (
                request
                for request in capture.video_m3u8_requests
                if request.response_body is not None or request.response_body_error
            ),
            None,
        )
        if completed_capture is not None:
            return True, elapsed_ms, completed_capture

        page.wait_for_timeout(poll_ms)
        elapsed_ms += poll_ms

    return bool(capture.video_m3u8_requests), elapsed_ms, (
        capture.video_m3u8_requests[0] if capture.video_m3u8_requests else None
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Open a visible browser, let a video play, and capture video.m3u8 request/response traffic."
    )
    parser.add_argument(
        "--output",
        default="response.html",
        help="Output HTML file path. Default: response.html",
    )
    parser.add_argument(
        "--requests-output",
        default="captured_requests.txt",
        help="Output text file for all captured request URLs. Default: captured_requests.txt",
    )
    args = parser.parse_args()

    if not BASE_URL:
        print("Set BASE_URL near the top of the file before running this script.")
        return

    prompt_value = read_prompt_value()
    if not prompt_value:
        print("No prompt value provided.")
        return

    first_url = build_first_url(BASE_URL, prompt_value)
    print(f"\nFirst URL: {first_url}")
    print_headers("Start headers", START_HEADERS)

    playwright = None
    browser = None
    context = None
    temp_user_data_dir = None
    try:
        playwright = sync_playwright().start()
        browser, context, page, capture, temp_user_data_dir = create_session(
            playwright,
            START_HEADERS,
            headless=False,
        )

        print(f"Opening first URL in visible browser: {first_url}")
        page.goto(first_url, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(1000)
        visible_first_page_url = page.url
        print(f"Visible browser reached first URL: {visible_first_page_url}")

        final_page_html = page.content()
        print(
            f"Click/play the video in the visible browser. Waiting up to {FINAL_VISIBLE_CAPTURE_TIMEOUT_MS // 1000}s for video.m3u8 traffic..."
        )

        found_match, elapsed_ms, _captured = wait_for_video_m3u8_capture(page, capture)
        if found_match:
            print(f"Captured video.m3u8 traffic after: {elapsed_ms}ms")
        else:
            print(f"Timed out after {elapsed_ms}ms without capturing video.m3u8 traffic")

        context.close()
        context = None
        if browser is not None and temp_user_data_dir is None:
            browser.close()
        browser = None
        print("Closed visible browser.")

        captured_response_path = write_video_m3u8_capture_file(capture.video_m3u8_requests, prompt_value)
        print(f"Saved video.m3u8 request/response capture to: {captured_response_path}")

        output_path = Path(args.output).resolve()
        write_response_file(final_page_html, output_path)
        print(f"\nSaved response body to: {output_path}")

        requests_output_path = Path(args.requests_output).resolve()
        write_lines_file(capture.all_request_urls, requests_output_path)
        print(f"Saved captured request URLs to: {requests_output_path}")

        print_all_request_urls(capture.all_request_urls)
        print_m3u8_candidates(capture.m3u8_candidate_urls)
        print_captured_requests(capture.video_m3u8_requests)
    except PlaywrightError as exc:
        print(f"Request failed: {exc}")
    except Exception as exc:
        print(f"Request failed: {exc}")
    finally:
        if context is not None:
            context.close()
        if browser is not None and temp_user_data_dir is None:
            browser.close()
        if temp_user_data_dir is not None:
            temp_user_data_dir.cleanup()
        if playwright is not None:
            playwright.stop()


if __name__ == "__main__":
    main()
