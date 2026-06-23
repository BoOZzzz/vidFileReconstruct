import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import compile as compile_module
from compile import detect_type


class DetectTypeTests(unittest.TestCase):
    def test_mpegts_wins_over_incidental_jpeg_marker(self):
        packet = bytearray(188)
        packet[0] = 0x47
        data = bytes(packet) * 5 + b"\xff\xd8"

        with tempfile.TemporaryDirectory() as folder:
            sample = Path(folder) / "sample.bin"
            sample.write_bytes(data)
            self.assertEqual(detect_type(sample), "mpegts")

    def test_compile_py_defaults_to_quiet_mode(self):
        with tempfile.TemporaryDirectory() as folder:
            output_file = Path(folder) / "video.mp4"
            stdout = io.StringIO()

            def fake_process(input_folder=None):
                print("Detected format: mpegts")
                return output_file

            with mock.patch("compile._process", side_effect=fake_process):
                with contextlib.redirect_stdout(stdout):
                    result = compile_module.main(["downloads/sample"])

            self.assertEqual(result, 0)
            self.assertIn("Compiled output:", stdout.getvalue())
            self.assertNotIn("Detected format:", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
