"""The whole pipeline offline: --preview makes stand-in clips with ffmpeg and cuts them."""

from __future__ import annotations

import json
import os

from beat_cutter import render
from beat_cutter.cli import main
from conftest import needs_ffmpeg


@needs_ffmpeg
def test_preview_run_makes_a_cut_on_the_beat(tmp_path, techno_track, photos, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)  # proves nothing paid is called
    motions = tmp_path / "motions.txt"
    motions.write_text("# test\npush in\npull back\n")
    out = tmp_path / "media"
    code = main(["run", "--preview", "--photos", str(photos), "--track", str(techno_track), "--motions", str(motions),
                 "--clips", "6", "--length", "12", "--out", str(out)])
    assert code == 0
    video = out / "cut-preview.mp4"
    assert video.exists() and (out / "cut-preview.gif").exists()
    plan = json.loads((out / "cut-preview.json").read_text())
    length = plan["window"][1] - plan["window"][0]
    assert abs(render.probe_duration(video) - length) < 0.1
    # Every cut lands on the output frame grid, so the total frame count is exact.
    assert render.count_frames(video) == round(length * 30)
    assert not (out / "runs.jsonl").exists()  # nothing billed, nothing logged

    # A second run reuses the clips.
    before = sorted(os.listdir(out / "preview-clips"))
    assert main(["run", "--preview", "--photos", str(photos), "--track", str(techno_track), "--motions", str(motions),
                 "--clips", "6", "--length", "12", "--out", str(out)]) == 0
    assert sorted(os.listdir(out / "preview-clips")) == before


@needs_ffmpeg
def test_dry_run_prints_cost_and_makes_nothing(tmp_path, techno_track, photos, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    motions = tmp_path / "motions.txt"
    motions.write_text("push in\n")
    out = tmp_path / "media"
    assert main(["run", "--dry-run", "--photos", str(photos), "--track", str(techno_track), "--motions", str(motions),
                 "--clips", "40", "--out", str(out)]) == 0
    text = capsys.readouterr().out
    assert "40 to make, estimated $0.600" in text
    assert not list((out / "clips").glob("*.mp4"))


@needs_ffmpeg
def test_paid_run_over_budget_stops_before_spending(tmp_path, techno_track, photos, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENROUTER_API_KEY", "not-a-real-key")
    motions = tmp_path / "motions.txt"
    motions.write_text("push in\n")
    code = main(["run", "--photos", str(photos), "--track", str(techno_track), "--motions", str(motions),
                 "--clips", "40", "--duration", "5", "--resolution", "720p", "--max-usd", "1", "--out", str(tmp_path / "m")])
    assert code == 1
    assert "hard stop" in capsys.readouterr().err
