"""Day-1 smoke test: verifies every external dependency with real credentials.

    python scripts/smoke_test.py                 # all checks
    python scripts/smoke_test.py --tts-languages # also render en / hi / auto samples on `rhea`
    python scripts/smoke_test.py --only gemini jev

Checks: LiveKit (token + RoomService), Sarvam STT (round-trips a TTS sample), Smallest
`lightning_v3.1_pro` + `rhea` (TTFB, en/hi), Gemini (TTFT, thoughts never surfaced), Jev
(noul + choice). Writes WAV samples to data/smoke/ so you can listen to the voice.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import sys
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import aiohttp  # noqa: E402

from core.config import DATA_DIR, settings  # noqa: E402

OUT_DIR = DATA_DIR / "smoke"
RESULTS: list[tuple[str, bool, str]] = []

EN_SAMPLE = "Hello, this is Rhea calling from Lumen Finance. Your EMI of twelve thousand five hundred rupees is due on the fifth of December."
HI_SAMPLE = "नमस्ते, मैं ल्यूमेन फाइनेंस से रिया बोल रही हूँ। आपकी बारह हज़ार पाँच सौ रुपये की EMI पाँच दिसंबर को ड्यू है।"


def record(name: str, ok: bool, detail: str) -> None:
    RESULTS.append((name, ok, detail))
    print(f"  {'PASS' if ok else 'FAIL'}  {name:<28} {detail}")


def write_wav(path: Path, pcm: bytes, sample_rate: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm)


# ── Smallest TTS ─────────────────────────────────────────────────────────────
async def smallest_tts(text: str, language: str) -> tuple[bytes, float]:
    """Stream synthesis through the LiveKit plugin; returns (pcm, ttfb_ms)."""
    from livekit.plugins import smallestai

    async with aiohttp.ClientSession() as http:
        tts = smallestai.TTS(
            api_key=settings.smallest_api_key,
            model=settings.tts_model,
            voice_id=settings.tts_voice_id,
            language=language,
            sample_rate=settings.tts_sample_rate,
            max_buffer_delay_ms=settings.tts_max_buffer_delay_ms,
            use_continuations=settings.tts_use_continuations,
            max_buffer_flush_ms=0,
            http_session=http,
        )
        t0 = time.perf_counter()
        ttfb = None
        pcm = bytearray()
        stream = tts.stream()
        stream.push_text(text)
        stream.end_input()
        async for ev in stream:
            if ttfb is None:
                ttfb = (time.perf_counter() - t0) * 1000
            pcm.extend(ev.frame.data.tobytes())
        await stream.aclose()
        await tts.aclose()
    return bytes(pcm), ttfb or -1


async def check_smallest(tts_languages: bool) -> bytes | None:
    if settings.tts_model == "lightning_v3.1":
        record("smallest.model", False, "lightning_v3.1 is retired Nov 30 2026 — use lightning_v3.1_pro")
        return None
    if not settings.smallest_api_key:
        record("smallest.tts", False, "SMALLEST_API_KEY missing")
        return None
    en_pcm = None
    combos = [("en", EN_SAMPLE), ("hi", HI_SAMPLE)]
    if tts_languages:
        combos += [("auto", EN_SAMPLE), ("auto", HI_SAMPLE)]
    for lang, text in combos:
        try:
            pcm, ttfb = await smallest_tts(text, lang)
            secs = len(pcm) / 2 / settings.tts_sample_rate
            tag = "en" if text == EN_SAMPLE else "hi"
            path = OUT_DIR / f"rhea_{settings.tts_model}_{lang}_{tag}.wav"
            write_wav(path, pcm, settings.tts_sample_rate)
            record(f"smallest.{lang}({tag})", secs > 1.0, f"ttfb={ttfb:.0f}ms audio={secs:.1f}s -> {path.name}")
            if lang == "en" and tag == "en":
                en_pcm = pcm
        except Exception as e:
            record(f"smallest.{lang}", False, f"{type(e).__name__}: {e}")
    return en_pcm


# ── Sarvam STT ───────────────────────────────────────────────────────────────
async def check_sarvam(sample_pcm: bytes | None) -> None:
    if not settings.sarvam_api_key:
        record("sarvam.stt", False, "SARVAM_API_KEY missing")
        return
    if not sample_pcm:
        record("sarvam.stt", False, "skipped: needs a TTS sample to transcribe")
        return
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(settings.tts_sample_rate)
        w.writeframes(sample_pcm)
    form = aiohttp.FormData()
    form.add_field("file", buf.getvalue(), filename="sample.wav", content_type="audio/wav")
    form.add_field("model", settings.stt_model)
    form.add_field("language_code", settings.stt_language)
    form.add_field("mode", "transcribe")
    t0 = time.perf_counter()
    try:
        async with aiohttp.ClientSession() as http:
            async with http.post(
                "https://api.sarvam.ai/speech-to-text",
                headers={"api-subscription-key": settings.sarvam_api_key},
                data=form,
                timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
                body = await resp.text()
        ms = (time.perf_counter() - t0) * 1000
        if resp.status >= 400:
            record("sarvam.stt", False, f"HTTP {resp.status}: {body[:200]}")
            return
        data = json.loads(body)
        text = data.get("transcript", "")
        ok = "lumen" in text.lower() or "emi" in text.lower() or "rhea" in text.lower()
        record("sarvam.stt", ok, f"{ms:.0f}ms lang={data.get('language_code')} '{text[:70]}'")
    except Exception as e:
        record("sarvam.stt", False, f"{type(e).__name__}: {e}")


# ── Gemini ───────────────────────────────────────────────────────────────────
async def check_gemini() -> None:
    if not settings.google_api_key:
        record("gemini", False, "GOOGLE_API_KEY missing")
        return
    from livekit.agents import llm

    from core.llm_factory import build_llm

    model = build_llm()
    ctx = llm.ChatContext()
    ctx.add_message(role="system", content="Reply with one short sentence. Start with <LANG:en-IN>.")
    ctx.add_message(role="user", content="Say hello to Rajesh from Lumen Finance.")
    for attempt in range(2):  # 2nd call shows warm-connection TTFT
        t0 = time.perf_counter()
        ttft, text = None, ""
        try:
            async with model.chat(chat_ctx=ctx) as stream:
                async for chunk in stream:
                    if chunk.delta and chunk.delta.content:
                        if ttft is None:
                            ttft = (time.perf_counter() - t0) * 1000
                        text += chunk.delta.content
            ok = text.strip().startswith("<LANG:") and "thought" not in text.lower()
            record(f"gemini.{settings.llm_model}#{attempt + 1}", ok, f"ttft={ttft or -1:.0f}ms '{text.strip()[:60]}'")
        except Exception as e:
            record("gemini", False, f"{type(e).__name__}: {e}")
            return


# ── Jev ──────────────────────────────────────────────────────────────────────
async def check_jev() -> None:
    from core.jev_client import JevClient, JevUnavailable

    jev = JevClient()
    if not jev.enabled:
        record("jev", False, "JEV_API_KEY missing")
        return
    try:
        d = await jev.verify_dob("1988-05-14", "fourteenth may eighty eight", "it's the fourteenth of May, eighty-eight")
        record("jev.noul(dob)", d.p_yes > 0.5, f"P(yes)={d.p_yes:.2f} {d.latency_ms:.0f}ms")
        d2 = await jev.verify_dob("1988-05-14", "fifteenth june ninety", "fifteenth of june nineteen ninety")
        record("jev.noul(dob mismatch)", d2.p_yes < 0.5, f"P(yes)={d2.p_yes:.2f} {d2.latency_ms:.0f}ms")
        from core.outcome_builder import OUTCOME_CRITERIA

        c = await jev.classify_outcome(
            "Agent: Your EMI is due on the fifth.\nBorrower: I lost my job last month, I can't pay right now.",
            {"verified": True, "escalate_to_human": True},
            OUTCOME_CRITERIA,
        )
        record("jev.choice(outcome)", c.choice == "financial_hardship", f"{c.choice} conf={c.confidence:.2f} {c.latency_ms:.0f}ms")
    except JevUnavailable as e:
        record("jev", False, str(e)[:200])
    finally:
        await jev.aclose()


# ── LiveKit ──────────────────────────────────────────────────────────────────
async def check_livekit() -> None:
    if not (settings.livekit_url and settings.livekit_api_key and settings.livekit_api_secret):
        record("livekit", False, "LIVEKIT_URL / LIVEKIT_API_KEY / LIVEKIT_API_SECRET missing")
        return
    from livekit import api

    try:
        token = (
            api.AccessToken(settings.livekit_api_key, settings.livekit_api_secret)
            .with_identity("smoke")
            .with_grants(api.VideoGrants(room_join=True, room="smoke-test"))
            .to_jwt()
        )
        t0 = time.perf_counter()
        async with api.LiveKitAPI(settings.livekit_url, settings.livekit_api_key, settings.livekit_api_secret) as lk:
            rooms = await lk.room.list_rooms(api.ListRoomsRequest())
        record("livekit", bool(token), f"RoomService OK ({len(rooms.rooms)} rooms) {(time.perf_counter() - t0) * 1000:.0f}ms")
    except Exception as e:
        record("livekit", False, f"{type(e).__name__}: {e}")


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tts-languages", action="store_true", help="also compare language='auto' on rhea")
    parser.add_argument("--only", nargs="*", default=None, help="subset: livekit smallest sarvam gemini jev")
    args = parser.parse_args()
    only = set(args.only or ["livekit", "smallest", "sarvam", "gemini", "jev"])
    print(f"Smoke test — TTS {settings.tts_model}/{settings.tts_voice_id}, LLM {settings.llm_model}, STT {settings.stt_model}\n")
    sample = None
    if "livekit" in only:
        await check_livekit()
    if "smallest" in only or "sarvam" in only:
        sample = await check_smallest(args.tts_languages)
    if "sarvam" in only:
        await check_sarvam(sample)
    if "gemini" in only:
        await check_gemini()
    if "jev" in only:
        await check_jev()
    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed.")
    if (OUT_DIR).exists():
        print(f"Listen to the voice samples in {OUT_DIR}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
