"""Dev API: Engine & Voice Config, unified prompt (syntax-only save, warnings, leak-proof
AUTH preview, conditional LOAN branches), call traces + audio (Range), demo lockout,
custom eval scenarios. Every file it writes is redirected to a temp dir."""

import shutil
import wave

import pytest
from fastapi.testclient import TestClient

import core.prompt_engine as prompt_engine
import core.prompt_store as prompt_store
import core.providers as providers
import evals.scenarios as scenarios
import server.dev_api as dev_api
from core.config import settings
from server.app import app


@pytest.fixture()
def client(tmp_path, monkeypatch):
    pdir = tmp_path / "prompts"
    shutil.copytree(prompt_engine.PROMPTS_DIR, pdir, ignore=shutil.ignore_patterns("__pycache__"))
    # start from the shipped prompt, whatever has been edited in the Prompt tab
    shutil.copyfile(pdir / prompt_engine.DEFAULT_TEMPLATE_NAME, pdir / prompt_engine.TEMPLATE_NAME)
    monkeypatch.setattr(prompt_engine, "PROMPTS_DIR", pdir)
    monkeypatch.setattr(prompt_store, "PROMPTS_DIR", pdir)
    monkeypatch.setattr(providers, "PIPELINE_PATH", tmp_path / "pipeline.json")
    monkeypatch.setattr(scenarios, "CUSTOM_SCENARIOS_PATH", tmp_path / "custom.json")
    monkeypatch.setattr(dev_api, "RECORDINGS_DIR", tmp_path / "recordings")
    object.__setattr__(settings, "app_mode", "dev")
    return TestClient(app)


# ── Engine & Voice Config ────────────────────────────────────────────────────
def test_config_and_pipeline_persistence(client):
    cfg = client.get("/api/config").json()
    assert cfg["mode"] == "dev" and cfg["pipeline"]["tts_voice"] and "thinking_levels" in cfg["catalog"]
    assert any(p["supports_thinking"] for p in cfg["catalog"]["llm"])
    out = client.put("/api/config/pipeline", json={"tts_speed": 0.85, "stt_min_endpointing_ms": 120, "interruption_min_words": 3, "llm_temperature": 0.7, "tts_language_mode": "hi"}).json()
    assert out["tts_speed"] == 0.85 and out["stt_min_endpointing_ms"] == 120 and out["interruption_min_words"] == 3
    assert out["llm_temperature"] == 0.7 and out["tts_language_mode"] == "hi"
    assert client.get("/api/config/pipeline").json() == out  # persisted
    clamped = client.put("/api/config/pipeline", json={"tts_speed": 9, "stt_provider": "nope"}).json()
    assert clamped["tts_speed"] == 1.5 and clamped["stt_provider"] == out["stt_provider"]


# ── unified prompt ───────────────────────────────────────────────────────────
def test_prompt_get_and_auth_preview_is_leak_proof(client):
    p = client.get("/api/prompt").json()
    assert p["name"] == "system_prompt.j2" and not p["modified"]
    assert {"context_phase", "emi_amount", "days_overdue"} <= {v["name"] for v in p["variables"]}
    auth = client.post("/api/prompt/preview", json={"borrower_id": "LUM-1001", "context_phase": "AUTH", "language_code": "en-IN"}).json()
    assert "CURRENT PHASE: IDENTITY CHECK" in auth["prompt"] and auth["warnings"] == []
    assert "verify_dob" in auth["prompt"] and "context_switch" not in auth["prompt"]
    for leak in ("twelve thousand", "Personal Loan", "fifth of December", "seven, eight, two, one", "four, five, six, nine"):
        assert leak not in auth["prompt"]
    loan = client.post("/api/prompt/preview", json={"borrower_id": "LUM-1001", "context_phase": "LOAN", "language_code": "en-IN"}).json()
    assert "twelve thousand five hundred rupees" in loan["prompt"] and "PRE-DUE FLOW" in loan["prompt"]
    assert "Saturday, Saturday" not in loan["prompt"] and "Saturday, Saturday" not in auth["prompt"]


