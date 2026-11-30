"""Deterministic (non-LLM) phrases.

Used for: the opening greeting, standard tool transitions (fast "static" mode),
every tool-error recovery, dead-air bridges and silence handling.  Every
lookup is an explicit if / elif / else with a generic `else` fallback, and an
unknown language always falls back to en-IN.

These return the *spoken text only*: the controller adds the <LANG:..>
opening tag (and <HANGUP> where noted) before handing it to TTS.
"""

from __future__ import annotations

from core.formatters import (
    format_date,
    normalize_language,
    overdue_phrase,
    spell_digits,
    spell_number,
)
from core.models import Borrower


def opening_greeting(borrower: Borrower, language: str) -> str:
    lang = normalize_language(language)
    if lang == "hi-IN":
        return f"नमस्ते। मैं Lumen Finance से रिया बोल रही हूँ। क्या मेरी बात {borrower.display_name('hi-IN')} जी से हो रही है?"
    return f"Hello. This is Rhea, calling from Lumen Finance. Am I speaking with {borrower.name}?"


def verified_intro(borrower: Borrower, language: str) -> str:
    """Static verified + EMI reminder (used when verify_dob needs no dynamic reply)."""
    lang = normalize_language(language)
    amount = spell_number(borrower.emi_amount, lang)
    due = format_date(borrower.due_date, lang)
    loan = borrower.loan_type  # English in both languages; the line itself says "EMI"
    name = borrower.first_name(lang)
    days = borrower.days_overdue
    if lang == "hi-IN":
        hi_loan = loan.replace(" EMI", "").replace(" emi", "")
        if days > 0:
            return (
                f"धन्यवाद {name} जी। आपके {hi_loan} की {amount} की EMI {due} को due थी, "
                f"जो अब {overdue_phrase(days, lang)} से बकाया है। क्या आप आज इसका payment कर पाएँगे?"
            )
        elif days == 0:
            return (
                f"धन्यवाद {name} जी। आपके {hi_loan} की {amount} की EMI आज due है। "
                f"क्या आप आज payment कर पाएँगे?"
            )
        else:
            return (
                f"धन्यवाद {name} जी। बस याद दिलाना था कि आपके {hi_loan} की {amount} की EMI "
                f"{due} को due है। क्या आप समय पर payment कर पाएँगे?"
            )
    # en-IN (generic else for language)
    loan_emi = loan if "emi" in loan.lower() else f"{loan} EMI"
    if days > 0:
        return (
            f"Thank you {name}. Your {loan_emi} of {amount} was due on {due}, "
            f"and it's now {overdue_phrase(days, lang)} overdue. Would you be able to clear it today?"
        )
    elif days == 0:
        return (
            f"Thank you {name}. Just a quick reminder that your {loan_emi} of {amount} "
            f"is due today. Will you be able to make the payment today?"
        )
    else:
        return (
            f"Thank you {name}. This is a friendly reminder that your {loan_emi} of "
            f"{amount} is due on {due}. Will you be able to pay it on time?"
        )


def verified_ack(borrower: Borrower, language: str) -> str:
    """Instant static ack for a DYNAMIC verify_dob: spoken right away while the
    LLM writes the rest (EMI reminder + whatever extra the caller said)."""
    lang = normalize_language(language)
    name = borrower.first_name(lang)
    if lang == "hi-IN":
        return f"धन्यवाद {name} जी, verification हो गया है।"
    return f"Thank you, {name}, you're verified."


def ask_dob(language: str) -> str:
    """Fast-path reply to 'yes, speaking' right after the greeting."""
    lang = normalize_language(language)
    if lang == "hi-IN":
        return "धन्यवाद। आगे बढ़ने से पहले, क्या आप एक छोटी सी सुरक्षा जाँच के लिए अपनी जन्मतिथि बता सकते हैं?"
    return "Thank you. Before I go ahead, could you please confirm your date of birth for a quick security check?"


def closing_goodbye(borrower: Borrower, language: str) -> str:
    """Fast-path warm close after 'no, that's all' (always followed by <HANGUP>)."""
    lang = normalize_language(language)
    if lang == "hi-IN":
        return f"धन्यवाद {borrower.first_name('hi-IN')} जी, आपका दिन शुभ हो!"
    return f"Thank you, {borrower.first_name('en-IN')}. Have a nice day!"


def auth_retry(language: str) -> str:
    lang = normalize_language(language)
    if lang == "hi-IN":
        return "यह हमारे record से मेल नहीं खा रही। क्या आप अपनी पूरी जन्मतिथि एक बार फिर बता सकते हैं, दिन, महीना और साल?"
    return "That doesn't match our records. Could you please tell me your full date of birth once more, with the day, month and year?"


def auth_failed_close(language: str) -> str:
    lang = normalize_language(language)
    if lang == "hi-IN":
        return "चूँकि security check पूरा नहीं हो पाया, हम यह call आगे नहीं बढ़ा सकते। आपके समय के लिए धन्यवाद, आपका दिन शुभ हो।"
    return "Since we couldn't complete the security check, we can't continue this call. Thank you for your time. Have a nice day."


