import pytest

from core import silence_lines
from core.models import CallState
from core.providers import RuntimeConfig, _keyterms_ok, resolve
from tests.test_tools import make_borrower

TIMES = silence_lines.timing(8, 12, 300)


def _state(verified=False, lang="en-IN"):
    return CallState(call_id="t", borrower=make_borrower(), active_language=lang, verified=verified)


def test_default_checkin_matches_the_old_hardcoded_instruction():
    text = silence_lines.instruction("silence_checkin", _state(), TIMES)
    assert text == (
        "The caller has been silent for about 8 seconds. In ONE short, warm sentence, check whether they are still there, "
        "picking up from the last thing you asked. Start with the language tag for the current call language (en-IN). Do not call any tool."
    )


def test_edit_is_used_with_timing_and_call_variables():
    silence_lines.save("silence_checkin", "After {{ silent_seconds }}s ask {{ first_name }} if they are there.")
    text = silence_lines.instruction("silence_checkin", _state(), silence_lines.timing(5, 10, 600))
    assert text.startswith("After 5s ask Rajesh if they are there.")
    assert text.endswith("Do not call any tool.")
    assert silence_lines.doc()["lines"][0]["modified"] is True
    silence_lines.reset("silence_checkin")
    assert silence_lines.doc()["lines"][0]["modified"] is False


def test_loan_fields_are_empty_before_verification():
    silence_lines.save("silence_close", "EMI {{ emi_amount }} due {{ due_date }}. Say goodbye.")
    before = silence_lines.instruction("silence_close", _state(verified=False), TIMES)
    after = silence_lines.instruction("silence_close", _state(verified=True), TIMES)
    assert "12500" not in before and before.startswith("EMI due . Say goodbye.")
    assert "12500" in after


def test_broken_or_empty_edit_falls_back_to_the_default(tmp_path):
    silence_lines.EDIT_DIR.mkdir(parents=True, exist_ok=True)
    (silence_lines.EDIT_DIR / "max_duration_close.j2").write_text("{{ 1 / 0 }}", encoding="utf-8")
    assert silence_lines.instruction("max_duration_close", _state(), TIMES).startswith("You have reached the maximum call time.")
    silence_lines.save("max_duration_close", "   ")
    assert silence_lines.instruction("max_duration_close", _state(), TIMES).startswith("You have reached the maximum call time.")


def test_save_rejects_bad_syntax_and_warns_on_unknown_variables():
    with pytest.raises(silence_lines.SilenceLineError):
        silence_lines.save("silence_checkin", "{% if %}")
    res = silence_lines.save("silence_checkin", "Hi {{ nope }}")
    assert res["warnings"] == ["'nope' is not a call variable (renders empty)"]


def test_preview_shows_both_phases():
    b = _state().borrower
    out = silence_lines.preview(b, {"silence_checkin": "Check on {{ first_name }}; EMI {{ emi_amount }}."}, TIMES)
    row = out["silence_checkin"]
    assert row["rendered"]["AUTH"].startswith("Check on Rajesh; EMI .")
    assert row["rendered"]["LOAN"].startswith("Check on Rajesh; EMI 12500.")
    assert out["silence_close"]["rendered"]["AUTH"].startswith("The caller has not responded")
    assert silence_lines.preview(b, {"silence_checkin": "{% if %}"}, TIMES)["silence_checkin"]["syntax_error"]


def test_timing_lives_in_the_pipeline_config():
    cfg = resolve({"silence_checkin_s": 5, "silence_hangup_s": 999, "max_call_s": 10}, base=RuntimeConfig())
    assert (cfg.silence_checkin_s, cfg.silence_hangup_s, cfg.max_call_s) == (5, 60, 60)
    assert silence_lines.timing(8, 12, 330)["max_call_minutes"] == 5.5


def test_keyterms_only_for_saaras_v4():
    # Sarvam rejects keyterms on any other model, which crashed calls on Sarvam Realtime
    assert _keyterms_ok("saaras:v4")
    assert not _keyterms_ok("saaras:v3-realtime")
    assert not _keyterms_ok("saarika:v2.5")
