"""Post-call outcome configuration (Dispositions tab). Everything that decides a call's
disposition is visible and editable here:

  1. Dispositions  core/prompts/outcome/config.json -> "dispositions": the catalog of
     outcomes. Each has an id, a label, a description (the criteria Jev sees), and two
     switches:
       skip_jev        when a Python rule resolves to it, Jev is NOT called at all
                       (neither the outcome nor the escalation question);
       include_in_jev  offered as a choice when Jev does decide the outcome.
     The 11 built-in ids (OUTCOME_VALUES) can be edited but not deleted (the state-only
     fallback, the evals and the UI rely on them); custom ones (e.g. "ptp_1_7") can be
     added and deleted.
  2. Rules  core/prompts/outcome/rules.j2 (shipped: rules.default.j2). Jinja over the
     call's FACTS (verified, promise_to_pay_date, ptp_days_away, end_reason, ...). If it
     renders a disposition id, that IS the outcome. If it renders nothing, Jev decides.
  3. Jev fallback  the outcome question, the needs-human-escalation question and its
     threshold (same config.json), used only when the rules do not short-circuit.

TRANSFER always escalates; so does an in-call flag (an invalid registered number).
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
from core.models import OUTCOME_VALUES, CallState
from core.prompt_engine import PROMPTS_DIR, make_env
from core.storage import write_text_atomic

logger = logging.getLogger("lumen.outcome_config")

DEFAULTS_DIR: Path = PROMPTS_DIR / "outcome"
EDIT_DIR: Path = PROMPTS_DIR / "outcome"

BUILTIN_IDS: tuple[str, ...] = OUTCOME_VALUES
ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]{1,47}$")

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

_BUILTIN: list[tuple[str, str, str, bool]] = [
    # (id, label, description = Jev criteria, skip_jev when a rule decides it)
    ("will_pay_on_time", "Will pay on time",
     "Verified borrower committed to pay on or before the due date (or today, if overdue).", True),
    ("already_paid", "Already paid", "Borrower says the EMI has already been paid.", False),
    ("promised_later_date", "Promised a later date",
     "Borrower committed to pay on a specific later date (later than today if overdue, or after the due date if upcoming).", True),
    ("financial_hardship", "Financial hardship",
     "Borrower cannot pay because of hardship (job loss, income cut, no money) or a medical emergency (borrower or family hospitalized).", False),
    ("disputed", "Disputed", "Borrower disputes the amount, says the loan is not theirs or already closed.", False),
    ("escalated", "Escalated",
     "The caller asked to speak with a human and was transferred to a specialist, without giving a hardship or dispute reason.", False),
    ("wrong_number_or_family", "Wrong number / family",
     "A wrong person or a family member / someone other than the borrower answered; the borrower was not reached.", False),
    ("callback_requested", "Callback requested",
     "The borrower asked to be called back later (busy, driving, in a meeting) without settling the payment.", False),
    ("caller_ended_or_rude", "Caller ended / refused",
     "The caller refused, was rude, asked to stop calling or ended the call before any payment commitment.", False),
    ("no_response", "No response", "Nobody responded meaningfully (silence, no answer).", True),
    ("verification_failed", "Verification failed",
     "The caller could not be verified: the date of birth did not match (twice, or once and then they stopped), or they did not know, could not, or would not give it.", True),
]
assert tuple(i for i, *_ in _BUILTIN) == BUILTIN_IDS

DEFAULT_CONFIG: dict[str, Any] = {
    "outcome_instructions": (
        "This is a completed outbound EMI reminder call from Lumen Finance's agent to a borrower "
        "(`call_transcript`), plus facts recorded by the system during the call (`system_flags`). "
        "Which single outcome best describes how the call ended for the borrower's EMI?"
    ),
    "dispositions": [
        {"id": i, "label": label, "description": desc, "skip_jev": skip, "include_in_jev": True}
        for i, label, desc, skip in _BUILTIN
    ],
    "escalation_instructions": (
        "In this completed EMI reminder call (`call_transcript`), did the BORROWER report financial "
        "hardship (job loss, income cut, unable to pay), report a medical emergency (themselves or family "
        "hospitalized / urgent medical crisis), dispute the loan or the amount (not theirs, already closed, "
        "wrong amount), or explicitly ask to speak with a human? Answer yes if any of these happened, "
        "even if the call then ended normally."
    ),
    "escalation_threshold": settings.jev_escalation_threshold,
}

_env = make_env()


class OutcomeConfigError(ValueError):
    pass


# ── dispositions ─────────────────────────────────────────────────────────────
def _default_disposition(did: str) -> dict[str, Any]:
    return copy.deepcopy(next(d for d in DEFAULT_CONFIG["dispositions"] if d["id"] == did))


def clean_dispositions(items: Any, *, strict: bool) -> list[dict[str, Any]]:
    """Validate the catalog. strict (a save from the UI): a missing built-in is an error.
    Not strict (reading a file): missing built-ins are restored at their defaults."""
    if not isinstance(items, list) or not items:
        raise OutcomeConfigError("dispositions must be a non-empty list")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for n, item in enumerate(items, 1):
        if not isinstance(item, dict):
            raise OutcomeConfigError(f"disposition #{n} is not an object")
        did = str(item.get("id") or "").strip()
        if not ID_PATTERN.match(did):
            raise OutcomeConfigError(
                f"disposition #{n}: id '{did}' must be 2-48 characters: lowercase letters, digits and _, starting with a letter"
            )
        if did in seen:
            raise OutcomeConfigError(f"disposition id '{did}' is used twice")
        seen.add(did)
        description = str(item.get("description") or "").strip()
        include = bool(item.get("include_in_jev", True))
        if include and not description:
            raise OutcomeConfigError(f"'{did}' is offered to Jev, so it needs a description (Jev's criteria)")
        out.append(
            {
                "id": did,
                "label": str(item.get("label") or "").strip() or did.replace("_", " ").capitalize(),
                "description": description,
                "skip_jev": bool(item.get("skip_jev", False)),
                "include_in_jev": include,
            }
        )
    missing = [b for b in BUILTIN_IDS if b not in seen]
    if missing:
        if strict:
            raise OutcomeConfigError(f"built-in dispositions cannot be deleted: {', '.join(missing)}")
        out.extend(_default_disposition(b) for b in missing)
    if not any(d["include_in_jev"] for d in out):
        raise OutcomeConfigError("at least one disposition must be offered to Jev")
    return out


def disposition_ids(cfg: Optional[dict[str, Any]] = None) -> list[str]:
    return [d["id"] for d in (cfg or load())["dispositions"]]


def disposition(cfg: dict[str, Any], did: Optional[str]) -> Optional[dict[str, Any]]:
    return next((d for d in cfg["dispositions"] if d["id"] == did), None) if did else None


# ── files ────────────────────────────────────────────────────────────────────
def default_rules() -> str:
    return (DEFAULTS_DIR / "rules.default.j2").read_text(encoding="utf-8")


def rules_source() -> str:
    p = EDIT_DIR / "rules.j2"
    return p.read_text(encoding="utf-8") if p.exists() else default_rules()


def load() -> dict[str, Any]:
    """Saved edits over the defaults. A broken saved catalog falls back to the defaults."""
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    p = EDIT_DIR / "config.json"
    if not p.exists():
        return cfg
    try:
        saved = json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        logger.exception("outcome/config.json is not valid JSON; using the defaults")
        return cfg
    if not isinstance(saved, dict):
        return cfg
    for k in ("outcome_instructions", "escalation_instructions"):
        if isinstance(saved.get(k), str) and saved[k].strip():
            cfg[k] = saved[k]
    if isinstance(saved.get("dispositions"), list):
        try:
            cfg["dispositions"] = clean_dispositions(saved["dispositions"], strict=False)
        except OutcomeConfigError:
            logger.exception("outcome/config.json dispositions are invalid; using the defaults")
    elif isinstance(saved.get("criteria"), dict):  # an older config.json: descriptions only
        for d in cfg["dispositions"]:
            v = saved["criteria"].get(d["id"])
            if isinstance(v, str) and v.strip():
                d["description"] = v
    if isinstance(saved.get("escalation_threshold"), (int, float)) and not isinstance(saved.get("escalation_threshold"), bool):
        cfg["escalation_threshold"] = min(1.0, max(0.0, float(saved["escalation_threshold"])))
    return cfg


def doc() -> dict[str, Any]:
    src = rules_source()
    cfg = load()
    return {
        "rules": {"content": src, "modified": src != default_rules()},
        "config": cfg,
        "config_modified": cfg != DEFAULT_CONFIG,
        "outcomes": disposition_ids(cfg),
        "builtin_ids": list(BUILTIN_IDS),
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


def validate(cfg: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(DEFAULT_CONFIG)
    for k in ("outcome_instructions", "escalation_instructions"):
        v = cfg.get(k)
        if not isinstance(v, str) or not v.strip():
            raise OutcomeConfigError(f"{k} cannot be empty")
        out[k] = v.strip()
    if "dispositions" in cfg:
        out["dispositions"] = clean_dispositions(cfg["dispositions"], strict=True)
    elif isinstance(cfg.get("criteria"), dict):  # older clients: descriptions only
        crit = cfg["criteria"]
        bad = sorted(set(crit) - set(BUILTIN_IDS))
        if bad:
            raise OutcomeConfigError(f"unknown outcome(s): {', '.join(bad)}")
        for d in out["dispositions"]:
            v = crit.get(d["id"])
            if not isinstance(v, str) or not v.strip():
                raise OutcomeConfigError(f"the description of '{d['id']}' cannot be empty")
            d["description"] = v.strip()
    try:
        thr = cfg.get("escalation_threshold", DEFAULT_CONFIG["escalation_threshold"])
        if isinstance(thr, bool):
            raise TypeError
        out["escalation_threshold"] = min(1.0, max(0.0, float(thr)))
    except (TypeError, ValueError) as e:
        raise OutcomeConfigError("escalation_threshold must be a number between 0 and 1") from e
    return out


def save_config(cfg: dict[str, Any]) -> dict[str, Any]:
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
    """The same facts rebuilt from a stored call (for previews in the Dispositions tab)."""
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
def apply_rules(facts: dict[str, Any], src: Optional[str] = None, ids: Optional[list[str]] = None) -> dict[str, Any]:
    """-> {"outcome": id | None, "raw": rendered text, "error": str | None}. Never raises:
    a broken rules file means Jev decides (and the error is shown in the Dispositions tab).
    Any disposition id in the configured catalog is accepted."""
    text = rules_source() if src is None else src
    valid = ids if ids is not None else disposition_ids()
    try:
        raw = " ".join(_env.from_string(text).render(**facts).split())
    except Exception as e:
        logger.warning("outcome rules failed: %s", e)
        return {"outcome": None, "raw": "", "error": f"{type(e).__name__}: {e}"}
    if not raw:
        return {"outcome": None, "raw": "", "error": None}
    if raw in valid:
        return {"outcome": raw, "raw": raw, "error": None}
    return {"outcome": None, "raw": raw, "error": f"'{raw}' is not a disposition id, so Jev decides"}


def jev_questions(cfg: dict[str, Any], *, ask_outcome: bool) -> dict[str, Any]:
    questions: dict[str, Any] = {}
    criteria = {d["id"]: d["description"] for d in cfg["dispositions"] if d["include_in_jev"] and d["description"]}
    if ask_outcome and criteria:
        questions["outcome"] = {"type": "choice", "instructions": cfg["outcome_instructions"], "criteria": criteria}
    questions["needs_human_escalation"] = {"type": "noul", "instructions": cfg["escalation_instructions"]}
    return questions


def plan(facts: dict[str, Any], cfg: Optional[dict[str, Any]] = None, src: Optional[str] = None) -> dict[str, Any]:
    """What the post-call step will do for these facts: the rule's verdict, whether Jev is
    called at all, and the exact questions it would be asked."""
    cfg = cfg or load()
    rule = apply_rules(facts, src, disposition_ids(cfg))
    d = disposition(cfg, rule["outcome"])
    if d is not None and d["skip_jev"]:
        return {
            "rule": rule,
            "will_call_jev": False,
            "skip_reason": f"Python rule matched '{d['id']}' and Skip Jev is on",
            "questions": {},
        }
    return {"rule": rule, "will_call_jev": True, "skip_reason": None, "questions": jev_questions(cfg, ask_outcome=rule["outcome"] is None)}