def test_save_is_syntax_only_with_soft_warnings(client):
    custom = (
        "{% if context_phase == 'AUTH' %}AUTH {{ emi_amount }} {{ spell_number(emi_amount, language_code) }}|{{ test_unset_var }}|"
        "{% elif context_phase == 'LOAN' %}{% if days_overdue > 15 %}FIRM{% elif emi_amount < 5000 %}SHORT{% else %}STD{% endif %} "
        "{{ format_date(due_date, language_code) }} {{ spell_digits(loan_account_last4, language_code) }}{% endif %}"
    )
    r = client.put("/api/prompt", json={"content": custom})
    assert r.status_code == 200 and r.json()["saved"] is True
    assert any("test_unset_var" in w for w in r.json()["warnings"])
    auth = client.post("/api/prompt/preview", json={"borrower_id": "LUM-1001", "context_phase": "AUTH"}).json()
    assert auth["prompt"] == "AUTH  |  |".strip() or "12500" not in auth["prompt"]  # loan vars absent -> empty
    assert "12500" not in auth["prompt"] and "twelve" not in auth["prompt"]
    loan = client.post("/api/prompt/preview", json={"borrower_id": "LUM-1001", "context_phase": "LOAN"}).json()
    assert loan["prompt"].startswith("STD") and "the fifth of December" in loan["prompt"]
    bad = client.put("/api/prompt", json={"content": "{% if context_phase %}unclosed"})
    assert bad.status_code == 422 and "line" in bad.json()["detail"]
    assert client.post("/api/prompt/reset").json()["modified"] is False


def test_full_name_and_helpers_as_filters(client):
    tpl = (
        "{{ full_name }}|{{ first_name }}"
        "{% if context_phase == 'LOAN' %}|{{ emi_amount | spell_number(language_code) }}"
        "|{{ loan_account_last4 | spell_digits(language_code) }}{% endif %}"
    )
    vars_ = {v["name"] for v in client.get("/api/prompt").json()["variables"]}
    assert "full_name" in vars_
    auth = client.post("/api/prompt/preview", json={"borrower_id": "LUM-1001", "context_phase": "AUTH", "template_override": tpl}).json()
    assert auth["warnings"] == [] and auth["prompt"].count("|") == 1
    full, first = auth["prompt"].split("|")
    assert full.startswith(first) and " " in full
    loan = client.post("/api/prompt/preview", json={"borrower_id": "LUM-1001", "context_phase": "LOAN", "template_override": tpl}).json()
    assert "twelve thousand five hundred" in loan["prompt"] and "seven, eight, two, one" in loan["prompt"]
    hi = client.post("/api/prompt/preview", json={"borrower_id": "LUM-1001", "context_phase": "AUTH", "language_code": "hi-IN", "template_override": "{{ full_name }}"}).json()
    assert hi["prompt"] == "Rajesh Sharma"  # names stay in English in Hindi calls (no Hindi spelling in client data)


def test_preview_runtime_error_is_a_warning_not_a_crash(client):
    r = client.post("/api/prompt/preview", json={"context_phase": "AUTH", "template_override": "{% if missing_number > 15 %}x{% endif %}"}).json()
    assert r["prompt"] == "" and any("Render error" in w for w in r["warnings"])


def test_safe_helpers_never_raise():
    from jinja2 import ChainableUndefined

    from core.formatters import format_date, loan_type_label, overdue_phrase, spell_digits, spell_number

    for fn in (spell_number, spell_digits, format_date, loan_type_label, overdue_phrase):
        assert fn(None) == "" and fn(ChainableUndefined(name="x")) == "" and fn("  ") == ""


# ── traces + audio ───────────────────────────────────────────────────────────
def test_call_trace_and_audio_range(client, tmp_path, monkeypatch):
    record = {
        "call_id": "call-test123",
        "borrower_id": "LUM-1001",
        "borrower_name": "Rajesh Sharma",
        "timestamp": 1.0,
        "transcript": [
            {"role": "assistant", "text": "Hello", "ts": 10.0, "source": "static", "static_kind": "greeting"},
            {"role": "user", "text": "Yes", "ts": 12.0},
            {"role": "assistant", "text": "Thanks", "ts": 14.0, "source": "llm"},
        ],
        "tool_events": [],
        "latency_metrics": [{"turn_index": 1, "total_perceived_ms": 900.0, "ts": 14.0}],
    }
    trace = {"turns": [{"turn_idx": 0, "llm": None}, {"turn_idx": 1, "llm": {"rendered_prompt": "SYS", "messages": [{"role": "user", "content": "Yes"}], "raw_output": "<LANG:en-IN>Thanks"}}]}
    monkeypatch.setattr(dev_api, "get_outcome", lambda cid: record if cid == "call-test123" else None)
    monkeypatch.setattr(dev_api, "load_trace", lambda cid: trace)
    out = client.get("/api/calls/call-test123").json()
    assert out["audio_url"] is None and out["turns"][1]["llm"]["rendered_prompt"] == "SYS"
    assert client.get("/api/calls/nope").status_code == 404
    rec_dir = tmp_path / "recordings"
    rec_dir.mkdir()
    with wave.open(str(rec_dir / "call-test123.wav"), "wb") as w:
        w.setnchannels(2), w.setsampwidth(2), w.setframerate(16000), w.writeframes(b"\x00\x00" * 2 * 16000)
    assert client.get("/api/calls/call-test123").json()["audio_url"] == "/api/calls/call-test123/audio"
    full = client.get("/api/calls/call-test123/audio")
    assert full.status_code == 200 and full.headers["content-type"] == "audio/wav"
    part = client.get("/api/calls/call-test123/audio", headers={"Range": "bytes=0-99"})
    assert part.status_code == 206 and len(part.content) == 100
    # demo mode: no prompts / history leave the server
    object.__setattr__(settings, "app_mode", "demo")
    try:
        demo = client.get("/api/calls/call-test123").json()
        assert demo["turns"][1]["llm"]["rendered_prompt"] is None and demo["turns"][1]["llm"]["messages"] is None
        assert demo["turns"][1]["rendered_system_prompt"] is None and demo["turns"][1]["messages_sent"] is None
    finally:
        object.__setattr__(settings, "app_mode", "dev")


