"""Gmail intake check: lists the mails GMAIL_QUERY would turn into tickets.
Read-only: nothing is marked read, stored or sent to Telegram.
Run:  python scripts/gmail_smoke.py ["other gmail query"]"""
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
load_dotenv(override=True)

from collectors.gmail import GmailSource  # noqa: E402

user, pw = os.environ.get("GMAIL_USER"), os.environ.get("GMAIL_APP_PASSWORD")
if not user or not pw:
    sys.exit("Set GMAIL_USER and GMAIL_APP_PASSWORD in .env (https://myaccount.google.com/apppasswords)")
query = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("GMAIL_QUERY", "label:ticket newer_than:7d")

tickets = GmailSource(user, pw, query, limit=20).fetch()
print(f"{user}  query: {query}  ->  {len(tickets)} mail")
for t in tickets:
    sender = t.body.splitlines()[0].removeprefix("Da: ")
    print(f"- [{t.ext_id}] {t.title[:70]}  ({sender})")
