from __future__ import annotations

import pytest
from PIL import Image

from webp_converter.cli import EXIT_FAILURES, EXIT_OK, EXIT_USAGE, main


@pytest.fixture
def photos(tmp_path):
    (tmp_path / "in" / "sub").mkdir(parents=True)
    Image.new("RGB", (40, 30), "red").save(tmp_path / "in" / "a.jpg")
    Image.new("RGBA", (40, 30), (0, 0, 255, 120)).save(tmp_path / "in" / "sub" / "b.png")
    return tmp_path


def test_recursive_into_out_dir(photos, capsys):
    code = main([str(photos / "in"), "-r", "-o", str(photos / "out"), "-j", "1"])
    assert code == EXIT_OK
    assert (photos / "out" / "a.webp").exists()
    assert (photos / "out" / "sub" / "b.webp").exists()
    assert "2 converted, 0 skipped, 0 failed" in capsys.readouterr().out


def test_second_run_skips_everything(photos, capsys):
    args = [str(photos / "in"), "-r", "-j", "1"]
    main(args)
    capsys.readouterr()
    assert main(args) == EXIT_OK
    assert "0 converted, 2 skipped" in capsys.readouterr().out


def test_dry_run_writes_nothing(photos, capsys):
    assert main([str(photos / "in"), "-r", "--dry-run"]) == EXIT_OK
    assert not list(photos.rglob("*.webp"))
    assert "2 image(s) would be converted" in capsys.readouterr().out


def test_no_images_hints_at_recursive(photos, capsys):
    assert main([str(photos / "in" / "sub" / ".."), "--quiet"]) == EXIT_OK  # a.jpg is at the top level
    empty = photos / "empty" / "nested"
    empty.mkdir(parents=True)
    Image.new("RGB", (5, 5)).save(empty / "x.png")
    assert main([str(photos / "empty")]) == EXIT_USAGE
    assert "-r" in capsys.readouterr().err


def test_failure_gives_exit_code_1(photos, capsys):
    (photos / "in" / "broken.jpg").write_bytes(b"nope")
    assert main([str(photos / "in"), "-j", "1"]) == EXIT_FAILURES
    assert "FAILED" in capsys.readouterr().err


def test_missing_path_is_a_usage_error(tmp_path, capsys):
    assert main([str(tmp_path / "missing")]) == EXIT_USAGE


@pytest.mark.parametrize("bad", [["-q", "150"], ["-q", "high"], ["--method", "9"], ["--max-width", "0"]])
def test_bad_arguments_are_rejected(photos, bad):
    with pytest.raises(SystemExit) as exc:
        main([str(photos / "in"), *bad])
    assert exc.value.code == 2
