"""Silence & time-out lines: what the LLM is told when the caller goes quiet or the call
runs long. The LLM writes the actual words in context; these are its instructions.

Edited in the Prompt tab -> core/prompts/silence/<name>.j2 (shipped: <name>.default.j2).
Jinja over the call variables (AUTH-only until the caller is verified, so nothing can
leak) plus the timing from Engine & Voice Config: {{ silent_seconds }},
{{ hangup_seconds }}, {{ max_call_minutes }}, {{ max_user_turns }}. A failing or empty render falls back to
the shipped default. The code always appends the language-tag / no-tool sentence.
"""

from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from jinja2 import TemplateSyntaxError, meta

from core.formatters import JINJA_GLOBALS
from core.models import Borrower, CallState
from core.prompt_engine import PROMPTS_DIR, make_env
from core.storage import write_text_atomic

logger = logging.getLogger("lumen.silence_lines")

DEFAULTS_DIR: Path = PROMPTS_DIR / "silence"
EDIT_DIR: Path = PROMPTS_DIR / "silence"


@dataclass(frozen=True)
class Line:
    name: str
    title: str
    when: str
    closes_call: bool


LINES: tuple[Line, ...] = (
    Line("silence_checkin", "Are you still there?", "After {silent_seconds} s of silence once Rhea has finished speaking.", False),
    Line("silence_close", "Silence goodbye", "After {hangup_seconds} s more silence. Not interruptible; the call hangs up after it.", True),
    Line("max_duration_close", "Max call length", "When the call reaches {max_call_minutes} min. Not interruptible; the call hangs up after it.", True),
    Line("max_turns_close", "Max caller turns", "After {max_user_turns} caller turns. Not interruptible; the call hangs up after it.", True),
)
NAMES = tuple(l.name for l in LINES)
TIMING_VARS = {
    "silent_seconds": "Seconds of silence before the check-in (Engine & Voice Config)",
    "hangup_seconds": "Further seconds of silence before the goodbye",
    "max_call_minutes": "Maximum call length in minutes",
    "max_user_turns": "Caller turns before the call wraps up",
}

_env = make_env()


class SilenceLineError(ValueError):
    pass


def _default_path(name: str) -> Path:
    return DEFAULTS_DIR / f"{name}.default.j2"


def _edit_path(name: str) -> Path:
    return EDIT_DIR / f"{name}.j2"


def _check_name(name: str) -> None:
    if name not in NAMES:
        raise KeyError(name)


def default_source(name: str) -> str:
    return _default_path(name).read_text(encoding="utf-8")


def source(name: str) -> str:
    p = _edit_path(name)
    return p.read_text(encoding="utf-8") if p.exists() else default_source(name)


def timing(checkin_s: float, hangup_s: float, max_call_s: float, max_user_turns: float = 16) -> dict[str, Any]:
    minutes = max_call_s / 60
    return {
        "silent_seconds": int(round(checkin_s)),
        "hangup_seconds": int(round(hangup_s)),
        "max_call_minutes": int(minutes) if minutes == int(minutes) else round(minutes, 1),
        "max_user_turns": int(round(max_user_turns)),
    }


def suffix(language: str) -> str:
    return f"Start with the language tag for the current call language ({language}). Do not call any tool."


def _ctx(state: CallState, today: Optional[dt.date], times: dict[str, Any]) -> dict[str, Any]:
    from core.tool_config import context_for

    return context_for(state, today, **times)


def _render(src: str, ctx: dict[str, Any]) -> str:
    return " ".join(_env.from_string(src).render(**ctx).split())


def instruction(name: str, state: CallState, times: dict[str, Any], today: Optional[dt.date] = None) -> str:
    """The exact instruction sent to the LLM for this event."""
    _check_name(name)
    ctx = _ctx(state, today, times)
    text = ""
    try:
        text = _render(source(name), ctx)
        if not text:
            logger.warning("silence/%s.j2 renders empty; using the default", name)
    except Exception:
        logger.exception("silence/%s.j2 failed; using the default", name)
    if not text:
        text = _render(default_source(name), ctx)
    return f"{text} {suffix(state.active_language)}"


def _known() -> set[str]:
    from core import prompt_store

    return {v["name"] for v in prompt_store.VARIABLES} | {"current_context", "today_spoken", "today_weekday"} | set(JINJA_GLOBALS) | set(TIMING_VARS)


def _check(src: str) -> list[str]:
    try:
        ast = _env.parse(src)
        undeclared = meta.find_undeclared_variables(ast)  # compiles: an unknown filter raises here
    except TemplateSyntaxError as e:  # includes TemplateAssertionError
        raise SilenceLineError(f"line {e.lineno}: {e.message}") from e
    unknown = undeclared - _known()
    return [f"'{n}' is not a call variable (renders empty)" for n in sorted(unknown)]


def doc() -> dict[str, Any]:
    lines = []
    for l in LINES:
        src = source(l.name)
        lines.append({"name": l.name, "title": l.title, "when": l.when, "closes_call": l.closes_call, "content": src, "modified": src != default_source(l.name)})
    return {"lines": lines, "timing_variables": [{"name": k, "description": v} for k, v in TIMING_VARS.items()]}


def preview(borrower: Borrower, sources: Optional[dict[str, str]], times: dict[str, Any], today: Optional[dt.date] = None) -> dict[str, Any]:
    """Per line: the instruction as sent before (AUTH) and after (LOAN) verification. Never raises."""
    out: dict[str, Any] = {}
    for l in LINES:
        src = (sources or {}).get(l.name)
        text = source(l.name) if src is None else src
        try:
            warnings = _check(text)
        except SilenceLineError as e:
            out[l.name] = {"syntax_error": str(e), "warnings": [], "rendered": {}}
            continue
        rendered: dict[str, str] = {}
        for phase in ("AUTH", "LOAN"):
            state = CallState(call_id="preview", borrower=borrower, active_language="en-IN", verified=phase == "LOAN")  # type: ignore[arg-type]
            ctx = _ctx(state, today, times)
            try:
                body = _render(text, ctx)
            except Exception as e:
                warnings.append(f"{phase}: {type(e).__name__}: {e} (the default is used)")
                body = ""
            if not body:
                warnings.append(f"{phase}: renders empty (the default is used)")
                body = _render(default_source(l.name), ctx)
            rendered[phase] = f"{body} {suffix('en-IN')}"
        out[l.name] = {"syntax_error": None, "warnings": list(dict.fromkeys(warnings)), "rendered": rendered}
    return out


def save(name: str, content: str) -> dict[str, Any]:
    _check_name(name)
    warnings = _check(content)  # syntax is the only blocking check
    write_text_atomic(_edit_path(name), content)
    return {**doc(), "warnings": warnings}


def reset(name: str) -> dict[str, Any]:
    _check_name(name)
    p = _edit_path(name)
    if p.exists():
        p.unlink()
    return doc()
