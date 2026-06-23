import unittest
from pathlib import Path
import tempfile

from input import normalize_request
from tools import (
    batch_request_names,
    decode_chunked_trace_payload,
    parse_batch_entries,
    parse_batch_requests,
    parse_trace_request,
    resolve_urls,
)


class NormalizeRequestTests(unittest.TestCase):
    def test_curl_command(self):
        self.assertEqual(
            normalize_request("curl 'https://example.com/video.m3u8' -H 'X-Test: yes'"),
            ["https://example.com/video.m3u8", "-H", "X-Test: yes"],
        )

    def test_bare_url(self):
        self.assertEqual(
            normalize_request("https://example.com/video.m3u8"),
            ["https://example.com/video.m3u8"],
        )

    def test_raw_get_request(self):
        args = normalize_request(
            "GET /video.m3u8 HTTP/1.1\n"
            "Host: cdn.example.com\n"
            "Connection: keep-alive\n"
            "Accept-Encoding: gzip, br\n"
            "Referer: https://example.com/watch"
        )
        self.assertEqual(args[:3], ["--request", "GET", "https://cdn.example.com/video.m3u8"])
        self.assertIn("Referer: https://example.com/watch", args)
        self.assertNotIn("Connection: keep-alive", args)
        self.assertNotIn("Accept-Encoding: gzip, br", args)

    def test_raw_post_request_with_body(self):
        args = normalize_request(
            "POST https://api.example.com/items HTTP/1.1\n"
            "Content-Type: application/json\n"
            "Content-Length: 12\n\n"
            '{"ok": true}'
        )
        self.assertEqual(args[:3], ["--request", "POST", "https://api.example.com/items"])
        self.assertEqual(args[-2:], ["--data-binary", '{"ok": true}'])
        self.assertNotIn("Content-Length: 12", args)

    def test_relative_target_requires_host(self):
        with self.assertRaisesRegex(ValueError, "Host header"):
            normalize_request("DELETE /items/1 HTTP/1.1")

    def test_batch_keeps_raw_http_body_with_request(self):
        requests = parse_batch_requests(
            "POST https://api.example.com/items HTTP/1.1\n"
            "Content-Type: application/json\n\n"
            '{"ok": true}\n\n'
            "curl https://example.com/video.m3u8"
        )
        self.assertEqual(len(requests), 2)
        self.assertTrue(requests[0].endswith('{"ok": true}'))
        self.assertTrue(requests[1].startswith("curl "))

    def test_batch_parses_manual_names_before_requests(self):
        entries = parse_batch_entries(
            "first video\n"
            "curl https://example.com/one.m3u8\n\n"
            "second.txt\n"
            "GET /two.m3u8 HTTP/1.1\n"
            "Host: example.com"
        )
        self.assertEqual(entries[0], ("first video", "curl https://example.com/one.m3u8"))
        self.assertEqual(entries[1][0], "second.txt")
        self.assertTrue(entries[1][1].startswith("GET /two.m3u8 HTTP/1.1"))
        self.assertEqual(
            batch_request_names(
                [request for _, request in entries],
                [name for name, _ in entries],
            ),
            ["first-video", "second"],
        )

    def test_duplicate_manual_names_get_unique_suffixes(self):
        requests = ["https://example.com/one", "https://example.com/two"]
        self.assertEqual(
            batch_request_names(requests, ["video", "video"]),
            ["video", "video-2"],
        )

    def test_chunked_trace_payload_is_decoded(self):
        payload = "5..hello..6.. world..0...."
        self.assertEqual(decode_chunked_trace_payload(payload), "hello world")

    def test_batch_trace_without_playlist_falls_back_to_direct_media_url(self):
        trace = (
            "=> Send header, 82 bytes (0x52)\n"
            "0000: GET /videos/sample.mp4 HTTP/1.1\n"
            "0023: Host: cdn.example.com\n"
            "003a: Referer: https://example.com/watch\n"
            "<= Recv header, 30 bytes (0x1e)\n"
            "0000: HTTP/1.1 206 Partial Content\n"
            "<= Recv header, 25 bytes (0x19)\n"
            "0000: Content-Type: video/mp4\n"
        )
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "trace.txt"
            path.write_text(trace, encoding="utf-8")
            urls, base_url, relative_count, referer = resolve_urls(path)

        self.assertEqual(urls, ["https://cdn.example.com/videos/sample.mp4"])
        self.assertEqual(base_url, "https://cdn.example.com/videos/sample.mp4")
        self.assertEqual(relative_count, 0)
        self.assertEqual(referer, "https://example.com/watch")

    def test_parse_trace_request_reconstructs_headers(self):
        request = (
            "GET /videos/sample.mp4 HTTP/1.1.."
            "Host: cdn.example.com.."
            "Range: bytes=2195456-.."
            "Referer: https://example.com/watch.."
        )
        method, url, headers = parse_trace_request(request)

        self.assertEqual(method, "GET")
        self.assertEqual(url, "https://cdn.example.com/videos/sample.mp4")
        self.assertIn(("Range", "bytes=2195456-"), headers)
        self.assertIn(("Referer", "https://example.com/watch"), headers)


if __name__ == "__main__":
    unittest.main()
