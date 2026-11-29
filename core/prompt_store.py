"""Playground backend for the ONE system prompt (core/prompts/system_prompt.j2).

Save = Jinja SYNTAX check only (`env.parse`). Unknown / custom variables never block a
save: they come back as non-blocking warnings (they render empty when unset, thanks
to ChainableUndefined + the safe helpers). A trial render of both phases for a sample
borrower turns runtime problems (e.g. `missing_var > 15`) into warnings too.
Saved text applies from the next prompt render (the worker's env auto-reloads).
"""

from __future__ import annotations

import datetime as dt
from typing import Any, Optional

from jinja2 import TemplateSyntaxError, meta

from core.formatters import JINJA_GLOBALS
from core.models import Borrower, CallState
from core.prompt_engine import (
    DEFAULT_TEMPLATE_NAME,
    PROMPTS_DIR,
    TEMPLATE_NAME,
    build_auth_context,
    build_loan_context,
    make_env,
)
from core.storage import write_text_atomic

VARIABLES: list[dict[str, str]] = [
    {"name": "context_phase", "phase": "both", "description": '"AUTH" before date-of-birth verification, "LOAN" after'},
    {"name": "language_code", "phase": "both", "description": '"en-IN" or "hi-IN" — the active call language'},
    {"name": "borrower_name", "phase": "both", "description": "Full name, e.g. Rajesh Sharma"},
    {"name": "borrower_name_hi", "phase": "both", "description": "Name in Devanagari (may be empty)"},
    {"name": "full_name", "phase": "both", "description": "Full name, always in English"},
    {"name": "first_name", "phase": "both", "description": "First name, always in English"},
    {"name": "failed_auth_attempts", "phase": "both", "description": "0, 1 or 2 wrong dates of birth so far"},
    {"name": "today_date", "phase": "both", "description": "Today spoken, e.g. Saturday, the twenty-eighth of November twenty twenty-six"},
    {"name": "today_iso", "phase": "both", "description": "Today as YYYY-MM-DD"},
    {"name": "loan_type", "phase": "LOAN", "description": "e.g. Personal Loan"},
    {"name": "loan_type_spoken", "phase": "LOAN", "description": "Loan type in the active language"},
    {"name": "emi_amount", "phase": "LOAN", "description": "EMI in rupees (int) — speak it with spell_number"},
    {"name": "due_date", "phase": "LOAN", "description": "YYYY-MM-DD — speak it with format_date"},
    {"name": "days_overdue", "phase": "LOAN", "description": "int; > 0 overdue, 0 due today, < 0 upcoming"},
    {"name": "loan_account_last4", "phase": "LOAN", "description": "Last 4 digits — speak with spell_digits"},
    {"name": "registered_phone_last4", "phase": "LOAN", "description": "Last 4 digits of the SMS number"},
    {"name": "payment_link_sent", "phase": "LOAN", "description": "bool — link already sent in this call"},
    {"name": "payment_link_error", "phase": "LOAN", "description": "Gateway error code if sending failed, else empty"},
    {"name": "promise_to_pay_date", "phase": "LOAN", "description": "YYYY-MM-DD once a promise is recorded"},
    {"name": "escalate_to_human", "phase": "LOAN", "description": "bool — already flagged for a specialist"},
    {"name": "calendar", "phase": "LOAN", "description": "Next 21 days: list of {weekday, iso, label}"},
]
HELPERS: list[dict[str, str]] = [
    {"signature": "spell_number(value, language_code, with_currency=True)", "description": "12500 → twelve thousand five hundred rupees / बारह हज़ार पाँच सौ रुपये"},
    {"signature": "spell_digits(value, language_code)", "description": "4569 → four, five, six, nine"},
    {"signature": "format_date(value, language_code, with_year=False, with_weekday=False)", "description": "2026-12-05 → the fifth of December"},
    {"signature": "overdue_phrase(days, language_code)", "description": "8 → eight days"},
    {"signature": "loan_type_label(loan_type, language_code)", "description": "Personal Loan → पर्सनल लोन"},
    {"signature": "weekday_name(value, language_code)", "description": "2026-12-04 → Friday"},
]
KNOWN = {v["name"] for v in VARIABLES} | {"current_context", "today_spoken", "today_weekday"} | set(JINJA_GLOBALS)


class PromptSyntaxError(ValueError):
    pass


def _path():
    return PROMPTS_DIR / TEMPLATE_NAME


def _default_text() -> str:
    return (PROMPTS_DIR / DEFAULT_TEMPLATE_NAME).read_text(encoding="utf-8")


def get_prompt() -> dict[str, Any]:
    content = _path().read_text(encoding="utf-8")
    return {
        "name": TEMPLATE_NAME,
        "content": content,
        "modified": content != _default_text(),
        "variables": VARIABLES,
        "helpers": HELPERS,
    }


def _syntax_check(source: str) -> Any:
    try:
        ast = make_env().parse(source)
        meta.find_undeclared_variables(ast)  # compiles it: an unknown filter / test raises here
        return ast
    except TemplateSyntaxError as e:  # includes TemplateAssertionError (unknown filter)
        raise PromptSyntaxError(f"line {e.lineno}: {e.message}") from e


def _state(borrower: Borrower, phase: str, language: str, **overrides: Any) -> CallState:
    state = CallState(call_id="preview", borrower=borrower, active_language=language)  # type: ignore[arg-type]
    if phase == "LOAN":
        state.verified = True
        state.context_phase = "LOAN"
    for k, v in overrides.items():
        if v is not None and hasattr(state, k):
            setattr(state, k, v)
    return state


def render_preview(
    borrower: Borrower,
    phase: str,
    language: str,
    template_override: Optional[str] = None,
    today: Optional[dt.date] = None,
    **state_overrides: Any,
) -> tuple[str, list[str]]:
    """(prompt, warnings). Never raises for template problems — they become warnings."""
    warnings: list[str] = []
    source = template_override if template_override is not None else _path().read_text(encoding="utf-8")
    try:
        ast = _syntax_check(source)
    except PromptSyntaxError as e:
        return "", [f"Syntax error, {e}"]
    for name in sorted(meta.find_undeclared_variables(ast) - KNOWN):
        warnings.append(f"Variable '{name}' is not in the default schema (renders empty unless set)")
    state = _state(borrower, phase, language, **state_overrides)
    ctx = build_loan_context(state, today) if phase == "LOAN" else build_auth_context(state, today)
    try:
        prompt = make_env({TEMPLATE_NAME: source}).get_template(TEMPLATE_NAME).render(**ctx).strip()
    except Exception as e:  # e.g. comparing a missing variable with ">" — report, don't crash
        return "", [*warnings, f"Render error in {phase}: {type(e).__name__}: {e}"]
    if not prompt:
        warnings.append(f"The {phase} prompt renders EMPTY; live calls would fall back to the shipped default")
    return prompt, warnings


def save(content: str, sample_borrower: Borrower) -> dict[str, Any]:
    _syntax_check(content)  # the ONLY blocking check
    warnings: list[str] = []
    for phase in ("AUTH", "LOAN"):
        for lang in ("en-IN", "hi-IN"):
            _, w = render_preview(sample_borrower, phase, lang, template_override=content)
            warnings.extend(x for x in w if x not in warnings)
    write_text_atomic(_path(), content)
    return {"saved": True, "modified": content != _default_text(), "warnings": warnings}


def reset() -> dict[str, Any]:
    content = _default_text()
    write_text_atomic(_path(), content)
    return {"content": content, "modified": False}
