import os
import stat
import tempfile
import unittest
from pathlib import Path

from clean import remove_children


class CleanTests(unittest.TestCase):
    def test_removes_readonly_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            child = root / "readonly"
            child.mkdir()
            file_path = child / "segment.bin"
            file_path.write_bytes(b"data")
            os.chmod(file_path, stat.S_IREAD)
            os.chmod(child, stat.S_IREAD)

            files, directories, failures = remove_children(root)

            self.assertEqual((files, directories), (0, 1))
            self.assertEqual(failures, [])
            self.assertFalse(child.exists())


if __name__ == "__main__":
    unittest.main()
