"""Streaming parser for the control-tag protocol.

The LLM (and our own static phrases) wrap spoken text in control tags:

    <LANG:en-IN> ... spoken text ... <HANGUP>
    <LANG:hi-IN> ... spoken text ... <TRANSFER>

`StreamingTagParser.feed(delta)` consumes LLM text deltas incrementally and
returns only the clean, speakable text.  Invariant: ZERO characters of a
control tag ever leave the parser, even when a tag is split across chunks
(e.g. "<LA" + "NG:hi" + "-IN>").

States (see SPEC §5.2):
    PREFIX         buffer the first chars until the opening tag resolves
    BODY           stream text straight through
    TAG_CANDIDATE  a '<' was seen; buffer until '>' (or the candidate can no
                   longer be a control tag) then strip-or-flush
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Optional

_TAG_RE = re.compile(r"^<\s*(?:(LANG)\s*:\s*(en|hi)\s*-\s*IN|(HANGUP)|(TRANSFER))\s*>$", re.IGNORECASE)
# characters that may legitimately appear inside a (possibly sloppy) control tag
_TAG_CHARS = re.compile(r"^<[A-Za-z:\-\s]*$")

PREFIX_MAX_CHARS = 16  # SPEC: max 16 chars safety timeout for the opening tag
TAG_MAX_CHARS = 20  # SPEC says 14; we allow a little slack for "<LANG: hi-IN >" style spacing

STATE_PREFIX = "PREFIX"
STATE_BODY = "BODY"
STATE_TAG_CANDIDATE = "TAG_CANDIDATE"


def _classify(candidate: str) -> tuple[str, Optional[str]] | None:
    """Return ("LANG", "hi-IN") / ("HANGUP", None) / ("TRANSFER", None) or None."""
    m = _TAG_RE.match(candidate)
    if not m:
        return None
    if m.group(1):
        return ("LANG", f"{m.group(2).lower()}-IN")
    if m.group(3):
        return ("HANGUP", None)
    return ("TRANSFER", None)


class StreamingTagParser:
    def __init__(
        self,
        default_language: str = "en-IN",
        on_language: Callable[[str], None] | None = None,
        on_action: Callable[[str], None] | None = None,
    ) -> None:
        self.language = default_language
        self.opening_language: Optional[str] = None  # language from the opening tag, if any
        self.pending_action: Optional[str] = None
        self.state = STATE_PREFIX
        self.languages_seen: list[str] = []
        self.had_opening_tag = False
        self._buf = ""
        self._on_language = on_language
        self._on_action = on_action
        self._clean_parts: list[str] = []

    # ── public API ────────────────────────────────────────────────────────────
    @property
    def prefix_resolved(self) -> bool:
        return self.state != STATE_PREFIX

    @property
    def clean_text(self) -> str:
        """All speakable text emitted so far."""
        return "".join(self._clean_parts)

    def feed(self, delta: str) -> str:
        out: list[str] = []
        for ch in delta:
            self._step(ch, out)
        text = "".join(out)
        if text:
            self._clean_parts.append(text)
        return text

    def finish(self) -> str:
        """Flush at end-of-stream. Partial control tags are dropped (zero-leak)."""
        out = ""
        if self.state == STATE_PREFIX:
            buf = self._buf.lstrip()
            if buf.startswith("<") and _TAG_CHARS.match(buf):
                out = ""  # an unterminated opening tag: never speak it
            else:
                out = self._buf
            self.state = STATE_BODY
        elif self.state == STATE_TAG_CANDIDATE:
            # Unterminated candidate: drop if it could still have become a tag.
            out = "" if _TAG_CHARS.match(self._buf) else self._buf
            self.state = STATE_BODY
        self._buf = ""
        if out:
            self._clean_parts.append(out)
        return out

    # ── internals ─────────────────────────────────────────────────────────────
    def _set_language(self, lang: str) -> None:
        self.languages_seen.append(lang)
        self.language = lang
        if self._on_language:
            self._on_language(lang)

    def _set_action(self, action: str) -> None:
        self.pending_action = action
        if self._on_action:
            self._on_action(action)

    def _apply_tag(self, candidate: str) -> str | None:
        """Apply a control tag; returns its kind ("LANG"/"HANGUP"/"TRANSFER") or None."""
        tag = _classify(candidate)
        if tag is None:
            return None
        kind, value = tag
        if kind == "LANG" and value:
            self._set_language(value)
        else:
            self._set_action(kind)
        return kind

    def _step(self, ch: str, out: list[str]) -> None:
        if self.state == STATE_PREFIX:
            self._buf += ch
            stripped = self._buf.lstrip()
            if not stripped:
                return  # only whitespace so far
            if not stripped.startswith("<"):
                # No opening tag at all -> speak immediately in the current language.
                self.state = STATE_BODY
                buf, self._buf = stripped, ""
                for c in buf:
                    self._step(c, out)
                return
            if ch == ">":
                candidate = stripped
                self._buf = ""
                self.state = STATE_BODY
                kind = self._apply_tag(candidate)
                if kind is None:
                    out.append(candidate)  # generic else: not a control tag -> speak it
                else:
                    self.had_opening_tag = True
                    if kind == "LANG":
                        self.opening_language = self.language
                return
            if len(stripped) > PREFIX_MAX_CHARS or not _TAG_CHARS.match(stripped):
                # Safety timeout: not a tag after all -> hand it to the body logic.
                self.state = STATE_BODY
                buf, self._buf = stripped, ""
                self._emit_body_text(buf, out)
            return

        if self.state == STATE_BODY:
            if ch == "<":
                self.state = STATE_TAG_CANDIDATE
                self._buf = ch
            else:
                out.append(ch)
            return

        # STATE_TAG_CANDIDATE
        self._buf += ch
        if ch == ">":
            candidate, self._buf = self._buf, ""
            self.state = STATE_BODY
            if self._apply_tag(candidate) is None:
                out.append(candidate)  # generic else: not a control tag -> speak it
            return
        if len(self._buf) > TAG_MAX_CHARS or not _TAG_CHARS.match(self._buf):
            candidate, self._buf = self._buf, ""
            self.state = STATE_BODY
            # the last char might itself start a new candidate ("<<HANGUP>")
            if candidate.endswith("<") and len(candidate) > 1:
                out.append(candidate[:-1])
                self.state = STATE_TAG_CANDIDATE
                self._buf = "<"
            else:
                out.append(candidate)

    def _emit_body_text(self, text: str, out: list[str]) -> None:
        """Re-run buffered prefix text through the BODY state machine (first '<' is literal)."""
        if text.startswith("<"):
            out.append("<")
            text = text[1:]
        for c in text:
            self._step(c, out)


def strip_control_tags(text: str) -> str:
    """Non-streaming convenience: remove every control tag from a complete string."""
    parser = StreamingTagParser()
    return (parser.feed(text) + parser.finish()).strip()


def parse_complete(text: str, default_language: str = "en-IN") -> StreamingTagParser:
    parser = StreamingTagParser(default_language=default_language)
    parser.feed(text)
    parser.finish()
    return parser
