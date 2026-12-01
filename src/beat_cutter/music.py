"""Make a backing track with Google's Lyria 3 on OpenRouter.

Lyria is a chat model with audio output, so it goes through /api/v1/chat/completions
with modalities ["text", "audio"]. OpenRouter streams audio output as server-sent
events; each chunk can carry base64 audio in choices[0].delta.audio.data. This module
collects those chunks, works out the container from the bytes, and saves the file.

  google/lyria-3-clip-preview   a 30 second clip, $0.04
  google/lyria-3-pro-preview    a full-length song, $0.08

The models list reports both prices as 0; the real prices are in the model
descriptions. Each call is paid and is never retried automatically.
"""

from __future__ import annotations

import base64
import io
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import wave
from dataclasses import dataclass

from .mischief import OPENROUTER_BASE_URL, USER_AGENT, MischiefError

MUSIC_MODELS = {
    "clip": "google/lyria-3-clip-preview",
    "pro": "google/lyria-3-pro-preview",
}
MUSIC_PRICE_USD = {"clip": 0.04, "pro": 0.08}


@dataclass
class Track:
    audio: bytes
    ext: str  # mp3, wav, flac, ogg or m4a
    text: str  # any text the model sent alongside the audio (Lyria may describe the track)
    cost_usd: float | None
    estimated_cost_usd: float
    wall_time_s: float
    model: str


def generate_track(prompt: str, size: str = "clip", seed: int | None = None, api_key: str | None = None,
                   base_url: str = OPENROUTER_BASE_URL) -> Track:
    if size not in MUSIC_MODELS:
        raise MischiefError(f"size must be one of {', '.join(MUSIC_MODELS)}, got {size}.")
    if not prompt.strip():
        raise MischiefError("A music prompt is required.")
    key = api_key or os.environ.get("OPENROUTER_API_KEY")
    if not key:
        raise MischiefError("OPENROUTER_API_KEY is not set. Copy .env.example to .env and add your key.")
    body: dict = {
        "model": MUSIC_MODELS[size],
        "messages": [{"role": "user", "content": prompt}],
        "modalities": ["text", "audio"],
        "stream": True,
        "usage": {"include": True},
    }
    if seed is not None:
        body["seed"] = seed
    req = urllib.request.Request(
        urllib.parse.urljoin(base_url, "/api/v1/chat/completions"),
        data=json.dumps(body).encode(),
        method="POST",
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
            "X-Title": USER_AGENT,
        },
    )
    started = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=600) as res:
            chunks, text, cost = parse_stream(res)
    except urllib.error.HTTPError as err:
        raw = err.read().decode(errors="replace")
        raise MischiefError(f"OpenRouter {err.code} on music request: {raw[:500]}", status=err.code, body=raw) from None
    if not chunks:
        raise MischiefError(f"The music model returned no audio. Text it sent: {text[:300] or '(none)'}")
    audio, ext = to_audio_file(base64.b64decode("".join(chunks)))
    return Track(audio=audio, ext=ext, text=text, cost_usd=cost, estimated_cost_usd=MUSIC_PRICE_USD[size],
                 wall_time_s=time.monotonic() - started, model=MUSIC_MODELS[size])


def parse_stream(lines) -> tuple[list[str], str, float | None]:
    """Reads an SSE response. Returns base64 audio chunks, the text, and usage.cost if sent.

    Also accepts a plain (non-streamed) JSON body, in case a provider ignores stream.
    """
    chunks: list[str] = []
    text: list[str] = []
    cost: float | None = None
    raw_lines = list(lines)
    if raw_lines and _decode(raw_lines[0]).lstrip().startswith("{"):
        payloads = [json.loads(b"".join(raw_lines))]
    else:
        payloads = []
        for raw in raw_lines:
            line = _decode(raw).strip()
            if not line.startswith("data:"):
                continue  # comments such as ": OPENROUTER PROCESSING"
            data = line[5:].strip()
            if data == "[DONE]":
                break
            payloads.append(json.loads(data))
    for payload in payloads:
        if "error" in payload:
            raise MischiefError(f"Music generation failed: {payload['error'].get('message', payload['error'])}")
        for choice in payload.get("choices") or []:
            part = choice.get("delta") or choice.get("message") or {}
            audio = part.get("audio")
            if isinstance(audio, dict) and audio.get("data"):
                chunks.append(audio["data"])
            elif isinstance(audio, str):
                chunks.append(audio)
            if isinstance(part.get("content"), str):
                text.append(part["content"])
        usage = payload.get("usage") or {}
        if isinstance(usage.get("cost"), (int, float)):
            cost = float(usage["cost"])
    return chunks, "".join(text).strip(), cost


def to_audio_file(data: bytes, sample_rate: int = 48_000, channels: int = 2) -> tuple[bytes, str]:
    """Names the container from its magic bytes. Headerless PCM16 is wrapped as WAV
    (Lyria makes 48 kHz stereo)."""
    if data[:3] == b"ID3" or (len(data) > 1 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0):
        return data, "mp3"
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return data, "wav"
    if data[:4] == b"fLaC":
        return data, "flac"
    if data[:4] == b"OggS":
        return data, "ogg"
    if data[4:8] == b"ftyp":
        return data, "m4a"
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(data)
    return buf.getvalue(), "wav"


def _decode(raw: bytes | str) -> str:
    return raw.decode(errors="replace") if isinstance(raw, bytes) else raw
