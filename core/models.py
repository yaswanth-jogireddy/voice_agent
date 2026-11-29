"""Pydantic data models shared by the worker, API server and evals."""

from __future__ import annotations

import time
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

LanguageCode = Literal["en-IN", "hi-IN"]
SUPPORTED_LANGUAGES: tuple[str, ...] = ("en-IN", "hi-IN")
ContextPhase = Literal["AUTH", "LOAN"]
ControlAction = Literal["HANGUP", "TRANSFER"]
EndReason = Literal["HANGUP", "TRANSFER", "SILENCE_TIMEOUT", "MAX_DURATION", "MAX_TURNS", "USER_DISCONNECT"]
LinkError = Literal["SMS_GATEWAY_TIMEOUT", "RATE_LIMITED", "INVALID_NUMBER", "UNKNOWN_ERROR"]
OutcomeEnum = Literal[
    "will_pay_on_time",
    "already_paid",
    "promised_later_date",
    "financial_hardship",
    "disputed",
    "escalated",
    "wrong_number_or_family",
    "callback_requested",
    "caller_ended_or_rude",
    "no_response",
    "verification_failed",
]
OUTCOME_VALUES: tuple[str, ...] = OutcomeEnum.__args__  # type: ignore[attr-defined]


class Borrower(BaseModel):
    borrower_id: str
    name: str
    name_hi: Optional[str] = None  # Devanagari spelling, used when speaking Hindi
    dob: str  # ISO YYYY-MM-DD — the ONLY verification secret
    loan_account_last4: str
    registered_phone_last4: str
    loan_type: str
    emi_amount: int
    due_date: str  # ISO YYYY-MM-DD
    days_overdue: int  # <0 upcoming, 0 due today, >0 overdue
    preferred_language: LanguageCode = "en-IN"
    simulate_link_error: Optional[LinkError] = None

    def first_name(self, language: str = "en-IN") -> str:
        """Always the English name, in every language (client data has no Hindi spelling)."""
        return self.name.split()[0] if self.name else self.name

    def display_name(self, language: str = "en-IN") -> str:
        return self.name


class LatencyTurnMetric(BaseModel):
    turn_index: int
    eou_delay_ms: float = 0.0
    transcription_delay_ms: float = 0.0
    llm_ttft_ms: float = 0.0
    tts_ttfb_ms: float = 0.0
    total_perceived_ms: float = 0.0  # LiveKit e2e_latency: user stopped speaking -> agent audio starts
    language_code: LanguageCode = "en-IN"
    source: Literal["llm", "static"] = "llm"
    ts: Optional[float] = None  # wall clock when the agent message was added


class CallState(BaseModel):
    call_id: str
    borrower: Borrower
    context_phase: ContextPhase = "AUTH"
    active_language: LanguageCode = "en-IN"
    verified: bool = False
    verification_confidence: Optional[float] = None
    verification_method: Optional[str] = None  # "deterministic" | "jev" | None
    verified_at: Optional[float] = None
    failed_auth_attempts: int = 0
    payment_link_sent: bool = False
    payment_link_error: Optional[str] = None
    payment_link_attempts: int = 0
    promise_to_pay_date: Optional[str] = None
    # set in-call only by hard facts (e.g. an invalid registered number); the outcome
    # builder adds TRANSFER and Jev's post-call escalation check
    escalate_to_human: bool = False
    escalation_reason: Optional[str] = None
    pending_action: Optional[ControlAction] = None
    end_reason: Optional[EndReason] = None
    started_at: float = Field(default_factory=time.time)
    ended_at: Optional[float] = None
    transcript: list[dict[str, Any]] = Field(default_factory=list)
    latency_metrics: list[LatencyTurnMetric] = Field(default_factory=list)
    tool_events: list[dict[str, Any]] = Field(default_factory=list)
    language_switches: list[dict[str, Any]] = Field(default_factory=list)

    def user_turns(self) -> list[str]:
        return [t["text"] for t in self.transcript if t.get("role") == "user" and t.get("text")]


class OutcomeRecord(BaseModel):
    borrower_id: str
    verified: bool
    # a disposition id from the configurable catalog (Dispositions tab); the 11 built-in ids
    # are OUTCOME_VALUES, custom ones (e.g. "ptp_1_7") are validated by core.outcome_config
    outcome: str
    promise_to_pay_date: Optional[str] = None
    payment_link_sent: bool = False
    escalate_to_human: bool = False
    notes: str


class LatencySummary(BaseModel):
    turns: int = 0
    median_ms: Optional[float] = None
    p90_ms: Optional[float] = None
    llm_ttft_median_ms: Optional[float] = None
    tts_ttfb_median_ms: Optional[float] = None
    eou_median_ms: Optional[float] = None


class CallRecord(BaseModel):
    """What gets persisted to data/call_outcomes.json for every finished call."""

    call_id: str
    timestamp: float
    borrower_id: str
    borrower_name: str
    outcome_record: OutcomeRecord
    outcome_source: str  # "jev" | "rule" | "fallback"
    outcome_confidence: Optional[float] = None
    escalation_source: Optional[str] = None  # "transfer" | "state" | "jev" | None (not escalated)
    escalation_confidence: Optional[float] = None  # Jev's P(needs a human); None = Jev not asked / unavailable
    jev_skipped: bool = False  # True when a Python rule decided a skip_jev disposition (no Jev request)
    call_date: Optional[str] = None  # the call's date (YYYY-MM-DD) the tools and rules used
    end_reason: Optional[str] = None
    duration_s: float = 0.0
    final_language: str = "en-IN"
    latency_summary: LatencySummary
    latency_metrics: list[LatencyTurnMetric] = Field(default_factory=list)
    transcript: list[dict[str, Any]] = Field(default_factory=list)
    tool_events: list[dict[str, Any]] = Field(default_factory=list)
    audio_url: Optional[str] = None  # /api/calls/{call_id}/audio once the recording is exported