def test_trace_debugger_fields_and_descriptions(client, monkeypatch):
    from core.trace import describe_call, enrich_turns

    turns = [
        {"turn_idx": 0, "start_sec": 1.0, "user_text": None, "assistant": [{"text": "Hello", "raw_text": "<LANG:en-IN>Hello", "source": "static", "static_kind": "greeting"}], "tool_calls": [], "spans": {}, "llm": None, "state": {"context_phase": "AUTH", "language_code": "en-IN", "verified": False}},
        {"turn_idx": 1, "start_sec": 8.0, "user_text": "1 Jan 1990", "assistant": [], "spans": {"e2e_ms": 700.0}, "llm": None, "state": {"context_phase": "AUTH", "language_code": "en-IN", "verified": False},
         "tool_calls": [{"name": "context_switch", "args": {"provided_dob": "1990-01-01"}, "result": {"status": "not_verified"}, "mode": "static", "latency_ms": 5.0, "jev_confidence": 0.1}]},
        {"turn_idx": 2, "start_sec": 17.0, "user_text": "14 May 1988", "spans": {"e2e_ms": 394.0, "eou_ms": 180.0}, "llm": {"rendered_prompt": "SYS", "messages": [], "raw_output": "", "fast_path": "fast_dob"},
         "assistant": [{"text": "Thank you, verified.", "raw_text": "<LANG:en-IN>Thank you, verified.", "source": "static", "static_kind": "verified_intro"}],
         "state": {"context_phase": "AUTH", "language_code": "en-IN", "verified": False},
         "tool_calls": [{"name": "context_switch", "args": {"provided_dob": "1988-05-14"}, "result": {"status": "verified", "current_context": "LOAN"}, "mode": "static", "latency_ms": 7.0, "jev_confidence": 1.0}]},
        {"turn_idx": 3, "start_sec": 40.0, "user_text": "Bye", "spans": {}, "llm": None, "state": {"context_phase": "LOAN", "language_code": "en-IN", "verified": True},
         "assistant": [{"text": "Goodbye.", "raw_text": "<LANG:en-IN>Goodbye.<HANGUP>", "source": "llm"}], "tool_calls": []},
    ]
    out = enrich_turns(turns, {"context_switch": ["provided_dob", "language_code", "next_focus"]})
    t2 = out[2]
    assert t2["turn_index"] == 2 and t2["timestamp_sec"] == 17.0
    assert (t2["context_phase_before"], t2["context_phase_after"]) == ("AUTH", "LOAN")
    assert t2["tool_calls"][0]["params"] == {"provided_dob": "1988-05-14", "language_code": None, "next_focus": None}
    assert t2["tool_calls"][0]["duration_ms"] == 7.0 and t2["tool_calls"][0]["error_code"] is None
    assert t2["state"]["failed_auth_attempts"] == 1 and t2["spans"]["eou_delay_ms"] == 180.0 and t2["spans"]["total_perceived_ms"] == 394.0
    assert t2["rendered_system_prompt"] == "SYS" and t2["parsed_tags"] == {"lang": "en-IN", "action": None}
    assert "context_switch → verified (Jev 1.00)" in t2["summary"] and "AUTH → LOAN" in t2["summary"] and "394 ms" in t2["summary"]
    assert out[0]["summary"] == "Opening greeting (static)." and out[3]["parsed_tags"]["action"] == "HANGUP"
    line = describe_call(out, {"promise_to_pay_date": "2026-12-10", "payment_link_sent": False}, "agent_hangup")
    assert line == "Verified DOB on turn #2 (Jev 1.00), promised to pay on 10 Dec 2026, ended with HANGUP."
    assert describe_call(out[:2], {}, "caller_hangup") == "Not verified (1 wrong DOB attempt), ended: caller hangup."


