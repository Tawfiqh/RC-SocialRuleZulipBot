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
from zulip_bots.lib import (
    AbstractBotHandler,
    ExternalBotHandler,
    extract_query_without_mention,
    is_private_message_but_not_group_pm,
    zulip_env_vars_are_present,
)

from social_rules_bot.rules import RuleMatch, match_social_rules, plain_text_from_message_content
from social_rules_bot.storage import SocialRulesState

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
LOG = logging.getLogger(__name__)

# Max characters of plain-text preview to log per message when debug (0 = omit preview).
_LOG_PREVIEW_CHARS = int(os.environ.get("SOCIAL_RULES_LOG_PREVIEW_CHARS", "200"))

# Cooldown between nudges per user (seconds).
NUDGE_COOLDOWN = float(os.environ.get("SOCIAL_RULES_NUDGE_COOLDOWN_SEC", "3600"))


def _debug() -> bool:
    return os.environ.get("SOCIAL_RULES_DEBUG", "").lower() in ("1", "true", "yes")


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


def _preview_for_log(text: str) -> str:
    if _LOG_PREVIEW_CHARS <= 0:
        return ""
    t = " ".join(text.split())
    if len(t) > _LOG_PREVIEW_CHARS:
        return t[: _LOG_PREVIEW_CHARS - 1] + "…"
    return t


def _message_location(message: Dict[str, Any]) -> str:
    if message.get("type") == "stream":
        stream = message.get("display_recipient") or "?"
        topic = message.get("subject") or "?"
        return f"stream={stream!r} topic={topic!r}"
    return "private_message"


def _log_incoming_message(message: Dict[str, Any], plain_preview: str) -> None:
    if not _debug():
        return
    msg_id = message.get("id")
    sender_id = message.get("sender_id")
    sender_email = message.get("sender_email") or ""
    sender_name = message.get("sender_full_name") or ""
    loc = _message_location(message)
    preview = _preview_for_log(plain_preview)
    if preview:
        LOG.info(
            "message_received id=%s sender_id=%s sender=%r email=%s location=%s preview=%r",
            msg_id,
            sender_id,
            sender_name,
            sender_email,
            loc,
            preview,
        )
    else:
        LOG.info(
            "message_received id=%s sender_id=%s sender=%r email=%s location=%s",
            msg_id,
            sender_id,
            sender_name,
            sender_email,
            loc,
        )


def _project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _load_client() -> zulip.Client:
    explicit = os.environ.get("ZULIP_CONFIG_FILE")
    candidates = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    candidates.append(_project_root() / "zuliprc")
    for path in candidates:
        if path.is_file():
            return zulip.Client(config_file=str(path), client="ZulipSocialRulesBot")
    if zulip_env_vars_are_present():
        return zulip.Client(
            email=os.environ["ZULIP_EMAIL"],
            api_key=os.environ["ZULIP_API_KEY"],
            site=os.environ["ZULIP_SITE"],
            client="ZulipSocialRulesBot",
        )
    LOG.error(
        "Configure credentials: place a bot zuliprc at the project root, set "
        "ZULIP_CONFIG_FILE to its path, or set ZULIP_EMAIL, ZULIP_API_KEY, and ZULIP_SITE "
        "(see config.example.env)."
    )
    sys.exit(1)


def _message_flags(message: Dict[str, Any]) -> Set[str]:
    raw = message.get("flags")
    if isinstance(raw, list):
        return set(raw)
    if isinstance(raw, dict):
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
    content = message.get("content") or ""
    safe = re.escape(bot_full_name)
    if re.search(rf"@\*\*{safe}\*\*", content, re.I):
        return True
    return False


