"""The paid path of `beat-cutter run`, against a fake OpenRouter on localhost. Nothing is billed."""

from __future__ import annotations

import json
import subprocess

import pytest

from beat_cutter import cli
from conftest import needs_ffmpeg
from test_mischief import FakeOpenRouter


@pytest.fixture
def clip_bytes(tmp_path):
    """A real 3 s, 16 fps, 832x480 MP4, shaped like a mischief clip."""
    out = tmp_path / "clip.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=832x480:rate=16",
                    "-t", "3.06", "-pix_fmt", "yuv420p", str(out)], check=True)
    return out.read_bytes()


def run(tmp_path, photos, track, *extra):
    motions = tmp_path / "motions.txt"
    motions.write_text("push in\npull back\n")
    return cli.main(["run", "--photos", str(photos), "--track", str(track), "--motions", str(motions),
                     "--clips", "4", "--length", "8", "--out", str(tmp_path / "media"), *extra])


@needs_ffmpeg
def test_paid_run_makes_clips_logs_cost_and_never_pays_twice(tmp_path, photos, techno_track, clip_bytes, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    fake = FakeOpenRouter(content=clip_bytes)
    monkeypatch.setattr(cli, "ClientOptions", fake.opts)
    try:
        assert run(tmp_path, photos, techno_track) == 0
        assert fake.submits == 4
        out = capsys.readouterr().out
        assert "bill: $0.060 this run, 4 new clips" in out
        log = [json.loads(line) for line in (tmp_path / "media/runs.jsonl").read_text().splitlines()]
        assert len(log) == 4 and all(e["cost_usd"] == 0.015 for e in log)
        assert (tmp_path / "media/cut.mp4").exists()
        body = next(c["body"] for c in fake.calls if c["method"] == "POST")
        assert body["prompt"] in ("push in", "pull back") and body["duration"] == 3 and body["resolution"] == "480p"

        # Second run: every clip is cached, so nothing is submitted or billed.
        assert run(tmp_path, photos, techno_track) == 0
        assert fake.submits == 4
        assert "bill: $0.000" in capsys.readouterr().out
    finally:
        fake.server.shutdown()


@needs_ffmpeg
def test_interrupted_job_is_resumed_not_resubmitted(tmp_path, photos, techno_track, clip_bytes, monkeypatch):
    monkeypatch.chdir(tmp_path)
    fake = FakeOpenRouter(content=clip_bytes)
    monkeypatch.setattr(cli, "ClientOptions", fake.opts)
    try:
        # Pretend an earlier run submitted every clip and then died before downloading.
        from beat_cutter.plan import plan_clips
        clips = tmp_path / "media/clips"
        clips.mkdir(parents=True)
        for job in plan_clips(sorted(photos.iterdir()), ["push in", "pull back"], 4):
            (clips / f"{job.key}.job.json").write_text(json.dumps({"id": "gen-1", "polling_url": "/api/v1/videos/gen-1", "status": "pending"}))
        assert run(tmp_path, photos, techno_track) == 0
        assert fake.submits == 0
        assert not list(clips.glob("*.job.json"))
    finally:
        fake.server.shutdown()


@needs_ffmpeg
def test_failed_clips_are_released_and_reported(tmp_path, photos, techno_track, clip_bytes, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    fake = FakeOpenRouter(statuses=("failed",), content=clip_bytes)
    monkeypatch.setattr(cli, "ClientOptions", fake.opts)
    try:
        assert run(tmp_path, photos, techno_track) == 1
        err = capsys.readouterr().err
        assert "provider error" in err and "No clips were made" in err
        assert not list((tmp_path / "media/clips").glob("*.job.json"))  # next run submits fresh jobs
    finally:
        fake.server.shutdown()


@needs_ffmpeg
def test_unclear_submit_is_counted_and_never_resubmitted(tmp_path, photos, techno_track, clip_bytes, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    fake = FakeOpenRouter(content=clip_bytes)
    monkeypatch.setattr(cli, "ClientOptions", fake.opts)

    def timeout(*a, **k):
        raise TimeoutError("read timed out")

    monkeypatch.setattr(cli, "submit", timeout)
    try:
        assert run(tmp_path, photos, techno_track) == 1
        out = capsys.readouterr()
        assert "may have been charged" in out.err and "bill: $0.060 this run" in out.out
        markers = list((tmp_path / "media/clips").glob("*.unknown"))
        assert len(markers) == 4
        monkeypatch.undo()
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(cli, "ClientOptions", fake.opts)
        # Next run: the four clips stay blocked, so nothing is submitted.
        assert run(tmp_path, photos, techno_track) == 1
        assert fake.submits == 0
        assert "delete" in capsys.readouterr().err
    finally:
        fake.server.shutdown()


@needs_ffmpeg
def test_a_failed_download_after_completion_is_on_the_bill_once(tmp_path, photos, techno_track, clip_bytes, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    fake = FakeOpenRouter(content=clip_bytes, content_status=500)
    monkeypatch.setattr(cli, "ClientOptions", fake.opts)
    try:
        assert run(tmp_path, photos, techno_track) == 1
        assert "bill: $0.060 this run" in capsys.readouterr().out  # completed jobs were billed
        assert len(list((tmp_path / "media/clips").glob("*.job.json"))) == 4
        fake.content_status = 200
        assert run(tmp_path, photos, techno_track) == 0
        assert fake.submits == 4, "the next run resumes, never resubmits"
        assert "bill: $0.000 this run" in capsys.readouterr().out  # not counted twice
    finally:
        fake.server.shutdown()


@needs_ffmpeg
def test_a_dropped_poll_connection_is_on_the_bill_once(tmp_path, photos, techno_track, clip_bytes, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    fake = FakeOpenRouter(content=clip_bytes)
    monkeypatch.setattr(cli, "ClientOptions", fake.opts)
    real_poll = cli.poll

    def dropped(*a, **k):
        raise ConnectionResetError("connection reset by peer")

    monkeypatch.setattr(cli, "poll", dropped)
    try:
        assert run(tmp_path, photos, techno_track) == 1
        assert "bill: $0.060 this run" in capsys.readouterr().out  # the jobs may still finish and bill
        monkeypatch.setattr(cli, "poll", real_poll)
        assert run(tmp_path, photos, techno_track) == 0
        assert fake.submits == 4, "the next run resumes, never resubmits"
        assert "bill: $0.000 this run" in capsys.readouterr().out  # not counted twice
    finally:
        fake.server.shutdown()


@needs_ffmpeg
def test_a_clip_whose_save_fails_is_on_the_bill_once(tmp_path, photos, techno_track, clip_bytes, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    fake = FakeOpenRouter(content=clip_bytes)
    monkeypatch.setattr(cli, "ClientOptions", fake.opts)
    real_write = cli.Path.write_bytes

    def disk_full(self, data):
        if self.suffix == ".part":
            raise OSError(28, "No space left on device")
        return real_write(self, data)

    monkeypatch.setattr(cli.Path, "write_bytes", disk_full)
    try:
        assert run(tmp_path, photos, techno_track) == 1
        assert "bill: $0.060 this run" in capsys.readouterr().out  # completed jobs were billed
        monkeypatch.setattr(cli.Path, "write_bytes", real_write)
        assert run(tmp_path, photos, techno_track) == 0
        assert fake.submits == 4, "the next run resumes, never resubmits"
        assert "bill: $0.000 this run" in capsys.readouterr().out  # not counted twice
    finally:
        fake.server.shutdown()


@needs_ffmpeg
def test_a_job_file_save_that_fails_after_completion_is_on_the_bill_once(tmp_path, photos, techno_track, clip_bytes, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    fake = FakeOpenRouter(content=clip_bytes)
    monkeypatch.setattr(cli, "ClientOptions", fake.opts)
    real_write = cli.Path.write_text

    def disk_full(self, data, *a, **k):
        if self.name.endswith(".job.json") and '"completed"' in data:
            raise OSError(28, "No space left on device")
        return real_write(self, data, *a, **k)

    monkeypatch.setattr(cli.Path, "write_text", disk_full)
    try:
        assert run(tmp_path, photos, techno_track) == 1
        assert "bill: $0.060 this run" in capsys.readouterr().out  # completed jobs were billed
        monkeypatch.setattr(cli.Path, "write_text", real_write)
        assert run(tmp_path, photos, techno_track) == 0
        assert fake.submits == 4, "the next run resumes, never resubmits"
        assert "bill: $0.000 this run" in capsys.readouterr().out  # not counted twice
    finally:
        fake.server.shutdown()


@needs_ffmpeg
def test_bad_key_stops_the_batch_early(tmp_path, photos, techno_track, clip_bytes, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    fake = FakeOpenRouter(submit_status=401, content=clip_bytes)
    monkeypatch.setattr(cli, "ClientOptions", fake.opts)
    try:
        assert run(tmp_path, photos, techno_track, "--concurrency", "1") == 1
        assert fake.submits == 0 and len([c for c in fake.calls if c["method"] == "POST"]) == 1
        assert "skipped" in capsys.readouterr().err
        assert not list((tmp_path / "media/clips").glob("*.unknown"))  # a 401 is a clear, free rejection
    finally:
        fake.server.shutdown()


@needs_ffmpeg
def test_poll_outage_keeps_the_job_for_the_next_run(tmp_path, photos, techno_track, clip_bytes, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("beat_cutter.mischief.time.sleep", lambda s: None)
    fake = FakeOpenRouter(content=clip_bytes, flaky_polls=1000)  # polling is down
    monkeypatch.setattr(cli, "ClientOptions", fake.opts)
    try:
        assert run(tmp_path, photos, techno_track) == 1
        assert fake.submits == 4
        assert len(list((tmp_path / "media/clips").glob("*.job.json"))) == 4  # resumable, not resubmitted
        fake.flaky = 0  # polling is back
        assert run(tmp_path, photos, techno_track) == 0
        assert fake.submits == 4
    finally:
        fake.server.shutdown()


@needs_ffmpeg
def test_poll_404_keeps_the_job_and_never_resubmits(tmp_path, photos, techno_track, clip_bytes, monkeypatch):
    monkeypatch.chdir(tmp_path)
    fake = FakeOpenRouter(content=clip_bytes, flaky_polls=1000, poll_status=404)
    monkeypatch.setattr(cli, "ClientOptions", fake.opts)
    try:
        assert run(tmp_path, photos, techno_track) == 1
        assert fake.submits == 4
        assert len(list((tmp_path / "media/clips").glob("*.job.json"))) == 4
        fake.flaky = 0
        assert run(tmp_path, photos, techno_track) == 0
        assert fake.submits == 4
    finally:
        fake.server.shutdown()


@needs_ffmpeg
def test_expired_download_is_counted_and_dropped(tmp_path, photos, techno_track, clip_bytes, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    fake = FakeOpenRouter(content=clip_bytes, content_status=410)
    monkeypatch.setattr(cli, "ClientOptions", fake.opts)
    try:
        assert run(tmp_path, photos, techno_track) == 1
        assert "download link expired" in capsys.readouterr().err
        assert not list((tmp_path / "media/clips").glob("*.job.json"))  # next run makes them again
    finally:
        fake.server.shutdown()


@needs_ffmpeg
def test_a_brief_404_on_download_keeps_the_job_and_never_resubmits(tmp_path, photos, techno_track, clip_bytes, monkeypatch):
    monkeypatch.chdir(tmp_path)
    fake = FakeOpenRouter(content=clip_bytes, content_status=404)
    monkeypatch.setattr(cli, "ClientOptions", fake.opts)
    try:
        assert run(tmp_path, photos, techno_track) == 1
        assert fake.submits == 4
        assert len(list((tmp_path / "media/clips").glob("*.job.json"))) == 4  # still resumable
        fake.content_status = 200
        assert run(tmp_path, photos, techno_track) == 0
        assert fake.submits == 4  # downloaded from the same jobs, not paid again
    finally:
        fake.server.shutdown()


def read_log(path):
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


@needs_ffmpeg
def test_failed_clips_get_log_lines_marked_by_whether_they_may_be_billed(tmp_path, photos, techno_track, clip_bytes, monkeypatch):
    monkeypatch.chdir(tmp_path)
    fake = FakeOpenRouter(statuses=("failed",), content=clip_bytes)
    monkeypatch.setattr(cli, "ClientOptions", fake.opts)
    try:
        assert run(tmp_path, photos, techno_track) == 1
        failed = [e for e in read_log(tmp_path / "media/runs.jsonl") if e.get("status") == "failed"]
        assert len(failed) == 4 and all(e["kind"] == "clip" and e["possibly_billed"] is False for e in failed)
    finally:
        fake.server.shutdown()

    monkeypatch.setattr(cli, "submit", lambda *a, **k: (_ for _ in ()).throw(TimeoutError("read timed out")))
    for p in (tmp_path / "media/clips").glob("*"):
        p.unlink()
    (tmp_path / "media/runs.jsonl").unlink()
    assert run(tmp_path, photos, techno_track) == 1
    failed = [e for e in read_log(tmp_path / "media/runs.jsonl") if e.get("status") == "failed"]
    assert len(failed) == 4 and all(e["possibly_billed"] is True for e in failed)


def test_a_text_only_music_reply_is_logged_and_not_retried(tmp_path, monkeypatch, capsys):
    from beat_cutter.music import NoAudioError
    monkeypatch.chdir(tmp_path)
    calls = []

    def text_only(*a, **k):
        calls.append(1)
        raise NoAudioError("The music model sent no audio, only the text '<instrumental>'.", text="<instrumental>",
                           cost_usd=0.04, shapes=["{choices:[{delta:{content:str}}]}"])

    monkeypatch.setattr(cli, "generate_track", text_only)
    assert cli.main(["music", "--prompt", "130 BPM techno, kick from bar one"]) == 1
    assert len(calls) == 1
    assert "Run the same command again" in capsys.readouterr().err
    [line] = read_log(tmp_path / "media/runs.jsonl")
    assert line["kind"] == "music" and line["possibly_billed"] is True and line["cost_usd"] == 0.04
    assert line["text"] == "<instrumental>" and line["stream_shapes"]


@needs_ffmpeg
def test_errors_before_any_request_are_not_logged_as_paid(tmp_path, photos, techno_track, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    log = tmp_path / "media/runs.jsonl"
    assert cli.main(["music", "--prompt", "130 BPM techno, kick from bar one"]) == 1
    assert cli.main(["music", "--prompt", "   "]) == 1
    scenes = tmp_path / "scenes.txt"
    scenes.write_text("a glass greenhouse at dawn\n")
    style = tmp_path / "style.txt"
    style.write_text("Flat poster. {scene}\n")
    assert cli.main(["stills", "--scenes", str(scenes), "--style", str(style), "--out", str(tmp_path / "media/stills")]) == 1
    assert not log.exists()  # nothing was sent, so nothing was paid or logged
    # A clip run with no key: no line, no estimate on the bill, and no .unknown blocking the clips later.
    assert run(tmp_path, photos, techno_track) == 1
    assert not list((tmp_path / "media").rglob("*.unknown"))
    assert not (tmp_path / "media/runs.jsonl").exists()
    assert "OPENROUTER_API_KEY is not set" in capsys.readouterr().err
