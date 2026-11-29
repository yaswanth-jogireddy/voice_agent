"""Voice-level end-to-end latency test through LiveKit Cloud (the real pipeline).

    python scripts/voice_e2e.py                 # scripted happy path on LUM-1001
    python scripts/voice_e2e.py --borrower LUM-1006
    python scripts/voice_e2e.py --script bargein  # talk over Rhea; checks she stops (and ignores "Okay.")

A simulated borrower joins the room exactly like the browser does (POST
/api/calls/start -> token -> WebRTC), speaks pre-synthesized lines (Smallest, a
different voice) in real time, and measures — from the CALLER's side of the
network — the gap between the end of its speech and the onset of Rhea's audio.
A line with a third element (seconds) is a barge-in: it starts that long after Rhea
starts her previous reply, over her speech, and the script reports how fast she went quiet.
Requires the API (:8000) and the agent worker to be running (scripts/dev.py).
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import aiohttp  # noqa: E402
import httpx  # noqa: E402
from livekit import rtc  # noqa: E402

from core.config import settings  # noqa: E402

SR = 24000
FRAME_MS = 10
SPF = SR * FRAME_MS // 1000

SCRIPT = [
    ("en", "Yes, speaking."),
    ("en", "It's fourteenth May, nineteen eighty eight."),
    ("en", "Yes, I'll pay it on time. Please send me the payment link."),
    ("en", "No, that's all. Thank you."),
]

SCRIPTS = {
    "happy": SCRIPT,
    # free-form turns that must go through Gemini (no fast path)
    "freeform": [
        ("en", "Yes, speaking."),
        ("en", "It's fourteenth May, nineteen eighty eight."),
        ("en", "Can I pay on the tenth instead? My salary comes in late this month."),
        ("en", "No, I don't need a link. I'll pay through the app."),
        ("en", "No, that's all. Thank you."),
    ],
    # refuses verification: the LLM's own goodbye with <HANGUP>; outcome classified post-call
    "refuse": [
        ("en", "Yes."),
        ("en", "No, I won't share my date of birth."),
    ],
    # tool calls whose reply the LLM writes AFTER the tool returns (needs_dynamic_reply=True):
    # two LLM round-trips per turn — the worst case
    "dynamic": [
        ("en", "Yes, speaking."),
        ("en", "It's fourteenth May, nineteen eighty eight."),
        ("en", "I'll pay on the tenth. Will there be any late fee if I pay on that day?"),
        ("en", "Okay. Can you send the link? Does it work with UPI?"),
        ("en", "No, that's all. Thank you."),
    ],
    # promise > 7 days away: recorded on the first call with a gentle nudge, then the tool hangs up
    "ptp_far": [
        ("en", "Yes, speaking."),
        ("en", "It's fourteenth May, nineteen eighty eight."),
        ("en", "I can't pay it now. I'll pay on the twentieth of December."),
    ],
    # silent caller: joins, hears the greeting, never speaks; Rhea checks in, says goodbye and
    # ends the call (end_reason SILENCE_TIMEOUT)
    "silence": [],
    # promise + a link request in the same turn (dynamic): recorded, no forced hang-up; the LLM
    # sends the link, then closes once the caller is done
    "ptp_link": [
        ("en", "Yes, speaking."),
        ("en", "It's fourteenth May, nineteen eighty eight."),
        ("en", "I'll pay on the third of December. Can you send me the payment link?"),
        ("en", "No, that's all. Thank you."),
    ],
    # medical emergency (overdue borrower, use --borrower LUM-1004): warm <HANGUP>, escalated post-call
    "medical": [
        ("en", "Yes, this is Arjun."),
        ("en", "Second December, nineteen ninety five."),
        ("en", "My father is in the hospital, it's an emergency. I really can't talk about this now."),
    ],
    # busy before verification: no time asked, "we'll call you back" + <HANGUP>
    "busy": [
        ("en", "Yes, speaking."),
        ("en", "I'm driving right now, call me later."),
    ],
    # relative date without a calendar in the prompt: "this Friday" -> the right YYYY-MM-DD
    "friday": [
        ("en", "Yes, speaking."),
        ("en", "It's fourteenth May, nineteen eighty eight."),
        ("en", "I can pay this Friday."),
        ("en", "No, that's all. Thank you."),
    ],
    # Hindi call (use --borrower LUM-1003): fixed lines keep payment link / Lumen Finance in English
    "hindi": [
        ("hi", "हाँ, मैं सुनीता बोल रही हूँ।"),
        ("hi", "तीस जनवरी उन्नीस सौ उन्यासी।"),
        ("hi", "हाँ, मैं आज ही भुगतान कर दूँगी, लिंक भेज दीजिए।"),
        ("hi", "नहीं, बस इतना ही, धन्यवाद।"),
    ],
    # Hindi-profile caller who answers in English (use --borrower LUM-1003): Rhea must switch to English
    "implicit": [
        ("en", "Yes, this is Sunita speaking."),
        ("en", "Thirtieth January, nineteen seventy nine."),
        ("en", "I will pay it on Friday."),
    ],
    # can't give the date of birth: verification failed, we can't continue (outcome verification_failed)
    "nodob": [
        ("en", "Yes."),
        ("en", "I don't know my date of birth right now."),
    ],
    # will pay on time: no payment link offered unless asked, then goodbye
    "ontime": [
        ("en", "Yes, speaking."),
        ("en", "It's fourteenth May, nineteen eighty eight."),
        ("en", "Yes, I will pay it on time."),
    ],
    # barge-in: a 1-word backchannel must NOT cut Rhea off (min 2 words); a full sentence must
    "bargein": [
        ("en", "Yes, speaking."),
        ("en", "Okay.", 1.2),  # over the date-of-birth question
        ("en", "It's fourteenth May, nineteen eighty eight."),
        ("en", "Sorry, one second, what is the exact amount again?", 2.0),  # over the EMI reminder
        ("en", "Okay, I will pay it on time. No link needed, that's all. Thank you."),
    ],
}


async def synth(text: str, lang: str, voice: str) -> np.ndarray:
    from livekit.plugins import smallestai

    async with aiohttp.ClientSession() as http:
        tts = smallestai.TTS(api_key=settings.smallest_api_key, model=settings.tts_model, voice_id=voice, language=lang, sample_rate=SR, http_session=http)
        pcm = bytearray()
        stream = tts.stream()
        stream.push_text(text)
        stream.end_input()
        async for ev in stream:
            pcm.extend(ev.frame.data.tobytes())
        await stream.aclose()
        await tts.aclose()
    return np.frombuffer(bytes(pcm), dtype=np.int16)


class AgentListener:
    """Tracks speech onset/offset of the agent's audio track by RMS energy."""

    def __init__(self) -> None:
        self.speaking = False
        self.onsets: list[float] = []
        self.offsets: list[float] = []
        self._quiet_since: float | None = None
        self.got_track = asyncio.Event()
        self.timeline: list[tuple[float, bool]] = []  # (time, loud) per frame

    async def run(self, track: rtc.Track) -> None:
        self.got_track.set()
        stream = rtc.AudioStream(track, sample_rate=SR, num_channels=1)
        async for ev in stream:
            now = time.perf_counter()
            samples = np.frombuffer(ev.frame.data, dtype=np.int16).astype(np.float32)
            rms = float(np.sqrt(np.mean(samples**2))) if samples.size else 0.0
            self.timeline.append((now, rms > 300))
            if rms > 300:
                self._quiet_since = None
                if not self.speaking:
                    self.speaking = True
                    self.onsets.append(now)
            elif self.speaking:
                if self._quiet_since is None:
                    self._quiet_since = now
                elif now - self._quiet_since > 0.9:  # 900 ms of silence = agent finished
                    self.speaking = False
                    self.offsets.append(self._quiet_since)

    async def wait_onset_after(self, t: float, timeout: float = 15) -> float | None:
        deadline = time.perf_counter() + timeout
        while time.perf_counter() < deadline:
            for o in self.onsets:
                if o > t:
                    return o
            await asyncio.sleep(0.005)
        return None

    def loud_near(self, t: float, window: float = 0.4) -> bool:
        """Was Rhea audible in the `window` seconds before t?"""
        return any(loud for ts, loud in self.timeline if t - window <= ts <= t)

    def first_quiet_after(self, t: float, min_quiet: float = 0.5) -> float | None:
        """Start of the first stretch of >= min_quiet s of silence after t."""
        start = None
        for ts, loud in self.timeline:
            if ts < t:
                continue
            if loud:
                start = None
            elif start is None:
                start = ts
            elif ts - start >= min_quiet:
                return start
        return None

    async def wait_done(self, timeout: float = 25) -> None:
        """Wait until the agent has finished all its speech for this turn (silence > 1.5 s)."""
        deadline = time.perf_counter() + timeout
        while time.perf_counter() < deadline:
            if not self.speaking and self.offsets and time.perf_counter() - self.offsets[-1] > 1.5:
                return
            await asyncio.sleep(0.05)


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--borrower", default="LUM-1001")
    ap.add_argument("--voice", default="devansh", help="Smallest voice for the simulated borrower")
    ap.add_argument("--api", default="http://127.0.0.1:8000")
    ap.add_argument("--script", default="happy", choices=list(SCRIPTS))
    ap.add_argument("--pipeline", default=None, help='JSON runtime_config, e.g. \'{"stt_provider":"smallest"}\'')
    ap.add_argument("--show-outcome", action="store_true", help="print the server-side transcript + outcome record after the call")
    args = ap.parse_args()

    print("Synthesizing borrower lines…")
    clips = []
    for lang, text, *barge in SCRIPTS[args.script]:
        try:
            pcm = await synth(text, lang, args.voice)
        except Exception:
            pcm = await synth(text, lang, settings.tts_voice_id)
        clips.append((text, pcm, barge[0] if barge else None))

    async with httpx.AsyncClient(timeout=20) as http:
        body: dict = {"borrower_id": args.borrower}
        if args.pipeline:
            import json as _json

            body["runtime_config"] = _json.loads(args.pipeline)
        r = await http.post(f"{args.api}/api/calls/start", json=body)
        r.raise_for_status()
        call = r.json()
    print(f"Call {call['call_id']} room {call['room_name']}")
    rc = call.get("runtime_config") or {}
    if rc:
        print(f"Pipeline: STT {rc['stt_provider']}/{rc['stt_model']} · TTS {rc['tts_provider']}/{rc['tts_model']}/{rc['tts_voice']} · LLM {rc['llm_provider']}/{rc['llm_model']} · nc={rc.get('noise_cancellation')}")

    room = rtc.Room()
    listener = AgentListener()
    disconnected = asyncio.Event()

    @room.on("disconnected")
    def _on_disconnected(*_a) -> None:  # noqa: ANN002
        disconnected.set()

    @room.on("track_subscribed")
    def _on_track(track: rtc.Track, pub, participant) -> None:  # noqa: ANN001
        if track.kind == rtc.TrackKind.KIND_AUDIO:
            asyncio.ensure_future(listener.run(track))

    t_connect = time.perf_counter()
    await room.connect(call["livekit_url"], call["token"])
    source = rtc.AudioSource(SR, 1, queue_size_ms=100)
    track = rtc.LocalAudioTrack.create_audio_track("mic", source)
    await room.local_participant.publish_track(track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))

    # ONE task owns the mic: it plays queued speech frames, otherwise silence (concurrent
    # capture_frame calls on the same source break it with "InvalidState").
    silence = np.zeros(SPF, dtype=np.int16).tobytes()
    pending: list[bytes] = []
    speech_sent = asyncio.Event()

    async def mic_pump() -> None:
        while True:
            if pending:
                frame = pending.pop(0)
                await source.capture_frame(rtc.AudioFrame(frame, SR, 1, SPF))
                if not pending:
                    speech_sent.set()
            else:
                await source.capture_frame(rtc.AudioFrame(silence, SR, 1, SPF))

    pump = asyncio.ensure_future(mic_pump())
    greet_onset = await listener.wait_onset_after(t_connect, timeout=20)
    if greet_onset is None:
        print("No greeting heard — is the worker running?")
        pump.cancel()
        return 1
    print(f"  greeting: first audio {((greet_onset - t_connect) * 1000):.0f} ms after joining the room (static, non-LLM)")
    await listener.wait_done()

    if not clips:
        # silent caller: stay on the line (sending silence) until Rhea checks in, says goodbye
        # and ends the call herself, or the budget runs out
        checkin = float(rc.get("silence_checkin_s") or settings.silence_checkin_s)
        hangup = float(rc.get("silence_hangup_s") or settings.silence_hangup_s)
        budget = checkin + hangup + 30.0
        print(f"  (staying silent: check-in expected after ~{checkin:.0f} s, hang-up ~{hangup:.0f} s later; waiting up to {budget:.0f} s)")
        t_quiet = time.perf_counter()
        mark = t_quiet
        while not disconnected.is_set() and time.perf_counter() - t_quiet < budget:
            onset = await listener.wait_onset_after(mark, timeout=1.0)
            if onset is not None:
                print(f"  Rhea spoke {onset - t_quiet:.1f} s into the silence")
                await listener.wait_done()
                mark = time.perf_counter()
        if disconnected.is_set():
            print(f"  the agent ended the call {time.perf_counter() - t_quiet:.1f} s into the silence")
        else:
            print(f"  no hang-up within {budget:.0f} s (expected SILENCE_TIMEOUT)")
        args.show_outcome = True

    results = []
    barges = []
    prev_onset = None
    for i, (text, pcm, barge) in enumerate(clips):
        if not room.isconnected():
            break
        frames = []
        for off in range(0, len(pcm), SPF):
            chunk = pcm[off : off + SPF]
            if len(chunk) < SPF:
                chunk = np.pad(chunk, (0, SPF - len(chunk)))
            frames.append(chunk.tobytes())
        if barge is not None and prev_onset is not None:
            await asyncio.sleep(max(0.0, prev_onset + barge - time.perf_counter()))
        speech_sent.clear()
        t_start = time.perf_counter() + 0.05
        over_rhea = listener.loud_near(t_start)
        pending.extend(frames)
        await speech_sent.wait()
        # the source buffers <=100 ms; count the end of speech when the last frame leaves it
        t_end = time.perf_counter() + 0.05
        if barge is not None:
            await asyncio.sleep(1.0)
            quiet = listener.first_quiet_after(t_start, 0.5)
            stop_ms = (quiet - t_start) * 1000 if quiet else None
            stopped = stop_ms is not None and quiet < t_end
            barges.append((text, over_rhea, stop_ms if stopped else None))
            print(
                f"  you (over Rhea{'' if over_rhea else ' - but she was already quiet'}): {text!r:<44} -> "
                + (f"Rhea went quiet {stop_ms:.0f} ms after you started" if stopped else "Rhea kept talking")
            )
        onset = await listener.wait_onset_after(t_end, timeout=12)
        lat = (onset - t_end) * 1000 if onset else None
        results.append((text, lat))
        print(f"  you: {text!r:<62} -> Rhea starts after {lat:.0f} ms" if lat else f"  you: {text!r} -> no new reply within 12 s")
        prev_onset = onset
        next_barges = i + 1 < len(clips) and clips[i + 1][2] is not None
        if not next_barges:
            await listener.wait_done()
    await asyncio.sleep(1.0)
    pump.cancel()
    await room.disconnect()

    lats = [x for _, x in results if x]
    if lats:
        s = sorted(lats)
        print(f"\nCaller-side e2e latency (end of borrower speech -> first agent audio): median {statistics.median(s):.0f} ms, p90 {s[max(0, round(0.9 * (len(s) - 1)))]:.0f} ms, n={len(s)}")
    if barges or args.show_outcome:
        await asyncio.sleep(6.0)  # let the worker write the outcome
        async with httpx.AsyncClient(timeout=20) as http:
            r = await http.get(f"{args.api}/api/outcomes/{call['call_id']}")
        if r.status_code == 200:
            rec = r.json()
            print("\nServer-side transcript (interrupted = Rhea was cut off by the caller):")
            for e in rec.get("transcript") or rec.get("outcome_record", {}).get("transcript") or []:
                who = "Rhea" if e.get("role") == "assistant" else ("Tool" if e.get("role") == "tool" else "You ")
                flag = "  [INTERRUPTED]" if e.get("interrupted") else ""
                print(f"  {who}: {e.get('text', '')}{flag}")
            o = rec.get("outcome_record") or {}
            print(
                f"\nOutcome: {o.get('outcome')} ({rec.get('outcome_source')}) · end_reason={rec.get('end_reason')} · "
                f"escalate_to_human={o.get('escalate_to_human')} ({rec.get('escalation_source')}, Jev {rec.get('escalation_confidence')}) · "
                f"promise_to_pay_date={o.get('promise_to_pay_date')} · link_sent={o.get('payment_link_sent')}\nNotes: {o.get('notes')}"
            )
        else:
            print(f"(outcome not ready: {r.status_code})")
    print("Agent-side per-turn breakdown is in data/call_outcomes.json (and the Call Outcomes view).")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