def payment_link_bridge(language: str) -> str:
    """Dead-air bridge spoken while the (slow) SMS gateway call is in flight."""
    lang = normalize_language(language)
    if lang == "hi-IN":
        return "जी, मैं अभी payment link भेज रही हूँ।"
    return "Sure, sending that link over right now."


def payment_link_sent_short(borrower: Borrower, language: str) -> str:
    """Link confirmation without the follow-up question (DYNAMIC mode: the LLM continues)."""
    lang = normalize_language(language)
    digits = spell_digits(borrower.registered_phone_last4, lang)
    if lang == "hi-IN":
        return f"हो गया, payment link {digits} पर खत्म होने वाले आपके नंबर पर SMS से भेज दिया है।"
    return f"Done, I've sent the payment link by SMS to your number ending in {digits}."


def payment_link_sent(borrower: Borrower, language: str) -> str:
    lang = normalize_language(language)
    if lang == "hi-IN":
        return payment_link_sent_short(borrower, lang) + " क्या मैं आपकी और कोई मदद कर सकती हूँ?"
    return payment_link_sent_short(borrower, lang) + " Is there anything else I can help you with?"


def payment_link_error(error: str | None, language: str) -> str:
    """Recovery line for every simulated gateway error, with a generic else fallback."""
    lang = normalize_language(language)
    if error == "SMS_GATEWAY_TIMEOUT":
        if lang == "hi-IN":
            return "अभी हमारा SMS system थोड़ा धीमा चल रहा है, इसलिए link नहीं जा पाया। आप Lumen Finance app से सीधे payment कर सकते हैं, या मैं थोड़ी देर में दोबारा कोशिश करूँ?"
        return "Our SMS system is running slow right now, so the link didn't go through. You can pay directly in the Lumen Finance app, or shall I try again in a bit?"
    elif error == "RATE_LIMITED":
        if lang == "hi-IN":
            return "लगता है हाल ही में आपके नंबर पर कुछ links भेजे जा चुके हैं, इसलिए अभी एक और नहीं भेज पा रही। आप Lumen Finance app में Pay EMI से कभी भी payment कर सकते हैं। क्या यह ठीक रहेगा?"
        return "It looks like a few links were sent to your number recently, so I can't send another one just now. You can pay anytime in the Lumen Finance app under Pay EMI. Would that work for you?"
    elif error == "INVALID_NUMBER":
        if lang == "hi-IN":
            return "आपके registered नंबर पर SMS नहीं जा पा रहा, शायद नंबर में कोई दिक्कत है। हमारी team का एक specialist इसे update करने के लिए आपसे संपर्क करेगा। तब तक आप Lumen Finance app से payment कर सकते हैं।"
        return "I'm unable to send the SMS to your registered number, there seems to be an issue with it. A specialist from our team will reach out to update it. Meanwhile, you can pay in the Lumen Finance app."
    else:  # generic else: any unknown / unexpected gateway error
        if lang == "hi-IN":
            return "Link भेजने में एक छोटी सी तकनीकी दिक्कत आ गई। आप Lumen Finance app से payment कर सकते हैं, या मैं दोबारा कोशिश करूँ?"
        return "I ran into a small technical issue sending the link. You can pay in the Lumen Finance app, or would you like me to try again?"


def promise_noted(promised_date_iso: str, language: str) -> str:
    """Date confirmation without the follow-up (DYNAMIC mode: the LLM continues)."""
    lang = normalize_language(language)
    spoken = format_date(promised_date_iso, lang)
    if lang == "hi-IN":
        return f"ठीक है, मैंने नोट कर लिया है कि आप {spoken} को payment करेंगे।"
    return f"Got it, I've noted that you'll pay on {spoken}."


def promise_recorded(promised_date_iso: str, language: str) -> str:
    lang = normalize_language(language)
    if lang == "hi-IN":
        return promise_noted(promised_date_iso, lang) + " क्या मैं आपको payment link भेज दूँ ताकि आसानी रहे?"
    return promise_noted(promised_date_iso, lang) + " Shall I send you a payment link so it's handy?"


def silence_checkin(language: str) -> str:
    lang = normalize_language(language)
    if lang == "hi-IN":
        return "हैलो, क्या आप सुन पा रहे हैं?"
    return "Hello, are you still there?"


def silence_close(language: str) -> str:
    lang = normalize_language(language)
    if lang == "hi-IN":
        return "हम आपको थोड़ी देर बाद call करेंगे। धन्यवाद, आपका दिन शुभ हो।"
    return "We'll call you back a little later. Thank you, have a nice day."


def max_duration_close(language: str) -> str:
    lang = normalize_language(language)
    if lang == "hi-IN":
        return "मुझे अब यह call समाप्त करनी होगी, हम आपको बाद में call करेंगे। आपके समय के लिए धन्यवाद, आपका दिन शुभ हो।"
    return "I need to wrap up this call now, and we'll call you back later. Thank you for your time. Have a nice day."


def generic_tool_error(language: str) -> str:
    lang = normalize_language(language)
    if lang == "hi-IN":
        return "मेरी तरफ़ एक छोटी सी तकनीकी दिक्कत आ गई। क्या आप वह बात एक बार फिर कह सकते हैं?"
    return "I hit a small technical glitch on my side. Could you say that once more?"
