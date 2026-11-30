"""Silence watchdog. Every line here is written by the LLM in context (design rule:
after the static greeting only TOOL responses are static); the static phrase is used
only if the LLM call fails. The instructions are editable (Prompt -> Silence lines,
core/silence_lines.py) and the timing comes from Engine & Voice Config:

  * silence_checkin_s of silence after the agent finishes -> LLM check-in ("…are you still there?")
  * silence_hangup_s more silence -> LLM goodbye, not interruptible; the hang-up is
    enforced after it (tag or not), end_reason=SILENCE_TIMEOUT
  * max_call_s total call duration -> LLM wrap-up + enforced hang-up (MAX_DURATION)

SILENCE_CHECKIN_MODE=static restores the fixed phrases.

The timer only runs while nobody is talking and the agent is idle (not speaking,
not thinking/running a tool, no queued speech, no pending hang-up).
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from livekit.agents import AgentSession

from core import silence_lines
from core.config import settings
from core.controller import CallController
from core.prompts import static_phrases as phrases

logger = logging.getLogger("lumen.silence")


class SilenceManager:
    def __init__(
        self,
        session: AgentSession,
        ctl: CallController,
        *,
        checkin_s: float,
        hangup_s: float,
        max_duration_s: float,
        tick_s: float = 0.25,
    ) -> None:
        self.session = session
        self.ctl = ctl
        self.checkin_s = checkin_s
        self.hangup_s = hangup_s
        self.max_duration_s = max_duration_s
        self.tick_s = tick_s
        self.agent_state = "initializing"
        self.user_state = "listening"
        self.quiet_since = time.monotonic()
        self.stage = 0  # 0 = normal, 1 = checked in, 2 = closing
        self.started = time.monotonic()
        self._task: asyncio.Task | None = None
        self._wrapped_up = False
        self.times = silence_lines.timing(checkin_s, hangup_s, max_duration_s, ctl.max_user_turns)
        ctl.times = self.times

    def instruction(self, name: str) -> str:
        """The editable instruction for this event, rendered for the call right now."""
        return silence_lines.instruction(name, self.ctl.state, self.times, self.ctl.today)

    def start(self) -> None:
        # the watchdog is attached after session start + the greeting: begin from the live
        # states, not the constructor's "initializing" (which would never count as idle)
        self.agent_state = getattr(self.session, "agent_state", None) or self.agent_state
        self.user_state = getattr(self.session, "user_state", None) or self.user_state
        self.session.on("agent_state_changed", self._on_agent_state)
        self.session.on("user_state_changed", self._on_user_state)
        # the caller hanging up closes the session well before job shutdown (which uploads the
        # session report first): stop here, or a check-in fires into a closed session
        self.session.on("close", self._on_close)
        self.started = time.monotonic()
        self.quiet_since = time.monotonic()
        self._task = asyncio.create_task(self._run(), name="silence-manager")

    def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    def _on_close(self, _ev: Any) -> None:
        self.stop()

    def _on_agent_state(self, ev: Any) -> None:
        self.agent_state = ev.new_state
        self.quiet_since = time.monotonic()

    def _on_user_state(self, ev: Any) -> None:
        self.user_state = ev.new_state
        self.quiet_since = time.monotonic()
        if ev.new_state == "speaking" and self.stage == 1:
            self.stage = 0  # caller is back: forget the check-in

    def _busy(self) -> bool:
        return (
            self.agent_state in ("speaking", "thinking", "initializing")
            or self.user_state == "speaking"
            or self.session.current_speech is not None
            or self.ctl.state.pending_action is not None
        )

    async def _run(self) -> None:
        try:
            while not self.ctl.ended.is_set():
                await asyncio.sleep(self.tick_s)
                now = time.monotonic()
                lang = self.ctl.state.active_language

                if not self._wrapped_up and now - self.started >= self.max_duration_s:
                    self._wrapped_up = True
                    self.stage = 2
                    self.ctl.state.end_reason = self.ctl.state.end_reason or "MAX_DURATION"
                    logger.info("max call duration reached — wrapping up")
                    self._closing_line(
                        "max_duration_close",
                        phrases.max_duration_close(lang),
                        "max_duration_close",
                    )
                    continue

                if self._busy():
                    self.quiet_since = now
                    continue
                quiet = now - self.quiet_since
                if self.stage == 0 and quiet >= self.checkin_s:
                    self.stage = 1
                    logger.info("%.0fs silence — checking in (%s)", quiet, settings.silence_checkin_mode)
                    if settings.silence_checkin_mode == "static":
                        self.ctl.speak_static(phrases.silence_checkin(lang), kind="silence_checkin")
                    else:
                        self._llm_line(
                            "silence_checkin",
                            phrases.silence_checkin(lang),
                            "silence_checkin",
                        )
                    self.quiet_since = now
                elif self.stage == 1 and quiet >= self.hangup_s:
                    self.stage = 2
                    logger.info("%.0fs more silence — disconnecting", quiet)
                    self.ctl.state.end_reason = self.ctl.state.end_reason or "SILENCE_TIMEOUT"
                    self._closing_line(
                        "silence_close",
                        phrases.silence_close(lang),
                        "silence_close",
                    )
        except asyncio.CancelledError:
            pass

    # ── LLM-written lines (static phrase only as the failure fallback) ───────
    def _llm_line(self, name: str, fallback: str, kind: str, *, allow_interruptions: bool = True) -> None:
        try:
            handle = self.session.generate_reply(
                instructions=self.instruction(name), tool_choice="none", allow_interruptions=allow_interruptions
            )
        except Exception:
            logger.exception("LLM %s failed — using the static fallback", kind)
            self.ctl.speak_static(fallback, kind=kind, allow_interruptions=allow_interruptions)
            return
        # LiveKit reports a failed generation on the handle, not by raising: if the check-in
        # errored or said nothing, play the static line once, but only if nothing moved on
        # meanwhile (same stage, no new caller turn, call still up).
        stage, turn = self.stage, self.ctl.user_turn_count

        def _check(h: Any) -> None:
            if self.ctl.ended.is_set() or self.ctl.closing or self.stage != stage or self.ctl.user_turn_count != turn:
                return
            if getattr(h, "interrupted", False):
                return
            failed = getattr(h, "exception", lambda: None)() is not None
            if failed or not self.ctl.agent_spoke_in(getattr(h, "id", None)):
                logger.warning("%s %s — speaking the static fallback", kind, "failed" if failed else "said nothing")
                self.ctl.speak_static(fallback, kind=kind, allow_interruptions=allow_interruptions)

        if handle is not None and hasattr(handle, "add_done_callback"):
            handle.add_done_callback(_check)

    def _closing_line(self, name: str, fallback: str, kind: str) -> None:
        """A goodbye that cannot be interrupted; the hard hang-up deadline is armed BEFORE
        any speech, the hang-up follows the line even if the model forgets <HANGUP>, and
        a failed / empty LLM goodbye falls back to the static line."""
        self.ctl.close_with_llm(
            self.instruction(name), fallback, kind, use_llm=settings.silence_checkin_mode != "static"
        )
