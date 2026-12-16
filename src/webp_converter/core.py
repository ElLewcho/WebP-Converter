"""Conversion logic shared by the command line and the GUI.

The flow is: find_images() -> plan_jobs() -> convert_many(), which calls
convert_one() for each job, in parallel processes when there's more than one.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from PIL import Image, ImageOps, ImageSequence

# .webp isn't an input: converting a WebP "next to itself" would target the same file.
SUPPORTED_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".bmp", ".gif", ".tif", ".tiff"})


@dataclass(frozen=True)
class Options:
    quality: int = 80
    lossless: bool = False
    method: int = 4
    max_width: int | None = None
    max_height: int | None = None
    keep_metadata: bool = True
    overwrite: bool = False
    skip_larger: bool = False

    def __post_init__(self) -> None:
        if not 0 <= self.quality <= 100:
            raise ValueError(f"quality must be 0-100, got {self.quality}")
        if not 0 <= self.method <= 6:
            raise ValueError(f"method must be 0-6, got {self.method}")
        for name in ("max_width", "max_height"):
            value = getattr(self, name)
            if value is not None and value < 1:
                raise ValueError(f"{name} must be at least 1, got {value}")


@dataclass(frozen=True)
class Job:
    source: Path
    dest: Path


class Status(str, Enum):
    CONVERTED = "converted"
    SKIPPED_EXISTS = "skipped (exists)"
    SKIPPED_LARGER = "skipped (larger)"
    FAILED = "failed"


@dataclass(frozen=True)
class Result:
    job: Job
    status: Status
    in_bytes: int = 0
    out_bytes: int = 0
    error: str | None = None


@dataclass(frozen=True)
class Summary:
    converted: int
    skipped: int
    failed: int
    in_bytes: int
    out_bytes: int

    @property
    def saved_bytes(self) -> int:
        return self.in_bytes - self.out_bytes

    @property
    def saved_percent(self) -> float:
        return 100.0 * self.saved_bytes / self.in_bytes if self.in_bytes else 0.0


# --- Finding and planning ---------------------------------------------------------


def find_images(inputs: Iterable[str | os.PathLike[str]], recursive: bool = False) -> list[tuple[Path, Path]]:
    """Expand files and folders into (image, base folder) pairs.

    The base folder is what output paths are made relative to, so converting a
    folder into --out keeps its sub-folder layout. Raises FileNotFoundError for
    an input that doesn't exist.
    """
    found: dict[str, tuple[Path, Path]] = {}
    for raw in inputs:
        path = Path(raw)
        if path.is_dir():
            pattern = "**/*" if recursive else "*"
            for candidate in path.glob(pattern):
                if candidate.is_file() and candidate.suffix.lower() in SUPPORTED_EXTENSIONS:
                    found.setdefault(_key(candidate), (candidate, path))
        elif path.is_file():
            # A file named directly is converted even with an unusual extension:
            # Pillow decides whether it can read it.
            found.setdefault(_key(path), (path, path.parent))
        else:
            raise FileNotFoundError(f"No such file or folder: {path}")
    return sorted(found.values(), key=lambda pair: _key(pair[0]))


def plan_jobs(images: Sequence[tuple[Path, Path]], out_dir: str | os.PathLike[str] | None = None) -> list[Job]:
    """Work out where each image's WebP goes.

    With out_dir, the layout under each base folder is mirrored there; without it,
    each WebP sits next to its original. No two jobs ever get the same output:
    see _unique_dest.
    """
    jobs: list[Job] = []
    taken: set[str] = set()
    for source, base in images:
        target_dir = Path(out_dir) / source.parent.relative_to(base) if out_dir else source.parent
        dest = _unique_dest(target_dir, source, taken)
        taken.add(_key(dest))
        jobs.append(Job(source, dest))
    return jobs


def _unique_dest(target_dir: Path, source: Path, taken: set[str]) -> Path:
    """First free name out of photo.webp, photo.jpg.webp, photo.jpg-2.webp, photo.jpg-3.webp...

    Clashes happen with photo.jpg + photo.png in one folder, or with same-named
    files from different folders passed to one --out. Every candidate, the
    fallbacks included, is checked against what's already planned, so a third
    clash can't land on the second one's fallback name.
    """
    candidate = target_dir / (source.stem + ".webp")
    n = 1
    while _key(candidate) in taken:
        suffix = "" if n == 1 else f"-{n}"
        candidate = target_dir / f"{source.name}{suffix}.webp"
        n += 1
    return candidate


def _key(path: Path) -> str:
    # Windows paths are case-insensitive: Photo.webp and photo.webp are the same file.
    return os.path.normcase(os.path.abspath(path))


# --- Converting -----------------------------------------------------------------------


def convert_one(job: Job, options: Options) -> Result:
    """Convert one image. Never raises: a failure comes back as a FAILED result,
    so one bad file doesn't stop a batch."""
    try:
        in_bytes = job.source.stat().st_size
        if job.dest.exists() and not options.overwrite:
            return Result(job, Status.SKIPPED_EXISTS, in_bytes, job.dest.stat().st_size)

        job.dest.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(job.source) as im:
            if getattr(im, "n_frames", 1) > 1:
                first, save_args = _prepare_animation(im, options)
            else:
                first, save_args = _prepare_still(im, options)
            out_bytes = _save_atomically(first, job.dest, save_args, in_bytes if options.skip_larger else None)

        if out_bytes is None:
            return Result(job, Status.SKIPPED_LARGER, in_bytes)
        return Result(job, Status.CONVERTED, in_bytes, out_bytes)
    except Exception as exc:  # noqa: BLE001 - report any failure for this file and carry on
        return Result(job, Status.FAILED, error=f"{type(exc).__name__}: {exc}")


