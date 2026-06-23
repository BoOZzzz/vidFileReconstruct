from __future__ import annotations
"""Delete generated contents inside the workspace folders."""

from pathlib import Path
import os
import shutil
import stat
import sys
import time

PROJECT_ROOT = Path(__file__).resolve().parent
TARGET_DIRS = [
    PROJECT_ROOT / "downloads",
    PROJECT_ROOT / "input",
    PROJECT_ROOT / "work",
]


def confirm(paths: list[Path]) -> bool:
    print("This will permanently delete the contents inside:")
    for path in paths:
        print(f"  - {path}")

    answer = input("Continue? [y/N]: ").strip().lower()
    return answer in {"y", "yes"}


def make_writable_and_retry(function, path, _error_info) -> None:
    os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    function(path)


def remove_directory(path: Path, attempts: int = 3) -> None:
    last_error: PermissionError | None = None
    for attempt in range(1, attempts + 1):
        try:
            shutil.rmtree(path, onerror=make_writable_and_retry)
            return
        except FileNotFoundError:
            return
        except PermissionError as exc:
            last_error = exc
            try:
                os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
            except FileNotFoundError:
                return
            if attempt < attempts:
                time.sleep(0.5 * attempt)
    assert last_error is not None
    raise last_error


def remove_children(path: Path) -> tuple[int, int, list[tuple[Path, OSError]]]:
    removed_files = 0
    removed_dirs = 0
    failures: list[tuple[Path, OSError]] = []

    for child in path.iterdir():
        try:
            if child.is_dir():
                remove_directory(child)
                removed_dirs += 1
            else:
                try:
                    child.unlink()
                except PermissionError:
                    os.chmod(child, stat.S_IWRITE | stat.S_IREAD)
                    child.unlink()
                removed_files += 1
        except OSError as exc:
            failures.append((child, exc))

    return removed_files, removed_dirs, failures


def main() -> int:
    existing_dirs = [path for path in TARGET_DIRS if path.exists() and path.is_dir()]

    if not existing_dirs:
        print("Nothing to delete.")
        return 0

    for path in existing_dirs:
        if path.parent != PROJECT_ROOT:
            raise RuntimeError(f"Refusing to delete unexpected path: {path}")

    if "--yes" not in sys.argv and not confirm(existing_dirs):
        print("Cancelled.")
        return 1

    failure_count = 0
    for path in existing_dirs:
        removed_files, removed_dirs, failures = remove_children(path)
        print(
            f"Cleaned {path}"
            f" ({removed_files} file(s), {removed_dirs} folder(s) removed)"
        )
        for failed_path, error in failures:
            failure_count += 1
            print(
                f"Could not remove {failed_path}: {error}. "
                "Close any terminal or program using that folder and retry.",
                file=sys.stderr,
            )

    return 2 if failure_count else 0


if __name__ == "__main__":
    raise SystemExit(main())
