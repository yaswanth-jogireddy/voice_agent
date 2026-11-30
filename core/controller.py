"""CallController — per-call state machine shared by voice and text (eval) modes.

It owns the CallState and exposes the primitives tools and nodes need:
  * speak_static()      deterministic phrase via session.say() (+ added to chat_ctx)
  * enter_loan_context  re-render loan_context.j2, swap instructions + unlock tools
  * set_language()      update state, re-render the active prompt, retune TTS
  * on_language_tag / on_action_tag   callbacks from the streaming tag parser
  * pending-action execution (<HANGUP>/<TRANSFER>) after the speech plays out
  * transcript + latency capture from AgentSession events
Transport specifics (data-channel publishing, room deletion, eval bookkeeping)
are injected as plain callbacks, so this module never imports LiveKit room code.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Optional

from core.config import settings, today as config_today
from core.formatters import normalize_language
from core.jev_client import JevClient
from core.models import SUPPORTED_LANGUAGES, Borrower, CallState, LatencyTurnMetric
from core.prompt_engine import render_active
from core.tag_parser import strip_control_tags

if TYPE_CHECKING:
    from livekit.agents import Agent, AgentSession
    from livekit.agents.voice import SpeechHandle

logger = logging.getLogger("lumen.controller")

EventSink = Callable[[str, dict[str, Any]], None]


class OnceTask:
    """Runs a coroutine at most once, as a task owned by whoever holds this object (NOT a
    controller background task, which aclose() cancels). Every caller awaits it through
    asyncio.shield: cancelling one caller (e.g. the end-call task when the caller hangs up
    mid-classification) never cancels the work, and later callers join the same run."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.task: Optional[asyncio.Task] = None

    def start(self, factory: Callable[[], Awaitable[Any]]) -> asyncio.Task:
        if self.task is None:
            self.task = asyncio.ensure_future(factory())
            if hasattr(self.task, "set_name"):
                self.task.set_name(self.name)
        return self.task

    def run(self, factory: Callable[[], Awaitable[Any]]) -> Awaitable[Any]:
        return asyncio.shield(self.start(factory))


@dataclass(frozen=True)
class ExpectedAction:
    """HANGUP/TRANSFER to run once the speech `speech_id` (the closing line) finishes.
    speech_id None = the next agent line that carries text (only when no handle exists)."""

    action: str
    speech_id: Optional[str]
    fallback: Optional[str] = None  # static line spoken if the closing line failed or was empty
    kind: str = "closing"


def tts_language_for(lang: str) -> str:
    """Map our language code to the Smallest `language` option."""
    if settings.tts_language_mode == "auto":
        return "auto"
    return "hi" if normalize_language(lang) == "hi-IN" else "en"


def _set_tts_language(tts: Any, lang: str, mode: str = "tag") -> None:
    try:
        from core.providers import set_tts_language  # provider-aware (Smallest `language` / Sarvam `target_language_code`)
    except Exception:  # plugins unavailable (unit tests): Smallest-style option
        tts.update_options(language=tts_language_for(lang))
        return
    set_tts_language(tts, lang, mode)