def _encoder_args(im: Image.Image, options: Options) -> dict:
    args: dict = {"format": "WEBP", "quality": options.quality, "lossless": options.lossless, "method": options.method}
    if options.keep_metadata and im.info.get("icc_profile"):
        # Without the colour profile, photos from wide-gamut cameras and phones look washed out.
        args["icc_profile"] = im.info["icc_profile"]
    return args


def _prepare_still(im: Image.Image, options: Options) -> tuple[Image.Image, dict]:
    args = _encoder_args(im, options)
    # Phones often store photos sideways plus an "Orientation" tag. Rotate the pixels
    # for real (this also drops the tag), so every viewer shows it the right way up.
    img = ImageOps.exif_transpose(im)
    if options.keep_metadata:
        exif = img.getexif()
        if exif:
            args["exif"] = exif.tobytes()
    img = _to_webp_mode(img)
    _shrink(img, options)
    return img, args


def _prepare_animation(im: Image.Image, options: Options) -> tuple[Image.Image, dict]:
    args = _encoder_args(im, options)
    frames, durations = [], []
    for frame in ImageSequence.Iterator(im):
        durations.append(frame.info.get("duration", im.info.get("duration", 100)))
        f = frame.convert("RGBA")
        _shrink(f, options)
        frames.append(f)
    args.update(save_all=True, append_images=frames[1:], duration=durations, loop=im.info.get("loop", 0))
    return frames[0], args


def _to_webp_mode(img: Image.Image) -> Image.Image:
    if img.mode in ("RGB", "RGBA"):
        return img
    # Palette PNGs with a transparent colour, LA, etc. need an alpha channel to keep it.
    return img.convert("RGBA" if img.has_transparency_data else "RGB")


def _shrink(img: Image.Image, options: Options) -> None:
    if options.max_width or options.max_height:
        # thumbnail() only ever shrinks, and keeps the aspect ratio.
        limit = (options.max_width or 1_000_000, options.max_height or 1_000_000)
        img.thumbnail(limit, Image.Resampling.LANCZOS)


def _save_atomically(img: Image.Image, dest: Path, save_args: dict, max_bytes: int | None) -> int | None:
    """Write to a temp file, then rename it into place, so a crash or Ctrl+C never
    leaves a half-written .webp that a later run would skip as "already done".
    Returns the size written, or None if it was discarded for being >= max_bytes."""
    fd, tmp_name = tempfile.mkstemp(prefix=".webpconv-", suffix=".tmp", dir=dest.parent)
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        img.save(tmp, **save_args)
        size = tmp.stat().st_size
        if max_bytes is not None and size >= max_bytes:
            return None
        os.replace(tmp, dest)
        return size
    finally:
        tmp.unlink(missing_ok=True)


def convert_many(
    jobs: Sequence[Job],
    options: Options,
    workers: int | None = None,
    on_result: Callable[[Result], None] | None = None,
) -> list[Result]:
    """Convert all jobs, in parallel processes unless workers == 1.

    Processes rather than threads: WebP encoding is CPU-bound, and separate
    processes use every core. on_result is called in this process as each file
    finishes (in completion order), for progress output.
    """
    results: list[Result] = []

    def record(result: Result) -> None:
        results.append(result)
        if on_result:
            on_result(result)

    if workers == 1 or len(jobs) <= 1:
        for job in jobs:
            record(convert_one(job, options))
        return results

    with ProcessPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(convert_one, job, options) for job in jobs]
        for future in as_completed(futures):
            record(future.result())
    return results


def summarise(results: Iterable[Result]) -> Summary:
    results = list(results)
    done = [r for r in results if r.status is Status.CONVERTED]
    return Summary(
        converted=len(done),
        skipped=sum(r.status in (Status.SKIPPED_EXISTS, Status.SKIPPED_LARGER) for r in results),
        failed=sum(r.status is Status.FAILED for r in results),
        in_bytes=sum(r.in_bytes for r in done),
        out_bytes=sum(r.out_bytes for r in done),
    )


def format_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if abs(n) < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    raise AssertionError("unreachable")
