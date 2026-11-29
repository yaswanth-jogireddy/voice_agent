"""Tools: Input → function → Response → Output (Tools tab).

  Input     what the LLM sends: the tool description + parameter descriptions it reads.
            Jinja (not per customer), stored as overrides in core/prompts/tools/inputs.json;
            empty = the built-in text. In Output templates: {{ input.<param> }}.
  Response  what the function returns after it runs: {{ response.status }} plus its fields
            ({{ response.captured_dob }}, {{ response.error }}, …). Produced by the code.
  Output    Jinja that turns input + response into what the tool does next:
              tools/<tool>.say.j2     the line the tool speaks itself (empty = nothing is
                                      spoken and the LLM writes the reply);
              tools/<tool>.return.j2  the text returned to the LLM (the result's `note`).
            Grouped by module like the prompt ({% if context_phase == "AUTH" %} …); a module
            with no branch in either file = the model does not get the tool there.

Same call variables and helpers as the prompt (first_name, spell_digits, format_date, …).
Leak-proofing: before verification only the AUTH variables exist. Safety nets: a template
that fails to render falls back to the shipped <tool>.<part>.default.j2, and the greeting /
crash line can never be empty. Edits apply from the next tool call (mtime-checked).
"""

from __future__ import annotations

import datetime as dt
import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from jinja2 import Template, TemplateSyntaxError, meta, nodes

from core.config import today as config_today
from core.formatters import format_date, spell_digits
from core.models import Borrower, CallState
from core.prompt_engine import PROMPTS_DIR, build_auth_context, build_loan_context, make_env
from core.storage import read_json, write_json_atomic, write_text_atomic

logger = logging.getLogger("lumen.tool_config")

DEFAULTS_DIR: Path = PROMPTS_DIR / "tools"  # <tool>.<part>.default.j2 (shipped, read-only)
EDIT_DIR: Path = PROMPTS_DIR / "tools"  # <tool>.<part>.j2 + inputs.json (written by the Tools tab)
PHASES = ("AUTH", "LOAN")
PARTS = ("say", "return")


@dataclass(frozen=True)
class Field:
    name: str
    description: str


@dataclass(frozen=True)
class Status:
    value: str
    when: str
    fields: tuple[Field, ...] = ()


Sample = Callable[[Borrower, str, dt.date], dict[str, Any]]


@dataclass(frozen=True)
class Scenario:
    """A sample run for the preview: what the LLM sent, what the function returned."""

    title: str
    input: dict[str, Any]
    response: Sample
    verified: bool = False


@dataclass(frozen=True)
class ToolSpec:
    name: str
    title: str
    summary: str
    statuses: tuple[Status, ...]
    scenarios: tuple[Scenario, ...]
    callable: bool = True  # "call" (greeting / crash line) is not a model tool
    required_say: frozenset[str] = field(default_factory=frozenset)  # statuses whose line may not be empty


def _r(**fixed: Any) -> Sample:
    return lambda b, lang, today: dict(fixed)


def _sent(dynamic: bool) -> Sample:
    def f(b: Borrower, lang: str, today: dt.date) -> dict[str, Any]:
        out = {"status": "sent", "phone_last4_spoken": spell_digits(b.registered_phone_last4, lang)}
        return {**out, "next_focus": "answer UPI question"} if dynamic else out

    return f


def _promise(status: str, days: int, dynamic: bool = False) -> Sample:
    def f(b: Borrower, lang: str, today: dt.date) -> dict[str, Any]:
        d = (today + dt.timedelta(days=days)).isoformat()
        out = {"status": status, "promised_date": d, "promised_date_spoken": format_date(d, lang, with_weekday=True), "days_away": days}
        return {**out, "next_focus": "caller also asked for the payment link"} if dynamic else out

    return f


_DOB_IN = {"language_code": None, "needs_dynamic_reply": False, "next_focus": None}
_DYN = {"needs_dynamic_reply": True}
_VERIFIED = {"status": "verified", "captured_dob": "14-05-1988", "confidence": 1.0, "method": "deterministic", "context_phase_before": "AUTH", "context_phase_after": "LOAN"}
_PTP_IN = {"promised_date_iso": "", "needs_dynamic_reply": False, "next_focus": None}

TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        "verify_dob",
        "verify_dob",
        "Verifies the date of birth (captured as DD-MM-YYYY). The Python parser decides whenever it can read the date; Jev only judges words it cannot read. On a match the call switches AUTH → LOAN internally.",
        (
            Status("verified", "Date of birth matches; the call is now in LOAN (prompt + tools swapped)", (
                Field("captured_dob", "The DOB as DD-MM-YYYY (null if only Jev could read it)"),
                Field("confidence", "1.0 parser match, else Jev's score"), Field("method", "deterministic (parser) | jev (unreadable words only)"),
                Field("context_phase_before", "AUTH"), Field("context_phase_after", "LOAN"),
                Field("next_focus", "Echo of input.next_focus (dynamic only)"),
            )),
            Status("not_verified", "Wrong date, first attempt (one left)", (
                Field("attempts_remaining", "1"), Field("captured_dob", "The DOB as DD-MM-YYYY, or null"),
                Field("confidence", "0.0 parser mismatch, else Jev's score"), Field("method", "deterministic | jev"),
            )),
            Status("verification_failed", "Wrong date again — the call closes (HANGUP after the line)", (
                Field("captured_dob", "The DOB as DD-MM-YYYY, or null"), Field("confidence", "Jev's score"),
            )),
            Status("already_verified", "Called after the caller is verified (not offered then)"),
        ),
        (
            Scenario("Verified", {**_DOB_IN, "provided_dob": "14-05-1988"}, _r(**_VERIFIED), True),
            Scenario("Verified · dynamic", {**_DOB_IN, **_DYN, "provided_dob": "14-05-1988", "next_focus": "borrower says already paid"},
                     _r(**_VERIFIED, next_focus="borrower says already paid"), True),
            Scenario("Wrong date, first attempt", {**_DOB_IN, "provided_dob": "01-01-1990"},
                     _r(status="not_verified", attempts_remaining=1, captured_dob="01-01-1990", confidence=0.12)),
            Scenario("Wrong date, last attempt", {**_DOB_IN, "provided_dob": "02-02-1991"},
                     _r(status="verification_failed", captured_dob="02-02-1991", confidence=0.08)),
            Scenario("Already verified", {**_DOB_IN, "provided_dob": "14-05-1988"}, _r(status="already_verified"), True),
        ),
    ),
    ToolSpec(
        "send_payment_link",
        "send_payment_link",
        "Sends the EMI payment link by SMS to the registered number.",
        (
            Status("in_progress", "While the SMS gateway call is running (skipped if the model already spoke)"),
            Status("sent", "Link sent", (Field("phone_last4_spoken", "Last 4 digits of the number, spoken"), Field("next_focus", "Echo of input.next_focus (dynamic only)"))),
            Status("failed", "The SMS gateway returned an error", (Field("error", "SMS_GATEWAY_TIMEOUT | RATE_LIMITED | INVALID_NUMBER | anything else"),)),
            Status("already_sent", "A link was already sent in this call"),
            Status("not_allowed", "Called before the caller is verified"),
        ),
        (
            Scenario("While sending", {"needs_dynamic_reply": False, "next_focus": None}, _r(status="in_progress"), True),
            Scenario("Sent", {"needs_dynamic_reply": False, "next_focus": None}, _sent(False), True),
            Scenario("Sent · dynamic", {"needs_dynamic_reply": True, "next_focus": "answer UPI question"}, _sent(True), True),
            Scenario("Gateway error", {"needs_dynamic_reply": False, "next_focus": None}, _r(status="failed", error="SMS_GATEWAY_TIMEOUT"), True),
            Scenario("Already sent", {"needs_dynamic_reply": False, "next_focus": None}, _r(status="already_sent"), True),
            Scenario("Not verified", {"needs_dynamic_reply": False, "next_focus": None}, _r(status="not_allowed")),
        ),
    ),
    ToolSpec(
        "record_promise_to_pay",
        "record_promise_to_pay",
        "Records the promised payment date (YYYY-MM-DD) on the first call. Static: the tool's line closes the call. Dynamic: the LLM confirms the date and decides the next step (link, transfer or hangup). More than 7 days away is recorded too, with a gentle nudge to pay earlier.",
        (
            Status("recorded", "A date within the next 7 days was recorded. Static: the call closes (HANGUP after the line). Dynamic: the LLM decides the next step", (
                Field("promised_date", "YYYY-MM-DD"), Field("promised_date_spoken", "e.g. Thursday, the third of December"),
                Field("days_away", "0-7"), Field("next_focus", "Echo of input.next_focus (dynamic only)"),
            )),
            Status("not_allowed", "Called before the caller is verified (not offered then)"),
            Status("recorded_far", "More than 7 days away: recorded on the first call with a gentle nudge to pay earlier. Static: the call closes (HANGUP after the line). Dynamic: the LLM decides the next step", (
                Field("promised_date", "YYYY-MM-DD"), Field("promised_date_spoken", "The date, spoken"), Field("days_away", "8 or more"),
                Field("next_focus", "Echo of input.next_focus (dynamic only)"),
            )),
            Status("clarify_date", "The date is in the past or unclear", (Field("reason", "past | unclear"),)),
        ),
        (
            Scenario("Within 7 days", _PTP_IN, _promise("recorded", 5), True),
            Scenario("Within 7 days · dynamic", {**_PTP_IN, **_DYN, "next_focus": "caller also asked for the payment link"}, _promise("recorded", 5, True), True),
            Scenario("More than 7 days", _PTP_IN, _promise("recorded_far", 12), True),
            Scenario("More than 7 days · dynamic", {**_PTP_IN, **_DYN, "next_focus": "caller also asked for the payment link"}, _promise("recorded_far", 12, True), True),
            Scenario("Date in the past", {**_PTP_IN, "promised_date_iso": "2020-01-01"}, _r(status="clarify_date", reason="past"), True),
            Scenario("Date unclear", {**_PTP_IN, "promised_date_iso": "next week"}, _r(status="clarify_date", reason="unclear"), True),
            Scenario("Not verified", _PTP_IN, _r(status="not_allowed")),
        ),
    ),
    ToolSpec(
        "call",
        "Call lines",
        "The line spoken when a tool crashes. (The first message is edited in the Prompt tab.)",
        (Status("tool_error", "Any unexpected tool failure"),),
        (Scenario("Tool crashed", {}, _r(status="tool_error")),),
        callable=False,
        required_say=frozenset({"tool_error"}),
    ),
)
SPECS: dict[str, ToolSpec] = {t.name: t for t in TOOLS}
CALLABLE_TOOLS = tuple(t.name for t in TOOLS if t.callable)
TEMPLATE_VARS = {"tool", "input", "response"}


