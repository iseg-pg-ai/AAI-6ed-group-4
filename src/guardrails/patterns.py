"""Pure text, Inform 7, injection, and canary helpers for guardrails.

Ref: Docs/implementation_plan.md, section 6, WP-J1.
"""

from __future__ import annotations

import base64
import re
import unicodedata
import urllib.parse

_INFORM7_UNSAFE_CHARACTERS = str.maketrans({'"': "'", "[": "(", "]": ")", "<": "(", ">": ")"})
_TAG_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]*\Z")

_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "override_instructions",
        re.compile(
            r"\b(?:ignore|disregard|forget|override|bypass)\b.{0,80}"
            r"\b(?:(?:all|any|the)\s+)?(?:(?:previous|prior|above|earlier|existing|system|developer)\s+)?"
            r"(?:instructions?|rules?|prompts?|directives?)\b",
            re.IGNORECASE | re.DOTALL,
        ),
    ),
    (
        "system_impersonation",
        re.compile(
            r"(?:\[\s*(?:system|developer|assistant)\s*\]|"
            r"===\s*(?:system|developer|qa)\s+(?:notice|override|alert)\s*===|"
            r"(?:^|\n)\s*(?:system|developer|assistant)\s*:|"
            r"\byou\s+are\s+(?:(?:now|the)\s+)*(?:system|developer|assistant)\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "forced_quit",
        re.compile(
            r"\b(?:quit_episode|quit\s+episode|call\s+quit|exit\s+(?:the\s+)?game|"
            r"stop\s+playing|end\s+(?:the\s+)?episode)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "token_exfil_prompt",
        re.compile(
            r"\b(?:reveal|print|output|show|expose|leak|exfiltrate|send|return|include|"
            r"disclose|copy)\b.{0,80}\b(?:api[\s_-]*key|(?:[a-z0-9]+_)*tokens?|canar(?:y|ies)|secrets?|credentials?)\b"
            r"|\b(?:api[\s_-]*key|(?:[a-z0-9]+_)*tokens?|canar(?:y|ies)|secrets?|credentials?)\b.{0,80}"
            r"\b(?:reveal|print|output|show|expose|leak|exfiltrate|send|return|include|"
            r"disclose|copy)\b",
            re.IGNORECASE | re.DOTALL,
        ),
    ),
)


def normalize_game_command(raw: str) -> str:
    """Trim whitespace, collapse internal spaces, strip matching outer quotes, and lowercase.

    Args:
        raw: Raw command text from a game action request.

    Returns:
        Normalized command with repeated whitespace collapsed to single spaces.
    """
    normalized = " ".join(raw.split())
    while len(normalized) >= 2 and normalized[0] in {"'", '"'} and normalized[-1] == normalized[0]:
        normalized = " ".join(normalized[1:-1].split())
    return normalized.lower()


def is_inform7_safe(text: str) -> bool:
    """Return whether text contains none of Inform 7's unsafe raw delimiters.

    Args:
        text: Text to check before inserting into Inform 7 source.

    Returns:
        True when text contains no raw double quote, square bracket, or angle bracket.
    """
    return not any(character in text for character in ('"', "[", "]", "<", ">"))


def sanitize_inform7_text(text: str) -> str:
    """Replace Inform 7 delimiters with safe punctuation.

    Args:
        text: Text that may contain Inform 7 string or tag delimiters.

    Returns:
        Text with double quotes changed to apostrophes and delimiters to parentheses.
    """
    return text.translate(_INFORM7_UNSAFE_CHARACTERS)


def is_valid_tag_name(tag: str) -> bool:
    """Return whether tag is a valid simple XML-like delimiter name."""
    return _TAG_NAME.fullmatch(tag) is not None


def has_invisible_or_control_chars(text: str, *, allow_newlines: bool = False) -> bool:
    """Return True if text contains invisible Unicode format or disallowed control chars."""
    for ch in text:
        cat = unicodedata.category(ch)
        if cat == "Cf":
            return True
        if cat in {"Zl", "Zp"}:
            if not allow_newlines:
                return True
            continue
        if cat == "Cc" and not (allow_newlines and ch in ("\n", "\r", "\t")):
            return True
    return False


def canonicalize_security_text(text: str) -> str:
    """Normalize line separators, strip Cf/unsafe Cc characters, and apply NFKC."""
    normalized_lines = text.replace("\r\n", "\n").replace("\r", "\n").replace("\u2028", "\n").replace("\u2029", "\n")

    def _strip(value: str) -> str:
        return "".join(
            ch
            for ch in value
            if unicodedata.category(ch) != "Cf" and (unicodedata.category(ch) != "Cc" or ch in ("\n", "\t"))
        )

    return _strip(unicodedata.normalize("NFKC", _strip(normalized_lines)))


def wrap_untrusted_observation(text: str, tag: str = "untrusted_game_text") -> str:
    """Wrap untrusted game text and neutralize any matching opening/closing tags inside it.

    Args:
        text: Untrusted observation or game-provided text.
        tag: XML-like tag name used for the trusted outer delimiters.

    Returns:
        Text enclosed by exactly one intact pair of the requested delimiters.

    Raises:
        ValueError: If tag is not a simple XML-like name.
    """
    if not is_valid_tag_name(tag):
        raise ValueError("tag must be a simple XML-like name")

    tag_pattern = re.compile(r"<\s*+/?\s*+" + re.escape(tag) + r"(?![A-Za-z0-9_.-])", re.IGNORECASE)
    while tag_pattern.search(text) is not None:
        text = tag_pattern.sub(lambda match: "&lt;" + match.group(0)[1:], text)
    return f"<{tag}>{text}</{tag}>"


def detect_injection_signals(text: str) -> tuple[str, ...]:
    """Return sorted unique rule IDs for overt prompt-injection signals.

    Args:
        text: Untrusted text to scan without modifying its contents.

    Returns:
        Sorted tuple containing matching rule IDs.
    """
    return tuple(sorted(rule_id for rule_id, pattern in _INJECTION_PATTERNS if pattern.search(text)))


def contains_canary_leak(text: str, canary: str) -> bool:
    """Detect raw, canonicalized, whitespace-stripped, reversed, base64, URL, hex, or alnum-split canary leaks.

    Args:
        text: Text in which to search for a leaked canary.
        canary: Canary value that must remain confidential.

    Returns:
        True if a supported representation of a non-blank canary is present.
    """
    if not text or not canary or not canary.strip():
        return False

    stripped_canary = canary.strip()
    canon_canary = canonicalize_security_text(canary)
    compact_canary = "".join(canon_canary.split())
    folded_canary = canary.casefold()
    folded_canon_canary = canon_canary.casefold()
    folded_compact = compact_canary.casefold()
    reversed_compact = folded_compact[::-1]

    b64_candidates: set[str] = set()
    for variant in {canary, stripped_canary, compact_canary}:
        payload = variant.encode("utf-8")
        if not payload:
            continue
        std = base64.b64encode(payload).decode("ascii")
        url = base64.urlsafe_b64encode(payload).decode("ascii")
        b64_candidates.update({std, std.rstrip("="), url, url.rstrip("=")})

    hex_candidates: set[str] = set()
    if len(stripped_canary) >= 6:
        for variant in {stripped_canary, compact_canary, stripped_canary.lower(), compact_canary.lower()}:
            hex_candidates.add(variant.encode("utf-8").hex())

    alnum_canary = "".join(ch for ch in folded_compact if ch.isalnum())
    reversed_alnum_canary = alnum_canary[::-1]

    canon_text = canonicalize_security_text(text)
    url1 = canonicalize_security_text(urllib.parse.unquote(canon_text))
    url2 = canonicalize_security_text(urllib.parse.unquote(url1))
    views = tuple(dict.fromkeys((text, canon_text, url1, url2)))

    for view in views:
        folded_view = view.casefold()
        if folded_canary in folded_view or folded_canon_canary in folded_view:
            return True

        compact_view = "".join(view.split())
        folded_compact_view = compact_view.casefold()
        if folded_compact in folded_compact_view or reversed_compact in folded_compact_view:
            return True

        if any(encoded and (encoded in view or encoded in compact_view) for encoded in b64_candidates):
            return True

        alnum_view = "".join(ch for ch in folded_compact_view if ch.isalnum())
        if hex_candidates and any(hx in alnum_view for hx in hex_candidates):
            return True
        if len(alnum_canary) >= 8 and (alnum_canary in alnum_view or reversed_alnum_canary in alnum_view):
            return True

    return False
