from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from webp_converter.core import (
    Job,
    Options,
    Status,
    convert_many,
    convert_one,
    find_images,
    format_bytes,
    plan_jobs,
    summarise,
)


def make_image(path: Path, mode: str = "RGB", size=(64, 48), **save_args) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    colour = {"RGB": (200, 30, 30), "RGBA": (0, 128, 255, 100), "CMYK": (0, 255, 255, 0), "L": 128, "P": 1}[mode]
    Image.new(mode, size, colour).save(path, **save_args)
    return path


def convert(src: Path, **opts):
    job = plan_jobs([(src, src.parent)])[0]
    return convert_one(job, Options(**opts))


# --- Finding and planning ---------------------------------------------------------


def test_find_images_filters_extensions_case_insensitively(tmp_path):
    make_image(tmp_path / "a.JPG")
    make_image(tmp_path / "b.jpeg")
    make_image(tmp_path / "c.png")
    (tmp_path / "notes.txt").write_text("not an image")
    make_image(tmp_path / "already.webp", format="WEBP")
    names = [p.name for p, _ in find_images([tmp_path])]
    assert names == ["a.JPG", "b.jpeg", "c.png"]


def test_find_images_only_recurses_when_asked(tmp_path):
    make_image(tmp_path / "top.png")
    make_image(tmp_path / "sub" / "deep.png")
    assert len(find_images([tmp_path])) == 1
    assert len(find_images([tmp_path], recursive=True)) == 2


def test_find_images_dedupes_overlapping_inputs(tmp_path):
    img = make_image(tmp_path / "a.png")
    assert len(find_images([tmp_path, img, str(img)])) == 1


def test_find_images_missing_input_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        find_images([tmp_path / "nope"])


def test_plan_replaces_only_the_extension(tmp_path):
    # The old version did name.replace("jpg", "webp"), which mangled this into "webps_trip.webp".
    src = make_image(tmp_path / "jpgs_trip.jpg")
    assert plan_jobs([(src, tmp_path)])[0].dest.name == "jpgs_trip.webp"


def test_plan_mirrors_folder_layout_into_out_dir(tmp_path):
    src = make_image(tmp_path / "in" / "2024" / "beach.jpg")
    job = plan_jobs(find_images([tmp_path / "in"], recursive=True), tmp_path / "out")[0]
    assert job.dest == tmp_path / "out" / "2024" / "beach.webp"


def test_plan_resolves_name_collisions_instead_of_overwriting(tmp_path):
    a = make_image(tmp_path / "photo.jpg")
    b = make_image(tmp_path / "photo.png")
    dests = sorted(j.dest.name for j in plan_jobs(find_images([a, b])))
    assert dests == ["photo.png.webp", "photo.webp"]


def test_plan_keeps_three_or_more_same_named_files_apart(tmp_path):
    # Regression: the third photo.jpg used to get the second one's fallback name.
    sources = [make_image(tmp_path / d / "photo.jpg") for d in ("a", "b", "c", "d")]
    jobs = plan_jobs(find_images(sources), tmp_path / "out")
    assert [j.dest.name for j in jobs] == ["photo.webp", "photo.jpg.webp", "photo.jpg-2.webp", "photo.jpg-3.webp"]


def test_plan_fallback_names_dont_clash_with_real_files(tmp_path):
    # "photo-2.jpg" would naturally want photo-2.webp; make sure the counters and
    # the natural names never land on the same output in any order.
    names = ["photo.jpg", "photo.png", "photo.gif", "photo.jpg-2.png", "photo.jpg.png"]
    sources = [make_image(tmp_path / n, format="PNG") for n in names]
    dests = [j.dest for j in plan_jobs(find_images(sources))]
    assert len({str(d).lower() for d in dests}) == len(dests)


def test_converting_colliding_names_writes_every_file(tmp_path):
    sources = [make_image(tmp_path / d / "photo.jpg", size=(10 + i, 10)) for i, d in enumerate("abc")]
    results = convert_many(plan_jobs(find_images(sources), tmp_path / "out"), Options(), workers=1)
    assert [r.status for r in results] == [Status.CONVERTED] * 3
    assert len(list((tmp_path / "out").glob("*.webp"))) == 3


# --- Converting -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "mode", "expected_mode"),
    [("rgb.jpg", "RGB", "RGB"), ("alpha.png", "RGBA", "RGBA"), ("cmyk.jpg", "CMYK", "RGB"), ("grey.png", "L", "RGB")],
)
def test_converts_common_modes(tmp_path, name, mode, expected_mode):
    src = make_image(tmp_path / name, mode)
    result = convert(src)
    assert result.status is Status.CONVERTED, result.error
    with Image.open(result.job.dest) as out:
        assert out.format == "WEBP"
        assert out.mode == expected_mode
        assert out.size == (64, 48)


def test_palette_png_keeps_transparency(tmp_path):
    src = tmp_path / "pal.png"
    img = Image.new("P", (10, 10), 0)
    img.putpalette([255, 0, 0, 0, 255, 0])
    img.save(src, transparency=0)
    result = convert(src)
    with Image.open(result.job.dest) as out:
        assert out.mode == "RGBA"
        assert out.getpixel((0, 0))[3] == 0


