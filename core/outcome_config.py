"""Post-call disposition config (Dispositions tab): a plain `if / elif` -> `else`.

  if / elif  core/prompts/outcome/rules.j2 (shipped: rules.default.j2). Jinja over the
             call's FACTS. If it renders a snake_case disposition id (e.g. `ptp_1_7`,
             `verification_failed`), that IS the outcome and Jev is skipped completely.
             The id does not have to be declared anywhere else. `<id> +jev` sets the
             outcome but still runs Jev's escalation check.
  else       core/prompts/outcome/config.json (shipped: DEFAULT_CONFIG). Flat JSON:
               {"outcome_prompt": str,
                "outcome": {"<id>": "<when to pick it>", ...},
                "escalation_prompt": str | "" | null,   ("" / null = no escalation check)
                "escalation_threshold": 0..1}
             jev_questions() wraps it into Jev's wire format; the editor never sees it.

In-call flags (end_reason TRANSFER, an in-call escalation such as an invalid registered
number) always set escalate_to_human, whatever the rules or Jev say.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import logging
import re
from pathlib import Path
from typing import Any, Optional

from jinja2 import TemplateError, meta

from core.config import settings
from core.models import CallState
from core.prompt_engine import PROMPTS_DIR, make_env
from core.storage import write_text_atomic

logger = logging.getLogger("lumen.outcome_config")

DEFAULTS_DIR: Path = PROMPTS_DIR / "outcome"
EDIT_DIR: Path = PROMPTS_DIR / "outcome"

ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]{1,47}$")
_RULE_RESULT = re.compile(r"^([a-z][a-z0-9_]{1,47})(\s+\+jev)?$")

FACTS: dict[str, str] = {
    "verified": "true once the date of birth matched",
    "failed_auth_attempts": "wrong dates of birth given (0, 1, 2)",
    "caller_turns": "how many times the caller spoke",
    "promise_to_pay_date": "YYYY-MM-DD recorded by record_promise_to_pay, else empty",
    "ptp_days_away": "days from the call date to promise_to_pay_date (0 = today), else empty",
    "ptp_within_7_days": "true when 0 <= ptp_days_away <= 7",
    "payment_link_sent": "true if the SMS link was sent",
    "payment_link_error": "gateway error code if sending failed, else empty",
    "end_reason": "HANGUP | TRANSFER | USER_DISCONNECT | SILENCE_TIMEOUT | MAX_DURATION | MAX_TURNS",
    "due_date": "EMI due date, YYYY-MM-DD",
    "days_overdue": "> 0 overdue, 0 due today, < 0 upcoming",
    "today_iso": "the call's date, YYYY-MM-DD",
}

DEFAULT_CONFIG: dict[str, Any] = {
    "outcome_prompt": "Which single outcome best describes how the call ended?",
    "outcome": {
        "will_pay_on_time": "Verified caller committed to pay on or before the due date (or today, if overdue), including a brief confirmation like 'yes', 'okay', or 'haan' when asked if they can pay on time.",
        "already_paid": "Caller says the EMI has already been paid.",
        "promised_later_date": "Caller committed to pay on a specific later date.",
        "financial_hardship": "Caller reports financial hardship (unable to pay) or a medical emergency (hospitalization / urgent crisis).",
        "disputed": "Caller disputes the amount or says the loan is not theirs.",
        "escalated": "Caller asked to speak with a human without a hardship or dispute reason.",
        "wrong_number": "A wrong number: the person who answered does not know the borrower.",
        "related_party": "Someone who knows the borrower answered (family member, relative, friend or colleague) and the borrower was not reached, so verification never happened.",
        "callback_requested": "Caller asked to be called back later.",
        "caller_ended_or_rude": "Caller refused, was rude, or ended the call early.",
        "no_response": "Nobody responded meaningfully.",
        "verification_failed": "The caller gave a date of birth that did not match, or would not or could not give it.",
    },
    "escalation_prompt": "Did the caller report hardship, a medical emergency, a dispute, ask for a waiver/discount/extension, or explicitly ask for a human?",
    "escalation_threshold": settings.jev_escalation_threshold,
}

_env = make_env()


class OutcomeConfigError(ValueError):
    pass


# ── files ────────────────────────────────────────────────────────────────────
def default_rules() -> str:
    return (DEFAULTS_DIR / "rules.default.j2").read_text(encoding="utf-8")


def rules_source() -> str:
    p = EDIT_DIR / "rules.j2"
    return p.read_text(encoding="utf-8") if p.exists() else default_rules()


def _from_legacy(saved: dict[str, Any]) -> dict[str, Any]:
    """Map an older config.json (outcome_instructions / escalation_instructions / criteria /
    dispositions) onto the flat schema. Unknown keys are dropped."""
    out: dict[str, Any] = {}
    out["outcome_prompt"] = saved.get("outcome_prompt", saved.get("outcome_instructions"))
    out["escalation_prompt"] = saved.get("escalation_prompt", saved.get("escalation_instructions"))
    if isinstance(saved.get("outcome"), dict):
        out["outcome"] = saved["outcome"]
    elif isinstance(saved.get("dispositions"), list):
        out["outcome"] = {
            str(d.get("id")): str(d.get("description") or "").strip()
            for d in saved["dispositions"]
            if isinstance(d, dict) and d.get("include_in_jev", True) and str(d.get("description") or "").strip()
        }
    elif isinstance(saved.get("criteria"), dict):
        out["outcome"] = saved["criteria"]
    if "escalation_threshold" in saved:
        out["escalation_threshold"] = saved["escalation_threshold"]
    return out


def load() -> dict[str, Any]:
    """The saved config.json (older layouts mapped), else the shipped default. A file that
    no longer validates falls back to the default, so a live call never breaks."""
    p = EDIT_DIR / "config.json"
    if not p.exists():
        return copy.deepcopy(DEFAULT_CONFIG)
    try:
        saved = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(saved, dict):
            raise OutcomeConfigError("config.json is not an object")
        merged = copy.deepcopy(DEFAULT_CONFIG)
        for k, v in _from_legacy(saved).items():
            if k == "escalation_prompt":
                if "escalation_prompt" in saved or "escalation_instructions" in saved:
                    merged[k] = v  # an explicit "" / null switches the escalation check off
            elif v is not None:
                merged[k] = v
        return validate(merged)
    except (ValueError, OutcomeConfigError):
        logger.exception("outcome/config.json is invalid; using the shipped default")
        return copy.deepcopy(DEFAULT_CONFIG)


def doc() -> dict[str, Any]:
    src = rules_source()
    cfg = load()
    return {
        "rules": {"content": src, "modified": src != default_rules()},
        "config": cfg,
        "config_modified": cfg != DEFAULT_CONFIG,
        "outcomes": list(cfg["outcome"]),
        "facts": [{"name": k, "description": v} for k, v in FACTS.items()],
    }


def _check_rules(src: str) -> list[str]:
    try:
        ast = _env.parse(src)
        unknown = meta.find_undeclared_variables(ast) - set(FACTS)
    except TemplateError as e:  # syntax errors AND compile-time ones (unknown filter / test)
        line = getattr(e, "lineno", None)
        raise OutcomeConfigError(f"{'line ' + str(line) + ': ' if line else ''}{e.message or e}") from e
    return [f"'{n}' is not a call fact (renders empty)" for n in sorted(unknown)]


def save_rules(content: str) -> dict[str, Any]:
    warnings = _check_rules(content)
    write_text_atomic(EDIT_DIR / "rules.j2", content)
    return {**doc(), "warnings": warnings}


def reset_rules() -> dict[str, Any]:
    p = EDIT_DIR / "rules.j2"
    if p.exists():
        p.unlink()
    return doc()


def validate(cfg: Any) -> dict[str, Any]:
    """The flat schema. Raises OutcomeConfigError with a message for the editor."""
    if not isinstance(cfg, dict):
        raise OutcomeConfigError("the config must be a JSON object")
    unknown = sorted(set(cfg) - set(DEFAULT_CONFIG))
    if unknown:
        raise OutcomeConfigError(f"unknown key(s): {', '.join(unknown)} (allowed: {', '.join(DEFAULT_CONFIG)})")
    prompt = cfg.get("outcome_prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise OutcomeConfigError('"outcome_prompt" must be a non-empty string')
    outcome = cfg.get("outcome")
    if not isinstance(outcome, dict) or not outcome:
        raise OutcomeConfigError('"outcome" must be a non-empty object of id -> description')
    clean: dict[str, str] = {}
    for k, v in outcome.items():
        if not isinstance(k, str) or not ID_PATTERN.match(k):
            raise OutcomeConfigError(f'outcome id "{k}" must be snake_case: lowercase letters, digits and _, starting with a letter (2-48 chars)')
        if not isinstance(v, str) or not v.strip():
            raise OutcomeConfigError(f'the description of "{k}" must be a non-empty string')
        clean[k] = v.strip()
    esc = cfg.get("escalation_prompt", DEFAULT_CONFIG["escalation_prompt"])
    if esc is not None and not isinstance(esc, str):
        raise OutcomeConfigError('"escalation_prompt" must be a string ("" or null = no escalation check)')
    thr = cfg.get("escalation_threshold", DEFAULT_CONFIG["escalation_threshold"])
    if isinstance(thr, bool) or not isinstance(thr, (int, float)) or not 0.0 <= float(thr) <= 1.0:
        raise OutcomeConfigError('"escalation_threshold" must be a number between 0 and 1')
    return {
        "outcome_prompt": prompt.strip(),
        "outcome": clean,
        "escalation_prompt": (esc or "").strip(),
        "escalation_threshold": float(thr),
    }


def save_config(cfg: Any) -> dict[str, Any]:
    clean = validate(cfg)
    EDIT_DIR.mkdir(parents=True, exist_ok=True)
    write_text_atomic(EDIT_DIR / "config.json", json.dumps(clean, ensure_ascii=False, indent=2))
    return doc()


def reset_config() -> dict[str, Any]:
    p = EDIT_DIR / "config.json"
    if p.exists():
        p.unlink()
    return doc()


# ── facts ────────────────────────────────────────────────────────────────────
def _ptp_facts(promise_to_pay_date: Optional[str], call_date: dt.date) -> dict[str, Any]:
    days: Optional[int] = None
    if promise_to_pay_date:
        try:
            days = (dt.date.fromisoformat(str(promise_to_pay_date)) - call_date).days
        except ValueError:
            days = None
    return {"ptp_days_away": days, "ptp_within_7_days": days is not None and 0 <= days <= 7}


def facts_from_state(state: CallState, today: Optional[dt.date] = None) -> dict[str, Any]:
    """`today` is the CALL's date (CallController.today): the same date the tools used."""
    b = state.borrower
    call_date = today or dt.date.today()
    return {
        "verified": state.verified,
        "failed_auth_attempts": state.failed_auth_attempts,
        "caller_turns": len(state.user_turns()),
        "promise_to_pay_date": state.promise_to_pay_date,
        **_ptp_facts(state.promise_to_pay_date, call_date),
        "payment_link_sent": state.payment_link_sent,
        "payment_link_error": state.payment_link_error,
        "end_reason": state.end_reason,
        "due_date": b.due_date,
        "days_overdue": b.days_overdue,
        "today_iso": call_date.isoformat(),
    }


