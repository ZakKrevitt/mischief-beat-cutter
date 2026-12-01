"""Clip planning and the cut list."""

from __future__ import annotations

from pathlib import Path

from beat_cutter.beats import Window
from beat_cutter.plan import cut_lengths, plan_clips, plan_cut


def make_photos(tmp_path, n=3):
    out = []
    for i in range(n):
        p = tmp_path / f"p{i}.jpg"
        p.write_bytes(bytes([i]) * 10)
        out.append(p)
    return out


def test_clips_spread_across_photos_with_varied_motions(tmp_path):
    photos = make_photos(tmp_path)
    jobs = plan_clips(photos, ["a", "b", "c", "d"], 12)
    assert [j.photo for j in jobs[:3]] == photos
    assert len({(j.photo, j.prompt) for j in jobs}) == 12  # no repeated photo and motion pair
    assert len({j.key for j in jobs}) == 12
    assert jobs[0].estimated_cost_usd == 0.015


def test_repeats_get_a_new_take_and_key(tmp_path):
    photos = make_photos(tmp_path, 1)
    jobs = plan_clips(photos, ["a"], 3)
    assert [j.take for j in jobs] == [0, 1, 2]
    assert len({j.key for j in jobs}) == 3


def test_key_is_stable(tmp_path):
    photos = make_photos(tmp_path)
    assert plan_clips(photos, ["a"], 2)[1].key == plan_clips(photos, ["a"], 2)[1].key


def window(n_beats=32, period=0.5, loud_bars=()):
    beats = [10.0 + i * period for i in range(n_beats)]
    strength = [1.0 if (i // 4) in loud_bars else 0.3 for i in range(n_beats)]
    return Window(start=beats[0], end=beats[-1] + period, beats=beats, strength=strength)


def test_steady_cuts_every_two_beats():
    segs = cut_lengths(window(), cut_every=2, accent=False)
    assert all(c == 2 for _, c in segs) and len(segs) == 16


def test_loud_bars_cut_every_beat():
    segs = cut_lengths(window(loud_bars=(6, 7)), cut_every=2, accent=True)
    ones = [i for i, c in segs if c == 1]
    assert ones == list(range(24, 32))


def test_cut_covers_the_window_without_gaps(tmp_path):
    photos = make_photos(tmp_path)
    w = window(loud_bars=(7,))
    clip_photos = [photos[i % 3] for i in range(12)]
    segs = plan_cut(w, clip_photos, clip_seconds=3.06)
    assert segs[0].start == 0.0
    assert abs(segs[-1].end - w.length) < 1e-9
    for a, b in zip(segs, segs[1:]):
        assert a.end == b.start
        assert clip_photos[a.clip] != clip_photos[b.clip]  # no photo twice in a row
    assert all(0 <= s.offset and s.offset + s.length <= 3.06 for s in segs)
    first_pass = [s.clip for s in segs[:12]]
    assert sorted(first_pass) == list(range(12))  # every clip used once before repeats


def test_identical_photos_never_share_a_key(tmp_path):
    a, b = tmp_path / "x.jpg", tmp_path / "y.jpg"
    a.write_bytes(b"same")
    b.write_bytes(b"same")
    jobs = plan_clips([a, b], ["push in"], 4)
    assert len({j.key for j in jobs}) == 4


def test_no_photo_twice_in_a_row_across_passes(tmp_path):
    photos = make_photos(tmp_path)
    clip_photos = [photos[i % 3] for i in range(6)]
    for seed in range(30):
        segs = plan_cut(window(n_beats=96, loud_bars=(3, 9, 17)), clip_photos, clip_seconds=5.06, seed=seed)
        assert all(clip_photos[a.clip] != clip_photos[b.clip] for a, b in zip(segs, segs[1:])), seed


def test_long_segments_are_split_to_fit_a_clip(tmp_path):
    photos = make_photos(tmp_path)
    segs = plan_cut(window(n_beats=32, period=0.5), photos, clip_seconds=3.06, cut_every=8, accent=False)
    assert all(s.length <= 3.06 - 0.2 for s in segs)
    assert all(s.offset + s.length <= 3.06 for s in segs)
