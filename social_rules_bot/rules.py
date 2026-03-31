"""
Classify messages against Recurse Center social rules (https://www.recurse.com/social-rules).

When ``OPENAI_API_KEY`` is set (and ``SOCIAL_RULES_FORCE_HEURISTIC`` is not set), classification
uses OpenAI. Otherwise the previous regex heuristics are used.

Only **no feigning surprise** and **no well-actually’s** are evaluated here. Rule 3 (back-seat)
and rule 4 (subtle -isms) are not auto-detected by design.
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from typing import List, Optional

LOG = logging.getLogger(__name__)

# Max characters sent to the model (saves tokens / avoids huge pastes).
_OPENAI_MAX_MESSAGE_CHARS = int(os.environ.get("SOCIAL_RULES_OPENAI_MAX_CHARS", "6000"))


@dataclass(frozen=True)
class RuleMatch:
    rule_key: str
    short_name: str
    nudge_hint: str


_RULE_MATCHES: dict[str, RuleMatch] = {
    "well_actually": RuleMatch(
        rule_key="well_actually",
        short_name="no well-actually’s",
        nudge_hint=(
            "Tiny corrections that don’t help the main point can make people "
            "less comfortable speaking up. If it can wait, it’s okay to let it slide."
        ),
    ),
    "feigned_surprise": RuleMatch(
        rule_key="feigned_surprise",
        short_name="no feigning surprise",
        nudge_hint=(
            "Surprise at someone not knowing something can discourage questions "
            "later — even when that’s not what you meant."
        ),
    ),
}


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


def _use_openai() -> bool:
    if os.environ.get("SOCIAL_RULES_FORCE_HEURISTIC", "").lower() in (
        "1",
        "true",
        "yes",
    ):
        return False
    return bool(os.environ.get("OPENAI_API_KEY", "").strip())


def _openai_client():
    from openai import OpenAI

    kwargs = {"api_key": os.environ["OPENAI_API_KEY"].strip()}
    base = os.environ.get("OPENAI_BASE_URL", "").strip()
    if base:
        kwargs["base_url"] = base
    return OpenAI(**kwargs)


_LLM_SYSTEM = """You classify a single chat message for Recurse Center’s social rules.

Evaluate ONLY these two rules (ignore everything else):
1) **No feigning surprise** — acting surprised that someone doesn’t know something, in a way that could discourage asking questions later.
2) **No well-actually’s** — pedantic corrections of small inaccuracies that don’t help the conversation’s main point.

Be **conservative**: if unsure, say none. Do not flag neutral questions, good-faith technical help, or corrections that clearly help understanding or safety.

Respond with a JSON object only, using this exact shape:
{"violation": "none" | "feigned_surprise" | "well_actually"}
"""


def _match_openai(text: str) -> Optional[RuleMatch]:
    truncated = text if len(text) <= _OPENAI_MAX_MESSAGE_CHARS else (
        text[: _OPENAI_MAX_MESSAGE_CHARS - 1] + "…"
    )
    model = os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
    client = _openai_client()
    user_msg = (
        "Message to classify:\n---\n"
        f"{truncated}\n---"
    )
    response = client.chat.completions.create(
        model=model,
        temperature=0,
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": _LLM_SYSTEM},
            {"role": "user", "content": user_msg},
        ],
    )
    raw = (response.choices[0].message.content or "").strip()
    data = json.loads(raw)
    violation = data.get("violation", "none")
    if violation in (None, "none", ""):
        return None
    if violation not in _RULE_MATCHES:
        LOG.warning("OpenAI returned unknown violation %r; treating as none", violation)
        return None
    LOG.debug("OpenAI classification: violation=%s model=%s", violation, model)
    return _RULE_MATCHES[violation]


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
        if len(s) < 120 and (
            low.startswith("actually,")
            or low.startswith("actually —")
            or low.startswith("actually -")
        ):
            return True
        break
    return False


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


def _match_heuristic(text: str) -> Optional[RuleMatch]:
    """Regex-based fallback (no API)."""
    if not text:
        return None

    if _line_starts_well_actually(text):
        return _RULE_MATCHES["well_actually"]

    for rx in _FEIGNED_SURPRISE_RES:
        if rx.search(text):
            return _RULE_MATCHES["feigned_surprise"]

    return None


def match_social_rules(text: str) -> Optional[RuleMatch]:
    """
    Return a rule match to nudge on, or None.

    Uses OpenAI when configured; otherwise heuristics. On API errors, logs and falls
    back to heuristics so the bot keeps working.
    """
    if not text or not text.strip():
        return None

    if _use_openai():
        try:
            return _match_openai(text)
        except Exception:
            LOG.exception("OpenAI classification failed; falling back to heuristics")
            return _match_heuristic(text)

    return _match_heuristic(text)
