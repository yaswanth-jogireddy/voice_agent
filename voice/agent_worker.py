"""LiveKit voice worker.

    python -m voice.agent_worker dev       # register with LiveKit Cloud (UI dispatches calls)
    python -m voice.agent_worker console   # talk to the agent from this terminal (mic/speakers)

Latency-critical choices (see README "Latency"):
  * vad=None + Sarvam saaras:v4 server-side end-of-speech, turn_detection="stt",
    endpointing min_delay=0.23 s  -> no local Silero VAD fighting the server VAD
  * preemptive generation: the LLM starts on the final transcript before the turn
    is committed
  * Gemini thinking_level=minimal, thoughts never streamed
  * Smallest lightning_v3.1_pro over a pre-warmed WebSocket, tokens streamed in
  * static (non-LLM) greeting and tool transitions — zero LLM latency on those turns
"""

from __future__ import annotations

import asyncio
import json
import logging
import statistics
import time
import uuid
from collections.abc import Awaitable
from typing import Optional

from livekit import rtc
from livekit.agents import AgentServer, AgentSession, JobContext, JobProcess, cli, room_io
from livekit.plugins import noise_cancellation

from core.agent import LumenAgent
from core.config import settings
from core.controller import CallController, OnceTask
from core.jev_client import JevClient
from core.llm_factory import warm_up
from core.models import Borrower
from core.outcome_builder import finalize_and_persist
from core.providers import RuntimeConfig, build_llm_for, build_stt_for, build_tts_for, load_active, resolve
from core.storage import RECORDINGS_DIR, get_borrower, load_borrowers, save_trace, update_outcome
from core.trace import annotate_transcript, build_turns
from voice.recorder import export_call_recording, recording_started_at
from voice.silence_manager import SilenceManager
from voice.telemetry import TelemetryPublisher

logger = logging.getLogger("lumen.worker")

# Keep job processes warm: on Windows a cold spawn + imports measured 5.8 s before the
# greeting could play (dev mode defaults to 0 idle processes).
server = AgentServer(num_idle_processes=settings.worker_idle_processes)


def prewarm(proc: JobProcess) -> None:
    # Pay every import / client construction cost here, before a call is assigned.
    # Each item below was measured as an event-loop stall on a live call.
    import httpcore  # noqa: F401  (380 ms first-import stall)
    import httpx  # noqa: F401
    import openai.lib.streaming.chat  # noqa: F401  (174 ms import on the first DeepSeek stream)
    from google import genai  # noqa: F401
    from livekit.agents.llm import utils as llm_utils
    from livekit.agents.tokenize import basic

    from core import tool_config
    from core.tools import ALL_TOOLS

    # The default-pipeline LLM (client + TLS context, 262 ms) is built once here and
    # reused by the call when the UI keeps the default LLM.
    active = load_active()  # the Engine & Voice Config pipeline at the time this process warms up
    proc.userdata["default_llm_key"] = _llm_key(active)
    proc.userdata["default_llm"] = build_llm_for(active)
    tool_config.warm()  # compile every tool-response template once
    for tool in ALL_TOOLS.values():  # 232 ms pydantic model build on the first tool call
        llm_utils.function_arguments_to_pydantic_model(tool)
        llm_utils.build_strict_openai_schema(tool)
        llm_utils.build_legacy_openai_schema(tool, internally_tagged=True)
    basic.hyphenate_word("prewarm")  # 101 ms hyphenator table build on the first TTS segment
    proc.userdata["borrowers"] = {b.borrower_id: b for b in load_borrowers()}


def _llm_key(cfg: RuntimeConfig) -> tuple:
    return (cfg.llm_provider, cfg.llm_model, cfg.llm_temperature, cfg.llm_thinking_level)


def save_call_trace(ctl: CallController) -> None:
    s = ctl.state
    t0 = ctl.recording_t0() if ctl.recording_t0 else None
    turns = build_turns(
        s.transcript,
        s.tool_events,
        ctl.llm_generations,
        [m.model_dump() for m in s.latency_metrics],
        ctl.timeline,
        t0=t0,
        started_at=s.started_at,
        initial_language=s.borrower.preferred_language,
    )
    s.transcript = annotate_transcript(s.transcript, turns)  # turn_idx / turn_start_sec on every entry
    save_trace(
        s.call_id,
        # raw timeline kept so turns can be rebuilt if the grouping logic ever changes
        {"call_id": s.call_id, "recording_started_at": t0, "llm": ctl.llm_label, "pipeline": ctl.pipeline, "turns": turns, "timeline": ctl.timeline},
    )
    # caller stops -> Rhea's FIRST audio, per borrower turn (static tool lines included)
    ctl.turn_e2e_ms = [t["spans"]["e2e_ms"] for t in turns if t["user_text"] and isinstance(t["spans"].get("e2e_ms"), (int, float))]


def e2e_summary(values: list[float], base: dict) -> dict:
    if not values:
        return base
    s = sorted(values)
    return {**base, "turns": len(s), "median_ms": round(statistics.median(s), 1), "p90_ms": round(s[max(0, int(round(0.9 * (len(s) - 1))))], 1)}


