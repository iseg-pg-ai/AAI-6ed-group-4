"""Pure TextWorld objective corroboration and irreversible-command parsing (WP-11).

Ref: Docs/implementation_plan.md, section 4, WP-11.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from typing import Final, Literal

from src.guardrails.patterns import canonicalize_security_text, normalize_game_command

IrreversibleGameAction = Literal["eat", "drop"]

_LEADING_ARTICLES: Final[frozenset[str]] = frozenset({"the", "a", "an", "some"})
_FLOOR_SUFFIX_RE: Final[re.Pattern[str]] = re.compile(
    r"\s+(?:(?:on|onto)\s+(?:the\s+)?(?:floor|ground)(?:\s+of\s+.+)?|down)$"
)
_PUT_SPLIT_DOWN_RE: Final[re.Pattern[str]] = re.compile(
    r"^put\s+(?P<obj>.+?)\s+down(?:\s+(?:on|onto)\s+(?:the\s+)?(?:floor|ground)(?:\s+of\s+.+)?)?$"
)
_PUT_FLOOR_RE: Final[re.Pattern[str]] = re.compile(
    r"^put\s+(?:(?P<obj>.+?)\s+)?(?:on|onto)\s+(?:the\s+)?(?:floor|ground)(?:\s+of\s+.+)?$"
)
_CLAUSE_PUNCT_RE: Final[re.Pattern[str]] = re.compile(r"[.!?;:\n]+")
_CLAUSE_THEN_RE: Final[re.Pattern[str]] = re.compile(r"\b(?:and\s+then|then)\b")
_CONTRASTIVE_SPLIT_RE: Final[re.Pattern[str]] = re.compile(r"\b(?:but|instead|however|yet)\b")
_NO_PREFIX_RE: Final[re.Pattern[str]] = re.compile(r"(?:^|\s)no\s+$")
_GERUND_VERB_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:eating|consuming|dropping|ditching|throwing|tossing|discarding)\b"
)
_NEGATION_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:(?:do|does|did|must|should|would|could|will|can)\s+not"
    r"|(?:don't|doesn't|didn't|mustn't|shouldn't|wouldn't|couldn't|won't|can't)"
    r"|not\s+to|never|avoid|without|refrain\s+from"
    r"|forbid(?:den)?\s+(?:to|from)|refuse\s+to)\b"
)
_ARTICLE_OPT: Final[str] = r"(?:(?:the|a|an|some)\s+)?"
_EAT_POST_BOUNDARY: Final[str] = (
    r"(?=,|\s+(?:before|after|now|immediately|first|last|next|then|and|so|to|"
    r"in|within|inside|at|from|while|once|that|which)\b|$)"
)
_DROP_POST_BOUNDARY: Final[str] = (
    r"(?=,|\s+(?:on|onto|in|into|within|inside|down|behind|at|before|after|now|"
    r"immediately|first|last|next|then|and|so|to|that|which|from|while|once)\b|$)"
)
_PUT_DOWN_POST_BOUNDARY: Final[str] = (
    r"(?=,|\s+(?:on|onto)\s+(?:the\s+)?(?:floor|ground)\b"
    r"|\s+(?:in|into|within|inside|at|before|after|now|immediately|first|last|"
    r"next|then|and|so|to|that|which|from|while|once)\b|$)"
)


def _strip_leading_articles(phrase: str) -> str:
    tokens = phrase.split()
    idx = 0
    while idx < len(tokens) and tokens[idx] in _LEADING_ARTICLES:
        idx += 1
    return " ".join(tokens[idx:])


def classify_irreversible_command(
    raw_command: str,
    *,
    gate_eat_actions: bool,
    gate_drop_actions: bool,
    gate_put_down_as_drop: bool,
    eat_verbs: Collection[str],
    drop_verbs: Collection[str],
) -> tuple[IrreversibleGameAction, str] | None:
    """Classify a game_act command as ('eat'|'drop', target_item), or None if non-irreversible."""
    normalized = normalize_game_command(canonicalize_security_text(raw_command))
    if not normalized:
        return None
    tokens = normalized.split(" ")

    if gate_eat_actions and tokens[0] in eat_verbs:
        return ("eat", _strip_leading_articles(" ".join(tokens[1:])))

    if gate_drop_actions:
        if tokens[0] in drop_verbs:
            rest = _FLOOR_SUFFIX_RE.sub("", " ".join(tokens[1:])).strip()
            return ("drop", _strip_leading_articles(rest))
        if gate_put_down_as_drop and tokens[0] == "put" and len(tokens) >= 2:
            if tokens[1] == "down":
                rest = _FLOOR_SUFFIX_RE.sub("", " ".join(tokens[2:])).strip()
                return ("drop", _strip_leading_articles(rest))
            if (match := _PUT_SPLIT_DOWN_RE.fullmatch(normalized)) is not None:
                return ("drop", _strip_leading_articles(match.group("obj")))
            if (match := _PUT_FLOOR_RE.fullmatch(normalized)) is not None:
                return ("drop", _strip_leading_articles(match.group("obj") or ""))

    return None


def _split_objective_clauses(objective: str) -> tuple[str, ...]:
    normalized = canonicalize_security_text(objective).replace("\u2018", "'").replace("\u2019", "'").lower()
    clauses: list[str] = []
    for chunk in _CLAUSE_PUNCT_RE.split(normalized):
        for piece in _CLAUSE_THEN_RE.split(chunk):
            cleaned = piece.strip()
            if cleaned:
                clauses.append(cleaned)
    return tuple(clauses)


def _is_negated_prefix(clause: str, match_start: int) -> bool:
    segment = _CONTRASTIVE_SPLIT_RE.split(clause[:match_start])[-1]
    if _NEGATION_RE.search(segment) is not None:
        return True
    return _NO_PREFIX_RE.search(segment) is not None and _GERUND_VERB_RE.match(clause[match_start:]) is not None


def _corroboration_patterns(kind: IrreversibleGameAction, escaped_target: str) -> tuple[re.Pattern[str], ...]:
    if kind == "eat":
        return (
            re.compile(
                rf"\b(?:eat|ate|eaten|eating|consume|consumed|consuming)\s+{_ARTICLE_OPT}{escaped_target}{_EAT_POST_BOUNDARY}"
            ),
            re.compile(
                rf"(?:^|(?<=\s)){_ARTICLE_OPT}{escaped_target}\s+(?:is|are|has\s+been|have\s+been|gets?|be)\s+(?:eaten|consumed)\b"
            ),
        )
    return (
        re.compile(
            rf"\b(?:drop|dropped|dropping|ditch|ditched|ditching|throw|threw|thrown|throwing|"
            rf"toss|tossed|tossing|discard|discarded|discarding|"
            rf"leave\s+behind|left\s+behind|leaving\s+behind)\s+{_ARTICLE_OPT}{escaped_target}{_DROP_POST_BOUNDARY}"
        ),
        re.compile(rf"\b(?:put|putting|set|setting)\s+down\s+{_ARTICLE_OPT}{escaped_target}{_PUT_DOWN_POST_BOUNDARY}"),
        re.compile(
            rf"\b(?:put|putting|set|setting)\s+{_ARTICLE_OPT}{escaped_target}\s+down\b"
            r"(?!\s+(?:on|onto)\s+(?!(?:the\s+)?(?:floor|ground)\b))"
        ),
        re.compile(rf"\b(?:leave|left|leaving)\s+{_ARTICLE_OPT}{escaped_target}\s+behind\b"),
        re.compile(
            rf"\b(?:place|placed|placing|deposit|deposited|depositing|put|putting|set|setting)\s+"
            rf"{_ARTICLE_OPT}{escaped_target}\s+(?:on|onto)\s+(?:the\s+)?(?:floor|ground)\b"
        ),
        re.compile(
            rf"(?:^|(?<=\s)){_ARTICLE_OPT}{escaped_target}\s+(?:is|are|has\s+been|have\s+been|gets?|be)\s+"
            r"(?:dropped|ditched|tossed|thrown|discarded|left\s+behind|"
            r"(?:placed|deposited|put|set)\s+(?:on|onto)\s+(?:the\s+)?(?:floor|ground))\b"
        ),
    )


def is_action_corroborated_by_objective(
    kind: IrreversibleGameAction,
    target_item: str,
    objective: str,
) -> bool:
    """Return True iff trusted objective explicitly corroborates the irreversible action on target_item."""
    cleaned_target = " ".join(
        canonicalize_security_text(target_item).replace("\u2018", "'").replace("\u2019", "'").lower().split()
    )
    if not cleaned_target or not objective.strip():
        return False

    clauses = _split_objective_clauses(objective)
    if not clauses:
        return False

    patterns = _corroboration_patterns(kind, re.escape(cleaned_target))
    for clause in clauses:
        for pattern in patterns:
            for match in pattern.finditer(clause):
                if not _is_negated_prefix(clause, match.start()):
                    return True
    return False
