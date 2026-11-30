"""Central settings loaded from `.env` (never hard-code keys)."""

from __future__ import annotations

import datetime as dt
import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
BORROWERS_PATH = DATA_DIR / "borrowers.json"
OUTCOMES_PATH = DATA_DIR / "call_outcomes.json"
EVAL_RESULTS_DIR = DATA_DIR / "eval_results"

load_dotenv(ROOT_DIR / ".env", override=False)


def _env(name: str, default: str = "") -> str:
    value = os.environ.get(name)
    return default if value is None or value.strip() == "" else value.strip()


def _float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


def _int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


def _bool(name: str, default: bool) -> bool:
    value = _env(name).lower()
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    return default


@dataclass(frozen=True)
class Settings:
    # LiveKit
    livekit_url: str = field(default_factory=lambda: _env("LIVEKIT_URL"))
    livekit_api_key: str = field(default_factory=lambda: _env("LIVEKIT_API_KEY"))
    livekit_api_secret: str = field(default_factory=lambda: _env("LIVEKIT_API_SECRET"))
    livekit_agent_name: str = field(default_factory=lambda: _env("LIVEKIT_AGENT_NAME", "lumen-emi-agent"))
    # STT
    sarvam_api_key: str = field(default_factory=lambda: _env("SARVAM_API_KEY"))
    stt_model: str = field(default_factory=lambda: _env("STT_MODEL", "saaras:v4"))
    stt_language: str = field(default_factory=lambda: _env("STT_LANGUAGE", "unknown"))
    stt_min_endpointing_delay: float = field(default_factory=lambda: _float("STT_MIN_ENDPOINTING_DELAY", 0.07))
    # TTS
    smallest_api_key: str = field(default_factory=lambda: _env("SMALLEST_API_KEY"))
    tts_model: str = field(default_factory=lambda: _env("TTS_MODEL", "lightning_v3.1_pro"))
    tts_voice_id: str = field(default_factory=lambda: _env("TTS_VOICE_ID", "rhea"))
    tts_language_mode: str = field(default_factory=lambda: _env("TTS_LANGUAGE_MODE", "explicit"))
    tts_speed: float = field(default_factory=lambda: _float("TTS_SPEED", 0.9))
    tts_sample_rate: int = field(default_factory=lambda: _int("TTS_SAMPLE_RATE", 24000))
    tts_max_buffer_delay_ms: int = field(default_factory=lambda: _int("TTS_MAX_BUFFER_DELAY_MS", 600))
    # Smallest continuations protocol. Off: each reply is synthesized in one pass (even pace,
    # pooled socket reused). On: audio is released at sentence boundaries / max_buffer_delay_ms.
    tts_use_continuations: bool = field(default_factory=lambda: _bool("TTS_USE_CONTINUATIONS", False))
    sarvam_backup_api_key: str = field(default_factory=lambda: _env("SARVAM_BACKUP_API_KEY"))
    # LLM — conversational provider: "deepseek" (Nebius, measured TTFT median 730 ms / p90 887 ms)
    # with automatic Gemini fallback, or "gemini" (3.5 Flash-Lite, ~850–950 ms median)
    llm_provider: str = field(default_factory=lambda: _env("LLM_PROVIDER", "deepseek").lower())
    deepseek_api_key: str = field(default_factory=lambda: _env("DEEPSEEK_NEBIUS_KEY"))
    deepseek_base_url: str = field(default_factory=lambda: _env("DEEPSEEK_BASE_URL", "https://api.tokenfactory.nebius.com/v1"))
    deepseek_model: str = field(default_factory=lambda: _env("DEEPSEEK_MODEL", "deepseek-ai/DeepSeek-V4.1-Flash-1017-fast"))
    llm_attempt_timeout_s: float = field(default_factory=lambda: _float("LLM_ATTEMPT_TIMEOUT_S", 3.0))
    google_api_key: str = field(default_factory=lambda: _env("GOOGLE_API_KEY"))
    llm_model: str = field(default_factory=lambda: _env("LLM_MODEL", "gemini-3.5-flash-lite"))
    llm_temperature: float = field(default_factory=lambda: _float("LLM_TEMPERATURE", 1.0))
    llm_thinking_level: str = field(default_factory=lambda: _env("LLM_THINKING_LEVEL", "minimal"))
    notes_llm_model: str = field(default_factory=lambda: _env("NOTES_LLM_MODEL", "gemini-3.5-flash-lite"))
    sim_llm_model: str = field(default_factory=lambda: _env("SIM_LLM_MODEL", "gemini-3.5-flash"))  # the Gemini backup
    # eval borrower simulator: "deepseek" (same Nebius model as the agent; Gemini as backup) | "gemini"
    sim_llm_provider: str = field(default_factory=lambda: _env("SIM_LLM_PROVIDER", "deepseek"))
    # Jev
    jev_api_url: str = field(default_factory=lambda: _env("JEV_API_URL", "https://api.typesafe.ai/v1/systemone"))
    jev_api_key: str = field(default_factory=lambda: _env("JEV_API_KEY"))
    jev_model: str = field(default_factory=lambda: _env("JEV_MODEL", "jev-latest"))
    jev_dob_threshold: float = field(default_factory=lambda: _float("JEV_DOB_THRESHOLD", 0.85))
    jev_escalation_threshold: float = field(default_factory=lambda: _float("JEV_ESCALATION_THRESHOLD", 0.75))
    jev_timeout_s: float = field(default_factory=lambda: _float("JEV_TIMEOUT_S", 4.0))
    # Call behaviour
    silence_checkin_s: float = field(default_factory=lambda: _float("SILENCE_CHECKIN_S", 8.0))
    silence_hangup_s: float = field(default_factory=lambda: _float("SILENCE_HANGUP_S", 12.0))
    max_call_duration_s: float = field(default_factory=lambda: _float("MAX_CALL_DURATION_S", 300.0))
    max_user_turns: float = field(default_factory=lambda: _float("MAX_USER_TURNS", 16))
    payment_link_latency_s: float = field(default_factory=lambda: _float("PAYMENT_LINK_LATENCY_S", 1.0))
    console_borrower_id: str = field(default_factory=lambda: _env("CONSOLE_BORROWER_ID", "LUM-1001"))
    noise_cancellation: str = field(default_factory=lambda: _env("NOISE_CANCELLATION", "off").lower())
    worker_idle_processes: int = field(default_factory=lambda: _int("WORKER_IDLE_PROCESSES", 2))
    silence_checkin_mode: str = field(default_factory=lambda: _env("SILENCE_CHECKIN_MODE", "llm").lower())
    today_override: str = field(default_factory=lambda: _env("TODAY_OVERRIDE"))
    # dev: Prompt Studio (edit Jinja prompts), live prompt telemetry, evals API writes.
    # demo: prompts are never sent to the browser and every prompt/eval-write endpoint returns 403.
    app_mode: str = field(default_factory=lambda: _env("APP_MODE", "dev").lower())
    smallest_stt_language: str = field(default_factory=lambda: _env("SMALLEST_STT_LANGUAGE", "auto"))

    @property
    def is_dev(self) -> bool:
        return self.app_mode != "demo"
    # Servers
    api_host: str = field(default_factory=lambda: _env("API_HOST", "127.0.0.1"))
    api_port: int = field(default_factory=lambda: _int("API_PORT", 8000))
    # Evals
    eval_trials: int = field(default_factory=lambda: _int("EVAL_TRIALS", 3))
    eval_concurrency: int = field(default_factory=lambda: _int("EVAL_CONCURRENCY", 4))
    eval_max_turns: int = field(default_factory=lambda: _int("EVAL_MAX_TURNS", 14))

    @property
    def jev_enabled(self) -> bool:
        return bool(self.jev_api_key)


settings = Settings()


def today() -> dt.date:
    """'Today' for prompts/date resolution. Honours TODAY_OVERRIDE for reproducible evals."""
    if settings.today_override:
        try:
            return dt.date.fromisoformat(settings.today_override)
        except ValueError:
            pass
    return dt.date.today()
