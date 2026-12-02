"""Telegram setup check.
Without TG_CHAT_ID: prints the chat ids that wrote to the bot (send /start to it first).
With TG_CHAT_ID: sends one test line per agent, plus one message with sample buttons.
Run:  python scripts/tg_smoke.py"""
import sys
from pathlib import Path

from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
load_dotenv(override=True)

from orchestrator.config import Settings  # noqa: E402
from orchestrator.telegram import AGENTS, TelegramMessenger  # noqa: E402

s = Settings.from_env()
if not s.tg_bot_token:
    sys.exit("Set TG_BOT_TOKEN in .env (from @BotFather)")
tg = TelegramMessenger(s.tg_bot_token, s.tg_chat_id)
me = tg.call("getMe")
print(f"Bot: @{me['username']}")

if not s.tg_chat_id:
    tg.call("deleteWebhook")
    seen = {}
    for u in tg.call("getUpdates", timeout=0) or []:
        msg = u.get("message") or {}
        chat, sender = msg.get("chat") or {}, msg.get("from") or {}
        if chat.get("type") == "private":
            seen[chat["id"]] = sender.get("username") or sender.get("first_name") or "?"
    if not seen:
        sys.exit(f"No messages yet. Open https://t.me/{me['username']}, send /start, then run this again.")
    for cid, who in seen.items():
        print(f"TG_CHAT_ID={cid}   ({who})")
    sys.exit(0)

for agent in AGENTS:
    tg.send(agent, f"Smoke test: {agent} can talk.")
tg.send("dispatcher", "Buttons test (tapping does nothing until the app is running).",
        [("✅ OK", "STATUS"), ("⏭ SKIP", "STATUS")])
print(f"Sent {len(AGENTS) + 1} messages to chat {s.tg_chat_id}.")