class CallController:
    def __init__(
        self,
        borrower: Borrower,
        call_id: str,
        *,
        jev: JevClient | None = None,
        mode: str = "voice",
        payment_link_latency_s: float | None = None,
    ) -> None:
        self.state = CallState(
            call_id=call_id, borrower=borrower, active_language=normalize_language(borrower.preferred_language)
        )
        self.jev = jev or JevClient()
        self.mode = mode
        self.payment_link_latency_s = (
            settings.payment_link_latency_s if payment_link_latency_s is None else payment_link_latency_s
        )
        self.today = config_today()
        self.session: Optional[AgentSession] = None
        self.agent: Optional[Agent] = None
        self.tts: Any = None
        self.stt: Any = None  # set by the worker; Smallest STT follows language switches
        self.tool_sets: dict[str, list] = {}
        self._sinks: list[EventSink] = []
        self._static_texts: dict[str, str] = {}
        self._end_call_cb: Optional[Callable[[], Awaitable[None]]] = None
        self._pending_action_speech_id: Optional[str] = None
        # A closing action bound to the EXACT speech handle that carries the closing line
        # (LiveKit plays a tool's follow-up reply on the tool call's own handle; a scheduled
        # goodbye binds to the handle generate_reply returned). Enforced after that line even
        # if the LLM forgets the tag; if the line failed or said nothing, `fallback` is spoken.
        self._expected_action: Optional[ExpectedAction] = None
        self._action_task: Optional[asyncio.Task] = None
        self._bg_tasks: set[asyncio.Task] = set()
        self._last_user_metrics: dict[str, Any] = {}
        self._last_user_text = ""
        self._speech_text_chars: dict[str, int] = {}
        self._turn_index = 0
        self.spoken_log: list[dict[str, Any]] = []
        self.ended = asyncio.Event()
        # ── trace capture (Traces / Playground / evals) ──
        self.tts_language_mode = "tag"
        self.llm_label = ""  # "provider/model" of the conversational LLM
        self.pipeline: dict[str, str] = {}  # llm / stt / tts labels, saved with the trace
        self.llm_generations: list[dict[str, Any]] = []  # one per llm_node call (exact prompt, messages, output, timing)
        self.timeline: list[dict[str, Any]] = []  # agent/user speaking-state changes (wall clock)
        self.recording_t0: Optional[Callable[[], Optional[float]]] = None  # -> recording start (wall clock)
        self.turn_e2e_ms: list[float] = []
        # ── turn ceiling (a counter set in Engine & Voice Config) ──
        self.max_user_turns = int(round(settings.max_user_turns))
        self.user_turn_count = 0
        self._closing = False
        from core import silence_lines

        self.times = silence_lines.timing(settings.silence_checkin_s, settings.silence_hangup_s, settings.max_call_duration_s, self.max_user_turns)

    # ── wiring ────────────────────────────────────────────────────────────────
    def add_sink(self, sink: EventSink) -> None:
        self._sinks.append(sink)

    def set_end_call_handler(self, cb: Callable[[], Awaitable[None]]) -> None:
        self._end_call_cb = cb

    def emit(self, event_type: str, payload: dict[str, Any] | None = None) -> None:
        data = {"type": event_type, "ts": time.time(), **(payload or {})}
        for sink in list(self._sinks):
            try:
                sink(event_type, data)
            except Exception:  # never let telemetry break the call
                logger.exception("event sink failed")

    def _spawn(self, coro: Awaitable[Any]) -> asyncio.Task:
        task = asyncio.ensure_future(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        return task

    def bind(self, session: AgentSession, agent: Agent, tts: Any = None) -> None:
        self.session = session
        self.agent = agent
        self.tts = tts
        session.on("conversation_item_added", self._on_conversation_item)
        session.on("user_input_transcribed", self._on_user_transcribed)
        session.on("speech_created", self._on_speech_created)
        session.on("agent_state_changed", self._on_agent_state)
        session.on("user_state_changed", self._on_user_state)
        if tts is not None:
            self.apply_tts_language(self.state.active_language)

    def _on_agent_state(self, ev: Any) -> None:
        self.timeline.append({"ts": time.time(), "who": "agent", "state": ev.new_state})
        self.emit("agent_state", {"state": ev.new_state})

    def _on_user_state(self, ev: Any) -> None:
        self.timeline.append({"ts": time.time(), "who": "user", "state": ev.new_state})
        self.emit("user_state", {"state": ev.new_state})

    # ── state snapshots ───────────────────────────────────────────────────────
    def state_snapshot(self) -> dict[str, Any]:
        s = self.state
        return {
            "context_phase": s.context_phase,
            "current_context": s.context_phase,
            "active_language": s.active_language,
            "verified": s.verified,
            "verification_confidence": s.verification_confidence,
            "verification_method": s.verification_method,
            "failed_auth_attempts": s.failed_auth_attempts,
            "payment_link_sent": s.payment_link_sent,
            "payment_link_error": s.payment_link_error,
            "promise_to_pay_date": s.promise_to_pay_date,
            "escalate_to_human": s.escalate_to_human,
            "pending_action": s.pending_action,
        }

    def publish_state(self) -> None:
        self.emit("state_update", self.state_snapshot())

    def last_user_text(self) -> str:
        return self._last_user_text

    def conversation_text(self) -> str:
        """Agent/Borrower transcript so far (used for the Jev DOB fallback). Built from the
        agent's live chat history, which already holds the utterance that triggered the tool."""
        lines: list[str] = []
        items = list(self.agent.chat_ctx.items) if self.agent is not None else []
        for it in items:
            if getattr(it, "type", None) != "message" or it.role not in ("user", "assistant"):
                continue
            text = strip_control_tags(it.text_content or "")
            if text:
                lines.append(f"{'Agent' if it.role == 'assistant' else 'Borrower'}: {text}")
        if not lines:  # no live session (unit tests): fall back to the recorded transcript
            for t in self.state.transcript:
                if t.get("role") in ("user", "assistant"):
                    lines.append(f"{'Agent' if t['role'] == 'assistant' else 'Borrower'}: {t['text']}")
        if self._last_user_text and (not lines or not lines[-1].endswith(self._last_user_text)):
            lines.append(f"Borrower: {self._last_user_text}")
        return "\n".join(lines)

    # ── speaking ─────────────────────────────────────────────────────────────
    def tagged(self, text: str, action: Optional[str] = None) -> str:
        out = f"<LANG:{self.state.active_language}>{text}"
        if action:
            out += f" <{action}>"
        return out

    def speak_static(
        self, text: str, *, kind: str = "static", action: Optional[str] = None, allow_interruptions: bool = True
    ) -> Optional[SpeechHandle]:
        """Speak a deterministic phrase. session.say() also appends it to chat_ctx
        as an assistant message, so the LLM keeps full conversational memory."""
        self._static_texts[strip_control_tags(text)] = kind
        self.spoken_log.append({"kind": kind, "text": text, "action": action, "language": self.state.active_language})
        if self.session is None:
            return None
        return self.session.say(self.tagged(text, action), allow_interruptions=allow_interruptions)

    def register_static(self, text: str, kind: str) -> None:
        """Mark a deterministic line produced outside speak_static (LLM fast path)."""
        self._static_texts[strip_control_tags(text)] = kind

    def greet(self) -> Optional[SpeechHandle]:
        from core import first_message

        return self.speak_static(first_message.render(self.state, self.today), kind="greeting")

    def apply_tts_language(self, lang: str) -> None:
        if self.tts is None:
            return
        try:
            _set_tts_language(self.tts, lang, self.tts_language_mode)
        except Exception:
            logger.exception("failed to update TTS language")

    # ── prompt / context management ──────────────────────────────────────────
    def publish_prompt(self, prompt: str, reason: str) -> None:
        """Dev mode only: stream the exact active prompt to the UI (never in demo)."""
        if not settings.is_dev:
            return
        self.emit(
            "prompt_update",
            {
                "context": self.state.context_phase,
                "language": self.state.active_language,
                "reason": reason,
                "prompt": prompt,
                "chars": len(prompt),
            },
        )

    def publish_tools(self) -> None:
        if not settings.is_dev:
            return
        tools = self.tool_sets.get(self.state.context_phase, [])
        names = [getattr(t, "id", None) or getattr(getattr(t, "info", None), "name", "?") for t in tools]
        self.emit("tools_update", {"context": self.state.context_phase, "tools": names})

    async def refresh_instructions(self, reason: str = "refresh") -> None:
        if self.agent is None:
            return
        prompt = render_active(self.state, self.today)
        await self.agent.update_instructions(prompt)
        self.publish_prompt(prompt, reason)

    async def switch_context(self, next_context: str) -> None:
        """current_context <- next_context: re-render that context's prompt and swap its tools."""
        prev = self.state.context_phase
        self.state.context_phase = next_context  # type: ignore[assignment]
        if self.agent is not None:
            prompt = render_active(self.state, self.today)
            await self.agent.update_instructions(prompt)
            if next_context in self.tool_sets:
                await self.agent.update_tools(self.tool_sets[next_context])
            self.publish_prompt(prompt, "verify_dob")
            self.publish_tools()
        self.emit("context_switch", {"previous_context": prev, "current_context": next_context})
        self.publish_state()

    async def enter_loan_context(self) -> None:
        await self.switch_context("LOAN")

    async def set_language(self, lang: str, *, source: str) -> None:
        lang = normalize_language(lang)
        if lang not in SUPPORTED_LANGUAGES or lang == self.state.active_language:
            return
        prev = self.state.active_language
        self.state.active_language = lang  # type: ignore[assignment]
        self.state.language_switches.append({"from": prev, "to": lang, "source": source, "ts": time.time()})
        self.apply_tts_language(lang)
        if self.stt is not None:
            try:
                from core.providers import set_stt_language

                set_stt_language(self.stt, lang)
            except Exception:
                logger.exception("failed to update STT language")
        self.emit("language_switch", {"from": prev, "to": lang, "source": source})
        self.publish_state()
        await self.refresh_instructions("language_switch")

    # ── tag-parser callbacks (called synchronously from transcription_node) ──
    def on_language_tag(self, lang: str) -> None:
        if normalize_language(lang) != self.state.active_language:
            self._spawn(self.set_language(lang, source="llm_tag"))

    def on_action_tag(self, action: str) -> None:
        self.state.pending_action = action  # type: ignore[assignment]
        current = self.session.current_speech if self.session is not None else None
        self._pending_action_speech_id = current.id if current is not None else None
        self.emit("pending_action", {"action": action})

    def on_agent_text(self, clean_delta: str) -> None:
        if not clean_delta:
            return
        current = self.session.current_speech if self.session is not None else None
        if current is not None:
            self._speech_text_chars[current.id] = self._speech_text_chars.get(current.id, 0) + len(clean_delta)
        self.emit("agent_text_delta", {"speech_id": current.id if current else None, "delta": clean_delta})

    def agent_spoke_in(self, speech_id: Optional[str]) -> bool:
        return bool(speech_id and self._speech_text_chars.get(speech_id, 0) > 0)

    # ── turn ceiling ─────────────────────────────────────────────────────────
    def count_user_turn(self) -> bool:
        """Called once per finished caller turn, before the LLM replies. True when this
        turn reaches the max-turn limit (the call then wraps up instead of replying)."""
        if self._closing or self.ended.is_set() or self.state.pending_action is not None:
            return False
        self.user_turn_count += 1
        return self.user_turn_count >= self.max_user_turns

    def note_dropped_user_turn(self, text: str, reason: str) -> None:
        if not text.strip():
            return
        entry = {"role": "user", "text": text.strip(), "ts": time.time(), "phase": self.state.context_phase, "language": self.state.active_language, "verified": self.state.verified, "dropped": reason}
        self.state.transcript.append(entry)
        self.emit("transcript_event", entry)

    def close_max_turns(self) -> None:
        self._closing = True
        self.state.end_reason = self.state.end_reason or "MAX_TURNS"
        logger.info("caller turn ceiling (%d) reached — wrapping up", self.max_user_turns)
        from core import silence_lines
        from core.prompts import static_phrases

        self.close_with_llm(
            silence_lines.instruction("max_turns_close", self.state, self.times, self.today),
            static_phrases.max_duration_close(self.state.active_language),
            "max_turns_close",
        )

    @property
    def closing(self) -> bool:
        """The call is wrapping up (a forced goodbye is under way) or has ended: caller
        turns get no reply."""
        return self._closing or self.ended.is_set()

    def close_with_llm(
        self, instructions: str, fallback: str, kind: str, *, deadline_s: float = 12.0, use_llm: bool = True
    ) -> None:
        """A goodbye that cannot be interrupted (LLM-written, or the static `fallback` when
        use_llm is False or the LLM call cannot be scheduled). The hard deadline is armed
        FIRST, so the call ends within `deadline_s` even if no speech ever plays; HANGUP is
        bound to the goodbye's own handle (tag or not), and if that line fails or says
        nothing the static fallback is spoken instead."""
        self._closing = True
        self._spawn(self._hangup_deadline(deadline_s))
        if use_llm and self.session is not None:
            try:
                handle = self.session.generate_reply(instructions=instructions, tool_choice="none", allow_interruptions=False)
            except Exception:
                logger.exception("LLM %s failed — using the static fallback", kind)
            else:
                self.expect_closing_action("HANGUP", getattr(handle, "id", None), fallback=fallback, kind=kind)
                return
        self.speak_static(fallback, kind=kind, action="HANGUP", allow_interruptions=False)

    def reply_after(self, handle: Optional[SpeechHandle], reason: str) -> None:
        """Ask for a FRESH LLM reply once `handle` finishes. LiveKit's automatic tool reply
        reuses the turn's original tool list, so after a phase switch (AUTH -> LOAN) only a
        new generation sees the new tools. Skipped if the handle was interrupted, the call
        is closing, or a newer caller turn has arrived (that turn gets its own reply)."""
        turn = self.user_turn_count

        def _go(h: Any) -> None:
            if getattr(h, "interrupted", False) or self.closing or self.user_turn_count != turn or self.session is None:
                logger.info("%s follow-up reply skipped (interrupted / closing / newer turn)", reason)
                return
            try:
                self.session.generate_reply(tool_choice="auto")
            except Exception:
                logger.exception("%s follow-up reply could not be scheduled", reason)

        if handle is None:
            _go(None)
        else:
            handle.add_done_callback(_go)

    async def _hangup_deadline(self, seconds: float) -> None:
        await asyncio.sleep(seconds)
        if not self.ended.is_set():
            logger.warning("closing line did not end the call within %.0fs — hanging up", seconds)
            await self.end_call()

    # ── pending action execution ─────────────────────────────────────────────
    def _on_speech_created(self, ev: Any) -> None:
        handle = ev.speech_handle
        handle.add_done_callback(self._on_speech_done)

    def expect_closing_action(
        self, action: str, speech_id: Optional[str], *, fallback: Optional[str] = None, kind: str = "closing"
    ) -> None:
        """Run `action` once the speech `speech_id` finishes: the handle that carries the
        closing line. For a dynamic tool reply that is the tool call's OWN handle (LiveKit
        plays the follow-up on it); for a scheduled goodbye, the handle generate_reply
        returned. None = the next agent line that carries text."""
        self._expected_action = ExpectedAction(action, speech_id, fallback, kind)

    def end_after_speech(self, action: str, speech_id: Optional[str]) -> None:
        """Run `action` once the given (already spoken / playing) speech finishes."""
        self.state.pending_action = action  # type: ignore[assignment]
        self._pending_action_speech_id = speech_id
        self.emit("pending_action", {"action": action, "enforced": True})

    def _match_expected(self, handle: SpeechHandle) -> None:
        exp = self._expected_action
        if exp is None or self.ended.is_set():
            return
        spoke = self._speech_text_chars.get(handle.id, 0) > 0
        if not (handle.id == exp.speech_id if exp.speech_id is not None else spoke):
            return  # another speech (an older line still playing, a check-in): not the closing line
        self._expected_action = None
        if handle.interrupted:
            logger.info("closing line interrupted by the caller: %s not enforced", exp.action)
            return  # a tagged pending action on this handle is cancelled below
        if self.state.pending_action is not None:
            return  # the LLM tagged it itself; executed below
        failed = getattr(handle, "exception", lambda: None)() is not None
        if (failed or not spoke) and exp.fallback:
            logger.warning("closing line %s — speaking the static fallback", "failed" if failed else "was empty")
            self.speak_static(exp.fallback, kind=exp.kind, action=exp.action, allow_interruptions=False)
            return
        logger.info("closing line had no <%s> tag; enforcing it", exp.action)
        self.state.pending_action = exp.action  # type: ignore[assignment]
        self._pending_action_speech_id = handle.id
        self.emit("pending_action", {"action": exp.action, "enforced": True})

    def _on_speech_done(self, handle: SpeechHandle) -> None:
        self._match_expected(handle)
        action = self.state.pending_action
        if action is None or self.ended.is_set():
            return
        if self._pending_action_speech_id not in (None, handle.id):
            return
        if handle.interrupted:
            # The caller barged in on the closing/transfer line: keep the call going.
            logger.info("pending %s cancelled: closing line was interrupted", action)
            self.state.pending_action = None
            self._pending_action_speech_id = None
            self._expected_action = None
            self.emit("pending_action", {"action": None, "cancelled": action})
            return
        if self._action_task is None:
            self._expected_action = None
            self._action_task = self._spawn(self.execute_pending_action())

    async def execute_pending_action(self) -> None:
        action = self.state.pending_action
        if action == "TRANSFER":
            self.state.escalate_to_human = True
            self.state.escalation_reason = self.state.escalation_reason or "caller_requested_specialist"
            self.state.end_reason = self.state.end_reason or "TRANSFER"
            self.emit("transfer_event", {"reason": self.state.escalation_reason})
        else:
            self.state.end_reason = self.state.end_reason or "HANGUP"
        await self.end_call()

    async def end_call(self) -> None:
        if self.ended.is_set():
            return
        self.ended.set()
        self.state.ended_at = time.time()
        self.publish_state()
        if self._end_call_cb is not None:
            try:
                await self._end_call_cb()
            except Exception:
                logger.exception("end-call handler failed")

    # ── tool bookkeeping ─────────────────────────────────────────────────────
    def record_tool_event(self, name: str, args: dict[str, Any], result: dict[str, Any], *, mode: str, latency_ms: float) -> None:
        event = {
            "name": name,
            "args": args,
            "result": result,
            "mode": mode,
            "latency_ms": round(latency_ms, 1),
            "ts": time.time(),
            "phase": self.state.context_phase,
        }
        self.state.tool_events.append(event)
        self.state.transcript.append({"role": "tool", "name": name, "text": _tool_summary(name, result), "ts": event["ts"], "mode": mode, "result": result})
        self.emit("tool_event", event)
        self.publish_state()

    # ── session events → transcript + latency ────────────────────────────────
    def _on_user_transcribed(self, ev: Any) -> None:
        self.emit("user_transcript", {"text": ev.transcript, "is_final": ev.is_final, "language": getattr(ev, "language", None)})

    def _on_conversation_item(self, ev: Any) -> None:
        item = ev.item
        role = getattr(item, "role", None)
        if role not in ("user", "assistant"):
            return
        raw = item.text_content or ""
        metrics = dict(getattr(item, "metrics", None) or {})
        now = time.time()
        if role == "user":
            text = raw.strip()
            if not text:
                return
            self._last_user_text = text
            self._last_user_metrics = metrics
            entry = {
                "role": "user",
                "text": text,
                "ts": now,
                "id": item.id,
                "phase": self.state.context_phase,
                "language": self.state.active_language,
                "verified": self.state.verified,
            }
            self.state.transcript.append(entry)
            self.emit("transcript_event", entry)
            return

        clean = strip_control_tags(raw)
        if not clean:
            return
        kind = self._static_texts.get(clean)
        entry = {
            "role": "assistant",
            "text": clean,
            "raw_text": raw,
            "ts": now,
            "id": item.id,
            "language": self.state.active_language,
            "source": "static" if kind else "llm",
            "static_kind": kind,
            "interrupted": bool(getattr(item, "interrupted", False)),
        }
        self.state.transcript.append(entry)
        self.emit("transcript_event", entry)

        e2e = metrics.get("e2e_latency")
        llm_ttft = metrics.get("llm_node_ttft")
        if e2e is not None or llm_ttft is not None:
            self._turn_index += 1
            um = self._last_user_metrics
            metric = LatencyTurnMetric(
                turn_index=self._turn_index,
                eou_delay_ms=round(float(um.get("end_of_turn_delay") or 0.0) * 1000, 1),
                transcription_delay_ms=round(float(um.get("transcription_delay") or 0.0) * 1000, 1),
                llm_ttft_ms=round(float(llm_ttft or 0.0) * 1000, 1),
                tts_ttfb_ms=round(float(metrics.get("tts_node_ttfb") or 0.0) * 1000, 1),
                total_perceived_ms=round(float(e2e or 0.0) * 1000, 1),
                language_code=self.state.active_language,
                source="static" if kind else "llm",
                ts=now,
            )
            self.state.latency_metrics.append(metric)
            self.emit("latency_metric", metric.model_dump())
            self._last_user_metrics = {}

    async def aclose(self) -> None:
        for t in list(self._bg_tasks):
            t.cancel()
        await self.jev.aclose()


def _tool_summary(name: str, result: dict[str, Any]) -> str:
    status = result.get("status", "")
    if name in ("verify_dob", "context_switch"):
        conf = result.get("confidence")
        before = result.get("context_phase_before") or result.get("previous_context")
        after = result.get("context_phase_after") or result.get("current_context")
        hop = f" · {before} → {after}" if before and after and before != after else ""
        return f"DOB check → {status}" + (f" (confidence {conf:.2f})" if isinstance(conf, (int, float)) else "") + hop
    if name == "send_payment_link":
        return f"Payment link → {status}" + (f" [{result.get('error')}]" if result.get("error") else "")
    if name == "record_promise_to_pay":
        date = result.get("promised_date")
        return f"Promise to pay → {date} ({status})" if date else f"Promise to pay → {status}"
    return f"{name} → {status}"
