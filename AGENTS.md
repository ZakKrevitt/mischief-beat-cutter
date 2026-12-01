# AGENTS.md

Notes for coding agents working in this repo or copying parts of it into another project.

## What this repo is

A command-line tool: a track and a folder of photos in, a music video cut to the beat out. It is one of the mischief starter kits, and the only one in Python (librosa does the beat tracking). The shape follows [mischief-template](https://github.com/ZakKrevitt/mischief-template).

- `src/beat_cutter/mischief.py` is a straight Python port of the template's `src/mischief.ts`. Keep the two in step: if the client needs a change, make it in the template first, then port it.
- Everything else is the kit: `beats.py`, `plan.py`, `render.py`, `music.py`, `stills.py`, `cli.py`.

## The model

| Fact | Value | Source |
| --- | --- | --- |
| Model id | `tbc/mischief-1` | `GET /api/v1/videos/models` |
| Input | One `first_frame` image and a text prompt, both required | template probe: no prompt returns 400 |
| Aspect ratio | 16:9 only; other shapes are centre-cropped | template probe |
| Resolution | `480p` is 832x480, `720p` is 1280x720 | template probe |
| Frame rate | 16 fps | template probe |
| Duration | 3 or 5 s, which come back as 3.06 s or 5.06 s of video | template probe |
| Defaults | 3 s at 480p | template probe |
| Audio | None | models API |
| Seed | Accepted, not deterministic | template probe |
| Price | 0.5 cents per output second at 480p, 1 cent at 720p | models API `pricing_skus` |
| Wall time | 16 to 27 s per clip | template probe |
| Cost report | `usage.cost` on the completed job | template probe |
| Download links | Expire 24 h after the job finishes | template probe |
| Bad parameters | 400 at submit, no charge | template probe |

The API flow:

```text
POST /api/v1/videos                         -> { id, polling_url, status: "pending" }
GET  <polling_url>   (repeat every ~5 s)    -> pending -> in_progress -> completed
GET  /api/v1/videos/{id}/content?index=0    -> MP4 bytes
```

## The other models this kit can call

| Use | Model | Endpoint | Price | Notes |
| --- | --- | --- | --- | --- |
| Music | `google/lyria-3-clip-preview` | `/api/v1/chat/completions` | $0.04 per 30 s clip | `modalities: ["text", "audio"]`, `stream: true`; base64 audio arrives in `choices[0].delta.audio.data` |
| Music | `google/lyria-3-pro-preview` | same | $0.08 per song | full length |
| Stills | `google/gemini-3-pro-image` | `/api/v1/chat/completions` | about $0.14 | `modalities: ["image", "text"]`, `image_config.aspect_ratio: "16:9"`; image in `choices[0].message.images[0].image_url.url` |

OpenRouter's model list shows both Lyria prices as 0. The real prices are only in the model descriptions. OpenRouter's audio docs say streamed audio is pcm16 only, so `music` asks for `audio: {"format": "pcm16"}` by default (`--audio-format none` leaves it out). Chunks are base64-decoded one by one when each is a whole number of quanta, because chunks padded one by one would silently corrupt if joined first. Containers are named from their magic bytes (MP3, WAV, FLAC, Ogg, M4A). Headerless PCM16 is wrapped as WAV at `--pcm-rate` and `--pcm-channels` (default 48 kHz stereo, from Lyria's description). The length is then checked: a clip must come out between 20 and 40 s, or the command fails, saves the raw `.pcm`, and lists the length under other common readings, so a wrong guess can never become a half- or double-speed track with the wrong BPM.

Confirmed by the first paid run (2026-12-01, `beat-cutter music --prompt-file prompts/music.txt` with the defaults):

- [x] Lyria accepted `audio: {"format": "pcm16"}` without a voice and returned an MP3 anyway (44.1 kHz stereo, about 194 kbps), so the headerless PCM path was not needed. The PCM length check stays as a guard.
- [x] `usage.cost` arrived in the stream: $0.04, matching the description price.
- [x] The clip is 30.8 s, and the prompt's 130 BPM came out as 129.2 BPM detected, close enough for the cutter.
- [x] One call, 8.7 s wall time, no retry needed.

## How the cut works

1. `beats.analyze` tracks onsets below 250 Hz (the kick). On the full spectrum, off-beat hi-hats can pull the grid half a beat late; the tests cover this. BPM comes from a straight-line fit through the beat times, which is more precise than the tracker's frame-quantised tempo. The result is folded into 90 to 180 BPM.
2. `beats.choose_window` takes whole bars from the guessed downbeat, and picks the loudest stretch (RMS at each beat) unless `--start` is given.
3. `plan.cut_lengths` cuts every `cut_every` beats, and every beat on bars in the loudest quarter.
4. `plan.plan_cut` uses each clip once before any repeats, never puts the same photo twice in a row, and starts each segment 0.4 s into its clip, where the motion is under way.
5. `render.render_cut` rounds every cut time to the 30 fps output grid and trims each segment to an exact frame count, then joins them with the concat demuxer and muxes the track's window underneath. Total frames equal `round(window length * 30)`, so nothing drifts.

## Rules for code that calls mischief

- Every submit is a paid generation. Never retry a submit automatically. Retry only polls and downloads, and only on 429, 5xx or a network error.
- Analyse the track before spending anything, so a bad input fails for free.
- At most 3 clips in flight (`--concurrency` accepts 1 to 3).
- The run's bill adds each finished clip's reported cost (the price table when none is reported), plus the estimate for a clip that may have been charged without finishing. Clips resumed from an earlier run are not added again.
- A clip's file name is a hash of its photo bytes, prompt, duration, resolution and take number. A finished file is never regenerated. The job is written to `<key>.job.json` right after submit, so an interrupted run resumes polling instead of paying again. A submit that fails with a 4xx is free. Any other failure (timeout, dropped connection, 5xx) may have started a paid job, so it is counted and `<key>.unknown` blocks a resubmit until the user deletes it. A poll error of any kind other than a terminal job status (failed, cancelled, expired), including a 404, keeps `<key>.job.json`, so the next run polls that job again instead of paying for a new one. After a job completes, the finished job (with `expires_at`) replaces the file. Only a download of a completed job that has passed `expires_at`, or that returns 410, counts as expired (a 404 alone can be brief, so it keeps the file and the next run downloads the same job): the clip was billed, so it stays on the bill, and the file is dropped so the next run makes it again. A download outage that outlasts the retries also keeps the file. A 401, 402 or 403 stops the rest of the batch: every other clip would fail the same way.
- Show cost and wall time for every run; log every paid call to `media/runs.jsonl`, failed ones too, with `status: "failed"` and `possibly_billed` (false only for a clear 4xx refusal or a clip job that ended failed, cancelled or expired). An error raised before anything is sent (no key, empty prompt) is marked with `music.not_sent` and gets no line: it cost nothing. A clip checks for the key itself, because `submit()` would otherwise fail without a status and the clip would be blocked as possibly billed.
- A Lyria reply with no audio raises `NoAudioError` with the reported cost, the text and the keys of each stream event. It is logged as possibly billed and not retried automatically: running the command again is the retry. Seen in mischief-track-visualizer on 2026-12-01, where Lyria sent only the text `<instrumental>`.
- The key comes from `OPENROUTER_API_KEY` in `.env`. The clients only send it to openrouter.ai.

## Extending

- More motions: add lines to `prompts/motions.txt`. Describe the camera move and what moves, not what the photo already shows.
- Different pacing: change `cut_lengths` in `plan.py`. It only sees beat times and loudness, so it is easy to test (see `tests/test_plan.py`).
- Vertical output: make the 16:9 cut, then crop it with ffmpeg. mischief cannot output portrait.
- Tests stay offline: `tests/test_mischief.py` has a fake OpenRouter on localhost, and `tests/conftest.py` makes synthetic techno.

## What broke or surprised

- First paid run: 40 of 40 mischief clips succeeded, $0.015 each as reported by `usage.cost`, 12.8 to 29.5 s each with 3 in flight. Every clip was used exactly once in the 40-segment cut.

- librosa's beat tracker on the full spectrum locked onto the off-beat hi-hats of a four-on-the-floor loop, half a beat late. Tracking only the low band fixed it.
- The tracker's own tempo is rounded to its analysis frames (143.6 for a 140 BPM loop). A line fit through the beat times gives the right number.
- The independent review found that two byte-identical photos produced duplicate clip keys, which two threads could submit at once, and that stills cached by file stem could send the wrong image. Takes are now counted by photo content, and stills are named by content hash.
- The PR review found that a 404 while polling was treated as an expired download, which would have paid again for accepted jobs, and that a bad key still fired every submit. Both are fixed and tested.
- ffmpeg's `-shortest` dropped the last frames of the cut, because the AAC audio ends a few milliseconds early. The video sets the length instead.
