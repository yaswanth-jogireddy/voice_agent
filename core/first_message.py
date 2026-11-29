"""The first message — the opening line Rhea speaks when the call connects.

core/prompts/first_message.j2 (shipped copy: first_message.default.j2), edited in the
Prompt tab. Jinja with the AUTH variables only (the caller is not verified yet), so a
language branch is just `{% if language_code == "hi-IN" %}`. It can never be empty or
crash the call: a failing or empty render falls back to the shipped default.
"""

from __future__ import annotations

import datetime as dt
import logging
from pathlib import Path
from typing import Any, Optional

from jinja2 import TemplateSyntaxError, meta

from core.formatters import JINJA_GLOBALS
from core.models import Borrower, CallState
from core.prompt_engine import PROMPTS_DIR, build_auth_context, make_env
from core.storage import write_text_atomic

logger = logging.getLogger("lumen.first_message")

NAME = "first_message.j2"
DEFAULT_PATH: Path = PROMPTS_DIR / "first_message.default.j2"
EDIT_PATH: Path = PROMPTS_DIR / NAME

_env = make_env()


class FirstMessageError(ValueError):
    pass


def default_source() -> str:
    return DEFAULT_PATH.read_text(encoding="utf-8")


def source() -> str:
    return EDIT_PATH.read_text(encoding="utf-8") if EDIT_PATH.exists() else default_source()


def _render(src: str, state: CallState, today: Optional[dt.date]) -> str:
    ctx = build_auth_context(state, today)  # never any loan field: the caller is not verified yet
    return " ".join(_env.from_string(src).render(**ctx).split())


def render(state: CallState, today: Optional[dt.date] = None) -> str:
    try:
        text = _render(source(), state, today)
        if text:
            return text
        logger.warning("first_message.j2 renders empty; using the default")
    except Exception:
        logger.exception("first_message.j2 failed; using the default")
    return _render(default_source(), state, today)


def doc() -> dict[str, Any]:
    src = source()
    return {"name": NAME, "content": src, "modified": src != default_source()}


def _check(src: str) -> list[str]:
    from core import prompt_store

    try:
        ast = _env.parse(src)
        undeclared = meta.find_undeclared_variables(ast)  # compiles: an unknown filter raises here
    except TemplateSyntaxError as e:  # includes TemplateAssertionError
        raise FirstMessageError(f"line {e.lineno}: {e.message}") from e
    auth_known = {v["name"] for v in prompt_store.VARIABLES if v["phase"] == "both"} | {"current_context", "today_spoken", "today_weekday"} | set(JINJA_GLOBALS)
    unknown = undeclared - auth_known
    return [f"'{n}' is not available before verification (renders empty)" for n in sorted(unknown)]


def preview(borrower: Borrower, src: Optional[str] = None, today: Optional[dt.date] = None) -> dict[str, Any]:
    """The first message in both languages for a customer; never raises."""
    text = source() if src is None else src
    try:
        warnings = _check(text)
    except FirstMessageError as e:
        return {"syntax_error": str(e), "warnings": [], "messages": {}}
    out: dict[str, str] = {}
    for lang in ("en-IN", "hi-IN"):
        state = CallState(call_id="preview", borrower=borrower, active_language=lang)  # type: ignore[arg-type]
        try:
            rendered = _render(text, state, today)
        except Exception as e:
            warnings.append(f"{lang}: {type(e).__name__}: {e} — the default is used")
            rendered = ""
        if not rendered:
            warnings.append(f"{lang}: renders empty — the default is used")
            rendered = _render(default_source(), state, today)
        out[lang] = rendered
    return {"syntax_error": None, "warnings": list(dict.fromkeys(warnings)), "messages": out}


def save(content: str, borrower: Borrower) -> dict[str, Any]:
    warnings = _check(content)  # syntax is the only blocking check
    write_text_atomic(EDIT_PATH, content)
    p = preview(borrower)
    return {**doc(), "warnings": list(dict.fromkeys([*warnings, *p["warnings"]]))}


def reset() -> dict[str, Any]:
    if EDIT_PATH.exists():
        EDIT_PATH.unlink()
    return doc()
