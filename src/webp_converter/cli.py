"""Command line: webpconv PATH... [options]"""

from __future__ import annotations

import argparse
import os
import sys
import time
from collections.abc import Sequence
from pathlib import Path

from . import __version__
from .core import Options, Result, Status, convert_many, find_images, format_bytes, plan_jobs, summarise

EXIT_OK, EXIT_FAILURES, EXIT_USAGE = 0, 1, 2


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="webpconv",
        description="Batch convert images (JPEG, PNG, GIF, BMP, TIFF) to WebP.",
        epilog="Examples:\n"
        "  webpconv photos/ -r -o webp/        convert a folder tree into webp/, same layout\n"
        "  webpconv *.png --lossless           lossless, next to the originals\n"
        "  webpconv site/img -r --max-width 1920 --skip-larger",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("paths", nargs="+", metavar="PATH", help="image files and/or folders")
    p.add_argument("-o", "--out", metavar="DIR", help="output folder (default: next to each original)")
    p.add_argument("-r", "--recursive", action="store_true", help="include sub-folders of folder inputs")

    enc = p.add_argument_group("encoding")
    enc.add_argument("-q", "--quality", type=_int_in(0, 100), default=80, help="0-100, default 80 (lossy only)")
    enc.add_argument("--lossless", action="store_true", help="lossless WebP (best for screenshots and graphics)")
    enc.add_argument("-m", "--method", type=_int_in(0, 6), default=4, help="0 (fast) to 6 (smallest), default 4")
    enc.add_argument("--max-width", type=_int_in(1, None), metavar="PX", help="shrink wider images to this width")
    enc.add_argument("--max-height", type=_int_in(1, None), metavar="PX", help="shrink taller images to this height")
    enc.add_argument("--strip-metadata", action="store_true", help="drop EXIF and colour profile (smaller, but loses camera info and wide-gamut colour)")

    beh = p.add_argument_group("behaviour")
    beh.add_argument("--overwrite", action="store_true", help="replace existing .webp files (default: skip them)")
    beh.add_argument("--skip-larger", action="store_true", help="don't write a WebP that's bigger than its original")
    beh.add_argument("-j", "--jobs", type=_int_in(1, None), metavar="N", help="parallel workers (default: all CPU cores)")
    beh.add_argument("-n", "--dry-run", action="store_true", help="show what would be converted, change nothing")
    beh.add_argument("--quiet", action="store_true", help="only print failures and the summary")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def _int_in(lo: int, hi: int | None):
    def parse(text: str) -> int:
        try:
            value = int(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"'{text}' is not a whole number") from None
        if value < lo or (hi is not None and value > hi):
            raise argparse.ArgumentTypeError(f"must be {lo}-{hi}" if hi is not None else f"must be at least {lo}")
        return value

    return parse


def _show(path: Path) -> str:
    """Relative to the current folder when it's inside it, otherwise the full path
    (a "..\\..\\.." chain is harder to read than the real location)."""
    try:
        rel = os.path.relpath(path)
    except ValueError:  # a different drive on Windows
        return str(path)
    return str(Path(path).resolve()) if rel.startswith("..") else rel


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    options = Options(
        quality=args.quality,
        lossless=args.lossless,
        method=args.method,
        max_width=args.max_width,
        max_height=args.max_height,
        keep_metadata=not args.strip_metadata,
        overwrite=args.overwrite,
        skip_larger=args.skip_larger,
    )

    try:
        images = find_images(args.paths, recursive=args.recursive)
    except FileNotFoundError as exc:
        print(f"webpconv: {exc}", file=sys.stderr)
        return EXIT_USAGE
    if not images:
        hint = "" if args.recursive else " (add -r to include sub-folders)"
        print(f"webpconv: no images found{hint}", file=sys.stderr)
        return EXIT_USAGE

    jobs = plan_jobs(images, args.out)
    if args.dry_run:
        for job in jobs:
            print(f"{_show(job.source)} -> {_show(job.dest)}")
        print(f"\n{len(jobs)} image(s) would be converted. Nothing was written (--dry-run).")
        return EXIT_OK

    total = len(jobs)
    width = len(str(total))
    done = 0

    def report(r: Result) -> None:
        nonlocal done
        done += 1
        prefix = f"[{done:>{width}}/{total}]"
        if r.status is Status.FAILED:
            print(f"{prefix} FAILED     {_show(r.job.source)}: {r.error}", file=sys.stderr)
        elif not args.quiet:
            if r.status is Status.CONVERTED:
                change = (r.out_bytes - r.in_bytes) / r.in_bytes * 100 if r.in_bytes else 0
                detail = f"{format_bytes(r.in_bytes)} -> {format_bytes(r.out_bytes)} ({change:+.0f}%)"
            else:
                detail = ""
            print(f"{prefix} {r.status.value:<17} {_show(r.job.source)}  {detail}".rstrip())

    started = time.perf_counter()
    try:
        results = convert_many(jobs, options, workers=args.jobs, on_result=report)
    except KeyboardInterrupt:
        print("\nStopped. Files already converted are complete; run again to carry on.", file=sys.stderr)
        return 130
    elapsed = time.perf_counter() - started

    s = summarise(results)
    print(
        f"\n{s.converted} converted, {s.skipped} skipped, {s.failed} failed in {elapsed:.1f}s."
        + (f" {format_bytes(s.in_bytes)} -> {format_bytes(s.out_bytes)}, saved {format_bytes(s.saved_bytes)} ({s.saved_percent:.0f}%)." if s.converted else "")
    )
    return EXIT_FAILURES if s.failed else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
