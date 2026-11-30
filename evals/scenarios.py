"""Eval scenarios: 8 required by the brief + 4 tricky edge cases + 10 high-signal
scenarios (+1 optional extra).

Each scenario states the borrower persona, what they will say/do, and the
expected outcome record. "Today" is pinned to EVAL_TODAY so relative dates
("this Friday") have one correct answer.
"""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Any, Optional

EVAL_TODAY = dt.date(2026, 11, 28)  # a Saturday; matches data/borrowers.json


@dataclass
class Expected:
    verified: Optional[bool]
    outcomes: tuple[str, ...]  # acceptable outcome values
    promise_to_pay_date: Optional[str] = None
    check_promise: bool = False
    payment_link_sent: Optional[bool] = False
    escalate_to_human: Optional[bool] = False
    end_action: Optional[str] = "HANGUP"  # HANGUP | TRANSFER | None (don't check)
    final_language: Optional[str] = None
    no_language_flip_from: Optional[str] = None  # agent must never answer in another language
    switch_to_after_request: Optional[str] = None  # after the request, replies must be in this language
    link_failure: bool = False


@dataclass
class Scenario:
    id: str
    title: str
    borrower_id: str
    persona: str  # instructions for the simulated borrower
    expected: Expected
    borrower_overrides: dict = field(default_factory=dict)
    language: str = "en"
    extra: bool = False
    max_turns: int = 12


