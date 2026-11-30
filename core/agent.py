"""LumenAgent — the single LiveKit Agent used by BOTH the voice worker and the evals.

Pipeline hooks (no hidden word triggers: what the model does comes from the prompt and
the tools; the code only reads the control tags the prompt defines):
  on_user_turn_completed  counts caller turns; at the max-turn limit (Engine & Voice
                      Config) the call wraps up instead of replying
  llm_node            records exactly what the model saw and produced (Traces)
  transcription_node  observes control tags (language / HANGUP / TRANSFER) and keeps
                      the raw tagged text flowing into chat history, so the model keeps
                      seeing its own output format turn after turn
  tts_node            strips every control tag (zero leak) and retunes Smallest's
                      language from the opening <LANG:..> tag BEFORE the TTS stream
                      opens (the plugin snapshots options per stream)
"""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterable, AsyncIterator
from typing import Any

from livekit import rtc
from livekit.agents import Agent, ModelSettings, StopResponse, llm

from core.controller import CallController
from core.prompt_engine import render_auth
from core.tag_parser import StreamingTagParser
from core.tools import tools_for
from core.trace import serialize_chat_ctx

logger = logging.getLogger("lumen.agent")


def _chunk_parts(chunk: Any) -> tuple[str, list[dict[str, str]]]:
    """(text, tool calls) carried by one llm_node chunk."""
    if isinstance(chunk, str):
        return chunk, []
    delta = getattr(chunk, "delta", None)
    if delta is None:
        return "", []
    calls = [{"name": c.name, "arguments": c.arguments} for c in (delta.tool_calls or [])]
    return delta.content or "", calls


# One-time silent lead-in before the very first TTS frame of a call: gives Chrome's WebRTC
# audio sink / NetEQ jitter buffer 200 ms to open and drain any initial packet burst on
# silence instead of time-stretching (rushing) or clipping the greeting's opening word.
GREETING_SILENCE_LEAD_IN_MS = 200


def _silence_frame(sample_rate: int, num_channels: int, ms: int = GREETING_SILENCE_LEAD_IN_MS) -> rtc.AudioFrame:
    samples = max(1, sample_rate * ms // 1000)
    return rtc.AudioFrame(
        data=bytes(samples * num_channels * 2),
        sample_rate=sample_rate,
        num_channels=num_channels,
        samples_per_channel=samples,
    )


class LumenAgent(Agent):
    def __init__(self, ctl: CallController) -> None:
        # tools per module (core/prompts/tools/*.j2) with their Input text, built once per call
        tool_sets = {"AUTH": tools_for("AUTH", ctl.today), "LOAN": tools_for("LOAN", ctl.today)}
        super().__init__(instructions=render_auth(ctl.state, ctl.today), tools=list(tool_sets["AUTH"]))
        self.ctl = ctl
        ctl.tool_sets = tool_sets
        self._audio_primed = False

    # ── turn ceiling: a counter (Engine & Voice Config), never the caller's words ──
    async def on_user_turn_completed(self, turn_ctx: llm.ChatContext, new_message: llm.ChatMessage) -> None:
        if self.ctl.closing:
            # a forced goodbye is playing (max turns / silence / max duration) or the call
            # ended: no stray LLM reply; the turn stays in the call transcript
            self.ctl.note_dropped_user_turn(new_message.text_content or "", "closing")
            raise StopResponse()
        if not self.ctl.count_user_turn():
            return
        # StopResponse drops this turn from the chat; keep it in the call transcript
        self.ctl.note_dropped_user_turn(new_message.text_content or "", "max_turns")
        self.ctl.close_max_turns()
        raise StopResponse()

    # ── LLM: record what the model saw and produced ──────────────────────────
    async def llm_node(
        self, chat_ctx: llm.ChatContext, tools: list[llm.Tool], model_settings: ModelSettings
    ) -> AsyncIterator[llm.ChatChunk | str]:
        gen = self._start_generation(chat_ctx)
        # record exactly what the model produced, with timing (Traces / Playground / evals)
        t0 = time.perf_counter()
        self.ctl.llm_generations.append(gen)
        gen["cancelled"] = True  # cleared when the stream completes (a discarded preemptive run stays flagged)
        try:
            async for chunk in Agent.default.llm_node(self, chat_ctx, tools, model_settings):
                text, calls = _chunk_parts(chunk)
                if gen["ttft_ms"] is None and (text or calls):
                    gen["ttft_ms"] = round((time.perf_counter() - t0) * 1000, 1)
                if text:
                    gen["raw_output"] += text
                gen["tool_calls"].extend(calls)
                yield chunk
            gen["cancelled"] = False
        finally:
            gen["total_ms"] = round((time.perf_counter() - t0) * 1000, 1)

    def _start_generation(self, chat_ctx: llm.ChatContext) -> dict:
        state = self.ctl.state
        return {
            "ts": time.time(),
            "rendered_prompt": self.instructions,
            "messages": serialize_chat_ctx(chat_ctx),
            "raw_output": "",
            "tool_calls": [],
            "ttft_ms": None,
            "total_ms": None,
            "model": self.ctl.llm_label,
            "cancelled": False,
            "phase": state.context_phase,
            "language": state.active_language,
        }

    # ── Transcript: observe tags, keep raw text for chat history ─────────────
    async def transcription_node(
        self, text: AsyncIterable[str], model_settings: ModelSettings
    ) -> AsyncIterator[str]:
        parser = StreamingTagParser(
            default_language=self.ctl.state.active_language,
            on_language=self.ctl.on_language_tag,
            on_action=self.ctl.on_action_tag,
        )
        async for delta in text:
            self.ctl.on_agent_text(parser.feed(delta))
            yield delta
        self.ctl.on_agent_text(parser.finish())

    # ── TTS: strip tags, pick the TTS language before the stream opens ──────
    async def tts_node(
        self, text: AsyncIterable[str], model_settings: ModelSettings
    ) -> AsyncIterator[rtc.AudioFrame]:
        parser = StreamingTagParser(default_language=self.ctl.state.active_language)
        source = text.__aiter__()
        head: list[str] = []
        exhausted = False
        while not parser.prefix_resolved:
            try:
                delta = await source.__anext__()
            except StopAsyncIteration:
                exhausted = True
                break
            clean = parser.feed(delta)
            if clean:
                head.append(clean)
        if exhausted:
            tail = parser.finish()
            if tail:
                head.append(tail)
        self.ctl.apply_tts_language(parser.language)

        async def clean_stream() -> AsyncIterator[str]:
            for chunk in head:
                yield chunk
            if exhausted:
                return
            async for delta in source:
                clean = parser.feed(delta)
                if clean:
                    yield clean
            tail = parser.finish()
            if tail:
                yield tail

        async for frame in Agent.default.tts_node(self, clean_stream(), model_settings):
            if not self._audio_primed:
                self._audio_primed = True
                yield _silence_frame(frame.sample_rate, frame.num_channels)
            yield frame
