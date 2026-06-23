import io
import unittest
from unittest import mock

from tools import BatchProgressDisplay, ConsoleProgressBar, build_parser


class TtyBuffer(io.StringIO):
    def isatty(self):
        return True


class ConsoleProgressBarTests(unittest.TestCase):
    def test_console_updates_in_place(self):
        output = TtyBuffer()
        with mock.patch("sys.stdout", output):
            progress = ConsoleProgressBar("Processing request.txt", width=10)
            progress.update(0, 10)
            progress.update(5, 10)
            self.assertNotIn("\n", output.getvalue())
            progress.finish("Completed request.txt 100%")

        value = output.getvalue()
        self.assertGreaterEqual(value.count("\r"), 3)
        self.assertTrue(value.endswith("\n"))

    def test_redirected_output_is_throttled(self):
        output = io.StringIO()
        with mock.patch("sys.stdout", output):
            progress = ConsoleProgressBar("Processing request.txt", width=10)
            for completed in range(101):
                progress.update(completed, 100)
            progress.finish("Completed request.txt 100%")

        self.assertEqual(len(output.getvalue().splitlines()), 12)

    def test_batch_uses_one_row_per_active_request(self):
        output = TtyBuffer()
        with mock.patch("sys.stdout", output):
            display = BatchProgressDisplay(3, width=10)
            display.update(1, "one.txt", 2, 10, "Downloading")
            display.update(2, "two.txt", 5, 10, "Downloading")
            display.update(3, "three.txt", 10, 10, "Compiling")

        value = output.getvalue()
        self.assertIn("one.txt [##--------]  20% Downloading", value)
        self.assertIn("two.txt [#####-----]  50% Downloading", value)
        self.assertIn("three.txt [##########] 100% Compiling", value)
        self.assertIn("\x1b[3F", value)

    def test_batch_concurrency_defaults_to_three(self):
        args = build_parser().parse_args(["run-all", "-f", "requests.txt"])
        self.assertEqual(args.processes, 3)


if __name__ == "__main__":
    unittest.main()
