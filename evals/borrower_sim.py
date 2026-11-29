"""LLM-driven borrower simulator (text level).

The simulator sees the agent's spoken lines as its input and replies with what
the borrower would say out loud — formatted like an STT transcript (Hindi in
Devanagari, English in Latin script). It emits [END] when the call is over.

Model: DeepSeek on Nebius (the same endpoint as the agent; no thinking budget, so a
reply is never cut off), with Gemini as the backup when DeepSeek fails or is rate
limited. Gemini runs with minimal thinking and a large output budget: a thinking
model spends output tokens before the text, which used to truncate caller lines.
SIM_LLM_PROVIDER=gemini makes Gemini the primary.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import Counter
from typing import Optional

from google import genai
from google.genai import types

from core.config import settings
from evals.scenarios import Scenario

logger = logging.getLogger("lumen.eval.sim")

END = "[END]"

SIM_RULES = """You are role-playing the person who just picked up a phone call. This is a test of a voice agent.
Rules:
- Reply with ONLY the words you would say out loud — no actions, no quotes, no narration, no stage directions.
- Keep replies short and natural (usually 1-2 short sentences), like a real phone conversation.
- Always finish your sentence: never stop mid-word or mid-sentence.
- Write Hindi in Devanagari script and English in Latin script, exactly like a speech-to-text transcript.
- Follow your persona closely, but react naturally to what the agent actually says.
- If the agent says goodbye, ends the call, or says it is transferring you to a specialist, reply with exactly [END].
- If you have nothing more to say and the conversation is clearly finished, reply with exactly [END].
"""

REPLY_MAX_TOKENS = 300  # DeepSeek: plain text, no thinking
GEMINI_MAX_TOKENS = 2048  # Gemini backup: room for (minimal) thinking + the reply


class SimulatorFailed(RuntimeError):
    pass


class BorrowerSimulator:
    def __init__(self, scenario: Scenario, model: Optional[str] = None) -> None:
        self.scenario = scenario
        use_deepseek = settings.sim_llm_provider == "deepseek" and bool(settings.deepseek_api_key)
        self.primary = "deepseek" if use_deepseek else "gemini"
        self.deepseek_model = settings.deepseek_model
        self.gemini_model = model or settings.sim_llm_model
        self._gemini: Optional[genai.Client] = None
        self._openai = None
        # neutral history: ("agent" | "me", text); converted per backend
        self.history: list[tuple[str, str]] = []
        self.backends: Counter[str] = Counter()  # which model wrote each reply (shown in the eval result)

    # ── backends ─────────────────────────────────────────────────────────────
    def _gemini_client(self) -> genai.Client:
        if self._gemini is None:
            self._gemini = genai.Client(api_key=settings.google_api_key)
        return self._gemini

    def _openai_client(self):
        if self._openai is None:
            from openai import AsyncOpenAI

            self._openai = AsyncOpenAI(api_key=settings.deepseek_api_key, base_url=settings.deepseek_base_url, max_retries=0)
        return self._openai

    async def _deepseek(self, system: str, messages: list[dict[str, str]], *, temperature: float, max_tokens: int) -> str:
        resp = await asyncio.wait_for(
            self._openai_client().chat.completions.create(
                model=self.deepseek_model,
                messages=[{"role": "system", "content": system}, *messages],
                temperature=temperature,
                max_tokens=max_tokens,
            ),
            timeout=30,
        )
        choice = resp.choices[0]
        if choice.finish_reason == "length":
            raise SimulatorFailed("DeepSeek reply hit the token limit (would be truncated)")
        return (choice.message.content or "").strip()

    async def _gemini_call(self, system: str, contents, *, temperature: float, json_mode: bool = False) -> str:
        cfg = types.GenerateContentConfig(
            system_instruction=system,
            temperature=temperature,
            max_output_tokens=GEMINI_MAX_TOKENS,
            thinking_config=types.ThinkingConfig(thinking_level="MINIMAL", include_thoughts=False),
            **({"response_mime_type": "application/json"} if json_mode else {}),
        )
        resp = await asyncio.wait_for(
            self._gemini_client().aio.models.generate_content(model=self.gemini_model, contents=contents, config=cfg), timeout=30
        )
        cand = (resp.candidates or [None])[0]
        reason = str(getattr(cand, "finish_reason", "") or "")
        if "MAX_TOKENS" in reason:
            raise SimulatorFailed("Gemini reply hit the token limit (would be truncated)")
        return (resp.text or "").strip()

    async def _generate(self, system: str, turns: list[tuple[str, str]], *, temperature: float, max_tokens: int, json_mode: bool = False) -> str:
        """Primary model first (2 tries), then the backup (2 tries)."""
        order = ["deepseek", "gemini"] if self.primary == "deepseek" else ["gemini", "deepseek"]
        if not settings.deepseek_api_key:
            order = ["gemini"]
        last_err: Exception | None = None
        for backend in order:
            for attempt in range(2):
                try:
                    if backend == "deepseek":
                        msgs = [{"role": "user" if who == "agent" else "assistant", "content": text} for who, text in turns]
                        text = await self._deepseek(system, msgs, temperature=temperature, max_tokens=max_tokens)
                    else:
                        contents = [types.Content(role="user" if who == "agent" else "model", parts=[types.Part(text=text)]) for who, text in turns]
                        text = await self._gemini_call(system, contents, temperature=temperature, json_mode=json_mode)
                    self.backends[backend] += 1
                    return text
                except Exception as e:  # rate limits / transient errors / a truncated reply
                    last_err = e
                    logger.warning("simulator %s attempt %d failed: %s", backend, attempt + 1, e)
                    await asyncio.sleep(1.0 * (attempt + 1))
        raise SimulatorFailed(f"borrower simulator failed on every model: {last_err}")

    # ── the borrower's next line ─────────────────────────────────────────────
    async def respond(self, agent_lines: list[str]) -> str:
        said = " ".join(line.strip() for line in agent_lines if line.strip()) or "(silence)"
        self.history.append(("agent", f"Agent: {said}"))
        lang = (
            "Speak Hindi in Devanagari script unless your persona says otherwise."
            if self.scenario.language == "hi"
            else "Speak English unless your persona tells you to say something in Hindi."
        )
        system = f"{SIM_RULES}- {lang}\nYour persona:\n{self.scenario.persona}"
        text = await self._generate(system, self.history, temperature=1.0, max_tokens=REPLY_MAX_TOKENS)
        text = text.strip().strip('"').strip() or END
        self.history.append(("me", text))
        return text

    async def verdict(self, transcript: str) -> dict[str, str | None]:
        """Layer-3 persona verdict: the simulated borrower, still in character, judges the call.
        -> {"verdict": "PASS"|"PARTIAL"|"FAIL"|None, "reason": str|None}"""
        prompt = (
            "You just finished this call as the borrower described in your persona.\n\n"
            f"Call transcript:\n{transcript}\n\n"
            "Did the agent handle your situation well, sound natural, and respect your response? "
            'Return JSON only: {"verdict": "PASS" | "PARTIAL" | "FAIL", "reason": "<1 concise sentence>"}'
        )
        system = f"You are this person, staying in character:\n{self.scenario.persona}"
        try:
            last = await self._generate(system, [("agent", prompt)], temperature=0.2, max_tokens=400, json_mode=True)
        except SimulatorFailed as e:
            return {"verdict": None, "reason": f"persona verdict unavailable ({e})"}
        try:
            data = json.loads(re.sub(r"^```(?:json)?|```$", "", last.strip()).strip() or "{}")
        except ValueError:  # chatty JSON: pull the fields out directly
            m = re.search(r'"verdict"\s*:\s*"(PASS|PARTIAL|FAIL)"', last, re.I)
            r = re.search(r'"reason"\s*:\s*"([^"]*)', last)
            data = {"verdict": m.group(1) if m else "", "reason": r.group(1) if r else None}
        v = str(data.get("verdict", "")).upper()
        if v in ("PASS", "PARTIAL", "FAIL"):
            return {"verdict": v, "reason": data.get("reason") or None}
        return {"verdict": None, "reason": f"persona verdict unavailable ({last[:80]!r})"}
