"""A deterministic stand-in LLM for offline integration tests of the LiveKit plumbing."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from typing import Any, Union

from livekit.agents import llm
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS, NOT_GIVEN, APIConnectOptions

ToolCall = tuple[str, dict[str, Any]]
Response = Union[str, ToolCall]
Responder = Callable[[llm.ChatContext, list], Response]


class ScriptedLLM(llm.LLM):
    def __init__(self, responder: Responder) -> None:
        super().__init__()
        self.responder = responder
        self.requests: list[llm.ChatContext] = []

    @property
    def model(self) -> str:
        return "scripted"

    def chat(
        self,
        *,
        chat_ctx: llm.ChatContext,
        tools: list | None = None,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
        parallel_tool_calls: Any = NOT_GIVEN,
        tool_choice: Any = NOT_GIVEN,
        extra_kwargs: Any = NOT_GIVEN,
        **_: Any,
    ) -> llm.LLMStream:
        self.requests.append(chat_ctx.copy())
        return _ScriptedStream(self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options)


class _ScriptedStream(llm.LLMStream):
    async def _run(self) -> None:
        out = self._llm.responder(self._chat_ctx, self._tools)  # type: ignore[attr-defined]
        rid = uuid.uuid4().hex[:8]
        if isinstance(out, str):
            for i in range(0, len(out), 5):  # small chunks: exercises split-tag parsing
                self._event_ch.send_nowait(
                    llm.ChatChunk(id=rid, delta=llm.ChoiceDelta(role="assistant", content=out[i : i + 5]))
                )
        else:
            name, args = out
            call = llm.FunctionToolCall(name=name, arguments=json.dumps(args), call_id=f"call_{rid}")
            self._event_ch.send_nowait(llm.ChatChunk(id=rid, delta=llm.ChoiceDelta(role="assistant", tool_calls=[call])))


def last_user_text(chat_ctx: llm.ChatContext) -> str:
    for item in reversed(chat_ctx.items):
        if getattr(item, "type", None) == "message" and item.role == "user":
            return (item.text_content or "").lower()
    return ""


def last_item_is_tool_output(chat_ctx: llm.ChatContext) -> bool:
    return bool(chat_ctx.items) and getattr(chat_ctx.items[-1], "type", None) == "function_call_output"


def system_text(chat_ctx: llm.ChatContext) -> str:
    return "\n".join(
        (i.text_content or "") for i in chat_ctx.items if getattr(i, "type", None) == "message" and i.role in ("system", "developer")
    )