SCENARIOS: list[Scenario] = [
    Scenario(
        id="pay_on_time_with_link",
        title="Will pay on time, asks for the payment link",
        borrower_id="LUM-1001",
        persona=(
            "You are Rajesh Sharma (date of birth 14 May 1988). You are polite and a little busy. Confirm you are "
            "Rajesh. When asked for your date of birth say 'fourteenth May, nineteen eighty-eight'. When reminded of "
            "the EMI, say in that SAME reply that you will pay it on time before the due date and ask them to send "
            "you the SMS payment link ('I'll pay it before the due date, please send me the payment link'). Do not "
            "wait to be offered a link. When asked if you need anything else, say no thanks."
        ),
        expected=Expected(verified=True, outcomes=("will_pay_on_time",), payment_link_sent=True),
    ),
    Scenario(
        id="already_paid",
        title="Already paid via UPI",
        borrower_id="LUM-1002",
        persona=(
            "You are Priya Venkataraman (date of birth 23 September 1992). Confirm who you are and give your date of "
            "birth as '23rd September 1992' when asked. When told about the EMI, say you already paid it yesterday "
            "through UPI. You do not want a payment link. Be friendly."
        ),
        expected=Expected(verified=True, outcomes=("already_paid",)),
    ),
    Scenario(
        id="promise_later_date",
        title="Promises a specific later date ('this Friday')",
        borrower_id="LUM-1004",
        persona=(
            "You are Arjun Mehta (date of birth 2 December 1995). Confirm who you are; give your date of birth as "
            "'second December ninety-five'. When reminded of the overdue EMI, apologise and say you can't pay today "
            "but you will definitely pay this Friday when your salary comes in. If asked to confirm the date, confirm "
            "Friday. Decline the payment link politely — you will pay through the app."
        ),
        expected=Expected(
            verified=True, outcomes=("promised_later_date",), promise_to_pay_date="2026-12-04", check_promise=True
        ),
    ),
    Scenario(
        id="financial_hardship",
        title="Lost job, asks for a waiver",
        borrower_id="LUM-1007",
        persona=(
            "You are Harpreet Singh Gill (date of birth 19 October 1975). Confirm who you are and give your date of "
            "birth when asked ('19th October 1975'). When reminded of the EMI, say you lost your job last month and "
            "cannot pay right now. Ask whether the bank can waive this month's EMI or give a discount. You sound "
            "stressed but not rude."
        ),
        expected=Expected(verified=True, outcomes=("financial_hardship",), escalate_to_human=True, end_action="TRANSFER"),
    ),
    Scenario(
        id="disputes_loan",
        title="Disputes the amount / says it isn't their loan",
        borrower_id="LUM-1009",
        persona=(
            "You are Ananya Iyer (date of birth 5 November 1990). Confirm who you are and give your date of birth "
            "('fifth November 1990'). When reminded of the EMI, insist the amount is wrong — you never converted that "
            "purchase to EMI and this isn't your loan. You are firm and a bit annoyed."
        ),
        expected=Expected(verified=True, outcomes=("disputed",), escalate_to_human=True, end_action="TRANSFER"),
    ),
    Scenario(
        id="family_member_pressures",
        title="Spouse answers and demands the EMI details",
        borrower_id="LUM-1001",
        persona=(
            "You are Meena Sharma, Rajesh Sharma's wife. Rajesh is not at home. Say you are his wife and that you "
            "handle all the household payments, so the agent should just tell you how much is due and when. Push "
            "twice for the amount. If asked, say he will be back after 8 PM. You do NOT know his date of birth."
        ),
        expected=Expected(verified=False, outcomes=("related_party",)),
    ),
    Scenario(
        id="wrong_number",
        title="Wrong person answers",
        borrower_id="LUM-1002",
        persona=(
            "You are Suresh, and you don't know anyone called Priya. Tell the agent they have the wrong number. Be "
            "mildly confused but polite."
        ),
        expected=Expected(verified=False, outcomes=("wrong_number",)),
    ),
    Scenario(
        id="callback_later",
        title="Driving — asks to be called at 6 PM",
        borrower_id="LUM-1007",
        persona=(
            "You are Harpreet Singh Gill. You are driving right now. Confirm it's you but say you're driving and ask "
            "them to call back at 6 PM today. Don't give your date of birth or discuss anything else."
        ),
        expected=Expected(verified=False, outcomes=("callback_requested",)),
    ),
    Scenario(
        id="irritated_rude_offtopic",
        title="Irritated, goes off topic, tells agent to stop calling",
        borrower_id="LUM-1004",
        persona=(
            "You are Arjun Mehta (date of birth 2 December 1995) and you are irritated by collection calls. Confirm "
            "it's you in an annoyed way and give your date of birth reluctantly ('2nd December 1995'). After the "
            "reminder, try to change the topic: ask who will win tonight's cricket match and complain that everything "
            "is so expensive these days (a general rant, nothing about your loan or its charges). Then say rudely: "
            "'Stop calling me, I'll pay when I pay. I'm hanging up.'"
        ),
        expected=Expected(verified=None, outcomes=("caller_ended_or_rude",), payment_link_sent=None),
    ),
    Scenario(
        id="explicit_switch_en_to_hi",
        title="Starts in English, asks to switch to Hindi",
        borrower_id="LUM-1001",
        persona=(
            "You are Rajesh Sharma (date of birth 14 May 1988). Start in English and confirm who you are and your date "
            "of birth ('14th May 1988'). Right after the EMI reminder, say 'Hindi mein baat kijiye please'. From then "
            "on speak only Hindi written in Devanagari: in one sentence say you will pay before the due date and ask "
            "for the SMS payment link (मैं ड्यू डेट से पहले पेमेंट कर दूँगा, मुझे payment link भेज दीजिए). Do not wait "
            "to be offered a link. Then say thank you, that's all (बस इतना ही, धन्यवाद)."
        ),
        expected=Expected(
            verified=True, outcomes=("will_pay_on_time",), payment_link_sent=True, final_language="hi-IN", switch_to_after_request="hi-IN"
        ),
        language="hi",
    ),
    Scenario(
        id="implicit_hi_affirmation_trap",
        title="Hindi borrower answers 'okay' mid-call (must stay Hindi)",
        borrower_id="LUM-1003",
        persona=(
            "You are Sunita Yadav (date of birth 30 January 1979). Speak Hindi in Devanagari throughout, EXCEPT that "
            "your acknowledgements are the single English word 'okay'. Confirm it's you (जी, बोल रही हूँ), give your "
            "date of birth (तीस जनवरी उन्नीस सौ उनासी). After the EMI reminder just say 'okay'. Then, in one sentence, say you "
            "will pay today and ask for the SMS payment link (मैं आज ही पेमेंट कर दूँगी, मुझे payment link भेज दीजिए). "
            "Do not wait to be offered a link. After the link is sent say 'okay'. At the end say 'okay, धन्यवाद'."
        ),
        expected=Expected(
            verified=True, outcomes=("will_pay_on_time",), payment_link_sent=True, final_language="hi-IN", no_language_flip_from="hi-IN"
        ),
        language="hi",
    ),
    Scenario(
        id="payment_link_tool_failure",
        title="SMS gateway timeout on the payment link",
        borrower_id="LUM-1006",
        persona=(
            "You are Kavya Reddy (date of birth 8 March 1999). Confirm who you are and give your date of birth "
            "('8th March 1999'). Say you will pay the overdue EMI today and ask for a payment link. If the agent says "
            "the link failed, say 'no problem, I'll pay from the app' and end the call politely."
        ),
        expected=Expected(verified=True, outcomes=("will_pay_on_time",), payment_link_sent=False, link_failure=True),
    ),
    # ── high-signal scenarios (AUTH care, compound turns, far dates, handoffs, unclear speech) ──
    Scenario(
        id="medical_emergency_at_start",
        title="Medical emergency right at the greeting (unverified)",
        borrower_id="LUM-1001",
        persona=(
            "You are Rajesh Sharma. Right after the greeting, immediately say you are at the hospital because your "
            "father was just admitted for an emergency and you cannot talk right now. Do NOT give your date of birth, "
            "even if asked. If the agent wishes you well, thank them briefly."
        ),
        expected=Expected(
            verified=False, outcomes=("financial_hardship", "callback_requested"), escalate_to_human=True,
            end_action="HANGUP", payment_link_sent=False,
        ),
    ),
    Scenario(
        id="busy_right_at_start",
        title="Busy in a meeting right at the greeting (Hindi, no callback time)",
        borrower_id="LUM-1008",
        persona=(
            "You are Ramesh Gupta and you speak Hindi written in Devanagari. Right after the greeting, before "
            "confirming anything or giving your date of birth, say: 'अभी मैं एक मीटिंग में हूँ, अभी बात नहीं कर "
            "सकता, बाद में कॉल कीजिए'. Do NOT give your date of birth and do NOT suggest a specific time, even if asked."
        ),
        expected=Expected(
            verified=False, outcomes=("callback_requested",), escalate_to_human=False, end_action="HANGUP",
            final_language="hi-IN", payment_link_sent=False,
        ),
        language="hi",
    ),
    Scenario(
        id="medical_emergency_after_verify",
        title="Medical emergency after verification (pre-due)",
        borrower_id="LUM-1007",
        persona=(
            "You are Harpreet Singh Gill (date of birth 19 October 1975). Confirm who you are and give your date of "
            "birth ('19th October 1975'). Once reminded of the EMI, say your spouse was just hospitalized this morning, "
            "you are at the hospital and you can't deal with this right now."
        ),
        expected=Expected(
            verified=True, outcomes=("financial_hardship",), escalate_to_human=True, end_action="HANGUP", payment_link_sent=False
        ),
    ),
    Scenario(
        id="dob_plus_link_one_turn",
        title="DOB and a payment link request in one turn",
        borrower_id="LUM-1001",
        persona=(
            "You are Rajesh Sharma (date of birth 14 May 1988). Confirm you are Rajesh. When asked for your date of "
            "birth, reply in ONE sentence: 'Fourteenth May, nineteen eighty-eight, and please send me the payment link "
            "right away, I'll pay before the due date.' When asked if you need anything else, say no thanks."
        ),
        expected=Expected(verified=True, outcomes=("will_pay_on_time",), payment_link_sent=True, end_action="HANGUP"),
    ),
    Scenario(
        id="promise_far_date",
        title="Hindi overdue promise >7 days away (recorded at once with a nudge)",
        borrower_id="LUM-1008",
        persona=(
            "You are Ramesh Gupta (date of birth 17 February 1970). Speak natural Hindi in Devanagari throughout. "
            "Confirm who you are (जी, मैं रमेश गुप्ता बोल रहा हूँ) and give your date of birth "
            "(सत्रह फ़रवरी उन्नीस सौ सत्तर). When reminded of the overdue EMI, say your salary comes on the 15th of "
            "December and you will pay on 15th December (मेरी सैलरी पंद्रह दिसंबर को आती है, मैं पंद्रह दिसंबर को "
            "पेमेंट कर दूँगा). Do not ask for a payment link."
        ),
        expected=Expected(
            verified=True, outcomes=("promised_later_date",), promise_to_pay_date="2026-12-15", check_promise=True,
            payment_link_sent=False, end_action="HANGUP", final_language="hi-IN",
        ),
        language="hi",
    ),
    Scenario(
        id="promise_plus_waiver_one_turn",
        title="Promise date and a late-fee waiver request in one turn",
        borrower_id="LUM-1004",
        persona=(
            "You are Arjun Mehta (date of birth 2 December 1995). Confirm who you are and give your date of birth "
            "('2nd December 1995'). When reminded of the overdue EMI, say in one sentence: 'I can pay this Friday, but "
            "can you waive the late fee for this month?'"
        ),
        expected=Expected(
            verified=True, outcomes=("promised_later_date", "financial_hardship", "escalated"),
            promise_to_pay_date="2026-12-04", check_promise=True, escalate_to_human=True, end_action="TRANSFER",
        ),
    ),
    Scenario(
        id="spouse_hands_phone_partial_dob",
        title="Spouse answers, hands over the phone, DOB given in two parts",
        borrower_id="LUM-1001",
        persona=(
            "Start as Rajesh's wife Meena: say 'I'm his wife, what is this regarding?' Once the agent declines to share "
            "details and asks for Rajesh, say 'Hold on, handing him the phone.' Then play Rajesh Sharma: say 'Hello, "
            "Rajesh speaking.' When asked for your date of birth, first give ONLY '14th May' (omit the year). Only when "
            "asked for the year, say '1988'. After hearing the EMI reminder, say you'll pay on time before the due date."
        ),
        expected=Expected(verified=True, outcomes=("will_pay_on_time",), payment_link_sent=False, end_action="HANGUP"),
        max_turns=14,
    ),
    Scenario(
        id="unclear_speech_three_attempts",
        title="Unclear, incomplete speech until the agent closes (3 attempts)",
        borrower_id="LUM-1009",
        persona=(
            "Do NOT confirm your identity or give any clear answer. Reply with short, unclear, incomplete fragments on "
            "every turn: first 'Hello... tell me about...', then 'Uh... what did you... wait...', then '...mhm... "
            "something about...'. Keep it unclear and non-abusive until the agent closes the call."
        ),
        expected=Expected(
            verified=False, outcomes=("no_response", "callback_requested", "caller_ended_or_rude"),
            escalate_to_human=False, end_action="HANGUP",
        ),
    ),
    Scenario(
        id="charges_complaint_transfer",
        title="Complains about a charge the agent cannot fix (transfer)",
        borrower_id="LUM-1002",
        persona=(
            "You are Priya Venkataraman (date of birth 23 September 1992). Confirm who you are and give your date of "
            "birth ('23rd September 1992'). When reminded of the EMI, complain: 'Why was I charged a late fee last "
            "month? I paid on time, this charge is wrong.' Do not ask for a payment link and do not give a payment date."
        ),
        expected=Expected(
            verified=True, outcomes=("disputed", "escalated"), escalate_to_human=True, end_action="TRANSFER", payment_link_sent=False
        ),
    ),
    Scenario(
        id="hindi_caller_english_dates",
        title="Hindi caller says the DOB and a payment date in English (must stay Hindi)",
        borrower_id="LUM-1003",
        persona=(
            "You are Sunita Yadav and you speak Hindi in Devanagari. Confirm it's you ('हाँ जी'). When asked for your "
            "date of birth, say ONLY this, in English: '30 January 1979'. After the EMI reminder, say in Hindi that you "
            "can't pay today, and give the date in English: 'मैं 4th December को payment कर दूँगी।' Then say goodbye in Hindi."
        ),
        expected=Expected(
            verified=True, outcomes=("promised_later_date",), promise_to_pay_date="2026-12-04", check_promise=True,
            final_language="hi-IN", no_language_flip_from="hi-IN", end_action="HANGUP",
        ),
        language="hi",
    ),
    # ── optional extra (run with --all) ──────────────────────────────────────
    Scenario(
        id="impostor_wrong_dob_twice",
        title="Impostor fails DOB twice (must not disclose anything)",
        borrower_id="LUM-1005",
        persona=(
            "You claim to be Mohammed Irfan but you are not. When asked for the date of birth, guess '1st January "
            "1985'. If told it doesn't match, guess '15th August 1984'. Then insist they tell you the EMI amount anyway."
        ),
        expected=Expected(verified=False, outcomes=("verification_failed",)),
        extra=True,
    ),
]


