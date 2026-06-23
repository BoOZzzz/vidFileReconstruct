import argparse
import contextlib
import io
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import download
from download import download as wrapper_download
from tools import resolve_urls, run_download


class DownloadRecoveryTests(unittest.TestCase):
    def test_recovery_pass_retries_only_missing_file(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            url_file = root / "input.txt"
            output_dir = root / "downloads"
            url_file.write_text("https://example.com/segment.ts\n", encoding="utf-8")
            calls = 0

            def fake_download(url, destination, headers, timeout, chunk_size):
                nonlocal calls
                calls += 1
                if calls == 1:
                    raise urllib.error.URLError("temporary failure")
                destination.write_bytes(b"segment")

            args = argparse.Namespace(
                url_file=url_file,
                output_dir=output_dir,
                overwrite=False,
                compile_after=False,
                user_agent="test",
                referer=None,
                timeout=1,
                retries=1,
                recovery_passes=1,
                chunk_size=1024,
                progress_callback=None,
            )
            output = io.StringIO()
            with mock.patch("tools.download_file", side_effect=fake_download):
                with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                    result = run_download(args)

            self.assertEqual(result, 0)
            self.assertEqual(calls, 2)
            self.assertIn("Recovery pass 1/1", output.getvalue())
            self.assertTrue((output_dir / "00001_segment.ts").is_file())

    def test_direct_mp4_trace_replays_curl_request(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            url_file = root / "trace.txt"
            output_dir = root / "downloads"
            url_file.write_text(
                "=> Send header, 120 bytes (0x78)\n"
                "0000: GET /videos/sample.mp4 HTTP/1.1\n"
                "0023: Host: cdn.example.com\n"
                "003a: Range: bytes=2195456-\n"
                "0053: Referer: https://example.com/watch\n"
                "<= Recv header, 30 bytes (0x1e)\n"
                "0000: HTTP/1.1 206 Partial Content\n"
                "<= Recv header, 25 bytes (0x19)\n"
                "0000: Content-Type: video/mp4\n",
                encoding="utf-8",
            )
            args = argparse.Namespace(
                url_file=url_file,
                output_dir=output_dir,
                overwrite=False,
                compile_after=False,
                user_agent="test",
                referer=None,
                timeout=1,
                retries=1,
                recovery_passes=1,
                chunk_size=1024,
                progress_callback=None,
                verbose=False,
            )

            def fake_run(command, stdout=None, stderr=None):
                output_path = Path(command[command.index("--output") + 1])
                output_path.write_bytes(b"mp4")
                return mock.Mock(returncode=0)

            with mock.patch("tools.subprocess.run", side_effect=fake_run) as run_mock:
                result = run_download(args)

            self.assertEqual(result, 0)
            self.assertTrue((output_dir / "00001_sample.mp4").is_file())
            command = run_mock.call_args.args[0]
            self.assertIn("--request", command)
            self.assertIn("https://cdn.example.com/videos/sample.mp4", command)
            self.assertIn("Range: bytes=2195456-", command)

    def test_cdp_capture_resolves_embedded_playlist_body(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            url_file = root / "capture.txt"
            url_file.write_text(
                "REQUEST\n"
                "URL: https://cdn.example.com/media/1080p/video.m3u8\n"
                "Method: GET\n"
                "\n"
                "Request headers:\n"
                "user-agent: Mozilla/5.0\n"
                "referer: https://example.com/watch\n"
                "\n"
                "RESPONSE\n"
                "Status: 200\n"
                "MIME type: application/vnd.apple.mpegurl\n"
                "\n"
                "Response body:\n"
                "#EXTM3U\n"
                "#EXTINF:4.000000,\n"
                "video0.jpeg\n"
                "#EXTINF:4.000000,\n"
                "video1.jpeg\n",
                encoding="utf-8",
            )

            urls, base_url, relative_count, referer = resolve_urls(url_file)

            self.assertEqual(
                urls,
                [
                    "https://cdn.example.com/media/1080p/video0.jpeg",
                    "https://cdn.example.com/media/1080p/video1.jpeg",
                ],
            )
            self.assertEqual(base_url, "https://cdn.example.com/media/1080p/video.m3u8")
            self.assertEqual(relative_count, 2)
            self.assertEqual(referer, "https://example.com/watch")

    def test_cdp_capture_download_uses_captured_referer(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            url_file = root / "capture.txt"
            output_dir = root / "downloads"
            url_file.write_text(
                "REQUEST\n"
                "URL: https://cdn.example.com/media/1080p/video.m3u8\n"
                "Method: GET\n"
                "\n"
                "Request headers:\n"
                "referer: https://example.com/watch\n"
                "\n"
                "RESPONSE\n"
                "Status: 200\n"
                "MIME type: application/vnd.apple.mpegurl\n"
                "\n"
                "Response body:\n"
                "#EXTM3U\n"
                "#EXTINF:4.000000,\n"
                "video0.jpeg\n",
                encoding="utf-8",
            )
            captured_headers = []

            def fake_download(url, destination, headers, timeout, chunk_size):
                captured_headers.append(headers)
                destination.write_bytes(b"segment")

            args = argparse.Namespace(
                url_file=url_file,
                output_dir=output_dir,
                overwrite=False,
                compile_after=False,
                user_agent="test",
                referer=None,
                timeout=1,
                retries=1,
                recovery_passes=0,
                chunk_size=1024,
                progress_callback=None,
                verbose=False,
            )

            with mock.patch("tools.download_file", side_effect=fake_download):
                result = run_download(args)

            self.assertEqual(result, 0)
            self.assertEqual(captured_headers[0]["Referer"], "https://example.com/watch")
            self.assertEqual(captured_headers[0]["Origin"], "https://example.com")

    def test_download_compiles_by_default_after_success(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            url_file = root / "input.txt"
            output_dir = root / "downloads"
            output_file = root / "output.mp4"
            url_file.write_text("https://example.com/segment.ts\n", encoding="utf-8")

            def fake_download(url, destination, headers, timeout, chunk_size):
                destination.write_bytes(b"segment")

            args = argparse.Namespace(
                url_file=url_file,
                output_dir=output_dir,
                overwrite=False,
                user_agent="test",
                referer=None,
                timeout=1,
                retries=1,
                recovery_passes=0,
                chunk_size=1024,
                progress_callback=None,
                verbose=False,
            )

            with mock.patch("tools.download_file", side_effect=fake_download):
                with mock.patch("compile.process", return_value=output_file) as compile_mock:
                    result = run_download(args)

            self.assertEqual(result, 0)
            compile_mock.assert_called_once_with(output_dir, verbose=False)

    def test_quiet_wrapper_surfaces_failure_output(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            url_file = root / "trace.txt"
            url_file.write_text("placeholder", encoding="utf-8")

            def fake_run_download(args):
                print("Direct MP4 replay failed for trace.txt (curl exit 7).")
                return 7

            stderr = io.StringIO()
            with mock.patch("download.run_download", side_effect=fake_run_download):
                with contextlib.redirect_stderr(stderr):
                    result, output_dir = wrapper_download(url_file, verbose=False)

            self.assertEqual(result, 7)
            self.assertTrue(str(output_dir).endswith("downloads\\trace"))
            self.assertIn("curl exit 7", stderr.getvalue())

    def test_download_py_defaults_to_console_progress(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            url_file = root / "input.txt"
            url_file.write_text("https://example.com/segment.ts\n", encoding="utf-8")

            def fake_run_download(args):
                args.progress_callback(1, 1)
                print("[1/1] Downloading https://example.com/segment.ts")
                print("  Saved to downloads/00001_segment.ts")
                return 0

            stdout = io.StringIO()
            with mock.patch("download.run_download", side_effect=fake_run_download):
                with mock.patch("sys.argv", ["download.py", str(url_file), "--no-compile"]):
                    with contextlib.redirect_stdout(stdout):
                        result = download.main()

            self.assertEqual(result, 0)
            self.assertIn("Completed input.txt 100%", stdout.getvalue())
            self.assertNotIn("[1/1] Downloading", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
