import random

import pytest

from core.tag_parser import StreamingTagParser, strip_control_tags

TAG_FRAGMENTS = ("<LANG", "LANG:", "HANGUP", "TRANSFER", "en-IN>", "hi-IN>", "<HANG", "<TRANS")


def run_chunks(chunks, default="en-IN"):
    langs, actions = [], []
    p = StreamingTagParser(default_language=default, on_language=langs.append, on_action=actions.append)
    out = "".join(p.feed(c) for c in chunks) + p.finish()
    return out, p, langs, actions


def assert_no_leak(text: str):
    for frag in TAG_FRAGMENTS:
        assert frag not in text, f"leaked {frag!r} in {text!r}"


def test_basic_prefix_and_hangup():
    out, p, langs, actions = run_chunks(["<LANG:en-IN>Thank you, goodbye! <HANGUP>"])
    assert out.strip() == "Thank you, goodbye!"
    assert p.language == "en-IN" and p.opening_language == "en-IN"
    assert actions == ["HANGUP"] and p.pending_action == "HANGUP"


def test_hindi_and_transfer_split_everywhere():
    text = "<LANG:hi-IN>मैं आपको हमारे स्पेशलिस्ट से जोड़ रही हूँ। <TRANSFER>"
    out, p, langs, actions = run_chunks(list(text))  # one char per chunk
    assert out.strip() == "मैं आपको हमारे स्पेशलिस्ट से जोड़ रही हूँ।"
    assert langs == ["hi-IN"] and actions == ["TRANSFER"]
    assert_no_leak(out)


@pytest.mark.parametrize("seed", range(200))
def test_random_chunking_zero_leak(seed):
    rng = random.Random(seed)
    lang = rng.choice(["en-IN", "hi-IN"])
    body = rng.choice(
        [
            "Your EMI of twelve thousand five hundred rupees is due on the fifth.",
            "जी, मैं अभी पेमेंट लिंक भेज रही हूँ।",
            "Is 5 < 7? Yes, and a <b> tag stays.",
        ]
    )
    action = rng.choice(["", " <HANGUP>", " <TRANSFER>"])
    text = f"<LANG:{lang}>{body}{action}"
    cuts = sorted(rng.sample(range(1, len(text)), k=min(len(text) - 1, rng.randint(1, 12))))
    chunks = [text[i:j] for i, j in zip([0] + cuts, cuts + [len(text)])]
    out, p, langs, actions = run_chunks(chunks)
    assert out.strip() == body.strip()
    assert_no_leak(out)
    assert p.language == lang
    assert actions == ([action.strip()[1:-1]] if action else [])


def test_mid_stream_language_tag_is_stripped():
    out, p, langs, _ = run_chunks(["<LANG:en-IN>Sure. ", "<LANG:", "hi-IN>ठीक है।"])
    assert out == "Sure. ठीक है।"
    assert langs == ["en-IN", "hi-IN"] and p.language == "hi-IN"


def test_no_opening_tag_streams_immediately():
    p = StreamingTagParser(default_language="hi-IN")
    assert p.feed("Hello") == "Hello"
    assert p.prefix_resolved and p.language == "hi-IN" and not p.had_opening_tag


def test_non_control_angle_text_is_flushed():
    out, *_ = run_chunks(["<LANG:en-IN>a <note> here"])
    assert out == "a <note> here"
    out, *_ = run_chunks(["<LANG:en-IN>5 <", " 7 is true"])
    assert out == "5 < 7 is true"


def test_unterminated_tag_at_end_is_dropped():
    out, *_ = run_chunks(["<LANG:en-IN>Goodbye now <HANG"])
    assert out.strip() == "Goodbye now"
    out, *_ = run_chunks(["<LANG:hi"])
    assert out == ""


def test_sloppy_tags_tolerated():
    out, p, langs, actions = run_chunks(["<lang: hi-IN>नमस्ते <hangup>"])
    assert out.strip() == "नमस्ते" and langs == ["hi-IN"] and actions == ["HANGUP"]


def test_strip_helper():
    assert strip_control_tags("<LANG:en-IN>Hi there. <HANGUP>") == "Hi there."