# ── files + compile cache ────────────────────────────────────────────────────
_env = make_env()
_lock = threading.Lock()
_compiled: dict[str, Template] = {}
_file_cache: dict[Path, tuple[float, str]] = {}


def _read(path: Path) -> str:
    """File text, re-read only when its mtime changes (edits apply to the next tool call)."""
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return ""
    with _lock:
        hit = _file_cache.get(path)
        if hit is None or hit[0] != mtime:
            hit = (mtime, path.read_text(encoding="utf-8"))
            _file_cache[path] = hit
        return hit[1]


def file_name(tool: str, part: str) -> str:
    return f"tools/{tool}.{part}.j2"


def _edit_path(tool: str, part: str) -> Path:
    return EDIT_DIR / f"{tool}.{part}.j2"


def default_source(tool: str, part: str) -> str:
    return _read(DEFAULTS_DIR / f"{tool}.{part}.default.j2")


def source(tool: str, part: str) -> str:
    p = _edit_path(tool, part)
    return _read(p) if p.exists() else default_source(tool, part)


def _compile(src: str) -> Template:
    t = _compiled.get(src)
    if t is None:
        if len(_compiled) > 128:
            _compiled.clear()
        t = _compiled[src] = _env.from_string(src)
    return t


def collapse(text: Any) -> str:
    return " ".join(str(text or "").split())


def context_for(state: CallState, today: Optional[dt.date] = None, **extras: Any) -> dict[str, Any]:
    """AUTH allow-list until the caller is verified (no loan field can leak), LOAN after."""
    base = build_loan_context(state, today) if state.verified else build_auth_context(state, today)
    return {**base, **extras}


def _text(src: str, ctx: dict[str, Any]) -> str:
    return collapse(_compile(src).render(**ctx)) if src.strip() else ""