def _record_call_date(rec: dict[str, Any]) -> dt.date:
    if rec.get("call_date"):
        try:
            return dt.date.fromisoformat(rec["call_date"])
        except ValueError:
            pass
    return dt.date.fromtimestamp(rec["timestamp"]) if rec.get("timestamp") else dt.date.today()


def facts_from_record(rec: dict[str, Any]) -> dict[str, Any]:
    """The same facts rebuilt from a stored call (for the Test panel)."""
    from core.storage import get_borrower

    o = rec.get("outcome_record") or {}
    events = rec.get("tool_events") or []
    dob = [e for e in events if e.get("name") in ("verify_dob", "context_switch")]
    ptp = [e for e in events if e.get("name") == "record_promise_to_pay"]
    link = [e for e in events if e.get("name") == "send_payment_link"]
    recorded = [(e.get("result") or {}).get("promised_date") for e in ptp if (e.get("result") or {}).get("status") in ("recorded", "recorded_far")]
    errors = [(e.get("result") or {}).get("error") for e in link if (e.get("result") or {}).get("status") == "failed"]
    b = get_borrower(rec.get("borrower_id") or "")
    call_date = _record_call_date(rec)
    promise = recorded[-1] if recorded else None
    return {
        "verified": bool(o.get("verified")),
        "failed_auth_attempts": sum(1 for e in dob if (e.get("result") or {}).get("status") in ("not_verified", "verification_failed")),
        "caller_turns": sum(1 for t in rec.get("transcript") or [] if t.get("role") == "user" and t.get("text")),
        "promise_to_pay_date": promise,
        **_ptp_facts(promise, call_date),
        "payment_link_sent": bool(o.get("payment_link_sent")),
        "payment_link_error": errors[-1] if errors else None,
        "end_reason": rec.get("end_reason"),
        "due_date": b.due_date if b else None,
        "days_overdue": b.days_overdue if b else None,
        "today_iso": call_date.isoformat(),
    }