def test_quality_is_applied_as_a_number(tmp_path):
    # The old version passed quality as a string from the text box.
    src = tmp_path / "noise.png"
    Image.effect_noise((256, 256), 64).convert("RGB").save(src)
    low = convert(src, quality=5)
    low_size = low.out_bytes
    high = convert(src, quality=95, overwrite=True)
    assert low_size < high.out_bytes


def test_exif_orientation_is_applied_to_the_pixels(tmp_path):
    src = tmp_path / "phone.jpg"
    exif = Image.Exif()
    exif[0x0112] = 6  # "rotate 90 CW to display": how phones store portrait photos
    Image.new("RGB", (80, 40), "white").save(src, exif=exif)
    result = convert(src)
    with Image.open(result.job.dest) as out:
        assert out.size == (40, 80)
        assert out.getexif().get(0x0112) in (None, 1)


def test_metadata_kept_by_default_and_strippable(tmp_path):
    src = tmp_path / "cam.jpg"
    exif = Image.Exif()
    exif[0x010F] = "TestCam"  # Make
    Image.new("RGB", (20, 20)).save(src, exif=exif)
    kept = convert(src)
    with Image.open(kept.job.dest) as out:
        assert out.getexif().get(0x010F) == "TestCam"
    stripped = convert(src, keep_metadata=False, overwrite=True)
    with Image.open(stripped.job.dest) as out:
        assert 0x010F not in out.getexif()


def test_animated_gif_stays_animated(tmp_path):
    src = tmp_path / "anim.gif"
    frames = [Image.new("RGB", (30, 30), c) for c in ("red", "green", "blue")]
    frames[0].save(src, save_all=True, append_images=frames[1:], duration=120, loop=0)
    result = convert(src)
    assert result.status is Status.CONVERTED, result.error
    with Image.open(result.job.dest) as out:
        assert out.n_frames == 3


def test_max_width_shrinks_but_never_enlarges(tmp_path):
    big = make_image(tmp_path / "big.jpg", size=(4000, 2000))
    small = make_image(tmp_path / "small.jpg", size=(300, 200))
    with Image.open(convert(big, max_width=1000).job.dest) as out:
        assert out.size == (1000, 500)
    with Image.open(convert(small, max_width=1000).job.dest) as out:
        assert out.size == (300, 200)


def test_existing_output_is_skipped_unless_overwrite(tmp_path):
    src = make_image(tmp_path / "a.png")
    assert convert(src).status is Status.CONVERTED
    assert convert(src).status is Status.SKIPPED_EXISTS
    assert convert(src, overwrite=True).status is Status.CONVERTED


def test_skip_larger_leaves_no_file(tmp_path):
    src = make_image(tmp_path / "tiny.png", size=(4, 4))
    result = convert(src, lossless=True, method=0, skip_larger=True)
    if result.status is Status.SKIPPED_LARGER:
        assert not result.job.dest.exists()
    else:  # the encoder beat a 4x4 PNG after all; then it must be smaller
        assert result.out_bytes < result.in_bytes


def test_broken_file_fails_without_stopping_the_batch(tmp_path):
    bad = tmp_path / "broken.jpg"
    bad.write_bytes(b"this is not a jpeg")
    good = make_image(tmp_path / "good.jpg")
    results = convert_many(plan_jobs(find_images([bad, good])), Options(), workers=1)
    by_name = {r.job.source.name: r for r in results}
    assert by_name["broken.jpg"].status is Status.FAILED
    assert by_name["broken.jpg"].error
    assert by_name["good.jpg"].status is Status.CONVERTED
    assert not list(tmp_path.glob(".webpconv-*.tmp")), "temp file left behind"


def test_parallel_matches_serial(tmp_path):
    for i in range(6):
        make_image(tmp_path / f"img{i}.png", size=(50 + i, 40))
    jobs = plan_jobs(find_images([tmp_path]))
    results = convert_many(jobs, Options(), workers=3)
    assert sorted(r.status for r in results) == [Status.CONVERTED] * 6
    assert all(j.dest.exists() for j in jobs)


def test_summary_and_bytes_formatting(tmp_path):
    src = make_image(tmp_path / "a.png")
    s = summarise([convert(src), convert(src)])
    assert (s.converted, s.skipped, s.failed) == (1, 1, 0)
    assert format_bytes(512) == "512 B"
    assert format_bytes(1536) == "1.5 KB"
    assert format_bytes(5 * 1024**3) == "5.0 GB"


@pytest.mark.parametrize("bad", [{"quality": 101}, {"quality": -1}, {"method": 7}, {"max_width": 0}])
def test_options_reject_bad_values(bad):
    with pytest.raises(ValueError):
        Options(**bad)


def test_job_with_missing_source_fails_cleanly(tmp_path):
    result = convert_one(Job(tmp_path / "gone.png", tmp_path / "gone.webp"), Options())
    assert result.status is Status.FAILED
