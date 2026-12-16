# WebP Converter

[![Tests](https://github.com/ElLewcho/WebP-Converter/actions/workflows/tests.yml/badge.svg)](https://github.com/ElLewcho/WebP-Converter/actions/workflows/tests.yml)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

Batch convert JPEG, PNG, GIF, BMP and TIFF images to WebP, from the command line or a small desktop app. It uses every CPU core, is safe to stop and run again, and keeps the things a quick script usually loses: photo orientation, colour profiles, transparency and animation.

```text
$ webpconv photos/ -r -o webp/ --max-width 1280
[ 1/12] converted         photos/2024/photo3.jpg  112.8 KB -> 18.4 KB (-84%)
[ 2/12] converted         photos/2024/photo1.jpg  110.8 KB -> 16.8 KB (-85%)
...
[12/12] converted         photos/2025/shot8.png  211.2 KB -> 18.4 KB (-91%)

12 converted, 0 skipped, 0 failed in 0.9s. 1.7 MB -> 213.8 KB, saved 1.5 MB (88%).
```

## Features

- **Files or whole folders**, optionally with sub-folders (`-r`). With `-o`, the folder layout is mirrored in the output folder.
- **Parallel**: converts on every CPU core, in separate processes (WebP encoding is CPU-bound, so threads don't help much).
- **Safe to re-run**: existing `.webp` files are skipped, so an interrupted batch carries on where it stopped. Each file is written to a temp file and renamed into place, so you never get a half-written image.
- **Right way up**: phone photos stored sideways with an EXIF orientation tag are rotated for real, so every viewer shows them correctly.
- **Keeps what matters**: EXIF (camera, date, GPS) and the ICC colour profile are kept by default; `--strip-metadata` removes them.
- **Transparency and animation**: transparent PNGs keep their alpha channel; animated GIFs become animated WebPs with the same timing.
- **Resize on the way**: `--max-width` / `--max-height` shrink large images (never enlarge), keeping the aspect ratio.
- **No surprises**: `--dry-run` shows the plan first; `--skip-larger` won't write a WebP bigger than the original; two files that would get the same name (`photo.jpg` and `photo.png`) don't overwrite each other.
- **One bad file doesn't stop the batch**: it's reported, and the exit code tells scripts something failed.

## Install

Needs Python 3.10 or newer. [pipx](https://pipx.pypa.io/) installs it as a command, in its own environment:

```bash
pipx install git+https://github.com/ElLewcho/WebP-Converter
```

Or with pip, in a virtual environment:

```bash
pip install git+https://github.com/ElLewcho/WebP-Converter
```

This gives you two commands: `webpconv` (command line) and `webpconv-gui` (desktop app).

## Command line

```bash
webpconv PATH... [options]
```

| Example | What it does |
|---|---|
| `webpconv holiday/` | Convert the images in `holiday/`, saving each WebP next to its original |
| `webpconv photos/ -r -o webp/` | Convert a whole folder tree into `webp/`, same layout |
| `webpconv *.png --lossless` | Lossless WebP: best for screenshots, logos and graphics |
| `webpconv site/img -r --max-width 1920 --skip-larger` | Shrink oversized web images, and only keep a WebP when it's smaller |
| `webpconv photos/ -r -n` | Dry run: list what would be converted, write nothing |

### Options

| Option | Default | Description |
|---|---|---|
| `-o`, `--out DIR` | next to originals | Output folder. Sub-folder layout is kept. |
| `-r`, `--recursive` | off | Include sub-folders of folder inputs. |
| `-q`, `--quality 0-100` | 80 | Lossy quality. 75–85 suits photos. |
| `--lossless` | off | Lossless encoding. |
| `-m`, `--method 0-6` | 4 | Encoder effort: 0 is fastest, 6 gives the smallest files. |
| `--max-width PX`, `--max-height PX` | none | Shrink larger images to fit. |
| `--strip-metadata` | off | Drop EXIF and the colour profile. |
| `--overwrite` | off | Replace existing `.webp` files instead of skipping them. |
| `--skip-larger` | off | Don't write a WebP that's bigger than its original. |
| `-j`, `--jobs N` | all cores | Number of parallel workers. |
| `-n`, `--dry-run` | off | Show the plan, change nothing. |
| `--quiet` | off | Only print failures and the summary. |

### Exit codes

| Code | Meaning |
|---|---|
| 0 | Everything converted or skipped |
| 1 | At least one file failed (listed on stderr) |
| 2 | Bad arguments, a path that doesn't exist, or no images found |
| 130 | Stopped with Ctrl+C (finished files are complete; run again to carry on) |

## Desktop app

```bash
webpconv-gui
```

![The WebP Converter desktop app after converting a folder of holiday photos: 8 converted, 2.5 MB saved (91%)](docs/gui.png)

Add files or folders, choose where to save, set the quality, and press **Convert**. It has the same options as the command line (lossless, max width, keep metadata, overwrite, skip if larger), a progress bar, and a log of every file with its before and after size. The window stays responsive while it works.

## Use it as a library

```python
from webp_converter.core import Options, convert_many, find_images, plan_jobs, summarise

if __name__ == "__main__":
    jobs = plan_jobs(find_images(["photos"], recursive=True), out_dir="webp")
    results = convert_many(jobs, Options(quality=82, max_width=1920))
    print(summarise(results))
```

Keep the `if __name__ == "__main__":` guard. `convert_many` runs its workers as separate processes, and on Windows and macOS each worker re-imports your script. Without the guard, every worker would start the whole batch again. Pass `workers=1` if you'd rather convert in a single process.

## Quality tips

- **Photos**: lossy at 75–85 is usually indistinguishable from the original and 25–35% smaller than the equivalent JPEG.
- **Screenshots, UI, logos, pixel art**: use `--lossless`. It's often far smaller than PNG and has no artefacts.
- **Smallest possible files**: add `-m 6`. It's slower to encode, with no cost when viewing.
- **For the web**: `--max-width 1920 --skip-larger` keeps hero images sharp on large screens without shipping 6000-pixel camera originals.

## Development

```bash
git clone https://github.com/ElLewcho/WebP-Converter
cd WebP-Converter
python -m venv .venv
.venv/bin/pip install -e ".[test]"     # Windows: .venv\Scripts\pip install -e ".[test]"
.venv/bin/pytest                       # Windows: .venv\Scripts\pytest
```

The tests generate their own images (CMYK JPEGs, palette PNGs with transparency, animated GIFs, rotated phone photos, broken files) and run on Windows, macOS and Linux in CI.

Layout:

```text
src/webp_converter/
  core.py   finding images, planning output paths, converting (shared by both front ends)
  cli.py    webpconv
  gui.py    webpconv-gui
tests/
```

## Licence

[MIT](LICENSE)
