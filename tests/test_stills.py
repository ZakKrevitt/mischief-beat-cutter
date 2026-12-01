"""Image response parsing and the stills prompt assembly, offline."""

from __future__ import annotations

import base64

import pytest

from beat_cutter.cli import main
from beat_cutter.mischief import MischiefError
from beat_cutter.stills import first_image, read_scenes


def test_first_image_reads_a_data_url():
    png = b"\x89PNGdata"
    payload = {"choices": [{"message": {"content": "", "images": [
        {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode()}}]}}]}
    assert first_image(payload) == (png, "png")


def test_no_image_is_a_clear_error():
    with pytest.raises(MischiefError, match="no image"):
        first_image({"choices": [{"message": {"content": "I can't draw that."}}]})


def test_scenes_are_paragraphs(tmp_path):
    f = tmp_path / "s.txt"
    f.write_text("# comment\n\nfirst line\ncontinues\n\nsecond\n")
    assert read_scenes(f) == ["first line continues", "second"]


def test_dry_run_shows_full_prompts_and_cost(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "scenes.txt").write_text("a barn\n\na goat\n")
    (tmp_path / "style.txt").write_text("# note\nInk style. Scene: {scene} No text.\n")
    assert main(["stills", "--dry-run", "--scenes", "scenes.txt", "--style", "style.txt", "--out", "out"]) == 0
    out = capsys.readouterr().out
    assert "2 to make" in out and "$0.28" in out
    assert "Ink style. Scene: a goat No text." in out
    assert "STYLE REFERENCES" not in out  # only added when --refs is given