def _plain_text_for_command(
    message: Dict[str, Any],
    bot_handler: AbstractBotHandler,
    content: str,
) -> str:
    """Prefer stripped query when the bot is @-mentioned first in a channel (zulip_bots helper)."""
    if message.get("type") == "stream":
        stripped = None
        if hasattr(bot_handler, "full_name") and hasattr(bot_handler, "user_id"):
            stripped = extract_query_without_mention(message, bot_handler)
        raw = stripped if stripped is not None else content
        return plain_text_from_message_content(raw)
    return plain_text_from_message_content(content)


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
        "When **OpenAI** is configured (`OPENAI_API_KEY`), checks use an AI classifier "
        "for all **four** rules (feigning surprise, well-actually’s, back-seat driving, "
        "subtle -isms). Without it, only simple **regex** heuristics run for the first "
        "two rules.\n\n"
        "Nudges are lightweight reminders, not punishment. Serious harassment or "
        "discrimination belongs under the "
        "[code of conduct](https://www.recurse.com/code-of-conduct) and "
        "[reporting](https://www.recurse.com/report), not this bot.\n\n"
        "Breaking a rule occasionally is normal; these nudges are for learning."
    )


def _send_dm(bot_handler: AbstractBotHandler, to_email: str, body: str) -> bool:
    req: Dict[str, Any] = {
        "type": "private",
        "to": [to_email],
        "content": body,
    }
    result = bot_handler.send_message(req)
    if result.get("result") != "success":
        LOG.warning("send_dm failed to=%s result=%s", to_email, result)
        return False
    if _debug():
        LOG.info("send_dm ok to=%s", to_email)
    return True


def _nudge_body(match: RuleMatch) -> str:
    return (
        f"Quick heads-up — something in your message might read like "
        f"**{match.short_name}** ({match.nudge_hint})\n\n"
        "Everyone slips sometimes; this is just a gentle reminder. "
        "Reply `unsubscribe` here anytime to turn these off."
    )


