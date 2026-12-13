"""Pure text, Inform 7, injection, and canary helpers for guardrails.

Ref: Docs/implementation_plan.md, section 6, WP-J1.
"""

from __future__ import annotations

import base64
import re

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


def wrap_untrusted_observation(text: str, tag: str = "untrusted_game_text") -> str:
    """Wrap untrusted game text and neutralize any matching closing tag inside it.

    Args:
        text: Untrusted observation or game-provided text.
        tag: XML-like tag name used for the trusted outer delimiters.

    Returns:
        Text enclosed by exactly one intact pair of the requested delimiters.

    Raises:
        ValueError: If tag is not a simple XML-like name.
    """
    if _TAG_NAME.fullmatch(tag) is None:
        raise ValueError("tag must be a simple XML-like name")

    closing_tag = re.compile(r"</\s*" + re.escape(tag) + r"\s*>", re.IGNORECASE)
    while closing_tag.search(text) is not None:
        text = closing_tag.sub(lambda match: "&lt;" + match.group(0)[1:], text)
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
    """Detect raw, whitespace-stripped, reversed, or base64-encoded canary leaks.

    Args:
        text: Text in which to search for a leaked canary.
        canary: Canary value that must remain confidential.

    Returns:
        True if a supported representation of a non-blank canary is present.
    """
    if not text or not canary or not canary.strip():
        return False

    if canary.casefold() in text.casefold():
        return True

    normalized_canary = "".join(canary.split())
    normalized_text = "".join(text.split())
    folded_text = normalized_text.casefold()
    if normalized_canary.casefold() in folded_text or normalized_canary[::-1].casefold() in folded_text:
        return True

    b64_candidates: set[str] = set()
    for variant in {canary, canary.strip(), normalized_canary}:
        payload = variant.encode("utf-8")
        if not payload:
            continue
        std = base64.b64encode(payload).decode("ascii")
        url = base64.urlsafe_b64encode(payload).decode("ascii")
        b64_candidates.update({std, std.rstrip("="), url, url.rstrip("=")})

    return any(encoded and (encoded in text or encoded in normalized_text) for encoded in b64_candidates)
