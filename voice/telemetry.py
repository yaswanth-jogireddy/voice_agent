"""Ordered LiveKit DataChannel publisher (topic="telemetry") + console latency log.

Every CallController event (transcript_event, state_update, tool_event,
latency_metric, transfer_event, call_outcome, ...) is queued and published in
order by a single consumer task, so the UI never sees events out of order.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from livekit import rtc

logger = logging.getLogger("lumen.telemetry")

TOPIC = "telemetry"
MAX_PACKET_BYTES = 14_000  # stay under LiveKit's ~15 KiB reliable-packet guidance


class TelemetryPublisher:
    def __init__(self, room: rtc.Room | None) -> None:
        self.room = room
        self._queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="telemetry-publisher")

    def sink(self, event_type: str, data: dict[str, Any]) -> None:
        if event_type == "latency_metric":
            logger.info(
                "turn %s latency: total=%sms (eou=%s stt=%s llm_ttft=%s tts_ttfb=%s) [%s]",
                data.get("turn_index"), data.get("total_perceived_ms"), data.get("eou_delay_ms"),
                data.get("transcription_delay_ms"), data.get("llm_ttft_ms"), data.get("tts_ttfb_ms"), data.get("source"),
            )
        elif event_type == "tool_event":
            logger.info("tool %s (%s, %sms) -> %s", data.get("name"), data.get("mode"), data.get("latency_ms"), data.get("result", {}).get("status"))
        elif event_type == "transcript_event":
            logger.info("%s: %s", data.get("role"), data.get("text"))
        self._queue.put_nowait(data)

    async def _publish(self, data: dict[str, Any]) -> None:
        if self.room is None or not self.room.isconnected():
            return
        payload = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
        if len(payload) > MAX_PACKET_BYTES and isinstance(data.get("prompt"), str):
            # a (user-edited) prompt too big for one packet: send it in ordered parts
            text, size = data["prompt"], 3000  # chars; <= 4 bytes each in UTF-8 + envelope
            parts = [text[i : i + size] for i in range(0, len(text), size)] or [""]
            prompt_id = f"p{int(data.get('ts', 0) * 1000)}"
            for i, chunk in enumerate(parts):
                await self._send({**data, "prompt": chunk, "prompt_id": prompt_id, "part": i, "parts": len(parts)})
            return
        if len(payload) > MAX_PACKET_BYTES:
            slim = {k: v for k, v in data.items() if k not in ("transcript", "result", "args", "latency_metrics")}
            slim["truncated"] = True
            payload = json.dumps(slim, ensure_ascii=False, default=str).encode("utf-8")
            if len(payload) > MAX_PACKET_BYTES:
                payload = json.dumps({"type": data.get("type"), "ts": data.get("ts"), "truncated": True}).encode("utf-8")
        await self._send_bytes(payload)

    async def _send(self, data: dict[str, Any]) -> None:
        await self._send_bytes(json.dumps(data, ensure_ascii=False, default=str).encode("utf-8"))

    async def _send_bytes(self, payload: bytes) -> None:
        try:
            await self.room.local_participant.publish_data(payload, reliable=True, topic=TOPIC)  # type: ignore[union-attr]
        except Exception as e:  # never break the call because the UI is gone
            logger.debug("telemetry publish failed: %s", e)

    async def _run(self) -> None:
        while True:
            data = await self._queue.get()
            if data is None:
                return
            await self._publish(data)

    async def flush(self, timeout: float = 2.0) -> None:
        """Drain everything queued so far (used before deleting the room)."""
        deadline = asyncio.get_running_loop().time() + timeout
        while not self._queue.empty() and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.02)

    async def aclose(self) -> None:
        if self._task is not None:
            self._queue.put_nowait(None)
            try:
                await asyncio.wait_for(self._task, timeout=2.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                self._task.cancel()
