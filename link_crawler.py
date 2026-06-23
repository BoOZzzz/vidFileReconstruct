from __future__ import annotations

import argparse
from dataclasses import dataclass

from playwright.sync_api import sync_playwright


@dataclass
class RequestInfo:
    url: str
    headers: dict[str, str]


def build_request_info(url: str) -> RequestInfo:
    headers = {
        "Referer": url,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36",
    }
    return RequestInfo(url=url, headers=headers)


def send_request(request_info: RequestInfo) -> str:
    headers = dict(request_info.headers)
    user_agent = headers.pop("User-Agent", None)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent=user_agent,
            extra_http_headers=headers,
        )
        page = context.new_page()
        page.goto(request_info.url, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(3000)
        body = page.content()
        context.close()
        browser.close()
        return body


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Send a GET request to a URL, using that same URL as the Referer, and print the response body."
    )
    parser.add_argument("url", help="Target URL, for example https://example.com")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    request_info = build_request_info(args.url)

    print(f"\nRequest URL: {request_info.url}")
    print("Headers:")
    for name, value in request_info.headers.items():
        print(f"  {name}: {value}")

    try:
        response_body = send_request(request_info)
    except Exception as exc:
        print(f"Request failed: {exc}")
        return

    print("\nResponse body:\n")
    print(response_body)


if __name__ == "__main__":
    main()
