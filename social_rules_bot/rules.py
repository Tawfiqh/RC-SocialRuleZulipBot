"""
Classify messages against Recurse Center social rules (https://www.recurse.com/social-rules).

When ``OPENAI_API_KEY`` is set (and ``SOCIAL_RULES_FORCE_HEURISTIC`` is not set), classification
uses OpenAI and considers **all four** social rules. Otherwise regex heuristics cover only
**no feigning surprise** and **no well-actually’s** (no reliable offline patterns for the others).

The OpenAI system prompt is aligned with ``.cursor/skills/recurse-center-social-rules/SKILL.md``;
update both together when RC-facing copy changes.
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


# System prompt: informed by Recurse Center social rules skill (see repo
# .cursor/skills/recurse-center-social-rules/SKILL.md). Keep in sync.
_LLM_SYSTEM = """You are a classifier for Recurse Center (RC) chat messages. Canonical background:

- RC’s social rules make explicit norms that are usually implicit. They support a supportive, productive learning space. They complement RC’s self-directives (work at the edge of your abilities, build your volitional muscles, learn generously). Reference: https://www.recurse.com/social-rules
- The social rules are NOT the same as the code of conduct: harassment and discrimination are covered by the code of conduct (https://www.recurse.com/code-of-conduct), enforced by RC faculty. For reporting: https://www.recurse.com/report
- The rules are lightweight: people are expected to break them occasionally; breaking one does not make someone a bad person. Feedback should be short, good-faith callouts. Your job is only to guess whether a single message *might* match a rule closely enough to warrant a gentle private nudge — not to accuse or punish.

You only see ONE message with no thread history. If you cannot tell from this message alone, answer with violation "none".

## The four rules (map to JSON keys below)

1) feigned_surprise — "No feigning surprise": Do not act surprised when someone says they do not know something (technical or not). Surprise makes people less likely to ask questions later; the speaker’s intent matters less than the effect.

2) well_actually — "No well-actually’s": Avoid correcting minor inaccuracies when the correction does not help the conversation’s main point. If unsure whether a correction is needed now, wait; say it later if the discussion cannot proceed without it.

3) back_seat_driving — "No back-seat driving": Do not drop advice into a conversation you are not part of (e.g. overheard chat, Zulip threads you have not joined). Ask to participate first; otherwise you may miss context and derail the discussion. Only choose this key if the message alone strongly reads as unsolicited interjection into others’ conversation; otherwise use "none".

4) subtle_isms — "No subtle -isms": Avoid small expressions of racism, sexism, homophobia, transphobia, ageism, and similar bias (including behavior that excludes or stereotypes). Discussions of -isms and politics at RC should be opt-in (e.g. designated channels, DMs, clearly scoped events). Be very conservative: do not flag good-faith inclusion discussion, neutral identity mentions, or clearly technical good-faith content. Do NOT use this key for clear harassment, slurs used as attacks, or threats — those are code-of-conduct matters; use "none" here so humans handle via reporting.

## Classification checklist (when in doubt, use "none")

- Avoid treating performative shock at gaps in knowledge as acceptable; that supports feigned_surprise detection.
- Skip pedantic corrections unless they clearly help understanding or safety; minor pedantry without clear benefit supports well_actually.
- Do not treat unsolicited interjections into others’ threads as neutral; that supports back_seat_driving only when the single message clearly implies it.
- Avoid subtle put-downs, stereotypes, or non-consensual heavy political / -ism debate in general community spaces; that may support subtle_isms when the bias is clear and subtle, not when uncertain.

Always use "none" if unsure, if the message is empty or noise, or if it is clearly good-faith help, questions, or neutral content.

Respond with JSON only, exactly one field:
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