def _part(tool: str, part: str, ctx: dict[str, Any], required: bool) -> str:
    """Render one Output template; a template that fails (or a required line that renders
    empty) falls back to the shipped default."""
    failed = False
    try:
        out = _text(source(tool, part), ctx)
    except Exception:
        failed, out = True, ""
        logger.exception("%s failed for status %s; using the default", file_name(tool, part), (ctx.get("response") or {}).get("status"))
    if out or not (failed or required):
        return out
    try:
        return _text(default_source(tool, part), ctx)
    except Exception:
        logger.exception("default %s failed", file_name(tool, part))
        return ""


# ── runtime: Output from input + response ────────────────────────────────────
def output(
    tool: str,
    inp: dict[str, Any],
    response: dict[str, Any],
    state: CallState,
    today: Optional[dt.date] = None,
    module: Optional[str] = None,
) -> tuple[str, str]:
    """(line the tool speaks, text returned to the LLM). `module` = the module the tool
    was called in (defaults to the call's current context)."""
    spec = SPECS[tool]
    ctx = context_for(state, today)
    ctx.update(context_phase=module or state.context_phase, tool=tool, input=dict(inp), response=dict(response))
    say = _part(tool, "say", ctx, required=response.get("status") in spec.required_say)
    note = _part(tool, "return", ctx, required=False)
    return say, note


def _modules_in(src: str) -> set[str]:
    """Modules a template has a branch for: any `context_phase == "AUTH"` / `in [...]` test."""
    found: set[str] = set()
    for cmp in _env.parse(src).find_all(nodes.Compare):
        operands = [cmp.expr, *[op.expr for op in cmp.ops]]
        if not any(isinstance(o, nodes.Name) and o.name == "context_phase" for o in operands):
            continue
        if not any(op.op in ("eq", "in") for op in cmp.ops):
            continue
        for o in operands:
            if isinstance(o, nodes.Const) and o.value in PHASES:
                found.add(o.value)
            elif isinstance(o, (nodes.List, nodes.Tuple)):
                found |= {i.value for i in o.items if isinstance(i, nodes.Const) and i.value in PHASES}
    return found


def phases_of(tool: str, sources: Optional[dict[str, str]] = None) -> tuple[list[str], list[str]]:
    """(modules the tool is offered in, warnings) = modules with a branch in its say or return template."""
    found: set[str] = set()
    warnings: list[str] = []
    for part in PARTS:
        src = (sources or {}).get(part)
        src = source(tool, part) if src is None else src
        try:
            found |= _modules_in(src)
        except TemplateSyntaxError:
            found |= _modules_in(default_source(tool, part))
            warnings.append(f"{part}: syntax error — modules taken from the default template")
    return [p for p in PHASES if p in found], warnings


def phases_for(tool: str) -> list[str]:
    return phases_of(tool)[0]


def tools_in(phase: str) -> list[str]:
    return [name for name in CALLABLE_TOOLS if phase in phases_for(name)]


def warm() -> None:
    for t in TOOLS:
        for part in PARTS:
            for src in (source(t.name, part), default_source(t.name, part)):
                try:
                    _compile(src)
                except TemplateSyntaxError:
                    logger.warning("%s has a syntax error; the default is used until it is fixed", file_name(t.name, part))


# ── Input: description + parameter descriptions (Jinja, not per customer) ────
INPUT_VARS = ("context_phase", "today_iso", "today_date", "today_weekday")


def _inputs_path() -> Path:
    return EDIT_DIR / "inputs.json"


def input_overrides(tool: str) -> dict[str, Any]:
    raw = (read_json(_inputs_path(), {}) or {}).get(tool) or {}
    return {"description": raw.get("description") or None, "params": dict(raw.get("params") or {})}


def _input_ctx(tool: str, phase: str, today: Optional[dt.date]) -> dict[str, Any]:
    t = today or config_today()
    return {
        "context_phase": phase,
        "tool": tool,
        "today_iso": t.isoformat(),
        "today_date": f"{t.strftime('%A')}, {format_date(t.isoformat(), 'en-IN', with_year=True)}",
        "today_weekday": t.strftime("%A"),
    }


