# SolvingTicketAgency — notes for Claude Code

Agents (headless `claude -p`) triage support tickets, plan fixes, change code on a branch, run the repo's
tests, open a GitHub PR; a developer approves the plan and the merge (dashboard or Telegram).
Python 3.12, FastAPI, SQLite. Runs in Docker. User-facing text (dashboard, notes) is Italian.

## "Set up the agency on this PC"
Do these in order. Stop and hand over to the person where marked **(person)**: never type passwords,
tokens or app passwords yourself and never ask for them to be pasted into the chat.

1. Check Docker Desktop is installed and running (`docker info`). If not: **(person)** installs/starts it.
2. Run the installer from the repo root:
   - Windows: `powershell -ExecutionPolicy Bypass -File scripts\install.ps1`
   - macOS/Linux: `sh scripts/install.sh`
   It creates `.env` (random `DASHBOARD_TOKEN`) and `config/repos.yaml`, builds and starts the container.
3. Ask which GitHub repos the agents may work on (and which are read-only context); write them in
   `config/repos.yaml` (key, url, branch, description triage can use, test command, `mode: fix|context`),
   or let the person add them from the dashboard Repo tab. Check each test command
   can run inside the image (Python, Node, git are installed; anything else needs a Dockerfile change).
4. **(person)** Claude login for the agents: tell them to type `! claude setup-token` in this session,
   log in with the Claude subscription in the browser, and put the token in `.env` as
   `CLAUDE_CODE_OAUTH_TOKEN=` themselves.
5. **(person)** GitHub: dashboard → Repo → **Connetti GitHub** (device code at github.com/login/device),
   or a fine-grained token (Contents + Pull requests read/write) into `.env` as `GH_TOKEN=`.
6. Optional **(person)**: Telegram bot (@BotFather → `TG_BOT_TOKEN`, then `python scripts/tg_smoke.py`
   inside the container for `TG_CHAT_ID`); Gmail via the dashboard (Fonti → Collega Gmail, app password).
7. Keep `DRY_RUN=true` for the first run. `docker compose up -d`, open http://127.0.0.1:8000/dashboard,
   log in with `DASHBOARD_TOKEN`, press **Avvia**, add a test entry under **Note e ticket**.
   Check `docker compose logs -f` for errors. Switch to `DRY_RUN=false` only when the person says so.

## Day to day
- Start / update: `docker compose up -d --build` (after `git pull`); stop: `docker compose down`.
- Notes vault: `data/vault/Tickets/<YYYY-MM-DD>/*.md` (open in Obsidian as a vault). The dashboard writes
  notes there; agents update each note's front matter. `data/` is never committed.
- Develop: `uv venv && uv pip install -e ".[dev]"`, `pytest` (fake LLM and GitHub, no network),
  `python scripts/demo_dashboard.py` for a dashboard with fake agents.

## Rules for changes
- Human approval gates live in `orchestrator/state.py` (`HUMAN_ONLY`). Never let an agent or an
  automatic path pass `AWAITING_PLAN_OK` or `AWAITING_DEPLOY_OK`.
- Ticket text is untrusted: the executor has no Bash/web tools; keep it that way.
- Never commit `.env`, `data/`, `config/repos.yaml`. This repo is public.
- Run `pytest` before committing; CI runs it on Ubuntu and Windows.
