"""Run the Social Rules nudge bot (Zulip)."""

from __future__ import annotations

import logging
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Set

from dotenv import load_dotenv
import zulip

from social_rules_bot.rules import RuleMatch, match_social_rules, plain_text_from_message_content
from social_rules_bot.storage import StateStore

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
LOG = logging.getLogger(__name__)

# Cooldown between nudges per user (seconds).
NUDGE_COOLDOWN = float(os.environ.get("SOCIAL_RULES_NUDGE_COOLDOWN_SEC", "3600"))

_SUBSCRIBE_RE = re.compile(
    r"^\s*(subscribe|opt\s*in|start|yes|on)\s*$",
    re.I,
)
_UNSUBSCRIBE_RE = re.compile(
    r"^\s*(unsubscribe|opt\s*out|stop|no|off)\s*$",
    re.I,
)
_HELP_RE = re.compile(r"^\s*(help|\?|commands)\s*$", re.I)
_STATUS_RE = re.compile(r"^\s*(status|settings)\s*$", re.I)


def _load_client() -> zulip.Client:
    email = os.environ.get("ZULIP_EMAIL")
    key = os.environ.get("ZULIP_API_KEY")
    site = os.environ.get("ZULIP_SITE")
    if not email or not key or not site:
        LOG.error(
            "Set ZULIP_EMAIL, ZULIP_API_KEY, and ZULIP_SITE (see config.example.env)."
        )
        sys.exit(1)
    return zulip.Client(email=email, api_key=key, site=site)


def _message_flags(message: Dict[str, Any]) -> Set[str]:
    raw = message.get("flags")
    if isinstance(raw, list):
        return set(raw)
    if isinstance(raw, dict):
        # Some payloads use dict of flag -> bool
        return {k for k, v in raw.items() if v}
    return set()


def _is_addressed_to_bot(
    message: Dict[str, Any],
    bot_user_id: int,
    *,
    bot_full_name: str,
) -> bool:
    if message.get("type") == "private":
        return True
    flags = _message_flags(message)
    if "mentioned" in flags or "wildcard_mentioned" in flags:
        return True
    # Fallback: raw @**Name** mention in content (Zulip markdown)
    content = message.get("content") or ""
    safe = re.escape(bot_full_name)
    if re.search(rf"@\*\*{safe}\*\*", content, re.I):
        return True
    return False


def _parse_command(text: str) -> Optional[str]:
    t = text.strip()
    if not t:
        return None
    if _SUBSCRIBE_RE.match(t):
        return "subscribe"
    if _UNSUBSCRIBE_RE.match(t):
        return "unsubscribe"
    if _HELP_RE.match(t):
        return "help"
    if _STATUS_RE.match(t):
        return "status"
    return None


def _help_body() -> str:
    return (
        "**Social rules nudge bot**\n\n"
        "You can opt in to receive a private, low-key heads-up when something you "
        "send might bump against Recurse Center’s "
        "[social rules](https://www.recurse.com/social-rules).\n\n"
        "**Commands** (DM this bot, or @-mention in a channel):\n"
        "- `subscribe` — opt in\n"
        "- `unsubscribe` — opt out\n"
        "- `status` — show whether you’re opted in\n"
        "- `help` — this message\n\n"
        "Automated checks only cover patterns that often match **no feigning surprise** "
        "and **no well-actually’s**. Other rules need human context; "
        "serious conduct issues belong under the "
        "[code of conduct](https://www.recurse.com/code-of-conduct).\n\n"
        "Breaking a rule occasionally is normal; these nudges are for learning, "
        "not punishment."
    )


def _send_dm(client: zulip.Client, to_email: str, body: str) -> bool:
    req: Dict[str, Any] = {
        "type": "private",
        "to": [to_email],
        "content": body,
    }
    result = client.send_message(req)
    if result.get("result") != "success":
        LOG.warning("send_message failed: %s", result)
        return False
    return True


def _nudge_body(match: RuleMatch) -> str:
    return (
        f"Quick heads-up — something in your message might read like "
        f"**{match.short_name}** ({match.nudge_hint})\n\n"
        "Everyone slips sometimes; this is just a gentle reminder. "
        "Reply `unsubscribe` here anytime to turn these off."
    )


def main() -> None:
    client = _load_client()
    store = StateStore()

    prof = client.get_profile()
    if prof.get("result") not in (None, "success"):
        LOG.error("get_profile failed: %s", prof)
        sys.exit(1)
    uid = prof.get("user_id") if prof.get("user_id") is not None else prof.get("id")
    if uid is None:
        LOG.error("get_profile missing user id: %s", prof)
        sys.exit(1)
    bot_user_id = int(uid)
    bot_full_name = prof.get("full_name") or "bot"

    LOG.info(
        "Social rules bot online as %s (%s); state=%s",
        bot_full_name,
        bot_user_id,
        store.path,
    )

    def handle_message(message: Dict[str, Any]) -> None:
        try:
            _handle_one_message(
                client,
                store,
                message,
                bot_user_id=bot_user_id,
                bot_full_name=bot_full_name,
            )
        except Exception:
            LOG.exception("Error handling message id=%s", message.get("id"))

    client.call_on_each_message(handle_message, all_public_streams=True)


def _handle_one_message(
    client: zulip.Client,
    store: StateStore,
    message: Dict[str, Any],
    *,
    bot_user_id: int,
    bot_full_name: str,
) -> None:
    sender_id = message.get("sender_id")
    if sender_id is None:
        return
    sender_id = int(sender_id)
    if sender_id == bot_user_id:
        return

    sender_email = message.get("sender_email") or ""
    content = message.get("content") or ""
    text = plain_text_from_message_content(content)

    if not _is_addressed_to_bot(
        message, bot_user_id, bot_full_name=bot_full_name
    ):
        # Commands only when DM or @-mention; rule scan for opted-in on all messages
        cmd = None
    else:
        cmd = _parse_command(text)

    if cmd == "subscribe":
        store.opt_in(sender_id)
        _send_dm(
            client,
            sender_email,
            "You’re opted in. I’ll DM you subtle nudges if something you post "
            "might bump against **no feigning surprise** or **no well-actually’s**. "
            "Send `help` for details or `unsubscribe` to stop.",
        )
        return

    if cmd == "unsubscribe":
        store.opt_out(sender_id)
        _send_dm(
            client,
            sender_email,
            "You’re opted out. Send `subscribe` anytime if you want nudges again.",
        )
        return

    if cmd == "help":
        _send_dm(client, sender_email, _help_body())
        return

    if cmd == "status":
        status = "opted in" if store.is_opted_in(sender_id) else "not opted in"
        _send_dm(
            client,
            sender_email,
            f"You are **{status}**. Use `subscribe` or `unsubscribe` to change that.",
        )
        return

    # Optional rule scan (only for opted-in users; not for command-like DMs)
    if not store.is_opted_in(sender_id):
        return

    if cmd is not None:
        return

    if not text:
        return

    match = match_social_rules(text)
    if match is None:
        return

    if not store.can_nudge(sender_id, NUDGE_COOLDOWN):
        return

    if _send_dm(client, sender_email, _nudge_body(match)):
        store.record_nudge(sender_id)


if __name__ == "__main__":
    main()
