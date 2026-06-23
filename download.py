#!/usr/bin/env python3
"""Compatibility wrapper for the unified workspace downloader."""

from __future__ import annotations

import argparse
import contextlib
import io
import pathlib
import sys
from collections.abc import Callable

from tools import ConsoleProgressBar, build_parser, default_download_dir, run_download


def download(
    url_file: pathlib.Path,
    *,
    overwrite: bool = False,
    compile_after: bool = True,
    user_agent: str = "Mozilla/5.0 (compatible; OrderedURLDownloader/1.0)",
    referer: str | None = None,
    timeout: float = 30.0,
    retries: int = 5,
    recovery_passes: int = 1,
    chunk_size: int = 1024 * 256,
    verbose: bool = False,
    progress_callback: Callable[[int, int], None] | None = None,
) -> tuple[int, pathlib.Path]:
    output_dir = default_download_dir(url_file)
    args = argparse.Namespace(
        url_file=url_file,
        output_dir=output_dir,
        overwrite=overwrite,
        compile_after=compile_after,
        user_agent=user_agent,
        referer=referer,
        timeout=timeout,
        retries=retries,
        recovery_passes=recovery_passes,
        chunk_size=chunk_size,
        progress_callback=progress_callback,
        verbose=verbose,
    )
    if verbose:
        return run_download(args), output_dir
    stdout_buffer = io.StringIO()
    stderr_buffer = io.StringIO()
    with contextlib.redirect_stdout(stdout_buffer), contextlib.redirect_stderr(stderr_buffer):
        result = run_download(args)
    if result != 0:
        output = stderr_buffer.getvalue().strip()
        if not output:
            output = stdout_buffer.getvalue().strip()
        if output:
            print(output, file=sys.stderr)
    return result, output_dir


def run_download_console(args: argparse.Namespace) -> int:
    progress = ConsoleProgressBar(f"Processing {args.url_file.name}")

    def show_progress(completed: int, count: int) -> None:
        progress.update(completed, count)

    args.progress_callback = show_progress
    stdout_buffer = io.StringIO()
    stderr_buffer = io.StringIO()
    show_progress(0, 1)
    with contextlib.redirect_stdout(stdout_buffer), contextlib.redirect_stderr(stderr_buffer):
        result = run_download(args)

    if result == 0:
        progress.finish(f"Completed {args.url_file.name} 100%")
        return 0

    progress.finish(f"Failed {args.url_file.name}")
    output = stderr_buffer.getvalue().strip()
    if not output:
        output = stdout_buffer.getvalue().strip()
    if output:
        print(output, file=sys.stderr)
    return result


def main() -> int:
    parser = build_parser()
    args = parser.parse_args(["download", *sys.argv[1:]])
    if args.verbose:
        return run_download(args)
    return run_download_console(args)


if __name__ == "__main__":
    raise SystemExit(main())
