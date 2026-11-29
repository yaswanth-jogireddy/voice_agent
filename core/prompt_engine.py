"""Runtime rendering of the ONE system prompt: core/prompts/system_prompt.j2.

Rendered (never mutated after generation) at three moments:
  1. call start            -> context_phase = "AUTH"
  2. successful DOB verify -> context_phase = "LOAN"
  3. active-language change (en-IN <-> hi-IN) -> re-render the current phase

Safety:
  * `ChainableUndefined`: a missing / custom variable renders empty — an edited prompt
    never crashes a call. The helpers (spell_number, format_date, ...) return "" on
    missing values too.
  * AUTH leak-proofing is architectural: the AUTH render context is built from an
    explicit allow-list (name, language, failed attempts, today). No loan field is
    ever in it, so even a template that references one renders it empty.
  * If an edited template still fails at render time (e.g. comparing a missing value
    with `>`), the call falls back to the shipped default prompt and logs it.
"""

from __future__ import annotations

import datetime as dt
import logging
from pathlib import Path

from jinja2 import ChainableUndefined, ChoiceLoader, DictLoader, Environment, FileSystemLoader

from core.config import today as config_today
from core.formatters import JINJA_GLOBALS, format_date, loan_type_label, normalize_language, upcoming_calendar, weekday_name
from core.models import CallState

logger = logging.getLogger("lumen.prompt")

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
TEMPLATE_NAME = "system_prompt.j2"
DEFAULT_TEMPLATE_NAME = "system_prompt.default.j2"  # pristine shipped copy (reset / render fallback)

# The ONLY keys the AUTH render may receive.
AUTH_ALLOWED_KEYS = frozenset(
    {
        "context_phase",
        "current_context",
        "borrower_name",
        "borrower_name_hi",
        "full_name",
        "first_name",
        "language_code",
        "failed_auth_attempts",
        "today_date",
        "today_iso",
        "today_spoken",
        "today_weekday",
    }
)
LOAN_ONLY_KEYS = (
    "loan_type",
    "loan_type_spoken",
    "loan_account_last4",
    "registered_phone_last4",
    "emi_amount",
    "due_date",
    "days_overdue",
    "payment_link_sent",
    "payment_link_error",
    "promise_to_pay_date",
    "escalate_to_human",
    "calendar",
)


def make_env(overrides: dict[str, str] | None = None) -> Environment:
    """Jinja env over core/prompts. `overrides` (template name -> source) lets the
    Playground preview / run unsaved text. auto_reload: a prompt saved from the UI
    applies to the next render in the running worker without a restart."""
    loader: FileSystemLoader | ChoiceLoader = FileSystemLoader(str(PROMPTS_DIR))
    if overrides:
        loader = ChoiceLoader([DictLoader(dict(overrides)), loader])
    env = Environment(
        loader=loader,
        undefined=ChainableUndefined,
        trim_blocks=False,
        lstrip_blocks=True,
        keep_trailing_newline=False,
        autoescape=False,
        auto_reload=True,
    )
    env.globals.update(JINJA_GLOBALS)
    # Same helpers as filters: {{ emi_amount | spell_number(language_code) }}
    env.filters.update(JINJA_GLOBALS)
    return env


_env = make_env()


def _today_ctx(language: str, today: dt.date | None) -> dict[str, str]:
    t = today or config_today()
    iso = t.isoformat()
    spoken = format_date(iso, language, with_year=True)
    weekday = weekday_name(iso, language)
    return {"today_iso": iso, "today_spoken": spoken, "today_weekday": weekday, "today_date": f"{weekday}, {spoken}"}


def build_auth_context(state: CallState, today: dt.date | None = None) -> dict:
    lang = normalize_language(state.active_language)
    b = state.borrower
    ctx = {
        "context_phase": "AUTH",
        "current_context": "AUTH",
        "borrower_name": b.name,
        "borrower_name_hi": b.name_hi or "",
        "full_name": b.display_name(lang),
        "first_name": b.first_name(lang),
        "language_code": lang,
        "failed_auth_attempts": state.failed_auth_attempts,
        **_today_ctx(lang, today),
    }
    assert set(ctx) <= AUTH_ALLOWED_KEYS, "AUTH prompt received a non-allow-listed key"
    return ctx


def build_loan_context(state: CallState, today: dt.date | None = None) -> dict:
    lang = normalize_language(state.active_language)
    b = state.borrower
    t = today or config_today()
    return {
        "context_phase": "LOAN",
        "current_context": "LOAN",
        "borrower_name": b.name,
        "borrower_name_hi": b.name_hi or "",
        "full_name": b.display_name(lang),
        "first_name": b.first_name(lang),
        "language_code": lang,
        "failed_auth_attempts": state.failed_auth_attempts,
        "loan_type": b.loan_type,
        "loan_type_spoken": loan_type_label(b.loan_type, lang),
        "loan_account_last4": b.loan_account_last4,
        "registered_phone_last4": b.registered_phone_last4,
        "emi_amount": int(b.emi_amount),
        "due_date": b.due_date,
        "days_overdue": int(b.days_overdue),
        "payment_link_sent": state.payment_link_sent,
        "payment_link_error": state.payment_link_error,
        "promise_to_pay_date": state.promise_to_pay_date,
        "escalate_to_human": state.escalate_to_human,
        "calendar": upcoming_calendar(t, days=21),
        **_today_ctx(lang, t),
    }


def _render(ctx: dict, env: Environment | None) -> str:
    env = env or _env
    try:
        out = env.get_template(TEMPLATE_NAME).render(**ctx).strip()
    except Exception:
        if env is not _env:
            raise  # previews / playground surface the error to the editor
        logger.exception("system_prompt.j2 failed to render — falling back to the shipped default")
        return _env.get_template(DEFAULT_TEMPLATE_NAME).render(**ctx).strip()
    if not out and env is _env:
        # e.g. the only content was {{ missing.nested }}: never send a live call an EMPTY prompt
        logger.error("system_prompt.j2 rendered EMPTY — falling back to the shipped default")
        return _env.get_template(DEFAULT_TEMPLATE_NAME).render(**ctx).strip()
    return out


def render_auth(state: CallState, today: dt.date | None = None, env: Environment | None = None) -> str:
    return _render(build_auth_context(state, today), env)


def render_loan(state: CallState, today: dt.date | None = None, env: Environment | None = None) -> str:
    if not state.verified:
        raise PermissionError("the LOAN prompt can only be rendered for a verified caller")
    return _render(build_loan_context(state, today), env)


def render_active(state: CallState, today: dt.date | None = None, env: Environment | None = None) -> str:
    """Render the current phase (call start, context switch, language change)."""
    if state.context_phase == "LOAN" and state.verified:
        return render_loan(state, today, env)
    return render_auth(state, today, env)
