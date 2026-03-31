"""
Heuristic matchers for RC social rules (see https://www.recurse.com/social-rules).

Automated checks are intentionally conservative. Rule 4 (subtle -isms) is not
detected here — false positives would be harmful; use human moderation for that.
Rule 3 (back-seat driving) needs thread/participation context the API does not
expose in one message, so it is not auto-detected.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional


@dataclass(frozen=True)
class RuleMatch:
    rule_key: str
    short_name: str
    nudge_hint: str


# Strip Zulip HTML / common markup to plain text for matching.
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def plain_text_from_message_content(content: str) -> str:
    t = _TAG_RE.sub(" ", content)
    t = t.replace("&nbsp;", " ")
    t = t.replace("&amp;", "&")
    t = t.replace("&lt;", "<")
    t = t.replace("&gt;", ">")
    t = _WS_RE.sub(" ", t).strip()
    return t


def _line_starts_well_actually(text: str) -> bool:
    """First non-empty line looks like a pedantic correction opener."""
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        low = s.lower()
        if low.startswith("well actually") or low.startswith("well, actually"):
            return True
        if low.startswith("technically,") or low.startswith("technically "):
            return True
        # Short line starting with "actually" (often a correction)
        if len(s) < 120 and (
            low.startswith("actually,")
            or low.startswith("actually —")
            or low.startswith("actually -")
        ):
            return True
        break
    return False


# Feigned surprise: phrases that often shame not-knowing (not exhaustive).
_FEIGNED_SURPRISE_RES: List[re.Pattern[str]] = [
    re.compile(
        r"\b(can't|cannot)\s+believe\s+you\s+(didn't|don't|haven't|never)\b",
        re.I,
    ),
    re.compile(r"\byou('ve| have)\s+never\s+heard\s+of\b", re.I),
    re.compile(r"\bhow\s+have\s+you\s+not\s+(heard|seen|tried)\b", re.I),
    re.compile(r"\bseriously\??\s+you\s+(didn't|don't)\s+know\b", re.I),
    re.compile(r"\b(i'?m|i am)\s+shocked\s+that\s+you\b", re.I),
    re.compile(r"\bwhat\??\s+you\s+don'?t\s+know\s+(what|who|how)\b", re.I),
]


def match_social_rules(text: str) -> Optional[RuleMatch]:
    """
    Return the first matching rule, or None.
    Order: well-actually (often shorter) vs surprise — we prefer one nudge per message.
    """
    if not text:
        return None

    if _line_starts_well_actually(text):
        return RuleMatch(
            rule_key="well_actually",
            short_name="no well-actually’s",
            nudge_hint=(
                "Tiny corrections that don’t help the main point can make people "
                "less comfortable speaking up. If it can wait, it’s okay to let it slide."
            ),
        )

    for rx in _FEIGNED_SURPRISE_RES:
        if rx.search(text):
            return RuleMatch(
                rule_key="feigned_surprise",
                short_name="no feigning surprise",
                nudge_hint=(
                    "Surprise at someone not knowing something can discourage questions "
                    "later — even when that’s not what you meant."
                ),
            )

    return None
