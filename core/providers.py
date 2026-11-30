"""Provider catalog, the persisted ACTIVE pipeline config, and pipeline construction.

A provider is *available* when its LiveKit plugin is installed and its API key is
in .env. The Engine & Voice Config drawer edits the active config
(PUT /api/config/pipeline -> data/pipeline_config.json); every call starts with it
(sent in the dispatch metadata). Anything missing or unavailable falls back to the
.env defaults, so a bad pick can never stop a call from starting.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Optional

from livekit.agents import llm as lk_llm
from livekit.agents import stt as lk_stt

# LiveKit plugins must be registered on the main thread at import time.
from livekit.plugins import google, openai, sarvam, smallestai
from pydantic import BaseModel

from core.config import settings
from core.formatters import normalize_language

logger = logging.getLogger("lumen.providers")


PIPELINE_PATH = Path(__file__).resolve().parent.parent / "data" / "pipeline_config.json"
TTS_LANGUAGE_MODES = [
    {"id": "tag", "label": "Follow <LANG> tag"},
    {"id": "auto", "label": "Auto-detect"},
    {"id": "en", "label": "Always English"},
    {"id": "hi", "label": "Always Hindi"},
]
THINKING_LEVELS = ["minimal", "low", "medium", "high"]


class RuntimeConfig(BaseModel):
    """The pipeline a call runs with (= PipelineConfig in the UI)."""

    stt_provider: str = "sarvam"
    stt_model: str = ""
    stt_min_endpointing_ms: int = 230  # wait after the STT's end-of-speech before committing the turn (70 cut callers off mid-sentence)
    interruption_min_words: int = 2  # 1-word backchannels ("hmm", "haan") never cut Rhea off
    tts_provider: str = "smallest"
    tts_model: str = ""
    tts_voice: str = ""
    tts_speed: float = 0.9  # 1.0 sounded rushed on a live call; Smallest `speed` / Sarvam `pace`
    tts_language_mode: str = "tag"  # tag | auto | en | hi
    # Smallest only. On, the server released the unprimed first clause rushed (~7.0 syl/s vs
    # ~5.4 after), cut streamed replies mid-phrase and reconnected the socket every turn.
    # Off: one clean pass per reply on a pooled socket (call-82f0a0e772 + live A/B).
    tts_use_continuations: bool = False
    llm_provider: str = ""
    llm_model: str = ""
    llm_temperature: float = 1.0
    llm_thinking_level: str = "minimal"  # Gemini only
    # Krisp BVC on the caller's mic: its model load stalls the agent loop ~0.9 s when the
    # mic stream opens (measured greeting 2.08 s on vs 1.17 s off) -> off by default.
    noise_cancellation: bool = False
    silence_checkin_s: int = 8  # silence after Rhea finishes -> "are you still there?"
    silence_hangup_s: int = 12  # more silence -> goodbye + hang-up
    max_call_s: int = 300  # call length -> wrap-up + hang-up
    max_user_turns: int = 16  # caller turns -> wrap-up + hang-up (no call loops forever)


def _keyterms_ok(model: str) -> bool:
    """Sarvam accepts keyterms only on saaras:v4 (any other model rejects the stream)."""
    return model.startswith("saaras:v4")


# ── catalog ──────────────────────────────────────────────────────────────────
SARVAM_V3_SPEAKERS = [
    "ritu", "pooja", "simran", "kavya", "ishita", "shreya", "priya", "neha", "roopa", "suhani", "rupali", "tanya",
    "shruti", "kavitha", "shubh", "rahul", "amit", "ratan", "rohan", "dev", "manan", "sumit", "aditya", "kabir", "varun",
]
SARVAM_V4_FLASH_SPEAKERS = [
    "simran_en_recovery", "sanchita_en_recovery", "rohan_en_recovery", "dev_en_recovery", "shubh_en_recovery",
    "ishita_en_customer", "neha_en_customer", "shalini_en_customer", "simran_en_customer", "simran_en_conversation",
    "sanchita_en_insurance", "ishita_en_numbers", "shubh_en_numbers",
]
# Checked against GET /waves/v1/lightning-v3.1-pro/get_voices and a real hi + en synthesis
# (2026-11-30). aarav, diya, ananya, emily and jasmine are not pro voices (HTTP 400), so they
# are not offered. arjun synthesizes but its English pace was erratic (10-24 s for a ~7 s line).
SMALLEST_VOICES = [
    ("rhea", "female · Indian"),
    ("meher", "female · Indian"),
    ("mishka", "female · Indian"),
    ("sophia", "female · American, no Hindi"),
    ("devansh", "male · Indian, young"),
    ("samarth", "male · Indian, middle-aged (collections)"),
    ("sudarshan", "male · Indian, middle-aged (collections)"),
    ("arjun", "male · Indian, young (pace unstable)"),
]


def _m(model_id: str, label: Optional[str] = None, note: Optional[str] = None) -> dict[str, Any]:
    return {"id": model_id, "label": label or model_id, "note": note}


def _v(ids: list[str]) -> list[dict[str, str]]:
    return [{"id": i, "label": i} for i in ids]


def catalog() -> dict[str, Any]:
    cat: dict[str, Any] = _catalog()
    for p in cat["llm"]:
        p["supports_thinking"] = p["id"] == "gemini"
    cat["tts_language_modes"] = TTS_LANGUAGE_MODES
    cat["thinking_levels"] = THINKING_LEVELS
    return cat


def _catalog() -> dict[str, list[dict[str, Any]]]:
    sarvam_ok = bool(settings.sarvam_api_key)
    smallest_ok = bool(settings.smallest_api_key)
    google_ok = bool(settings.google_api_key)
    nebius_ok = bool(settings.deepseek_api_key)
    no_key = lambda env: f"{env} missing in .env"  # noqa: E731
    return {
        "stt": [
            {
                "id": "sarvam",
                "label": "Sarvam (streaming, server VAD)",
                "available": sarvam_ok,
                "reason": None if sarvam_ok else no_key("SARVAM_API_KEY"),
                "note": "Current default. Final transcript ~550 ms after speech ends; no interim transcripts, so a barge-in only stops Rhea after the caller finishes their sentence. Backup key failover.",
                "default_model": settings.stt_model,
                "models": [_m("saaras:v4", note="best accuracy, en/hi auto-detect"), _m("saaras:v3"), _m("saarika:v2.5")],
            },
            {
                "id": "sarvam_realtime",
                "label": "Sarvam Realtime (interim transcripts)",
                "available": sarvam_ok,
                "reason": None if sarvam_ok else no_key("SARVAM_API_KEY"),
                "note": "Interim transcripts, so barge-in is fast (measured: Rhea stops 1.2 s after the caller starts talking). Turn latency ≈ Sarvam. No keyterms (only saaras:v4 takes them).",
                "default_model": "saaras:v3-realtime",
                "models": [_m("saaras:v3-realtime"), _m("saaras:v4")],
            },
            {
                "id": "smallest",
                "label": "Smallest Pulse",
                "available": smallest_ok,
                "reason": None if smallest_ok else no_key("SMALLEST_API_KEY"),
                "note": "Fastest end-of-turn measured (+267 ms vs Sarvam +533 ms), but may end a turn at a mid-sentence pause. Language follows the call (en/hi).",
                "default_model": "pulse",
                "models": [_m("pulse")],
            },
        ],
        "tts": [
            {
                "id": "smallest",
                "label": "Smallest Lightning",
                "available": smallest_ok,
                "reason": None if smallest_ok else no_key("SMALLEST_API_KEY"),
                "note": "Current default (~200 ms TTFB warm). lightning_v3.1 (non-pro) is retired Nov 30, 2026.",
                "default_model": settings.tts_model,
                "default_voice": settings.tts_voice_id,
                "models": [_m("lightning_v3.1_pro")],
                "voices": {"lightning_v3.1_pro": [{"id": i, "label": label} for i, label in SMALLEST_VOICES]},
            },
            {
                "id": "sarvam",
                "label": "Sarvam Bulbul",
                "available": sarvam_ok,
                "reason": None if sarvam_ok else no_key("SARVAM_API_KEY"),
                "note": "Indian voices; language follows the <LANG> tag (target_language_code).",
                "default_model": "bulbul:v3",
                "default_voice": "ritu",
                "models": [_m("bulbul:v3"), _m("bulbul:v4-flash", note="voice name encodes the style")],
                "voices": {"bulbul:v3": _v(SARVAM_V3_SPEAKERS), "bulbul:v4-flash": _v(SARVAM_V4_FLASH_SPEAKERS)},
            },
        ],
        "llm": [
            {
                "id": "deepseek",
                "label": "Nebius (OpenAI-compatible)",
                "available": nebius_ok,
                "reason": None if nebius_ok else no_key("DEEPSEEK_NEBIUS_KEY"),
                "note": "Current default. DeepSeek V4.1 Flash-fast: ~600–650 ms TTFT in calls. Falls back to Gemini on error/stall.",
                "default_model": settings.deepseek_model,
                "models": [_m(settings.deepseek_model, note="fastest measured")],
            },
            {
                "id": "gemini",
                "label": "Google Gemini",
                "available": google_ok,
                "reason": None if google_ok else no_key("GOOGLE_API_KEY"),
                "note": "Thinking minimal, thoughts never streamed. ~850–950 ms TTFT.",
                "default_model": settings.llm_model,
                "models": [_m("gemini-3.5-flash-lite"), _m("gemini-3.5-flash")],
            },
            {
                "id": "sarvam",
                "label": "Sarvam LLM",
                "available": sarvam_ok,
                "reason": None if sarvam_ok else no_key("SARVAM_API_KEY"),
                "note": "Indic-tuned models (OpenAI-compatible).",
                "default_model": "sarvam-105b-conversations",
                "models": [_m("sarvam-105b-conversations"), _m("sarvam-105b"), _m("gemma4"), _m("glm5.2")],
            },
        ],
    }


def default_config() -> RuntimeConfig:
    llm_provider = settings.llm_provider if settings.llm_provider in ("deepseek", "gemini", "sarvam") else "gemini"
    if llm_provider == "deepseek" and not settings.deepseek_api_key:
        llm_provider = "gemini"
    return RuntimeConfig(
        stt_provider="sarvam",
        stt_model=settings.stt_model,
        stt_min_endpointing_ms=int(round(settings.stt_min_endpointing_delay * 1000)),
        interruption_min_words=2,
        tts_provider="smallest",
        tts_model=settings.tts_model,
        tts_voice=settings.tts_voice_id,
        tts_speed=settings.tts_speed,
        tts_language_mode="auto" if settings.tts_language_mode == "auto" else "tag",
        tts_use_continuations=settings.tts_use_continuations,
        llm_provider=llm_provider,
        llm_model=settings.deepseek_model if llm_provider == "deepseek" else settings.llm_model,
        llm_temperature=settings.llm_temperature,
        llm_thinking_level=settings.llm_thinking_level if settings.llm_thinking_level in THINKING_LEVELS else "minimal",
        noise_cancellation=settings.noise_cancellation == "bvc",
        silence_checkin_s=int(round(settings.silence_checkin_s)),
        silence_hangup_s=int(round(settings.silence_hangup_s)),
        max_call_s=int(round(settings.max_call_duration_s)),
        max_user_turns=int(round(settings.max_user_turns)),
    )


def _clamp(value: Any, lo: float, hi: float, cast: Any) -> Any:
    try:
        return cast(min(hi, max(lo, float(value))))
    except (TypeError, ValueError):
        return None


def resolve(raw: Optional[dict[str, Any]], base: Optional[RuntimeConfig] = None) -> RuntimeConfig:
    """Merge a (partial) selection over `base` (default: .env defaults); unavailable
    providers and out-of-range numbers fall back instead of failing."""
    base = base or default_config()
    if not raw:
        return base
    cat = catalog()
    data = base.model_dump()
    for kind in ("stt", "tts", "llm"):
        pid = raw.get(f"{kind}_provider")
        if pid is None:
            if raw.get(f"{kind}_model"):
                data[f"{kind}_model"] = raw[f"{kind}_model"]
            if kind == "tts" and raw.get("tts_voice"):
                data["tts_voice"] = raw["tts_voice"]
            continue
        prov = next((p for p in cat[kind] if p["id"] == pid), None)
        if prov is None or not prov["available"]:
            continue  # keep the current provider + model for this stage
        changed = pid != data[f"{kind}_provider"]
        data[f"{kind}_provider"] = pid
        data[f"{kind}_model"] = raw.get(f"{kind}_model") or (prov["default_model"] if changed else data[f"{kind}_model"]) or prov["default_model"]
        if kind == "tts":
            data["tts_voice"] = raw.get("tts_voice") or (prov.get("default_voice") if changed else data["tts_voice"]) or prov.get("default_voice") or ""
    for flag in ("noise_cancellation", "tts_use_continuations"):
        if flag in raw:
            data[flag] = bool(raw[flag])
    numeric = {
        "tts_speed": (0.6, 1.5, lambda x: round(x, 2)),
        "stt_min_endpointing_ms": (0, 2000, lambda x: int(round(x))),
        "interruption_min_words": (1, 10, lambda x: int(round(x))),
        "llm_temperature": (0.0, 2.0, lambda x: round(x, 2)),
        "silence_checkin_s": (3, 60, lambda x: int(round(x))),
        "silence_hangup_s": (3, 60, lambda x: int(round(x))),
        "max_call_s": (60, 1800, lambda x: int(round(x))),
        "max_user_turns": (4, 50, lambda x: int(round(x))),
    }
    for key, (lo, hi, cast) in numeric.items():
        if raw.get(key) is not None:
            v = _clamp(raw[key], lo, hi, cast)
            if v is not None:
                data[key] = v
    if raw.get("tts_language_mode") in {m["id"] for m in TTS_LANGUAGE_MODES}:
        data["tts_language_mode"] = raw["tts_language_mode"]
    if raw.get("llm_thinking_level") in THINKING_LEVELS:
        data["llm_thinking_level"] = raw["llm_thinking_level"]
    return RuntimeConfig(**data)


def load_active() -> RuntimeConfig:
    """The persisted active pipeline (Engine & Voice Config), over the .env defaults."""
    try:
        saved = json.loads(PIPELINE_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        saved = None
    return resolve(saved)


def save_active(patch: dict[str, Any]) -> RuntimeConfig:
    cfg = resolve(patch, base=load_active())
    PIPELINE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = PIPELINE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg.model_dump(), indent=2), encoding="utf-8")
    tmp.replace(PIPELINE_PATH)
    return cfg


# ── builders ─────────────────────────────────────────────────────────────────
def build_gemini(model: Optional[str] = None, temperature: Optional[float] = None, thinking_level: Optional[str] = None) -> Any:
    kwargs: dict[str, Any] = {}
    if settings.google_api_key:
        kwargs["api_key"] = settings.google_api_key
    return google.LLM(
        model=model or settings.llm_model,
        temperature=settings.llm_temperature if temperature is None else temperature,  # Google's recommendation for Gemini 3.x: 1.0
        thinking_config={"thinking_level": thinking_level or settings.llm_thinking_level, "include_thoughts": False},
        **kwargs,
    )


def build_llm_for(cfg: RuntimeConfig, *, fallback: bool = True) -> Any:
    provider, model, temp = cfg.llm_provider, cfg.llm_model, cfg.llm_temperature
    if provider == "deepseek" and settings.deepseek_api_key:
        primary: Any = openai.LLM(
            model=model or settings.deepseek_model,
            api_key=settings.deepseek_api_key,
            base_url=settings.deepseek_base_url,
            temperature=temp,
        )
    elif provider == "sarvam" and settings.sarvam_api_key:
        primary = sarvam.LLM(model=model or "sarvam-105b-conversations", api_key=settings.sarvam_api_key, temperature=temp)
    else:  # gemini, or the generic fallback
        return build_gemini(model or None, temp, cfg.llm_thinking_level)
    if fallback and settings.google_api_key:  # any non-Gemini primary falls back to Gemini on error / stall
        return lk_llm.FallbackAdapter(
            llm=[primary, build_gemini(None, temp, cfg.llm_thinking_level)],
            attempt_timeout=settings.llm_attempt_timeout_s,
            max_retry_per_llm=0,
        )
    return primary


def smallest_stt_language_for(lang: str) -> str:
    """SMALLEST_STT_LANGUAGE=auto (default): follow the call language. 'multi' was measured
    transcribing English speech in Devanagari script, so it is opt-in only."""
    if settings.smallest_stt_language not in ("", "auto"):
        return settings.smallest_stt_language
    return "hi" if normalize_language(lang) == "hi-IN" else "en"


def build_stt_for(cfg: RuntimeConfig, keyterms: Optional[list[str]] = None, language: str = "en-IN") -> Any:
    if cfg.stt_provider == "smallest" and settings.smallest_api_key:
        kw: dict[str, Any] = {}
        if keyterms:
            kw["keywords"] = [(k, 1.5) for k in keyterms][:20]
        return smallestai.STT(
            model=cfg.stt_model or "pulse",
            language=smallest_stt_language_for(language),
            api_key=settings.smallest_api_key,
            sample_rate=16000,
            # Measured: with server VAD events a spurious speech_started right after
            # speech_ended delayed END_OF_SPEECH to +2.5 s. Without them every final
            # closes the turn: final + END_OF_SPEECH at +267 ms (Sarvam: +533 ms), at the
            # cost of occasionally ending a turn at a mid-sentence pause.
            vad_events=False,
            **kw,
        )
    if cfg.stt_provider == "sarvam_realtime" and settings.sarvam_api_key:
        rt_model = cfg.stt_model or "saaras:v3-realtime"
        return sarvam.STTRealtime(
            model=rt_model,
            language="auto",  # realtime endpoint: en/hi auto-detect is "auto" (not "unknown")
            stream_type="fast",
            vad_min_silence_ms=300,  # measured END_OF_SPEECH +272 ms, final +485-519 ms
            api_key=settings.sarvam_api_key,
            keyterms=(keyterms or None) if _keyterms_ok(rt_model) else None,
        )

    # sarvam (default / generic fallback): primary key + backup key failover
    model = cfg.stt_model or settings.stt_model

    def one(key: str) -> Any:
        return sarvam.STT(
            model=model,
            language=settings.stt_language,  # "unknown" -> per-utterance en/hi detection
            mode="transcribe",
            api_key=key,
            keyterms=(keyterms or None) if _keyterms_ok(model) else None,
        )

    primary = one(settings.sarvam_api_key)
    if settings.sarvam_backup_api_key and settings.sarvam_backup_api_key != settings.sarvam_api_key:
        return lk_stt.FallbackAdapter(stt=[primary, one(settings.sarvam_backup_api_key)])
    return primary


def build_tts_for(cfg: RuntimeConfig, language: str) -> Any:
    if cfg.tts_provider == "sarvam" and settings.sarvam_api_key:
        kwargs: dict[str, Any] = {}
        if cfg.tts_voice:
            kwargs["speaker"] = cfg.tts_voice
        return sarvam.TTS(
            model=cfg.tts_model or "bulbul:v3",
            target_language_code=sarvam_language_for(language, cfg.tts_language_mode),
            api_key=settings.sarvam_api_key,
            speech_sample_rate=24000,
            pace=cfg.tts_speed,
            **kwargs,
        )
    return smallestai.TTS(
        model=cfg.tts_model or settings.tts_model,  # lightning_v3.1_pro (never the retired lightning_v3.1)
        voice_id=cfg.tts_voice or settings.tts_voice_id,
        language=smallest_language_for(language, cfg.tts_language_mode),
        sample_rate=settings.tts_sample_rate,
        speed=cfg.tts_speed,
        use_continuations=cfg.tts_use_continuations,
        max_buffer_delay_ms=settings.tts_max_buffer_delay_ms,  # continuations only
        max_buffer_flush_ms=0,  # legacy protocol: synthesize on the reply's final flush, no timed cut
    )


def smallest_language_for(lang: str, mode: str = "tag") -> str:
    """tag: follow the reply's <LANG> tag · auto: Smallest detects · en / hi: forced."""
    if mode in ("auto", "en", "hi"):
        return mode
    if settings.tts_language_mode == "auto":
        return "auto"
    return "hi" if normalize_language(lang) == "hi-IN" else "en"


def sarvam_language_for(lang: str, mode: str = "tag") -> str:
    if mode == "en":
        return "en-IN"
    if mode == "hi":
        return "hi-IN"
    return normalize_language(lang)  # Sarvam has no auto mode: "auto" behaves like "tag"


def set_stt_language(stt: Any, lang: str) -> None:
    """Smallest STT is single-language per stream: follow a mid-call language switch.
    Sarvam (both endpoints) auto-detects en/hi per utterance — nothing to do."""
    if isinstance(stt, smallestai.STT) and settings.smallest_stt_language in ("", "auto"):
        stt.update_options(language=smallest_stt_language_for(lang))


def set_tts_language(tts: Any, lang: str, mode: str = "tag") -> None:
    """Switch the TTS language for the next utterance, whichever provider is active."""
    if isinstance(tts, sarvam.TTS):
        tts.update_options(target_language_code=sarvam_language_for(lang, mode))
    else:
        tts.update_options(language=smallest_language_for(lang, mode))