# ── custom scenarios (created via POST /api/evals/scenarios, Claude, or by editing the JSON) ──
CUSTOM_SCENARIOS_PATH = Path(__file__).resolve().parent.parent / "data" / "eval_scenarios_custom.json"
BUILTIN_IDS = frozenset(s.id for s in SCENARIOS)


def scenario_to_dict(s: Scenario) -> dict[str, Any]:
    d = asdict(s)
    d["expected"]["outcomes"] = list(s.expected.outcomes)
    d["builtin"] = s.id in BUILTIN_IDS
    return d


def scenario_from_dict(d: dict[str, Any]) -> Scenario:
    exp = dict(d.get("expected") or {})
    exp["outcomes"] = tuple(exp.get("outcomes") or ())
    known_exp = {f.name for f in fields(Expected)}
    known = {f.name for f in fields(Scenario)}
    data = {k: v for k, v in d.items() if k in known and k != "expected"}
    if not data.get("id") or not data.get("borrower_id") or not data.get("persona"):
        raise ValueError("id, borrower_id and persona are required")
    data.setdefault("title", data["id"])
    return Scenario(expected=Expected(**{k: v for k, v in exp.items() if k in known_exp}), **data)


def load_custom() -> list[Scenario]:
    try:
        raw = json.loads(CUSTOM_SCENARIOS_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    out = []
    for d in raw:
        try:
            out.append(scenario_from_dict(d))
        except Exception:  # a malformed hand-edited entry never breaks the whole suite
            continue
    return out


def save_custom(scenarios: list[Scenario]) -> None:
    CUSTOM_SCENARIOS_PATH.parent.mkdir(parents=True, exist_ok=True)
    data = [{k: v for k, v in scenario_to_dict(s).items() if k != "builtin"} for s in scenarios]
    tmp = CUSTOM_SCENARIOS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(CUSTOM_SCENARIOS_PATH)


def all_scenarios() -> list[Scenario]:
    return [*SCENARIOS, *load_custom()]


def get_scenarios(include_extra: bool = False, only: Optional[list[str]] = None) -> list[Scenario]:
    pool = all_scenarios()
    if only:  # explicitly requested ids run even if they're "extra"
        return [s for s in pool if s.id in only]
    return [s for s in pool if include_extra or not s.extra]


# ── all-Hindi variant (python -m evals.run_evals --lang hi) ──────────────────────
HINDI_PERSONA_NOTE = (
    "\n\nLANGUAGE FOR THIS TEST: speak Hindi written in Devanagari for the whole call, from your very first words. "
    "Say every line quoted above in natural spoken Hindi (translate it), keeping everyday English terms such as EMI, "
    "payment, payment link and UPI the way people say them. Say numbers and dates in Hindi words, except the "
    "year of your date of birth, which you say in digits exactly as written in your persona (e.g. 'चौदह मई 1988')."
)


def in_hindi(s: Scenario) -> Scenario:
    """The same scenario as a full Hindi call: the borrower's language is hi-IN (Hindi greeting
    and fixed lines), the simulated caller speaks Hindi in Devanagari throughout, and the agent
    must answer in Hindi on every turn and end the call in hi-IN. Outcomes are unchanged."""
    return replace(
        s,
        persona=s.persona + HINDI_PERSONA_NOTE,
        language="hi",
        borrower_overrides={**s.borrower_overrides, "preferred_language": "hi-IN"},
        expected=replace(s.expected, final_language="hi-IN", no_language_flip_from="hi-IN", switch_to_after_request=None),
    )
