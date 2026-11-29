"""Back-compat shims over core.providers (the single place pipelines are built).

LLM_PROVIDER=deepseek (default): DeepSeek V4.1 Flash-fast on Nebius (OpenAI-compatible),
measured TTFT median 730 ms / p90 887 ms with our real prompts + tools, wrapped in a
LiveKit FallbackAdapter so a Nebius error / rate limit / stall (> LLM_ATTEMPT_TIMEOUT_S)
falls through to Gemini 3.5 Flash-Lite automatically.
LLM_PROVIDER=gemini: Gemini only (median ~850–950 ms).
"""

from __future__ import annotations

from typing import Any, Optional

from livekit.agents import llm as lk_llm

from core.providers import RuntimeConfig, build_gemini, build_llm_for, build_stt_for, default_config, load_active  # noqa: F401


def build_llm(provider: Optional[str] = None, model: Optional[str] = None) -> Any:
    cfg = load_active()  # the Engine & Voice Config pipeline (temperature, thinking level, ...)
    if provider and provider != cfg.llm_provider:
        cfg = cfg.model_copy(update={"llm_provider": provider.lower(), "llm_model": model or ""})
    elif model:
        cfg = cfg.model_copy(update={"llm_model": model})
    return build_llm_for(cfg)


def build_stt(keyterms: Optional[list[str]] = None) -> Any:
    """Sarvam saaras:v4, with SARVAM_BACKUP_API_KEY as an automatic failover account."""
    return build_stt_for(default_config(), keyterms)


async def warm_up(model: Any) -> None:
    """One tiny generation at call start: the first real turn measured ~1.3 s TTFT
    cold vs ~0.85 s warm, so pay the cold cost while the greeting is playing."""
    ctx = lk_llm.ChatContext()
    ctx.add_message(role="user", content="Reply with the single word: ok")
    try:
        async with model.chat(chat_ctx=ctx) as stream:
            async for _ in stream:
                pass
    except Exception:
        pass
