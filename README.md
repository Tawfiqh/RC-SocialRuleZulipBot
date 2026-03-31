# RC Social Rules Zulip Bot

A small [Zulip](https://zulip.com/) bot that lets people **opt in** to receive **private, low-key nudges** when something they post might bump against [Recurse Center’s social rules](https://www.recurse.com/social-rules) (for example **no feigning surprise** and **no well-actually’s**). Nudges are never posted in-channel.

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

4. **Configure credentials**. Copy the example env file and edit it:

   ```bash
   cp config.example.env .env
   ```

   Set:

   | Variable | Description |
   |----------|-------------|
   | `ZULIP_EMAIL` | The bot’s email (from the bot’s Zulip settings) |
   | `ZULIP_API_KEY` | The bot’s API key |
   | `ZULIP_SITE` | Your Zulip server URL, e.g. `https://your-org.zulipchat.com` |

   Optional:

   | Variable | Description |
   |----------|-------------|
   | `SOCIAL_RULES_STATE_PATH` | Where to store opt-ins and nudge cooldowns (default: `opted_in_users.json` in the project root) |
   | `SOCIAL_RULES_NUDGE_COOLDOWN_SEC` | Minimum seconds between nudges to the same user (default: `3600`) |

   The app loads `.env` from the project root automatically (via `python-dotenv`).

## Run the bot

From the project root, with the virtual environment activated:

```bash
python3 -m social_rules_bot
```

Leave this process running (for example under `systemd`, a process manager, or a hosting platform). If you restart the bot, opt-in state is preserved as long as the state file path is unchanged.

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

The bot uses **simple pattern matching**, not full natural-language understanding. It is meant to flag *common* “feigned surprise” and “well-actually” shapes of phrasing. It does **not** try to detect **back-seat driving** (needs thread/participation context) or **subtle -isms** (too easy to get wrong). Serious issues belong under your community’s [code of conduct](https://www.recurse.com/code-of-conduct) and reporting process, not this bot.

### Cooldown

By default, you get at most **one nudge per hour** per person (`SOCIAL_RULES_NUDGE_COOLDOWN_SEC`), so a busy thread does not spam you.

### Where the bot “sees” messages

The bot registers with **`all_public_streams=True`**, so it can receive messages on **public** streams across the organization (for opted-in users). For **private** streams, add the bot as a member of those streams if you want nudges there too.

## Project layout

- `social_rules_bot/bot.py` — Zulip client, commands, DM nudges
- `social_rules_bot/rules.py` — Text cleanup and rule heuristics
- `social_rules_bot/storage.py` — JSON state (opted-in user IDs, last nudge time)
