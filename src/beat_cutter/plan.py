"""Plan which clips to make and where each one goes in the cut. No I/O, no network."""

from __future__ import annotations

import hashlib
import random
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .beats import Window
from .mischief import estimate_cost_usd


@dataclass(frozen=True)
class ClipJob:
    photo: Path
    prompt: str
    duration: int
    resolution: str
    take: int  # 0 for the first take of this photo and prompt, 1 for the next, and so on

    @property
    def key(self) -> str:
        """Stable id for this clip. A clip with the same key is never paid for twice."""
        h = hashlib.sha256()
        h.update(_file_digest(self.photo).encode())
        h.update(f"|{self.prompt}|{self.duration}|{self.resolution}|{self.take}".encode())
        return h.hexdigest()[:16]

    @property
    def estimated_cost_usd(self) -> float:
        return estimate_cost_usd(self.duration, self.resolution)


@dataclass(frozen=True)
class Segment:
    clip: int  # index into the list of finished clips
    start: float  # where the segment starts in the cut, seconds from the window start
    end: float
    offset: float  # where to start reading inside the clip, seconds

    @property
    def length(self) -> float:
        return self.end - self.start


def plan_clips(photos: list[Path], motions: list[str], count: int, duration: int = 3,
               resolution: str = "480p") -> list[ClipJob]:
    """Spreads count clips across the photos, giving each photo a different run of motions."""
    if not photos:
        raise ValueError("No photos: put .jpg, .png or .webp files in the photos folder.")
    if not motions:
        raise ValueError("No motion prompts.")
    jobs: list[ClipJob] = []
    seen: dict[tuple[Path, str], int] = {}
    for i in range(count):
        p = i % len(photos)
        round_ = i // len(photos)
        motion = motions[(p + round_) % len(motions)]  # offset by photo so neighbours differ
        take = seen.get((photos[p], motion), 0)
        seen[(photos[p], motion)] = take + 1
        jobs.append(ClipJob(photos[p], motion, duration, resolution, take))
    return jobs


def cut_lengths(window: Window, cut_every: int = 2, accent: bool = True,
                beats_per_bar: int = 4) -> list[tuple[int, int]]:
    """Splits the window's beats into segments, as (first beat, beat count) pairs.

    Cuts every `cut_every` beats. With accent on, bars in the loudest quarter of the
    window cut on every beat, so the edit speeds up where the track hits hardest.
    """
    n = len(window.beats)
    strength = np.asarray(window.strength or [1.0] * n, dtype=float)
    bar_energy = [float(strength[i:i + beats_per_bar].mean()) for i in range(0, n, beats_per_bar)]
    loud = float(np.quantile(bar_energy, 0.75)) if bar_energy else 1.0
    spread = (max(bar_energy) - min(bar_energy)) if bar_energy else 0.0
    out: list[tuple[int, int]] = []
    i = 0
    while i < n:
        bar = i // beats_per_bar
        step = cut_every
        if accent and spread > 0.05 and bar_energy[bar] >= loud:
            step = 1
        step = min(step, n - i)
        out.append((i, step))
        i += step
    return out


def plan_cut(window: Window, clip_photos: list[Path], clip_seconds: float, cut_every: int = 2,
             accent: bool = True, seed: int = 7) -> list[Segment]:
    """Assigns a clip to every segment of the window.

    clip_photos is the photo behind each finished clip, used to avoid showing the same
    photo twice in a row. Clips are used once each before any repeats; a repeat reads
    from a different part of the clip.
    """
    if not clip_photos:
        raise ValueError("No clips to cut.")
    rng = random.Random(seed)
    beats = window.beats + [window.end]
    segments: list[Segment] = []
    order: list[int] = []
    uses: dict[int, int] = {}
    last_photo: Path | None = None
    for first, count in cut_lengths(window, cut_every, accent):
        if not order:
            order = list(range(len(clip_photos)))
            rng.shuffle(order)
        pick = next((k for k in order if clip_photos[k] != last_photo), order[0])
        order.remove(pick)
        start = beats[first] - window.start
        end = beats[first + count] - window.start
        n = uses.get(pick, 0)
        uses[pick] = n + 1
        segments.append(Segment(pick, start, end, _offset(clip_seconds, end - start, n)))
        last_photo = clip_photos[pick]
    return segments


def _offset(clip_seconds: float, length: float, use: int) -> float:
    """Starts a little into the clip, where the motion is under way. Later uses of the
    same clip read further along."""
    room = max(0.0, clip_seconds - length - 0.1)
    return round(min(room, 0.4 + use * 0.9) if room > 0 else 0.0, 3)


_digests: dict[Path, str] = {}


def _file_digest(path: Path) -> str:
    if path not in _digests:
        _digests[path] = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    return _digests[path]
