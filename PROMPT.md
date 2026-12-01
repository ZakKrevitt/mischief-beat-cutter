# Copy for AI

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