# ── evaluation ───────────────────────────────────────────────────────────────
def apply_rules(facts: dict[str, Any], src: Optional[str] = None) -> dict[str, Any]:
    """-> {"outcome": id | None, "jev_escalation": bool, "raw": rendered text, "error": str | None}.
    Never raises: a broken rules file means Jev decides (the error shows in the editor).
    Any snake_case id counts; `<id> +jev` also asks Jev's escalation question."""
    text = rules_source() if src is None else src
    try:
        raw = " ".join(_env.from_string(text).render(**facts).split())
    except Exception as e:
        logger.warning("outcome rules failed: %s", e)
        return {"outcome": None, "jev_escalation": False, "raw": "", "error": f"{type(e).__name__}: {e}"}
    if not raw:
        return {"outcome": None, "jev_escalation": False, "raw": "", "error": None}
    m = _RULE_RESULT.match(raw)
    if m:
        return {"outcome": m.group(1), "jev_escalation": bool(m.group(2)), "raw": raw, "error": None}
    return {"outcome": None, "jev_escalation": False, "raw": raw, "error": f"'{raw}' is not a snake_case id (optionally followed by +jev), so Jev decides"}


def jev_questions(cfg: dict[str, Any], *, ask_outcome: bool) -> dict[str, Any]:
    """The flat config wrapped into Jev's wire format."""
    questions: dict[str, Any] = {}
    if ask_outcome and cfg["outcome"]:
        questions["outcome"] = {"type": "choice", "instructions": cfg["outcome_prompt"], "criteria": dict(cfg["outcome"])}
    if cfg.get("escalation_prompt"):
        questions["needs_human_escalation"] = {"type": "noul", "instructions": cfg["escalation_prompt"]}
    return questions


def plan(facts: dict[str, Any], cfg: Optional[dict[str, Any]] = None, src: Optional[str] = None) -> dict[str, Any]:
    """What the post-call step will do: the rule's verdict, whether Jev is called at all,
    and the exact questions it would get."""
    cfg = cfg or load()
    rule = apply_rules(facts, src)
    if rule["outcome"]:
        questions = jev_questions(cfg, ask_outcome=False) if rule["jev_escalation"] else {}
        if not questions:
            return {"rule": rule, "will_call_jev": False, "skip_reason": f"rule matched '{rule['outcome']}'", "questions": {}}
        return {"rule": rule, "will_call_jev": True, "skip_reason": None, "questions": questions}
    return {"rule": rule, "will_call_jev": True, "skip_reason": None, "questions": jev_questions(cfg, ask_outcome=True)}
