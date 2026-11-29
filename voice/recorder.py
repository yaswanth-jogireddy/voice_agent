"""Call recording export.

LiveKit's RecorderIO (on for every session) already writes one stereo OGG/Opus file per
call on a single absolute timeline — caller audio on the left channel where it
arrived, Rhea's audio on the right where it actually played. Its start time is
`recording_started_at` (wall clock), which is what trace turn offsets are measured from.

After the call this module flushes that recorder and converts the file to
data/recordings/{call_id}.wav (16 kHz, 16-bit, stereo) for the Traces audio player.
No extra cloud cost: nothing leaves the machine.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Optional

import av

logger = logging.getLogger("lumen.recorder")

SAMPLE_RATE = 16000


def recorder_of(session: Any) -> Any:
    return getattr(session, "_recorder_io", None)


def recording_started_at(session: Any) -> Optional[float]:
    rec = recorder_of(session)
    return getattr(rec, "recording_started_at", None) if rec is not None else None


def ogg_to_wav(src: Path, dst: Path, rate: int = SAMPLE_RATE) -> float:
    """Decode any audio file and write 16-bit PCM WAV (stereo kept). Returns seconds."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".tmp.wav")
    samples = 0
    with av.open(str(src)) as inp:
        in_stream = inp.streams.audio[0]
        layout = "stereo" if (in_stream.codec_context.channels or 1) >= 2 else "mono"
        resampler = av.AudioResampler(format="s16", layout=layout, rate=rate)
        with av.open(str(tmp), "w", format="wav") as out:
            stream = out.add_stream("pcm_s16le", rate=rate)
            stream.layout = layout  # type: ignore[attr-defined]
            for frame in inp.decode(in_stream):
                for f in resampler.resample(frame):
                    samples += f.samples
                    for packet in stream.encode(f):
                        out.mux(packet)
            for f in resampler.resample(None):
                samples += f.samples
                for packet in stream.encode(f):
                    out.mux(packet)
            for packet in stream.encode(None):
                out.mux(packet)
    tmp.replace(dst)
    return round(samples / rate, 2)


async def export_call_recording(session: Any, dst: Path, timeout: float = 15.0) -> Optional[float]:
    """Flush the session recorder and convert its OGG to `dst`. Returns duration (s) or None."""
    rec = recorder_of(session)
    if rec is None or not getattr(rec, "recording", False) and getattr(rec, "output_path", None) is None:
        return None
    try:
        await asyncio.wait_for(rec.aclose(), timeout=timeout)  # writes the tail + closes the file
    except Exception:
        logger.exception("recorder close failed (exporting what was written)")
    src = getattr(rec, "output_path", None)
    if src is None or not Path(src).exists() or Path(src).stat().st_size == 0:
        logger.warning("no session recording found at %s", src)
        return None
    try:
        return await asyncio.to_thread(ogg_to_wav, Path(src), dst)
    except Exception:
        logger.exception("failed to convert %s to wav", src)
        return None
