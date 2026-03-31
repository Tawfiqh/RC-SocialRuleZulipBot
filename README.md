# RC Social Rules Zulip Bot

A small [Zulip](https://zulip.com/) bot that lets people **opt in** to receive **private, low-key nudges** when something they post might bump against [Recurse Center’s social rules](https://www.recurse.com/social-rules). With **OpenAI** configured, classification can consider all **four** rules; without it, built-in regex covers two. Nudges are never posted in-channel.

## Requirements

- Python 3.9+ (3.10+ recommended)
- A Zulip **bot account** on your organization (Settings → Personal → Bots, or your org’s equivalent)

## Setup

1. **Clone or copy** this repository and open a terminal in the project root.

2. **Create a virtual environment** (recommended):

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate   # Windows: .venv\Scripts\activate
   ```

3. **Install dependencies**:

   ```bash
   pip install -r requirements.txt
   ```

4. **Configure credentials** (pick one):

   **Recommended:** Download the bot’s **`zuliprc`** from Zulip (Settings → Bots → your bot → download config) and place it in the **project root** as `zuliprc`. The bot loads this file automatically.

   **Or** set `ZULIP_CONFIG_FILE` to the absolute path of that file.

   **Or** set these environment variables (no `zuliprc` file):

   | Variable | Description |
   |----------|-------------|
   | `ZULIP_EMAIL` | The bot’s email (from the bot’s Zulip settings) |
   | `ZULIP_API_KEY` | The bot’s API key |
   | `ZULIP_SITE` | Your Zulip server URL, e.g. `https://your-org.zulipchat.com` |

   Optional **tuning** (you can put these in a `.env` file in the project root; see [`config.example.env`](config.example.env)):

   | Variable | Description |
   |----------|-------------|
   | `SOCIAL_RULES_NUDGE_COOLDOWN_SEC` | Minimum seconds between nudges to the same user (default: `3600`) |
   | `SOCIAL_RULES_DEBUG` | Set to `1` for verbose per-message logs (default: off) |
   | `SOCIAL_RULES_LOG_PREVIEW_CHARS` | Max chars of message preview when debug is on (default: `200`; `0` = no preview) |

   **OpenAI (optional):** If you set `OPENAI_API_KEY`, the bot uses an OpenAI chat model to classify messages (instead of built-in regex heuristics). See [`config.example.env`](config.example.env) for `OPENAI_MODEL`, `OPENAI_BASE_URL`, `SOCIAL_RULES_OPENAI_MAX_CHARS`, and `SOCIAL_RULES_FORCE_HEURISTIC`.

   Opt-in and cooldown state is stored in **Zulip’s bot storage** on the server (not in a local JSON file).

## Run the bot

From the project root, with the virtual environment activated:

```bash
python3 -m social_rules_bot
```

Leave this process running (for example under `systemd`, a process manager, or a hosting platform). Restarting the process does not lose opt-in state; it lives in Zulip’s storage for the bot user.

## Testing `handle_message` without a live server

The [`zulip_bots`](https://pypi.org/project/zulip_bots/) package includes **`zulip-bot-shell`**, which runs a handler’s `handle_message` in the terminal with a mock `bot_handler` (no `all_public_streams` or real Zulip connection).

From the project root:

```bash
python3 -m zulip_bots.bot_shell /path/to/social_rules_bot/bot.py
```

or, if `zulip-bot-shell` is on your `PATH`:

```bash
zulip-bot-shell "$(pwd)/social_rules_bot/bot.py"
```

Try `subscribe`, `help`, etc. This does **not** exercise subscribing to all public streams or server-side storage; for that you need a real bot against your organization.

## Using the bot

### Commands

Send **exactly one** of these as the message body (extra spaces at the start/end are fine). You can either **DM the bot** or **@-mention the bot in a channel** with the command.

| Command | Aliases (examples) | What it does |
|---------|-------------------|--------------|
| `subscribe` | `opt in`, `start`, `yes`, `on` | Opt in to private nudges |
| `unsubscribe` | `opt out`, `stop`, `no`, `off` | Opt out |
| `status` | `settings` | Whether you are currently opted in |
| `help` | `?`, `commands` | Longer explanation and links |

After you run `subscribe`, the bot will **DM you** if it detects phrasing that often matches the automated rules (see below). It will not reply in the channel for those checks.

### What gets detected (and what does not)

With **`OPENAI_API_KEY`** set, the bot asks a model to classify each message against all **four** social rules (feigning surprise, well-actually’s, back-seat driving, subtle -isms), using conservative prompts — when unsure, it should not nudge.

Without OpenAI, only **regex heuristics** run, and those cover **feigned surprise** and **well-actually**-shaped phrasing only.

Automated tools can be wrong either way. Serious harassment or discrimination belongs under the [code of conduct](https://www.recurse.com/code-of-conduct) and [reporting](https://www.recurse.com/report), not this bot.

### Cooldown

By default, you get at most **one nudge per hour** per person (`SOCIAL_RULES_NUDGE_COOLDOWN_SEC`), so a busy thread does not spam you.

### Where the bot “sees” messages

The bot registers with **`all_public_streams=True`**, so it can receive messages on **public** streams across the organization (for opted-in users). For **private** streams, add the bot as a member of those streams if you want nudges there too.

This project uses a **custom** `main()` that calls the Zulip client directly; it does **not** use stock `zulip-run-bot`, which only delivers messages to handlers when the bot is @-mentioned or in a 1:1 DM—too narrow for quiet channel scanning.

## Project layout

- `social_rules_bot/bot.py` — `SocialRulesBotHandler` (`usage` / `handle_message`), custom `main()`, `zuliprc` / env config
- `social_rules_bot/rules.py` — Plain-text cleanup, optional OpenAI classification (four rules), regex fallback (two rules)
- `social_rules_bot/storage.py` — Opt-in and cooldown via Zulip bot storage API
