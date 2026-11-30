"""Smallest continuations are off by default, selectable per pipeline, and reach smallestai.TTS."""

import json
from pathlib import Path

import pytest

from core import config, providers
from core.providers import RuntimeConfig, build_tts_for, resolve


def test_off_by_default():
    assert RuntimeConfig().tts_use_continuations is False
    assert resolve(None, base=RuntimeConfig()).tts_use_continuations is False
    assert resolve({"tts_speed": 1.0}, base=RuntimeConfig()).tts_use_continuations is False
    saved = json.loads((Path(__file__).resolve().parents[1] / "data" / "pipeline_config.json").read_text(encoding="utf-8"))
    assert saved["tts_use_continuations"] is False


def test_resolve_accepts_true_and_back():
    on = resolve({"tts_use_continuations": True}, base=RuntimeConfig())
    assert on.tts_use_continuations is True
    assert resolve({"tts_speed": 0.9}, base=on).tts_use_continuations is True  # a partial patch keeps it
    assert resolve({"tts_use_continuations": False}, base=on).tts_use_continuations is False


@pytest.mark.parametrize(("raw", "want"), [(None, False), ("", False), ("false", False), ("0", False), ("true", True), ("1", True), ("on", True), ("junk", False)])
def test_env_default(monkeypatch, raw, want):
    if raw is None:
        monkeypatch.delenv("TTS_USE_CONTINUATIONS", raising=False)
    else:
        monkeypatch.setenv("TTS_USE_CONTINUATIONS", raw)
    assert config.Settings().tts_use_continuations is want


@pytest.mark.parametrize("flag", [False, True])
def test_build_tts_for_passes_use_continuations(monkeypatch, flag):
    seen: dict = {}

    class FakeTTS:
        def __init__(self, **kwargs):
            seen.update(kwargs)

    monkeypatch.setattr(providers.smallestai, "TTS", FakeTTS)
    build_tts_for(RuntimeConfig(tts_provider="smallest", tts_model="lightning_v3.1_pro", tts_voice="rhea", tts_use_continuations=flag), "hi-IN")
    assert seen["use_continuations"] is flag
    assert seen["max_buffer_flush_ms"] == 0
    assert seen["model"] == "lightning_v3.1_pro" and seen["voice_id"] == "rhea"