server.setup_fnc = prewarm


def resolve_call(ctx: JobContext) -> tuple[Borrower, str, RuntimeConfig]:
    """Borrower + pipeline config come from the dispatch metadata (UI), else the
    console defaults (CONSOLE_BORROWER_ID, .env providers)."""
    call_id = f"call-{uuid.uuid4().hex[:10]}"
    meta_raw = (ctx.job.metadata or "").strip()
    if meta_raw:
        try:
            meta = json.loads(meta_raw)
            borrower = Borrower.model_validate(meta.get("borrower", meta))
            return borrower, meta.get("call_id", call_id), resolve(meta.get("runtime_config"))
        except Exception:
            logger.exception("invalid dispatch metadata, falling back to console borrower")
    borrower = get_borrower(settings.console_borrower_id) or load_borrowers()[0]
    return borrower, call_id, resolve(None)


async def wait_audio_subscribed(room: rtc.Room, timeout: float) -> bool:
    """Wait until a remote participant subscribes to the agent's audio track (at most
    `timeout` s, then greet anyway). True if it was subscribed in time."""
    pubs = [p for p in room.local_participant.track_publications.values() if p.kind == rtc.TrackKind.KIND_AUDIO]
    if not pubs:
        return False
    t0 = time.perf_counter()
    waits = [asyncio.ensure_future(p.wait_for_subscription()) for p in pubs]
    done, pending = await asyncio.wait(waits, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
    for w in pending:
        w.cancel()
    ms = (time.perf_counter() - t0) * 1000
    if done:
        logger.info("caller subscribed to the agent audio after %.0f ms; greeting", ms)
        return True
    logger.warning("caller not subscribed to the agent audio after %.0f ms; greeting anyway", ms)
    return False


@server.rtc_session(agent_name=settings.livekit_agent_name)
async def entrypoint(ctx: JobContext) -> None:
    borrower, call_id, cfg = resolve_call(ctx)
    logger.info("starting call %s for %s (%s) pipeline=%s", call_id, borrower.borrower_id, borrower.preferred_language, cfg.model_dump())

    ctl = CallController(borrower, call_id, jev=JevClient(), mode="voice")

    # ── shutdown is registered FIRST, before anything below can fail ─────────────
    # One finalize task, owned here (NOT in ctl._bg_tasks, which ctl.aclose() cancels).
    # Every exit path awaits it through asyncio.shield, so a caller who hangs up while
    # Jev is classifying can no longer cancel the outcome; shutdown waits for it before
    # closing telemetry, exporting the recording and closing the controller.
    finalizer = OnceTask(f"finalize-{call_id}")
    started = False  # session.start() reached: there is a call to finalize and a recording
    session: Optional[AgentSession] = None
    telemetry: Optional[TelemetryPublisher] = None
    silence: Optional[SilenceManager] = None

    async def _finalize_once(default_reason: str) -> None:
        if silence is not None:
            silence.stop()
        ctl.state.end_reason = ctl.state.end_reason or default_reason  # type: ignore[assignment]
        ctl.state.ended_at = ctl.state.ended_at or time.time()
        try:
            save_call_trace(ctl)  # turns: prompts, raw outputs, tools, spans, seek offsets
        except Exception:
            logger.exception("failed to build the call trace")
        try:
            record = await finalize_and_persist(ctl.state, ctl.jev, today=ctl.today)
            if getattr(ctl, "turn_e2e_ms", None):
                record.latency_summary = record.latency_summary.model_copy(update=e2e_summary(ctl.turn_e2e_ms, {}))
                update_outcome(call_id, latency_summary=record.latency_summary.model_dump(), turn_e2e_ms=ctl.turn_e2e_ms)
            summary = record.model_dump(exclude={"transcript", "tool_events", "latency_metrics"})
            ctl.emit("call_outcome", summary)
            logger.info("outcome %s: %s", call_id, json.dumps(record.outcome_record.model_dump(), ensure_ascii=False))
        except Exception:
            logger.exception("failed to build/persist outcome")
        if telemetry is not None:
            await telemetry.flush()

    def finalize(default_reason: str) -> Awaitable[None]:
        # the first caller's reason wins; every later caller joins that same run
        return finalizer.run(lambda: _finalize_once(default_reason))

    async def export_recording() -> None:
        duration = await export_call_recording(session, RECORDINGS_DIR / f"{call_id}.wav")
        if duration:
            update_outcome(call_id, audio_url=f"/api/calls/{call_id}/audio", recording_duration_s=duration)
            logger.info("recording saved: %s (%.1fs)", RECORDINGS_DIR / f"{call_id}.wav", duration)

    async def on_shutdown() -> None:
        if started:
            try:
                await finalize("USER_DISCONNECT")  # joins a finalize already in flight
            except Exception:
                logger.exception("finalize failed")
        if telemetry is not None:
            await telemetry.aclose()
        if started and session is not None:
            try:
                await export_recording()  # after finalize: the outcome record exists to attach audio_url to
            except Exception:
                logger.exception("recording export failed")
        await ctl.aclose()

    ctx.add_shutdown_callback(on_shutdown)

    ctl.tts_language_mode = cfg.tts_language_mode
    ctl.llm_label = f"{cfg.llm_provider}/{cfg.llm_model}"
    ctl.pipeline = {"llm": ctl.llm_label, "stt": f"{cfg.stt_provider}/{cfg.stt_model}", "tts": f"{cfg.tts_provider}/{cfg.tts_model}/{cfg.tts_voice}"}

    # STT / TTS / LLM per the UI's pipeline pick (defaults: Sarvam saaras:v4 with backup-key
    # failover, Smallest lightning_v3.1_pro/rhea, DeepSeek on Nebius -> Gemini fallback)
    stt = build_stt_for(cfg, keyterms=[borrower.name, *borrower.name.split(), "Lumen Finance", "EMI", "UPI"], language=ctl.state.active_language)
    ctl.stt = stt
    tts = build_tts_for(cfg, ctl.state.active_language)
    pre = ctx.proc.userdata
    llm = pre["default_llm"] if pre.get("default_llm") is not None and pre.get("default_llm_key") == _llm_key(cfg) else build_llm_for(cfg)
    # Warm every connection while the caller's phone is still "ringing":
    # cold Gemini TTFT measured ~1.4 s vs ~0.9 s warm; Smallest/Sarvam sockets likewise.
    llm.prewarm()
    stt.prewarm()

    session = AgentSession(
        stt=stt,
        llm=llm,
        tts=tts,
        vad=None,  # Sarvam's server-side VAD drives turn-taking; no Silero conflict
        userdata=ctl,
        turn_handling={
            "turn_detection": "stt",
            "endpointing": {"min_delay": cfg.stt_min_endpointing_ms / 1000.0},
            "interruption": {"min_words": cfg.interruption_min_words},  # 2: 1-word backchannels never cut Rhea off
            "preemptive_generation": {"enabled": True},
        },
        user_away_timeout=None,  # our SilenceManager owns silence handling
    )
    agent = LumenAgent(ctl)
    ctl.bind(session, agent, tts=tts)
    ctl.recording_t0 = lambda: recording_started_at(session)

    telemetry = TelemetryPublisher(ctx.room)
    ctl.add_sink(telemetry.sink)
    ctl.max_user_turns = cfg.max_user_turns
    silence = SilenceManager(
        session,
        ctl,
        checkin_s=cfg.silence_checkin_s,
        hangup_s=cfg.silence_hangup_s,
        max_duration_s=cfg.max_call_s,
    )

    async def on_end_call() -> None:
        # <HANGUP>/<TRANSFER>/silence: the closing line has fully played out.
        # End the room immediately so the caller does not sit in dead air while Jev +
        # Gemini notes run; start the single OnceTask here so it owns the end reason and
        # begins right away, and on_shutdown() joins it before export and ctl.aclose().
        if silence is not None:
            silence.stop()
        ctl.state.end_reason = ctl.state.end_reason or "HANGUP"  # type: ignore[assignment]
        ctl.state.ended_at = ctl.state.ended_at or time.time()
        if telemetry is not None:
            await telemetry.flush()
        finalizer.start(lambda: _finalize_once("HANGUP"))
        await asyncio.sleep(0.15)  # brief tail so final audio/transcript packets land
        try:
            await ctx.delete_room()
        except Exception:
            ctx.shutdown(reason="call ended")

    ctl.set_end_call_handler(on_end_call)

    started = True
    await session.start(
        agent=agent,
        room=ctx.room,
        room_options=room_io.RoomOptions(
            audio_input=room_io.AudioInputOptions(
                noise_cancellation=noise_cancellation.BVC() if cfg.noise_cancellation else None,
                sample_rate=16000,  # Sarvam's native rate: no resampler on the STT path
            ),
            close_on_disconnect=True,
        ),
    )
    tts.prewarm()  # open the Smallest WebSocket now, not on the first reply
    telemetry.start()
    ctl.emit("call_started", {"call_id": call_id, "borrower_id": borrower.borrower_id, "borrower_name": borrower.name})
    ctl.emit("runtime_config", cfg.model_dump())
    ctl.publish_state()
    ctl.publish_prompt(agent.instructions, "call_start")  # dev mode only
    ctl.publish_tools()

    try:
        await asyncio.wait_for(ctx.wait_for_participant(), timeout=60)
    except Exception:
        pass
    # Greet only once the caller is receiving Rhea's audio track: audio sent before the
    # browser subscribes reaches it in a burst, and its jitter buffer plays the start back
    # faster to catch up (the first sentence of the greeting sounded sped up).
    await wait_audio_subscribed(ctx.room, timeout=3.0)
    ctl.greet()  # static, non-LLM opening line -> instant first audio
    asyncio.ensure_future(warm_up(llm))  # warm Gemini while the greeting plays
    silence.start()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    cli.run_app(server)
