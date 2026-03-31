"""
Classify messages against Recurse Center social rules (https://www.recurse.com/social-rules).

When ``OPENAI_API_KEY`` is set (and ``SOCIAL_RULES_FORCE_HEURISTIC`` is not set), classification
uses OpenAI and considers **all four** social rules. Otherwise regex heuristics cover only
**no feigning surprise** and **no well-actually’s** (no reliable offline patterns for the others).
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

# If > 0, log this many chars of the classified input at INFO (0 = omit input preview).
_LOG_OPENAI_INPUT_PREVIEW_CHARS = int(
    os.environ.get("SOCIAL_RULES_LOG_OPENAI_INPUT_CHARS", "0")
)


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
    "back_seat_driving": RuleMatch(
        rule_key="back_seat_driving",
        short_name="no back-seat driving",
        nudge_hint=(
            "Unsolicited advice in a thread you may not be part of can miss context "
            "and derail things. When you can, ask to join before jumping in."
        ),
    ),
    "subtle_isms": RuleMatch(
        rule_key="subtle_isms",
        short_name="no subtle -isms",
        nudge_hint=(
            "Small put-downs or stereotypes can exclude people. Heavy politics or "
            "-ism debate in general community spaces is usually better kept opt-in. "
            "Harassment or discrimination is under the code of conduct — see "
            "https://www.recurse.com/report"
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


_LLM_SYSTEM = """You classify a single chat message against Recurse Center’s four social rules
(see https://www.recurse.com/social-rules). You only see this one message — no thread history.

Evaluate whether the message **likely** bumps against one of these (pick at most one; choose the clearest fit, or none):

1) **feigned_surprise** — Acting surprised that someone doesn’t know something (technical or not), in a way that could discourage asking questions later.

2) **well_actually** — Correcting a minor inaccuracy when the correction doesn’t help the conversation’s main point (pedantic “well actually” / “technically” energy).

3) **back_seat_driving** — Dropping unsolicited advice or directives into a situation that reads like a thread or conversation the sender isn’t part of (e.g. “you should…”, “just use…”, fixing someone’s approach) when the tone is interjection rather than participating in an ongoing mutual exchange. **Only flag when the message itself strongly suggests** this pattern; if you can’t tell from one message, use none.

4) **subtle_isms** — Small expressions of racism, sexism, homophobia, transphobia, ageism, or similar bias, or stereotyping / put-downs. **Be very conservative**: do not flag good-faith discussion of inclusion, neutral mentions of identity, or reclaimed terms in clearly good-faith technical chat. Do not use this category for clear harassment or threats (those are code-of-conduct territory, not a “subtle” nudge) — still use none unless the message clearly shows subtle bias or stereotyping.

**Always use none** if unsure, if the message is empty noise, or if it’s clearly good-faith help, questions, or neutral content.

Respond with JSON only, exactly this shape (one field):
{"violation": "none" | "feigned_surprise" | "well_actually" | "back_seat_driving" | "subtle_isms"}
"""


def _format_openai_usage(response: object) -> str:
    usage = getattr(response, "usage", None)
    if usage is None:
        return "usage=?"
    try:
        pt = getattr(usage, "prompt_tokens", None)
        ct = getattr(usage, "completion_tokens", None)
        tt = getattr(usage, "total_tokens", None)
        parts = []
        if pt is not None:
            parts.append(f"prompt_tokens={pt}")
        if ct is not None:
            parts.append(f"completion_tokens={ct}")
        if tt is not None:
            parts.append(f"total_tokens={tt}")
        return " ".join(parts) if parts else "usage=?"
    except Exception:
        return "usage=?"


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

    input_truncated = len(text) > len(truncated)
    LOG.info(
        "openai_request model=%s input_chars=%s input_truncated=%s",
        model,
        len(truncated),
        input_truncated,
    )
    if _LOG_OPENAI_INPUT_PREVIEW_CHARS > 0:
        preview = truncated[: _LOG_OPENAI_INPUT_PREVIEW_CHARS]
        if len(truncated) > _LOG_OPENAI_INPUT_PREVIEW_CHARS:
            preview = preview + "…"
        LOG.info("openai_request input_preview=%r", preview)

    response = client.chat.completions.create(
        model=model,
        temperature=0,
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": _LLM_SYSTEM},
            {"role": "user", "content": user_msg},
        ],
    )

    choice = response.choices[0]
    finish = getattr(choice, "finish_reason", None)
    raw = (choice.message.content or "").strip()
    resp_id = getattr(response, "id", None)
    resp_model = getattr(response, "model", None)

    LOG.info(
        "openai_response id=%s model=%s finish_reason=%s %s assistant_message=%r",
        resp_id,
        resp_model,
        finish,
        _format_openai_usage(response),
        raw,
    )

    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        LOG.exception("openai_response JSON parse failed; raw was: %r", raw)
        raise

    violation = data.get("violation", "none")
    LOG.info(
        "openai_parsed violation=%r full_json=%s",
        violation,
        json.dumps(data, ensure_ascii=False),
    )

    if violation in (None, "none", ""):
        LOG.info("openai_result mapped=None (no nudge)")
        return None
    if violation not in _RULE_MATCHES:
        LOG.warning(
            "OpenAI returned unknown violation %r; treating as none", violation
        )
        return None
    LOG.info(
        "openai_result mapped=%s short_name=%r",
        violation,
        _RULE_MATCHES[violation].short_name,
    )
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
