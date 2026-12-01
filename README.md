# mischief-beat-cutter

Give it a track and a folder of photos. It finds the beat, turns the photos into about 40 short clips with [tbc/mischief-1](https://openrouter.ai/tbc/mischief-1) on OpenRouter, and cuts them into a 20 to 30 second music video with every cut on the kick.

![The first 8 seconds of the demo cut: robots, goats and a wind turbine on an ecovillage night, cut on the kick](media/cut.gif)

The GIF has no sound. Watch [media/cut.mp4](media/cut.mp4) with the track: 29.7 s, 40 cuts at 129 BPM, made from 6 photos and 40 clips for $0.64 in all.

A 30 second cut from 40 clips of 3 s at 480p costs about $0.60. You can try the whole edit for free first with `--preview`.

## Copy for AI

```text
Build a beat-synced music video maker in this project, using tbc/mischief-1 on OpenRouter.
Use https://github.com/ZakKrevitt/mischief-beat-cutter as the reference implementation,
especially src/beat_cutter/mischief.py (copy it in as-is), src/beat_cutter/beats.py,
src/beat_cutter/render.py and AGENTS.md (the API facts and limits).
mischief is image to video only: every clip needs a start image (first frame) AND a
motion prompt. It is 16:9 only and returns 3 or 5 second clips at 480p (832x480) or
720p (1280x720), 16 fps, with no audio. The API is async: POST /api/v1/videos, poll the
polling_url until status is completed, then download /api/v1/videos/{id}/content?index=0.
Read the key from OPENROUTER_API_KEY in .env and never hardcode it.
Steps: detect the track's beats first (librosa, tracking onsets below 250 Hz so the kick
sets the grid), pick a window of whole bars, plan N clips across the photos with varied
motion prompts, make them with at most 3 in flight, then cut them with ffmpeg so every
cut lands on a beat: round each cut time to the output frame grid and trim each segment
to an exact frame count, so the edit never drifts. Mux the track's window underneath.
Show the cost and wall time of every run. Estimate the batch first, ask above $5, stop
hard at $20. Never retry a submit automatically: each submit is a paid generation.
Cache finished clips by a hash of photo, prompt and settings so a rerun never pays twice.
```

## Quickstart

You need Python 3.10 or newer and ffmpeg (`brew install ffmpeg` or `apt install ffmpeg`).

```bash
git clone https://github.com/ZakKrevitt/mischief-beat-cutter && cd mischief-beat-cutter
python -m venv .venv && source .venv/bin/activate
pip install -e .
git config core.hooksPath .githooks   # turns on the pre-push key check
cp .env.example .env                  # then paste your key from openrouter.ai/settings/keys
```

Put your photos in `samples/photos/` and a track in `samples/`, then:

```bash
beat-cutter run --preview     # free: the whole cut, with local zoom-and-pan stand-ins
beat-cutter run --dry-run     # free: every clip it would make, and the cost
beat-cutter run               # paid: makes the mischief clips and cuts media/cut.mp4
```

`uv` works too: `uv run beat-cutter run --preview`.

## What it does

1. Analyses the track (free). It tracks the kick drum, works out the BPM, guesses where each bar starts, and picks the loudest stretch of whole bars that fits `--length`. A track with no beat fails here, before anything is spent.
2. Plans the clips. `--clips 40` spreads 40 clips across your photos and gives each photo a different run of motions from `prompts/motions.txt`.
3. Makes the clips, three at a time, with a spend check before the first submit. Each finished clip is saved under a hash of its photo, prompt and settings, so running again never pays for the same clip twice. If a run is interrupted after a submit, the next run picks the job up again instead of paying for a new one.
4. Cuts on the beat. It cuts every 2 beats (`--cut-every`), and every beat on the loudest bars, so the edit speeds up where the track hits hardest (`--steady` turns that off). The same photo never shows twice in a row, and every clip is used once before any repeats. Each cut time is rounded to the 30 fps output grid and each segment is trimmed to an exact frame count, so the picture stays on the beat to the end.
5. Writes `media/cut.mp4` with the track underneath, `media/cut.gif` (the first 8 s, for a README), and `media/cut.json` (which photo, prompt and clip is in every segment).

Options worth knowing:

```bash
beat-cutter analyze samples/track.mp3                # BPM, beat count and the window it would cut
beat-cutter run --length 20 --start 45               # a 20 s cut starting near 0:45
beat-cutter run --bpm 140                            # tempo hint if detection locks to half or double
beat-cutter run --clips 24 --duration 5 --resolution 720p
```

## No photos or no track?

Two optional helpers make them on OpenRouter with the same key. Both are paid, and both log to `media/runs.jsonl`.

```bash
beat-cutter stills --dry-run                         # shows each full prompt and the cost first
beat-cutter stills                                   # 6 stills from prompts/stills.txt, about $0.14 each
beat-cutter music --prompt-file prompts/music.txt    # a 30 s track with Lyria 3, $0.04
beat-cutter music --size pro --prompt "..."          # a full-length song, $0.08
```

`stills` uses `google/gemini-3-pro-image` with the style in `prompts/style.txt`. Pass `--refs <folder>` to send style reference images along with each prompt, and keep that folder outside the repo if the images are not yours.

`music` uses Google's Lyria 3 on OpenRouter. Name the tempo and ask for the kick from the first bar, so the beat tracker gets a clean grid. If the audio arrives without a header, it is wrapped as 48 kHz stereo WAV and its length is checked; if the length is wrong, the command stops, keeps the raw audio, and tells you how to convert it, so you never pay twice.

## The demo run

| | |
| --- | --- |
| Track | `samples/track.mp3`, a 30.8 s Lyria 3 clip from `prompts/music.txt`, detected at 129 BPM, $0.04, 9 s |
| Photos | 6 black-and-white stills in `samples/photos/` |
| Clips | 40 clips of 3 s at 480p, $0.015 each, $0.60 in all, 13 to 30 s each with 3 in flight |
| Cut | `media/cut.mp4`: 29.7 s, 40 segments, every clip used once |
| Log | `media/runs.jsonl` has the cost and wall time of every call |

All 40 clips came back and all 40 are in the cut. The barn dance, the drum, the goats and the turbine move best. The crowd at the bonfire reads as human figures more than robots, and the sparking face is darker than the rest of the set.

## What it costs

| Step | Model | Cost |
| --- | --- | --- |
| One clip, 3 s at 480p | tbc/mischief-1 | $0.015 |
| One clip, 5 s at 720p | tbc/mischief-1 | $0.05 |
| A cut from 40 clips, 3 s at 480p | tbc/mischief-1 | $0.60 |
| A 30 s track | google/lyria-3-clip-preview | $0.04 |
| One still | google/gemini-3-pro-image | about $0.14 |

Every run prints what it spent and how long it took. Above $5 it asks before starting, and it never goes past $20 in one run (`--max-usd` can lower that, not raise it). If a submit fails without a clear answer, such as a timeout, the clip is counted as paid and is not submitted again until you check your [OpenRouter activity](https://openrouter.ai/activity) and delete its `.unknown` file in `media/clips/`.

## When not to use it

mischief makes fast, cheap drafts: 3 or 5 seconds, 16:9, up to 720p, no audio. That suits a cut made of many short shots. It does not do portrait output (crop the finished cut instead), text to video, or long continuous shots. For a final take of any single shot, use [Seedance](https://openrouter.ai/bytedance/seedance-2.0) on OpenRouter with the same start frame and prompt.

## Layout

```text
src/beat_cutter/mischief.py   the mischief client: submit, poll, download, cost, budget, concurrency
src/beat_cutter/beats.py      beat tracking, tempo folding, the cut window
src/beat_cutter/plan.py       which clips to make, and which clip goes on which beat
src/beat_cutter/render.py     ffmpeg: stills, free preview clips, the cut, the GIF
src/beat_cutter/music.py      Lyria 3 tracks
src/beat_cutter/stills.py     start images from an image model
src/beat_cutter/cli.py        the beat-cutter command
prompts/                      motion, music, style and scene prompts
samples/                      the demo's photos and track
media/                        the demo's cut, GIF and cost log
tests/                        offline tests: a fake OpenRouter on localhost, synthetic techno
AGENTS.md                     API facts and rules for coding agents
PROMPT.md                     the Copy for AI prompt
```

## Keys

The key lives only in `.env`, which git ignores. With `git config core.hooksPath .githooks`, a pre-push hook refuses to push anything that looks like a key, in the files or in history. Run it by hand with `bash scripts/check-keys.sh`.

## Tests

```bash
pip install -e '.[dev]' && pytest
```

The tests run offline and cost nothing. They run the client against a fake OpenRouter on localhost, check beat detection on synthetic techno at 124, 128 and 140 BPM, and run the whole pipeline end to end in preview mode.

## License

MIT
