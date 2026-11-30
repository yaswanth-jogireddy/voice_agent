"""Component latency benchmark with real credentials.

    python scripts/latency_bench.py llm      # Gemini TTFT / time-to-tool-call with the real prompts + tools
    python scripts/latency_bench.py tts      # Smallest warm TTFB (en / hi)
    python scripts/latency_bench.py stt      # Sarvam streaming: end of speech -> final transcript
    python scripts/latency_bench.py all

Prints median / p90 per configuration and appends raw samples to data/latency_bench.json.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import aiohttp  # noqa: E402
from livekit import rtc  # noqa: E402
from livekit.agents import llm as lk_llm  # noqa: E402

from core.config import DATA_DIR, settings  # noqa: E402
from core.models import Borrower, CallState  # noqa: E402
from core.prompt_engine import render_auth, render_loan  # noqa: E402
from core.prompts import static_phrases as phrases  # noqa: E402
from core.storage import get_borrower  # noqa: E402

RESULTS: dict[str, Any] = {}


def stats(xs: list[float]) -> str:
    if not xs:
        return "n=0"
    s = sorted(xs)
    p90 = s[max(0, int(round(0.9 * (len(s) - 1))))]
    return f"median {statistics.median(s):6.0f} ms | p90 {p90:6.0f} ms | min {s[0]:5.0f} | n={len(s)}"


def borrower() -> Borrower:
    b = get_borrower("LUM-1001")
    assert b is not None
    return b


def auth_ctx(user_text: str) -> lk_llm.ChatContext:
    st = CallState(call_id="bench", borrower=borrower())
    ctx = lk_llm.ChatContext()
    ctx.add_message(role="system", content=render_auth(st))
    ctx.add_message(role="assistant", content="<LANG:en-IN>" + phrases.opening_greeting(st.borrower, "en-IN"))
    ctx.add_message(role="user", content=user_text)
    return ctx


def loan_ctx(user_text: str) -> lk_llm.ChatContext:
    st = CallState(call_id="bench", borrower=borrower(), verified=True, context_phase="LOAN")
    ctx = lk_llm.ChatContext()
    ctx.add_message(role="system", content=render_loan(st))
    ctx.add_message(role="assistant", content="<LANG:en-IN>" + phrases.opening_greeting(st.borrower, "en-IN"))
    ctx.add_message(role="user", content="Yes, speaking.")
    ctx.add_message(role="assistant", content="<LANG:en-IN>Thank you. Could you please confirm your date of birth for a quick security check?")
    ctx.add_message(role="user", content="Fourteenth May 1988.")
    ctx.add_message(role="assistant", content="<LANG:en-IN>" + phrases.verified_intro(st.borrower, "en-IN"))
    ctx.add_message(role="user", content=user_text)
    return ctx


# ── LLM ──────────────────────────────────────────────────────────────────────
async def one_llm(model: lk_llm.LLM, ctx: lk_llm.ChatContext, tools: list) -> tuple[float, str, str]:
    t0 = time.perf_counter()
    first = None
    kind = "text"
    text = ""
    async with model.chat(chat_ctx=ctx, tools=tools) as stream:
        async for chunk in stream:
            if chunk.delta and (chunk.delta.content or chunk.delta.tool_calls):
                if first is None:
                    first = (time.perf_counter() - t0) * 1000
                if chunk.delta.tool_calls:
                    kind = f"tool:{chunk.delta.tool_calls[0].name}"
                if chunk.delta.content:
                    text += chunk.delta.content
    return first or -1, kind, text


async def bench_llm(n: int) -> None:
    from livekit.plugins import google

    from core.tools import tools_for

    AUTH_TOOLS, LOAN_TOOLS = tools_for("AUTH"), tools_for("LOAN")

    def make(model: str, level: str | None = "minimal", tier: Any = None, budget: int | None = None) -> google.LLM:
        kw: dict[str, Any] = {"model": model, "api_key": settings.google_api_key, "temperature": settings.llm_temperature}
        if level is not None:
            kw["thinking_config"] = {"thinking_level": level, "include_thoughts": False}
        if budget is not None:
            kw["thinking_config"] = {"thinking_budget": budget}
        if tier is not None:
            kw["service_tier"] = tier
        return google.LLM(**kw)

    from google.genai import types

    configs = [
        ("3.5-flash-lite minimal", make("gemini-3.5-flash-lite")),
        ("3.5-flash-lite minimal PRIORITY", make("gemini-3.5-flash-lite", tier=types.ServiceTier.PRIORITY)),
        ("3.5-flash minimal", make("gemini-3.5-flash")),
        ("2.5-flash-lite budget0", make("gemini-2.5-flash-lite", level=None, budget=0)),
    ]
    cases = [
        ("auth: confirm identity -> text", lambda: auth_ctx("Yes, speaking. Who is this?"), AUTH_TOOLS),
        ("auth: DOB -> tool call", lambda: auth_ctx("It's fourteenth May, nineteen eighty-eight."), AUTH_TOOLS),
        ("loan: will pay -> text", lambda: loan_ctx("Yes, I'll pay it before the fifth."), LOAN_TOOLS),
        ("loan: hardship -> tool/text", lambda: loan_ctx("I lost my job last month, I really can't pay right now."), LOAN_TOOLS),
    ]
    for label, model in configs:
        # warm-up (connection + TLS) — not counted
        try:
            await one_llm(model, auth_ctx("Hello?"), AUTH_TOOLS)
        except Exception as e:
            print(f"\n{label}: UNAVAILABLE ({type(e).__name__}: {str(e)[:140]})")
            continue
        print(f"\n{label}")
        for case, ctx_fn, tools in cases:
            samples, kinds = [], []
            for _ in range(n):
                try:
                    ms, kind, text = await one_llm(model, ctx_fn(), tools)
                    samples.append(ms)
                    kinds.append(kind)
                except Exception as e:
                    kinds.append(f"ERR {type(e).__name__}")
            RESULTS.setdefault("llm", {}).setdefault(label, {})[case] = samples
            print(f"  {case:<32} {stats(samples)}  [{', '.join(sorted(set(kinds)))}]")


# ── TTS ──────────────────────────────────────────────────────────────────────
async def bench_tts(n: int) -> None:
    from livekit.plugins import smallestai

    lines = {
        "en": ["Thank you. Could you please confirm your date of birth for a quick security check?", "Sure, sending that link over right now."],
        "hi": ["धन्यवाद। क्या आप अपनी जन्मतिथि बता सकते हैं?", "जी, मैं अभी पेमेंट लिंक भेज रही हूँ।"],
    }
    async with aiohttp.ClientSession() as http:
        for lang, texts in lines.items():
            tts = smallestai.TTS(
                api_key=settings.smallest_api_key, model=settings.tts_model, voice_id=settings.tts_voice_id,
                language=lang, sample_rate=settings.tts_sample_rate, max_buffer_delay_ms=settings.tts_max_buffer_delay_ms,
                use_continuations=settings.tts_use_continuations, max_buffer_flush_ms=0, http_session=http,
            )
            tts.prewarm()
            await asyncio.sleep(1.0)
            samples = []
            for i in range(n):
                text = texts[i % len(texts)]
                stream = tts.stream()
                t0 = time.perf_counter()
                # simulate LLM token streaming: push words as they'd arrive
                for w in text.split(" "):
                    stream.push_text(w + " ")
                stream.end_input()
                first = None
                async for _ in stream:
                    if first is None:
                        first = (time.perf_counter() - t0) * 1000
                await stream.aclose()
                samples.append(first or -1)
                await asyncio.sleep(0.3)  # let the pool prewarm the next socket
            RESULTS.setdefault("tts", {})[lang] = samples
            print(f"  smallest {settings.tts_model}/{settings.tts_voice_id} [{lang}] warm TTFB  {stats(samples)}")
            await tts.aclose()


# ── STT ──────────────────────────────────────────────────────────────────────
async def synth(text: str, lang: str, voice: str) -> tuple[bytes, int]:
    from livekit.plugins import smallestai

    sr = 16000
    async with aiohttp.ClientSession() as http:
        tts = smallestai.TTS(api_key=settings.smallest_api_key, model=settings.tts_model, voice_id=voice, language=lang, sample_rate=sr, http_session=http)
        pcm = bytearray()
        stream = tts.stream()
        stream.push_text(text)
        stream.end_input()
        async for ev in stream:
            pcm.extend(ev.frame.data.tobytes())
        await stream.aclose()
        await tts.aclose()
    return bytes(pcm), sr


async def bench_stt(n: int) -> None:
    from livekit.agents import stt as lk_stt
    from livekit.plugins import sarvam

    utterances = [
        ("en", "Yes, speaking. Who is this?"),
        ("en", "It's fourteenth May, nineteen eighty eight."),
        ("hi", "हाँ, मैं कल पेमेंट कर दूँगा।"),
    ]
    clips = []
    for lang, text in utterances:
        pcm, sr = await synth(text, lang, settings.tts_voice_id)
        clips.append((text, pcm, sr))
    async with aiohttp.ClientSession() as http:
        import os
        extra = json.loads(os.environ.get("SARVAM_EXTRA", "{}"))
        print(f"  sarvam extra params: {extra or '(defaults)'}")
        stt = sarvam.STT(model=settings.stt_model, language=settings.stt_language, mode="transcribe", api_key=settings.sarvam_api_key, http_session=http, **extra)
        eos_samples, final_samples = [], []
        for i in range(n):
            text, pcm, sr = clips[i % len(clips)]
            stream = stt.stream()
            frame_ms = 20
            spf = sr * frame_ms // 1000
            silence = b"\x00\x00" * spf
            speech_end: float | None = None
            got: dict[str, float] = {}
            transcript = ""

            async def feed() -> None:
                nonlocal speech_end
                for _ in range(15):  # 300 ms of leading silence
                    stream.push_frame(rtc.AudioFrame(silence, sr, 1, spf))
                    await asyncio.sleep(frame_ms / 1000)
                for off in range(0, len(pcm), spf * 2):
                    chunk = pcm[off : off + spf * 2]
                    if len(chunk) < spf * 2:
                        chunk += b"\x00" * (spf * 2 - len(chunk))
                    stream.push_frame(rtc.AudioFrame(chunk, sr, 1, spf))
                    await asyncio.sleep(frame_ms / 1000)
                speech_end = time.perf_counter()
                for _ in range(150):  # 3 s trailing silence, real time
                    stream.push_frame(rtc.AudioFrame(silence, sr, 1, spf))
                    await asyncio.sleep(frame_ms / 1000)
                    if "final" in got and "eos" in got:
                        break
                stream.end_input()

            async def read() -> None:
                nonlocal transcript
                async for ev in stream:
                    now = time.perf_counter()
                    if ev.type == lk_stt.SpeechEventType.FINAL_TRANSCRIPT and "final" not in got:
                        got["final"] = now
                        transcript = ev.alternatives[0].text if ev.alternatives else ""
                    elif ev.type == lk_stt.SpeechEventType.END_OF_SPEECH and "eos" not in got:
                        got["eos"] = now
                    if "final" in got and "eos" in got:
                        break

            reader = asyncio.create_task(read())
            await feed()
            try:
                await asyncio.wait_for(reader, timeout=5)
            except asyncio.TimeoutError:
                reader.cancel()
            await stream.aclose()
            if speech_end and "eos" in got:
                eos_samples.append((got["eos"] - speech_end) * 1000)
            if speech_end and "final" in got:
                final_samples.append((got["final"] - speech_end) * 1000)
            print(f"    '{text[:30]}' -> '{transcript[:40]}'  eos={((got.get('eos', 0) - speech_end) * 1000) if speech_end and 'eos' in got else -1:.0f}ms final={((got.get('final', 0) - speech_end) * 1000) if speech_end and 'final' in got else -1:.0f}ms")
        RESULTS["stt"] = {"end_of_speech": eos_samples, "final_transcript": final_samples}
        print(f"  sarvam {settings.stt_model} speech end -> END_OF_SPEECH     {stats(eos_samples)}")
        print(f"  sarvam {settings.stt_model} speech end -> FINAL_TRANSCRIPT  {stats(final_samples)}")


async def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("what", nargs="*", default=["all"])
    p.add_argument("-n", type=int, default=5)
    a = p.parse_args()
    what = set(a.what)
    if what & {"all", "llm"}:
        print("== LLM (real auth/loan prompts + tools; time to first text token or tool call) ==")
        await bench_llm(a.n)
    if what & {"all", "tts"}:
        print("\n== TTS ==")
        await bench_tts(a.n)
    if what & {"all", "stt"}:
        print("\n== STT (streamed in real time) ==")
        await bench_stt(a.n)
    out = DATA_DIR / "latency_bench.json"
    prev = json.loads(out.read_text(encoding="utf-8")) if out.exists() else []
    prev.append({"ts": time.time(), "results": RESULTS})
    out.write_text(json.dumps(prev, indent=1), encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main())
