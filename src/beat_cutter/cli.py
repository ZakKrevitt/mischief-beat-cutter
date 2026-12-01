"""beat-cutter: a track plus a folder of photos in, a music video cut to the beat out.

  beat-cutter analyze samples/track.mp3                 free: BPM, beat grid and the window it will cut
  beat-cutter run --preview                             free: the whole cut with local zoom-and-pan stand-ins
  beat-cutter run --dry-run                             free: the clip plan and what it would cost
  beat-cutter run                                       paid: makes the mischief clips, then cuts them
  beat-cutter music --prompt-file prompts/music.txt     paid: makes a track with Lyria 3
  beat-cutter stills                                    paid: makes start images when you have no photos
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from . import beats as beatlib
from . import render
from .mischief import FRAME_SIZES, ClientOptions, MischiefError, download, map_with_concurrency, poll, submit
from .music import MUSIC_PRICE_USD, NoAudioError, PcmLengthError, generate_track, not_sent
from .plan import ClipJob, file_digest, plan_clips, plan_cut
from .stills import IMAGE_MODEL, IMAGE_PRICE_USD, generate_still, read_scenes

REFS_LINE = ("The attached frames are STYLE REFERENCES ONLY: match their ink line, flat colour, caricature, "
             "texture and finish. Do not copy their characters, people, places or composition.")

# Bad key, no credits, or forbidden: every other clip would fail the same way, so stop early.
STOP_STATUSES = (401, 402, 403)
PHOTO_TYPES = {".jpg", ".jpeg", ".png", ".webp"}
AUDIO_TYPES = {".mp3", ".wav", ".flac", ".ogg", ".m4a", ".aac"}


def main(argv: list[str] | None = None) -> int:
    load_dotenv(Path(".env"))
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (MischiefError, RuntimeError, ValueError, OSError) as err:  # OSError covers URLError
        print(f"error: {err}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped. Finished clips are kept in media/clips and are not paid for again.", file=sys.stderr)
        return 130


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="beat-cutter", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(required=True)

    a = sub.add_parser("analyze", help="find the BPM, beats and the window to cut (free)")
    a.add_argument("track", nargs="?", type=Path, default=None)
    a.add_argument("--length", type=float, default=30.0)
    a.add_argument("--start", type=float, default=None)
    a.add_argument("--bpm", type=float, default=None, help="tempo hint if detection is off")
    a.set_defaults(func=cmd_analyze)

    r = sub.add_parser("run", help="make clips and cut them to the track")
    r.add_argument("--photos", type=Path, default=Path("samples/photos"))
    r.add_argument("--track", type=Path, default=None, help="default: the first audio file in samples/")
    r.add_argument("--motions", type=Path, default=Path("prompts/motions.txt"))
    r.add_argument("--clips", type=int, default=40, help="how many mischief clips to make (default 40)")
    r.add_argument("--duration", type=int, choices=(3, 5), default=3, help="seconds per clip")
    r.add_argument("--resolution", choices=("480p", "720p"), default="480p")
    r.add_argument("--length", type=float, default=30.0, help="target length of the cut in seconds")
    r.add_argument("--start", type=float, default=None, help="where in the track to start (default: loudest stretch)")
    r.add_argument("--bpm", type=float, default=None, help="tempo hint if detection is off")
    r.add_argument("--cut-every", type=int, default=2, help="beats per cut (default 2)")
    r.add_argument("--steady", action="store_true", help="no faster cuts on the loudest bars")
    r.add_argument("--concurrency", type=int, choices=(1, 2, 3), default=3, help="clips in flight, at most 3")
    r.add_argument("--out", type=Path, default=Path("media"))
    r.add_argument("--preview", action="store_true", help="free: local zoom-and-pan clips instead of mischief")
    r.add_argument("--dry-run", action="store_true", help="print the plan and cost, make nothing")
    r.set_defaults(func=cmd_run)

    m = sub.add_parser("music", help="make a track with Lyria 3 on OpenRouter (paid)")
    g = m.add_mutually_exclusive_group(required=True)
    g.add_argument("--prompt")
    g.add_argument("--prompt-file", type=Path)
    m.add_argument("--size", choices=tuple(MUSIC_PRICE_USD), default="clip", help="clip: 30 s, $0.04. pro: full song, $0.08")
    m.add_argument("--seed", type=int, default=None)
    m.add_argument("--out", type=Path, default=Path("samples/track"), help="file name without extension")
    m.add_argument("--audio-format", default="pcm16",
                   help='audio format to ask for; OpenRouter streams pcm16 (default). "none" leaves it out')
    m.add_argument("--pcm-rate", type=int, default=48_000, help="sample rate if the audio arrives without a header")
    m.add_argument("--pcm-channels", type=int, choices=(1, 2), default=2)
    m.set_defaults(func=cmd_music)

    s = sub.add_parser("stills", help="make start images with an image model (paid)")
    s.add_argument("--scenes", type=Path, default=Path("prompts/stills.txt"), help="one scene per paragraph")
    s.add_argument("--style", type=Path, default=Path("prompts/style.txt"), help="prompt with a {scene} slot")
    s.add_argument("--refs", type=Path, default=None, help="folder of style reference images (keep it outside the repo)")
    s.add_argument("--model", default=IMAGE_MODEL)
    s.add_argument("--out", type=Path, default=Path("samples/photos"))
    s.add_argument("--dry-run", action="store_true", help="print the prompts and cost, make nothing")
    s.set_defaults(func=cmd_stills)
    return p


def cmd_analyze(args) -> int:
    track = args.track or find_track(Path("samples"))
    a = beatlib.analyze(str(track), args.bpm)
    w = beatlib.choose_window(a, args.length, args.start)
    print(f"{track}: {a.duration:.1f} s, {a.bpm:.1f} BPM, {len(a.beats)} beats")
    print(f"cut window: {w.start:.2f} s to {w.end:.2f} s ({w.length:.2f} s, {len(w.beats)} beats)")
    return 0


def cmd_run(args) -> int:
    render.require_ffmpeg()
    started = time.monotonic()
    photos = find_photos(args.photos)
    motions = read_prompts(args.motions)
    track = args.track or find_track(Path("samples"))

    # Analyse first: a track with no usable beat fails here, before any money is spent.
    a = beatlib.analyze(str(track), args.bpm)
    window = beatlib.choose_window(a, args.length, args.start)
    print(f"track: {track.name}, {a.bpm:.1f} BPM, cutting {window.start:.2f} s to {window.end:.2f} s ({window.length:.1f} s)")

    jobs = plan_clips(photos, motions, args.clips, args.duration, args.resolution)
    clip_dir = args.out / ("preview-clips" if args.preview else "clips")
    clip_dir.mkdir(parents=True, exist_ok=True)
    if window.length < args.length - 0.5:
        print(f"note: the track only has {window.length:.1f} s of whole bars, shorter than --length {args.length:g}")
    blocked = [j for j in jobs if (clip_dir / f"{j.key}.unknown").exists()]
    for j in blocked:
        print(f"  skipped {j.key} ({j.photo.name}): an earlier submit may have gone through. Check your OpenRouter "
              f"activity, then delete {clip_dir / (j.key + '.unknown')} to try it again.", file=sys.stderr)
    jobs = [j for j in jobs if j not in blocked]
    todo = [j for j in jobs if not (clip_dir / f"{j.key}.mp4").exists()]
    to_submit = [j for j in todo if not (clip_dir / f"{j.key}.job.json").exists()]  # resumed jobs were paid already
    planned = 0.0 if args.preview else round(sum(j.estimated_cost_usd for j in to_submit), 4)
    print(f"clips: {len(jobs)} planned from {len(photos)} photos, {len(jobs) - len(todo)} already made, "
          f"{len(todo)} to make, estimated ${planned:.3f}" + (" (preview: free)" if args.preview else ""))

    if args.dry_run:
        for j in todo:
            print(f"  {j.key}  {j.photo.name}  {j.duration}s {j.resolution}  {j.prompt}")
        return 0

    bill = Bill()

    # Stills are named by content, so two photos never share one and an edited photo gets a new still.
    stills = {p: render.prepare_still(p, args.out / "stills" / f"{file_digest(p)[:16]}.jpg") for p in photos}
    size = FRAME_SIZES[args.resolution]
    done_count = [len(jobs) - len(todo)]

    stop = threading.Event()  # set on a key or credit error, so the rest of the batch is skipped

    def make(job: ClipJob) -> Path:
        out = clip_dir / f"{job.key}.mp4"
        if out.exists():
            return out
        if stop.is_set():
            raise MischiefError("skipped: an earlier request was refused (see above)")
        if args.preview:
            render.preview_clip(stills[job.photo], out, job.duration, jobs.index(job), size)
        else:
            try:
                make_clip(job, stills[job.photo], out, bill, args.out / "runs.jsonl")
            except Exception as err:
                log_failed(args.out / "runs.jsonl", "clip", job.estimated_cost_usd, err, clip_possibly_billed(err),
                           key=job.key, photo=job.photo.name, prompt=job.prompt)
                if not isinstance(err, MischiefError):
                    raise
                if err.status in STOP_STATUSES or "OPENROUTER_API_KEY" in str(err):
                    stop.set()
                raise
        done_count[0] += 1
        print(f"  [{done_count[0]}/{len(jobs)}] {job.photo.name}: {job.prompt[:60]}")
        return out

    results = map_with_concurrency(jobs, 1 if args.preview else args.concurrency, make)
    made = [(job, r) for job, r in zip(jobs, results) if isinstance(r, Path)]
    failed = [(job, r) for job, r in zip(jobs, results) if not isinstance(r, Path)]
    for job, err in failed:
        print(f"  failed: {job.photo.name} / {job.prompt[:50]}: {err}", file=sys.stderr)
    if not made:
        if bill.total_usd:
            print(f"bill: ${bill.total_usd:.3f} this run (clips that may have been charged), "
                  f"wall time {time.monotonic() - started:.0f} s")
        raise RuntimeError("No clips were made, so there is nothing to cut.")
    if failed:
        print(f"{len(failed)} clips failed; cutting with the {len(made)} that worked. Run again to retry the rest.")

    clip_paths = [path for _, path in made]
    clip_seconds = render.probe_duration(clip_paths[0])
    segments = plan_cut(window, [job.photo for job, _ in made], clip_seconds, args.cut_every, not args.steady)
    name = "cut-preview" if args.preview else "cut"
    video = render.render_cut(segments, clip_paths, window, track, args.out / f"{name}.mp4", size)
    gif = render.make_gif(video, args.out / f"{name}.gif", seconds=min(8.0, window.length))
    (args.out / f"{name}.json").write_text(json.dumps({
        "track": track.name, "bpm": a.bpm, "window": [round(window.start, 3), round(window.end, 3)],
        "segments": [{"start": round(s.start, 3), "end": round(s.end, 3), "photo": made[s.clip][0].photo.name,
                      "prompt": made[s.clip][0].prompt, "clip": clip_paths[s.clip].name, "offset": s.offset}
                     for s in segments],
    }, indent=2) + "\n")

    used = len({s.clip for s in segments})
    spent = bill.total_usd
    print(f"done: {video} ({window.length:.1f} s, {len(segments)} cuts from {used} clips at {a.bpm:.1f} BPM), {gif}")
    print(f"bill: ${spent:.3f} this run" + ("" if args.preview else f", {len(todo)} new clips") +
          f", wall time {time.monotonic() - started:.0f} s")
    return 0


def make_clip(job: ClipJob, still: Path, out: Path, bill: "Bill", log: Path) -> None:
    """Makes one mischief clip. The job is saved as soon as the submit returns, so an
    interrupted run resumes polling on the next start instead of paying again."""
    pending = out.with_suffix(".job.json")
    opts = ClientOptions()
    if not (opts.api_key or os.environ.get("OPENROUTER_API_KEY")):
        # Checked here, not left to submit(): without it the clip would be marked as possibly billed and blocked.
        raise not_sent("OPENROUTER_API_KEY is not set. Copy .env.example to .env and add your key.")
    started = time.monotonic()
    if pending.exists():
        job_obj = json.loads(pending.read_text())  # paid for in an earlier run: not added to this run's bill
        resumed = True
    else:
        resumed = False
        try:
            job_obj = submit(still, job.prompt, job.duration, job.resolution, opts=opts)
        except MischiefError as err:
            if err.status is not None and 400 <= err.status < 500:
                err.submit_refused = True
                raise  # rejected at submit: free
            unclear(out, bill, job.estimated_cost_usd, err)
        except Exception as err:  # noqa: BLE001 - timeout or dropped connection
            unclear(out, bill, job.estimated_cost_usd, err)
        pending.write_text(json.dumps(job_obj))
    try:
        finished = poll(job_obj, opts)
    except MischiefError as err:
        if err.job and err.job.get("status") in ("failed", "cancelled", "expired"):
            pending.unlink(missing_ok=True)  # terminal, not billed: the next run submits a fresh job
        elif not resumed:
            bill.add(job.estimated_cost_usd)  # may finish and bill; counted here, not again on resume
        # Anything else (404, 5xx, timeout) keeps the job file: the next run polls again.
        raise
    except Exception:  # dropped connection or timeout after the retries: the job may still finish and bill
        if not resumed:
            bill.add(job.estimated_cost_usd)
        raise
    try:
        pending.write_text(json.dumps(finished))  # keeps expires_at and the cost for a resumed download
    except Exception:  # a full disk: completed and billed, and the next run resumes it without adding it
        if not resumed:
            bill.add(job.estimated_cost_usd)
        raise
    try:
        video = download(finished, opts)
    except MischiefError as err:
        if err.status == 410:
            # Completed and billed, but the link expired (24 h): the clip is gone for good. download() also
            # raises 410 itself once expires_at has passed. A 404 alone can be brief, so it falls through and
            # keeps the job file: dropping it would pay for a clip a later run can still download.
            pending.unlink(missing_ok=True)
            if not resumed:
                bill.add(job.estimated_cost_usd)
            raise MischiefError(f"{out.stem} finished but its download link expired; the next run makes it again "
                                "as a new paid clip.", status=err.status) from err
        if not resumed:
            bill.add(job.estimated_cost_usd)  # completed and billed; the next run downloads it without adding it again
        raise
    except Exception:  # dropped connection after the retries: completed and billed
        if not resumed:
            bill.add(job.estimated_cost_usd)
        raise
    cost = (finished.get("usage") or {}).get("cost")
    cost = float(cost) if isinstance(cost, (int, float)) else None
    if not resumed:
        # Billed once the job completed: count it before the disk writes, which can fail.
        bill.add(job.estimated_cost_usd if cost is None else cost)
    tmp = out.with_suffix(".part")
    tmp.write_bytes(video)
    tmp.replace(out)
    pending.unlink(missing_ok=True)
    append_log(log, {"kind": "clip", "key": job.key, "photo": job.photo.name, "prompt": job.prompt,
                     "duration": job.duration, "resolution": job.resolution, "job_id": finished.get("id"),
                     "cost_usd": cost, "estimated_cost_usd": job.estimated_cost_usd,
                     "wall_time_s": round(time.monotonic() - started, 1)})


def log_failed(log: Path, kind: str, estimate_usd: float, err: BaseException, possibly_billed: bool | None = None,
               cost_usd: float | None = None, **extra) -> None:
    """Every paid call that failed still gets a line in runs.jsonl. possibly_billed is false only for
    a clear 4xx refusal (or a clip job that ended failed, cancelled or expired). An error raised
    before anything was sent (no key, empty prompt) is not a paid call and gets no line."""
    if getattr(err, "sent", True) is False:
        return
    if possibly_billed is None:
        status = getattr(err, "status", None)
        possibly_billed = not (status is not None and 400 <= status < 500)
    append_log(log, {"kind": kind, "status": "failed", "possibly_billed": possibly_billed, "cost_usd": cost_usd,
                     "estimated_cost_usd": estimate_usd, "error": str(err)[:300], **extra})


def clip_possibly_billed(err: BaseException) -> bool:
    """Free only when the submit was clearly refused or the job ended failed, cancelled or expired."""
    if getattr(err, "submit_refused", False):
        return False
    job = getattr(err, "job", None)
    return not (isinstance(job, dict) and job.get("status") in ("failed", "cancelled", "expired"))


def unclear(out: Path, bill: "Bill", estimate_usd: float, err: Exception) -> None:
    """A submit that failed without a clear rejection may still have started a paid job.
    Count it, and block automatic resubmits of this clip until the user checks."""
    bill.add(estimate_usd)
    out.with_suffix(".unknown").write_text(f"{type(err).__name__}: {err}\n")
    e = MischiefError(f"Submit for {out.stem} failed without a clear answer ({err}). It may have been charged; "
                      f"this clip will not be resubmitted until you delete {out.with_suffix('.unknown')}.")
    raise e


def cmd_music(args) -> int:
    prompt = args.prompt if args.prompt else args.prompt_file.read_text().strip()
    print(f"making a track with Lyria 3 ({args.size}, about ${MUSIC_PRICE_USD[args.size]:.2f})...")
    try:
        fmt = None if args.audio_format.lower() == "none" else args.audio_format
        track = generate_track(prompt, args.size, args.seed, audio_format=fmt,
                               pcm_rate=args.pcm_rate, pcm_channels=args.pcm_channels)
    except PcmLengthError as err:
        raw = args.out.with_suffix(".pcm")
        raw.parent.mkdir(parents=True, exist_ok=True)
        raw.write_bytes(err.data)
        append_log(Path("media/runs.jsonl"), {"kind": "music", "file": raw.name, "cost_usd": None,
                                              "estimated_cost_usd": MUSIC_PRICE_USD[args.size], "note": "length check failed"})
        raise MischiefError(f"{err} The paid audio is saved as {raw}. Convert it with the right reading, for example: "
                            f"ffmpeg -f s16le -ar 24000 -ac 1 -i {raw} {args.out.with_suffix('.wav')}") from None
    except NoAudioError as err:
        # Not retried: the call may have been billed. Running the command again is the retry.
        log_failed(Path("media/runs.jsonl"), "music", MUSIC_PRICE_USD[args.size], err, True,
                   cost_usd=err.cost_usd, text=err.text[:200], stream_shapes=err.shapes[:12])
        raise MischiefError(f"{err} It may have been billed (about ${MUSIC_PRICE_USD[args.size]:.2f}, logged in "
                            "media/runs.jsonl). Run the same command again to ask once more.") from None
    except Exception as err:
        log_failed(Path("media/runs.jsonl"), "music", MUSIC_PRICE_USD[args.size], err)
        raise
    out = args.out.with_suffix(f".{track.ext}")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(track.audio)
    cost = track.cost_usd if track.cost_usd is not None else track.estimated_cost_usd
    shown = "" if track.cost_usd is not None else " (estimated: no cost reported)"
    print(f"saved {out} ({len(track.audio) / 1e6:.1f} MB) in {track.wall_time_s:.0f} s, ${cost:.3f}{shown}")
    if track.text:
        print(f"model notes: {track.text[:400]}")
    append_log(Path("media/runs.jsonl"), {"kind": "music", "model": track.model, "file": out.name,
                                          "cost_usd": track.cost_usd, "estimated_cost_usd": track.estimated_cost_usd,
                                          "wall_time_s": round(track.wall_time_s, 1)})
    return 0


def cmd_stills(args) -> int:
    render.require_ffmpeg()
    scenes = read_scenes(args.scenes)
    style = "\n".join(ln for ln in args.style.read_text().splitlines() if not ln.startswith("#")).strip()
    refs = sorted(p for p in args.refs.iterdir() if p.suffix.lower() in PHOTO_TYPES) if args.refs else []
    prompts = [((REFS_LINE + "\n\n") if refs else "") + style.replace("{scene}", scene) for scene in scenes]
    args.out.mkdir(parents=True, exist_ok=True)
    todo = [(i, p) for i, p in enumerate(prompts, 1) if not (args.out / f"still-{i:02d}.jpg").exists()]
    for i, _ in list(todo):  # a paid image saved before a failed crop: finish it, don't pay again
        raw = next(args.out.glob(f".still-{i:02d}.*"), None)
        if raw:
            render.prepare_still(raw, args.out / f"still-{i:02d}.jpg")
            raw.unlink()
            todo = [t for t in todo if t[0] != i]
    planned = round(len(todo) * IMAGE_PRICE_USD, 2)
    print(f"stills: {len(prompts)} scenes, {len(todo)} to make with {args.model}, {len(refs)} style references, "
          f"estimated ${planned:.2f}")
    if args.dry_run:
        for i, prompt in todo:
            print(f"\n--- still-{i:02d}.jpg ---\n{prompt}")
        return 0
    bill = Bill()
    for i, prompt in todo:
        try:
            still = generate_still(prompt, refs, args.model)
        except Exception as err:
            log_failed(Path("media/runs.jsonl"), "still", IMAGE_PRICE_USD, err, file=f"still-{i:02d}.jpg")
            raise
        bill.add(IMAGE_PRICE_USD if still.cost_usd is None else still.cost_usd)
        raw = args.out / f".still-{i:02d}.{still.ext}"
        raw.write_bytes(still.image)
        render.prepare_still(raw, args.out / f"still-{i:02d}.jpg")  # 1280x720, the shape mischief wants
        raw.unlink()
        cost = still.cost_usd if still.cost_usd is not None else IMAGE_PRICE_USD
        print(f"  still-{i:02d}.jpg in {still.wall_time_s:.0f} s, ${cost:.3f}")
        append_log(Path("media/runs.jsonl"), {"kind": "still", "model": args.model, "file": f"still-{i:02d}.jpg",
                                              "cost_usd": still.cost_usd, "wall_time_s": round(still.wall_time_s, 1)})
    print(f"bill: ${bill.total_usd:.3f}")
    return 0


# Helpers


def find_photos(folder: Path) -> list[Path]:
    if not folder.is_dir():
        raise FileNotFoundError(f"Photo folder {folder} does not exist.")
    photos = sorted(p for p in folder.iterdir() if p.suffix.lower() in PHOTO_TYPES)
    if not photos:
        raise ValueError(f"No .jpg, .png or .webp photos in {folder}.")
    return photos


def find_track(folder: Path) -> Path:
    tracks = sorted(p for p in folder.glob("*") if p.suffix.lower() in AUDIO_TYPES) if folder.is_dir() else []
    if not tracks:
        raise FileNotFoundError(f"No track found in {folder}/. Pass --track, or make one with `beat-cutter music`.")
    return tracks[0]


def read_prompts(path: Path) -> list[str]:
    lines = [ln.strip() for ln in path.read_text().splitlines()]
    return [ln for ln in lines if ln and not ln.startswith("#")]


class Bill:
    """What this run cost, added up across clip threads. Reported cost when known, the price table otherwise."""

    def __init__(self) -> None:
        self._total = 0.0
        self._lock = threading.Lock()

    def add(self, usd: float) -> None:
        with self._lock:
            self._total = round(self._total + usd, 4)

    @property
    def total_usd(self) -> float:
        return self._total


def append_log(path: Path, entry: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **entry}
    with path.open("a") as f:
        f.write(json.dumps(entry) + "\n")


def load_dotenv(path: Path) -> None:
    """Reads KEY=value lines from .env into the environment, without overriding real env vars."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip('"').strip("'")
        if value:
            os.environ.setdefault(key.strip(), value)


if __name__ == "__main__":
    sys.exit(main())