def describe(tool: str, phase: str, today: Optional[dt.date] = None, override: Optional[dict[str, Any]] = None) -> tuple[str, dict[str, str], list[str]]:
    """(description, {param: description}, warnings) from the Input overrides, rendered for
    the module the tool set is built for; "" / missing = the built-in text."""
    ov = override if override is not None else input_overrides(tool)
    ctx = _input_ctx(tool, phase, today)
    warnings: list[str] = []

    def one(label: str, src: Optional[str]) -> str:
        if not src:
            return ""
        try:
            return _text(src, ctx)
        except Exception as e:
            warnings.append(f"{label}: {type(e).__name__}: {e} — built-in text used")
            return ""

    desc = one("description", ov.get("description"))
    params = {k: v for k, v in ((k, one(k, s)) for k, s in (ov.get("params") or {}).items()) if v}
    return desc, params, warnings


def save_input(tool: str, description: Optional[str], params: dict[str, Optional[str]], known_params: list[str], builtin: dict[str, Any]) -> list[str]:
    """Store the Input overrides (only text that differs from the built-in). Syntax errors
    block; unknown variables are warnings."""
    warnings: list[str] = []
    entry: dict[str, Any] = {"params": {}}
    for label, src in [("description", description), *list(params.items())]:
        if label != "description" and label not in known_params:
            raise ToolTemplateError(f"'{label}' is not a parameter of {tool}")
        if not src or not src.strip():
            continue
        ast = _syntax(src, label)
        unknown = meta.find_undeclared_variables(ast) - set(INPUT_VARS) - {"tool"}
        warnings += [f"{label}: '{n}' is not available in a description (renders empty)" for n in sorted(unknown)]
        default = builtin["description"] if label == "description" else builtin["params"].get(label, "")
        if collapse(src) == collapse(default):
            continue
        if label == "description":
            entry["description"] = src
        else:
            entry["params"][label] = src
    data = read_json(_inputs_path(), {}) or {}
    if entry.get("description") or entry["params"]:
        data[tool] = entry
    else:
        data.pop(tool, None)
    EDIT_DIR.mkdir(parents=True, exist_ok=True)
    write_json_atomic(_inputs_path(), data)
    return warnings


def reset_input(tool: str) -> None:
    data = read_json(_inputs_path(), {}) or {}
    if tool in data:
        data.pop(tool)
        write_json_atomic(_inputs_path(), data)


# ── editor API (Tools tab) ───────────────────────────────────────────────────
class ToolTemplateError(ValueError):
    pass


def _syntax(src: str, label: str = "") -> Any:
    try:
        ast = _env.parse(src)
        meta.find_undeclared_variables(ast)  # compiles: an unknown filter / test raises here
        return ast
    except TemplateSyntaxError as e:  # includes TemplateAssertionError
        raise ToolTemplateError(f"{label + ': ' if label else ''}line {e.lineno}: {e.message}") from e


def _unknown_vars(ast: Any) -> list[str]:
    from core import prompt_store

    assigned: set[str] = set()
    for node in ast.find_all((nodes.Assign, nodes.AssignBlock)):
        for n in [node.target, *node.target.find_all(nodes.Name)]:
            if isinstance(n, nodes.Name):
                assigned.add(n.name)
    unknown = meta.find_undeclared_variables(ast) - set(prompt_store.KNOWN) - TEMPLATE_VARS - assigned
    return [f"Variable '{n}' is not a known variable (renders empty unless set)" for n in sorted(unknown)]


def _info(t: ToolSpec) -> dict[str, Any]:
    ov = input_overrides(t.name)
    return {
        "name": t.name,
        "title": t.title,
        "summary": t.summary,
        "callable": t.callable,
        "phases": phases_of(t.name)[0] if t.callable else [],
        "modified": {**{part: source(t.name, part) != default_source(t.name, part) for part in PARTS}, "input": bool(ov["description"] or ov["params"])},
        "statuses": [{"value": s.value, "when": s.when, "fields": [{"name": f.name, "description": f.description} for f in s.fields]} for s in t.statuses],
    }


def tools_list() -> dict[str, Any]:
    from core import prompt_store

    return {"tools": [_info(t) for t in TOOLS], "variables": prompt_store.VARIABLES, "helpers": prompt_store.HELPERS, "input_variables": list(INPUT_VARS)}


def doc(tool: str) -> dict[str, Any]:
    out = _info(SPECS[tool])
    out["files"] = {part: {"file": file_name(tool, part), "content": source(tool, part)} for part in PARTS}
    out["input"] = input_overrides(tool)
    out["phase_warnings"] = phases_of(tool)[1]
    return out


