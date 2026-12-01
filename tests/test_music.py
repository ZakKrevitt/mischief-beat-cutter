"""The Lyria client's stream parsing and file naming, offline."""

from __future__ import annotations

import base64
import json
import wave
import io

import pytest

from beat_cutter.mischief import MischiefError
from beat_cutter.music import parse_stream, to_audio_file

MP3 = b"ID3\x04\x00" + b"\x00" * 64


def sse(*payloads):
    lines = [b": OPENROUTER PROCESSING\n"]
    for p in payloads:
        lines.append(f"data: {json.dumps(p)}\n".encode())
        lines.append(b"\n")
    lines.append(b"data: [DONE]\n")
    return lines


def test_stream_audio_chunks_are_joined_and_cost_read():
    b64 = base64.b64encode(MP3).decode()
    lines = sse(
        {"choices": [{"delta": {"content": "A dark 130 BPM track."}}]},
        {"choices": [{"delta": {"audio": {"data": b64[:20]}}}]},
        {"choices": [{"delta": {"audio": {"data": b64[20:]}}}]},
        {"choices": [], "usage": {"cost": 0.04}},
    )
    chunks, text, cost = parse_stream(lines)
    assert base64.b64decode("".join(chunks)) == MP3
    assert text == "A dark 130 BPM track."
    assert cost == 0.04


def test_non_streamed_body_is_accepted():
    body = json.dumps({"choices": [{"message": {"content": "", "audio": {"data": base64.b64encode(MP3).decode()}}}],
                       "usage": {"cost": 0.08}}).encode()
    chunks, _, cost = parse_stream([body])
    assert base64.b64decode("".join(chunks)) == MP3 and cost == 0.08


def test_error_in_stream_raises():
    with pytest.raises(MischiefError, match="quota"):
        parse_stream(sse({"error": {"message": "quota exceeded"}}))


def test_containers_are_named_from_bytes():
    assert to_audio_file(MP3)[1] == "mp3"
    assert to_audio_file(b"RIFF\x00\x00\x00\x00WAVEfmt ")[1] == "wav"
    assert to_audio_file(b"fLaC\x00")[1] == "flac"
    assert to_audio_file(b"OggS\x00")[1] == "ogg"


def test_raw_pcm_is_wrapped_as_48k_stereo_wav():
    data, ext = to_audio_file(b"\x01\x00" * 4800)
    assert ext == "wav"
    with wave.open(io.BytesIO(data)) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (48000, 2, 2)
