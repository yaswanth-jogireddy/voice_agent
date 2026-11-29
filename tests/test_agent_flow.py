"""Offline integration test: the real LumenAgent + CallController inside a real
LiveKit AgentSession (text mode), driven by a scripted LLM. Verifies the wiring
that unit tests cannot: say() from inside tools, instruction/tool swapping on
verify_dob, tag observation in transcription_node, the language guard, and
<HANGUP> executing only after the closing line has finished.
"""

import asyncio
import datetime as dt

from livekit.agents import AgentSession

from core.agent import LumenAgent
from core.controller import CallController
from core.models import Borrower
from tests.scripted_llm import ScriptedLLM, last_item_is_tool_output, last_user_text, system_text
from tests.test_tools import FakeJev


def borrower(**kw):
    base = dict(
        borrower_id="LUM-T1", name="Rajesh Sharma", name_hi="राजेश शर्मा", dob="1988-05-14",
        loan_account_last4="7821", registered_phone_last4="4569", loan_type="Personal Loan",
        emi_amount=12500, due_date="2026-12-05", days_overdue=-7, preferred_language="en-IN",
    )
    base.update(kw)
    return Borrower(**base)


async def settle(session: AgentSession, ctl: CallController, rounds: int = 30) -> None:
    for _ in range(rounds):
        await asyncio.sleep(0.05)
        if ctl.ended.is_set():
            return


async def start(responder, **bkw):
    ctl = CallController(borrower(**bkw), "call-int", jev=FakeJev(), mode="text", payment_link_latency_s=0.05)
    ctl.today = dt.date(2026, 11, 28)
    agent = LumenAgent(ctl)
    fake = ScriptedLLM(responder)
    session = AgentSession(llm=fake, vad=None, userdata=ctl)
    ended = []

    async def on_end():
        ended.append(ctl.state.end_reason)

    ctl.set_end_call_handler(on_end)
    ctl.bind(session, agent)
    await session.start(agent)
    ctl.greet()
    await settle(session, ctl)
    return ctl, agent, session, fake, ended


async def say_user(session, ctl, text):
    await session.run(user_input=text)
    await settle(session, ctl)


async def test_full_happy_path_with_static_tools_and_hangup():
    def responder(chat_ctx, tools):
        user = last_user_text(chat_ctx)
        names = {t.id if hasattr(t, "id") else t.info.name for t in tools}
        if last_item_is_tool_output(chat_ctx):
            return "<LANG:en-IN>Okay."
        if "speaking" in user:
            assert names == {"verify_dob"}  # AUTH: the only tool
            return "<LANG:en-IN>Thank you. Could you please confirm your date of birth for a quick security check?"
        if "1988" in user:
            return ("verify_dob", {"provided_dob": "14-05-1988"})
        if "send" in user:
            assert names == {"send_payment_link", "record_promise_to_pay"}  # LOAN: verify_dob is gone
            assert "VERIFIED" in system_text(chat_ctx)
            return ("send_payment_link", {})
        if "no thanks" in user:
            return "<LANG:en-IN>Thank you, Rajesh. Have a lovely day! <HANGUP>"
        return "<LANG:en-IN>Sorry, could you repeat that?"

    ctl, agent, session, fake, ended = await start(responder)
    await say_user(session, ctl, "Yes, speaking")
    assert not ctl.state.verified
    await say_user(session, ctl, "It's 14th May 1988")
    assert ctl.state.verified and ctl.state.context_phase == "LOAN"
    await say_user(session, ctl, "Yes please send the link")
    assert ctl.state.payment_link_sent
    await say_user(session, ctl, "No thanks, that's all")
    await settle(session, ctl, rounds=60)

    assert ended == ["HANGUP"] and ctl.ended.is_set()
    kinds = [t.get("static_kind") for t in ctl.state.transcript if t["role"] == "assistant"]
    assert kinds[0] == "greeting" and "verified_intro" in kinds and "link_bridge" in kinds and "link_sent" in kinds
    # Static tool replies must not trigger an extra LLM round-trip
    assert not any("Okay." == t["text"] for t in ctl.state.transcript if t["role"] == "assistant")
    # No control tag ever reaches the transcript shown to humans
    for t in ctl.state.transcript:
        assert "<LANG" not in t.get("text", "") and "<HANGUP" not in t.get("text", "")
    # ...but the chat history keeps the tags so the model keeps the format
    history = [i.text_content for i in agent.chat_ctx.items if getattr(i, "type", None) == "message" and i.role == "assistant"]
    assert all(h.startswith("<LANG:") for h in history)
    await session.aclose()


async def test_language_switch_comes_only_from_the_llm_tag():
    seen = []

    def responder(chat_ctx, tools):
        seen.append(system_text(chat_ctx))
        user = last_user_text(chat_ctx)
        if "hindi" in user:
            return "<LANG:hi-IN>जी ज़रूर, अब मैं हिंदी में बात करूँगी।"
        return "<LANG:hi-IN>ठीक है।"

    ctl, agent, session, fake, ended = await start(responder)
    await say_user(session, ctl, "Hindi mein baat kijiye")
    assert ctl.state.active_language == "hi-IN"  # switched by the <LANG:hi-IN> tag
    assert "hi-IN" in agent.instructions  # prompt re-rendered for hi-IN
    assert not any("[Language]" in n for n in seen)  # no hidden per-turn notes
    await session.aclose()


async def test_interrupted_or_failed_auth_closes_without_disclosure():
    def responder(chat_ctx, tools):
        user = last_user_text(chat_ctx)
        if "1990" in user or "1991" in user:
            return ("verify_dob", {"provided_dob": user})
        return "<LANG:en-IN>Could you share your date of birth?"

    ctl, agent, session, fake, ended = await start(responder)
    await say_user(session, ctl, "1990-01-01")
    assert ctl.state.failed_auth_attempts == 1 and not ended
    await say_user(session, ctl, "1991-02-02")
    await settle(session, ctl, rounds=60)
    assert ended == ["HANGUP"] and not ctl.state.verified
    spoken = " ".join(t["text"] for t in ctl.state.transcript if t["role"] == "assistant")
    assert "twelve thousand" not in spoken and "Personal Loan" not in spoken
    await session.aclose()


async def test_turn_ceiling_stops_the_reply_and_wraps_up():
    """At the max-turn limit the caller's turn gets no normal reply: the call wraps up."""
    import pytest
    from livekit.agents import StopResponse, llm

    ctl, agent, session, fake, ended = await start(lambda chat_ctx, tools: "<LANG:en-IN>Okay.")
    ctl.max_user_turns = 2
    msg = lambda t: llm.ChatMessage(role="user", content=[t])  # noqa: E731
    await agent.on_user_turn_completed(agent.chat_ctx, msg("first"))
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(agent.chat_ctx, msg("second"))
    assert ctl.state.end_reason == "MAX_TURNS" and ctl.state.transcript[-1].get("dropped") == "max_turns"
    await session.aclose()