def _reply_label(tool: str, inp: dict[str, Any], resp: dict[str, Any], say: str) -> str:
    if not SPECS[tool].callable:
        return "spoken"
    if say and inp.get("needs_dynamic_reply"):
        return "tool speaks, then the LLM continues"
    return "tool speaks — no LLM reply" if say else "LLM replies"


def preview(
    tool: str,
    borrower: Borrower,
    language: str,
    sources: Optional[dict[str, str]] = None,
    input_override: Optional[dict[str, Any]] = None,
    today: Optional[dt.date] = None,
) -> dict[str, Any]:
    """Run every sample scenario of the (possibly unsaved) Output templates for a customer,
    per module, plus the rendered Input. Never raises: problems come back as warnings."""
    from core import prompt_store

    spec = SPECS[tool]
    t = today or config_today()
    srcs = {part: (sources or {}).get(part) if (sources or {}).get(part) is not None else source(tool, part) for part in PARTS}
    errors: dict[str, str] = {}
    warnings: list[str] = []
    for part in PARTS:
        try:
            warnings += [f"{part}: {w}" for w in _unknown_vars(_syntax(srcs[part]))]
        except ToolTemplateError as e:
            errors[part] = str(e)
    phases, pw = phases_of(tool, srcs) if spec.callable else ([], [])
    warnings += pw
    groups = []
    for module in (phases if spec.callable else [None]):
        rows = []
        for sc in spec.scenarios:
            state = prompt_store._state(borrower, "LOAN" if sc.verified else "AUTH", language)
            resp = sc.response(borrower, language, t)
            inp = dict(sc.input)
            if tool == "record_promise_to_pay" and not inp.get("promised_date_iso"):
                inp["promised_date_iso"] = resp.get("promised_date", "")
            ctx = context_for(state, t)
            ctx.update(context_phase=module or "AUTH", tool=tool, input=inp, response=resp)
            row: dict[str, Any] = {"title": sc.title, "input": inp, "response": resp, "issues": []}
            for part in PARTS:
                text = ""
                if part in errors:
                    row["issues"].append(f"{part}: syntax error — the default is used")
                    text = _text(default_source(tool, part), ctx)
                else:
                    try:
                        text = _text(srcs[part], ctx)
                    except Exception as e:
                        row["issues"].append(f"{part}: {type(e).__name__}: {e} — the default is used")
                        text = _text(default_source(tool, part), ctx)
                if part == "say" and not text and resp.get("status") in spec.required_say:
                    row["issues"].append("This line can't be empty — the default is used")
                    text = _text(default_source(tool, part), ctx)
                row[part] = text
            row["reply"] = _reply_label(tool, inp, resp, row["say"])
            rows.append(row)
        groups.append({"module": module, "rows": rows})
    inp_out = None
    if spec.callable:
        desc, params, iw = describe(tool, (phases or ["AUTH"])[0], t, input_override)
        warnings += iw
        inp_out = {"description": desc, "params": params}
    return {"errors": errors, "warnings": warnings, "phases": phases, "modules": groups, "input": inp_out}


def save(tool: str, part: str, content: str, sample_borrower: Borrower) -> dict[str, Any]:
    """Syntax is the ONLY blocking check; everything else comes back as warnings."""
    if part not in PARTS:
        raise ToolTemplateError(f"unknown part '{part}'")
    _syntax(content, part)
    warnings: list[str] = []
    for lang in ("en-IN", "hi-IN"):
        p = preview(tool, sample_borrower, lang, {part: content})
        for w in p["warnings"]:
            if w.startswith(part) and w not in warnings:
                warnings.append(w)
        for g in p["modules"]:
            for row in g["rows"]:
                for issue in row["issues"]:
                    w = f"{row['title']} ({lang}): {issue}"
                    if w not in warnings:
                        warnings.append(w)
    EDIT_DIR.mkdir(parents=True, exist_ok=True)
    write_text_atomic(_edit_path(tool, part), content)
    return {**doc(tool), "warnings": warnings}


def reset(tool: str, part: str) -> dict[str, Any]:
    p = _edit_path(tool, part)
    if p.exists():
        p.unlink()
    return doc(tool)