def test_build_turns_groups_and_times():
    from core.trace import build_turns

    transcript = [
        {"role": "assistant", "text": "Hello", "raw_text": "<LANG:en-IN>Hello", "ts": 10.0, "source": "static", "static_kind": "greeting"},
        {"role": "user", "text": "Yes", "ts": 12.0, "phase": "AUTH", "language": "en-IN", "verified": False},
        {"role": "assistant", "text": "Your DOB?", "ts": 15.0, "source": "llm"},
    ]
    gens = [{"ts": 11.9, "rendered_prompt": "P", "messages": [], "raw_output": "<LANG:en-IN>Your DOB?", "tool_calls": [], "ttft_ms": 600.0, "total_ms": 900.0}]
    timeline = [
        {"ts": 9.0, "who": "agent", "state": "speaking"},
        {"ts": 11.0, "who": "user", "state": "speaking"},
        {"ts": 11.6, "who": "user", "state": "listening"},
        {"ts": 12.8, "who": "agent", "state": "speaking"},
    ]
    turns = build_turns(transcript, [], gens, [], timeline, t0=8.0)
    assert [t["turn_idx"] for t in turns] == [0, 1]
    assert turns[0]["start_sec"] == 1.0 and turns[1]["start_sec"] == 3.0  # greeting at 9 s, user at 11 s
    assert turns[1]["llm"]["ttft_ms"] == 600.0 and turns[1]["spans"]["e2e_ms"] == 1200.0  # 11.6 -> 12.8
    assert turns[1]["assistant"][0]["start_sec"] == 4.8


# ── demo lockout + scenarios ─────────────────────────────────────────────────
def test_demo_mode_hides_prompt_and_playground(client):
    object.__setattr__(settings, "app_mode", "demo")
    try:
        assert client.get("/api/config").json()["mode"] == "demo"
        assert client.get("/api/prompt").status_code == 403
        assert client.post("/api/prompt/preview", json={}).status_code == 403
        assert client.post("/api/playground/run", json={"messages": []}).status_code == 403
        assert client.post("/api/evals/jobs", json={}).status_code == 403
        for path in ("/api/evals/runs", "/api/evals/scenarios", "/api/evals/jobs", "/api/tools/config", "/api/prompt/first-message", "/api/prompt/silence"):
            assert client.get(path).status_code == 403, path
    finally:
        object.__setattr__(settings, "app_mode", "dev")


def test_silence_lines_api(client):
    doc = client.get("/api/prompt/silence").json()
    assert [l["name"] for l in doc["lines"]] == ["silence_checkin", "silence_close", "max_duration_close", "max_turns_close"]
    assert doc["timing"]["silent_seconds"] >= 3
    assert client.put("/api/prompt/silence/silence_checkin", json={"content": "{% if %}"}).status_code == 422
    assert client.put("/api/prompt/silence/nope", json={"content": "x"}).status_code == 404
    saved = client.put("/api/prompt/silence/silence_checkin", json={"content": "Ask {{ first_name }} after {{ silent_seconds }}s."}).json()
    assert saved["lines"][0]["modified"] is True
    prev = client.post("/api/prompt/silence/preview", json={"borrower_id": "LUM-1001"}).json()
    assert prev["silence_checkin"]["rendered"]["AUTH"].startswith("Ask Rajesh after ")
    assert client.post("/api/prompt/silence/silence_checkin/reset").json()["lines"][0]["modified"] is False


def test_custom_scenarios_crud(client):
    base = len(client.get("/api/evals/scenarios").json())
    body = {
        "id": "custom_upi_question",
        "title": "Asks if UPI works",
        "borrower_id": "LUM-1001",
        "persona": "You are Rajesh... ask whether the link works with UPI.",
        "expected": {"verified": True, "outcomes": ["will_pay_on_time"], "payment_link_sent": True},
    }
    assert client.post("/api/evals/scenarios", json=body).json()["builtin"] is False
    assert len(client.get("/api/evals/scenarios").json()) == base + 1
    assert client.post("/api/evals/scenarios", json={**body, "id": "already_paid"}).status_code == 400
    assert client.delete("/api/evals/scenarios/custom_upi_question").status_code == 204