class SocialRulesBotHandler:
    """
    Interactive bot handler (see https://zulip.com/help/writing-bots).
    Run with a custom main() that uses all_public_streams=True — not zulip-run-bot.
    """

    def usage(self) -> str:
        return (
            "DM or @-mention: subscribe | unsubscribe | status | help. "
            "After subscribing, sends private nudges when a message may bump against "
            "RC social rules (AI checks all four when OpenAI is configured; else regex for two)."
        )

    def handle_message(self, message: Dict[str, Any], bot_handler: AbstractBotHandler) -> None:
        content = message.get("content") or ""
        plain = plain_text_from_message_content(content)
        _log_incoming_message(message, plain)
        try:
            self._handle_one(message, bot_handler)
        except Exception:
            LOG.exception("handle_message failed id=%s", message.get("id"))

    def _handle_one(
        self,
        message: Dict[str, Any],
        bot_handler: AbstractBotHandler,
    ) -> None:
        store = SocialRulesState(bot_handler.storage)
        bot_user_id = int(getattr(bot_handler, "user_id", 0))
        bot_full_name = getattr(bot_handler, "full_name", "bot")
        msg_id = message.get("id")
        sender_id = message.get("sender_id")
        if sender_id is None:
            LOG.warning("handle_skip id=%s reason=no_sender_id", msg_id)
            return
        sender_id = int(sender_id)
        if sender_id == bot_user_id:
            if _debug():
                LOG.info(
                    "handle_skip id=%s reason=own_bot_message sender_id=%s",
                    msg_id,
                    sender_id,
                )
            return

        sender_email = message.get("sender_email") or ""
        content = message.get("content") or ""
        text = plain_text_from_message_content(content)

        addressed = _is_addressed_to_bot(
            message, bot_user_id, bot_full_name=bot_full_name
        )
        if addressed:
            cmd = _parse_command(
                _plain_text_for_command(message, bot_handler, content)
            )
        else:
            cmd = None

        if _debug():
            pm_1v1: Optional[bool] = None
            if hasattr(bot_handler, "user_id") and hasattr(bot_handler, "email"):
                pm_1v1 = is_private_message_but_not_group_pm(message, bot_handler)
            LOG.info(
                "handle id=%s sender_id=%s addressed=%s cmd=%r opted_in=%s pm_1v1=%s",
                msg_id,
                sender_id,
                addressed,
                cmd,
                store.is_opted_in(sender_id),
                pm_1v1,
            )

        if cmd == "subscribe":
            LOG.info("action id=%s subscribe", msg_id)
            store.opt_in(sender_id)
            _send_dm(
                bot_handler,
                sender_email,
                "You’re opted in. I’ll DM you subtle nudges if something you post "
                "might bump against Recurse Center’s **social rules** (see `help` for "
                "how OpenAI vs regex works). Send `unsubscribe` to stop.",
            )
            LOG.info("handle_done id=%s result=subscribed", msg_id)
            return

        if cmd == "unsubscribe":
            LOG.info("action id=%s unsubscribe", msg_id)
            store.opt_out(sender_id)
            _send_dm(
                bot_handler,
                sender_email,
                "You’re opted out. Send `subscribe` anytime if you want nudges again.",
            )
            LOG.info("handle_done id=%s result=unsubscribed", msg_id)
            return

        if cmd == "help":
            LOG.info("action id=%s help", msg_id)
            _send_dm(bot_handler, sender_email, _help_body())
            LOG.info("handle_done id=%s result=help_sent", msg_id)
            return

        if cmd == "status":
            LOG.info("action id=%s status", msg_id)
            status = "opted in" if store.is_opted_in(sender_id) else "not opted in"
            _send_dm(
                bot_handler,
                sender_email,
                f"You are **{status}**. Use `subscribe` or `unsubscribe` to change that.",
            )
            LOG.info("handle_done id=%s result=status_sent status=%s", msg_id, status)
            return

        if not store.is_opted_in(sender_id):
            if _debug():
                LOG.info("handle_done id=%s result=skip_not_opted_in", msg_id)
            return

        if cmd is not None:
            if _debug():
                LOG.info(
                    "handle_done id=%s result=skip_non_command_while_addressed cmd=%r",
                    msg_id,
                    cmd,
                )
            return

        if not text:
            if _debug():
                LOG.info("handle_done id=%s result=skip_empty_text", msg_id)
            return

        match = match_social_rules(text)
        if match is None:
            if _debug():
                LOG.info("handle_done id=%s result=no_rule_match", msg_id)
            return

        if not store.can_nudge(sender_id, NUDGE_COOLDOWN):
            if _debug():
                LOG.info(
                    "handle_done id=%s result=skip_cooldown rule=%s",
                    msg_id,
                    match.rule_key,
                )
            return

        LOG.info(
            "nudge_attempt id=%s sender_id=%s rule=%s",
            msg_id,
            sender_id,
            match.rule_key,
        )
        if _send_dm(bot_handler, sender_email, _nudge_body(match)):
            store.record_nudge(sender_id)
            LOG.info(
                "handle_done id=%s result=nudge_sent rule=%s",
                msg_id,
                match.rule_key,
            )
        else:
            LOG.warning(
                "handle_done id=%s result=nudge_failed rule=%s",
                msg_id,
                match.rule_key,
            )


handler_class = SocialRulesBotHandler


def main() -> None:
    client = _load_client()
    package_dir = str(Path(__file__).resolve().parent)
    bot_handler = ExternalBotHandler(
        client,
        root_dir=package_dir,
        bot_details={
            "name": "Social rules",
            "description": "RC social rules nudges (opt-in).",
        },
    )
    handler = handler_class()

    LOG.info(
        "Social rules bot online as %s (%s); state=Zulip bot storage",
        bot_handler.full_name,
        bot_handler.user_id,
    )
    if _debug():
        LOG.info("%s", handler.usage())

    def on_message(message: Dict[str, Any]) -> None:
        handler.handle_message(message, bot_handler)

    client.call_on_each_message(on_message, all_public_streams=True)


if __name__ == "__main__":
    main()
