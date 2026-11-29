"""LLM-driven borrower simulator (text level).

The simulator sees the agent's spoken lines as its input and replies with what
the borrower would say out loud — formatted like an STT transcript (Hindi in
Devanagari, English in Latin script). It emits [END] when the call is over.
"""

from __future__ import annotations

import asyncio
import json
import re

from google import genai
from google.genai import types

from core.config import settings
from evals.scenarios import Scenario

END = "[END]"

SIM_RULES = """You are role-playing the person who just picked up a phone call. This is a test of a voice agent.
Rules:
- Reply with ONLY the words you would say out loud — no actions, no quotes, no narration, no stage directions.
- Keep replies short and natural (usually 1-2 short sentences), like a real phone conversation.
- Write Hindi in Devanagari script and English in Latin script, exactly like a speech-to-text transcript.
- Follow your persona closely, but react naturally to what the agent actually says.
- If the agent says goodbye, ends the call, or says it is transferring you to a specialist, reply with exactly [END].
- If you have nothing more to say and the conversation is clearly finished, reply with exactly [END].
"""


class BorrowerSimulator:
    def __init__(self, scenario: Scenario, model: str | None = None) -> None:
        self.scenario = scenario
        self.model = model or settings.sim_llm_model
        self.client = genai.Client(api_key=settings.google_api_key)
        self.history: list[types.Content] = []

    async def respond(self, agent_lines: list[str]) -> str:
        said = " ".join(line.strip() for line in agent_lines if line.strip()) or "(silence)"
        self.history.append(types.Content(role="user", parts=[types.Part(text=f"Agent: {said}")]))
        cfg = types.GenerateContentConfig(
            system_instruction=f"{SIM_RULES}\nYour persona:\n{self.scenario.persona}",
            temperature=1.0,
            max_output_tokens=200,
        )
        last_err: Exception | None = None
        for attempt in range(4):
            try:
                resp = await asyncio.wait_for(
                    self.client.aio.models.generate_content(model=self.model, contents=self.history, config=cfg), timeout=30
                )
                text = (resp.text or "").strip().strip('"').strip()
                if not text:
                    text = END
                self.history.append(types.Content(role="model", parts=[types.Part(text=text)]))
                return text
            except Exception as e:  # rate limits / transient errors
                last_err = e
                await asyncio.sleep(1.5 * (attempt + 1))
        raise RuntimeError(f"borrower simulator failed: {last_err}")

    async def verdict(self, transcript: str) -> dict[str, str | None]:
        """Layer-3 persona verdict: the simulated borrower, still in character, judges the call.
        -> {"verdict": "PASS"|"PARTIAL"|"FAIL"|None, "reason": str|None}"""
        prompt = (
            "You just finished this call as the borrower described in your persona.\n\n"
            f"Call transcript:\n{transcript}\n\n"
            "Did the agent handle your situation well, sound natural, and respect your response? "
            'Return JSON only: {"verdict": "PASS" | "PARTIAL" | "FAIL", "reason": "<1 concise sentence>"}'
        )
        cfg = types.GenerateContentConfig(
            system_instruction=f"You are this person, staying in character:\n{self.scenario.persona}",
            temperature=0.2,
            max_output_tokens=1024,  # thinking models spend part of the budget before the JSON
            response_mime_type="application/json",
        )
        last = ""
        for attempt in range(3):
            try:
                resp = await asyncio.wait_for(
                    self.client.aio.models.generate_content(model=self.model, contents=prompt, config=cfg), timeout=30
                )
                last = (resp.text or "").strip()
                try:
                    data = json.loads(last or "{}")
                except ValueError:  # truncated / chatty JSON: pull the fields out directly
                    m = re.search(r'"verdict"\s*:\s*"(PASS|PARTIAL|FAIL)"', last, re.I)
                    r = re.search(r'"reason"\s*:\s*"([^"]*)', last)
                    data = {"verdict": m.group(1) if m else "", "reason": r.group(1) if r else None}
                v = str(data.get("verdict", "")).upper()
                if v in ("PASS", "PARTIAL", "FAIL"):
                    return {"verdict": v, "reason": data.get("reason") or None}
            except Exception:
                pass
            await asyncio.sleep(1.5 * (attempt + 1))
        return {"verdict": None, "reason": f"persona verdict unavailable ({last[:80]!r})" if last else "persona verdict unavailable"}
