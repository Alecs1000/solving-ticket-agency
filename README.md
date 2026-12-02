# SolvingTicketAgency

Claude agents that work your support tickets end to end:

1. **Intake** reads tickets (Gmail, Obsidian notes, or a JSON file).
2. **Triage** picks the repo, category and priority, and sends you a digest on Telegram.
3. **Planner** reads a fresh clone of the repo and writes a fix plan. → **you approve** (`OK n`)
4. **Executor** changes the code on branch `ticket/<n>`; the repo's own tests run; a **pull request** is opened.
5. **DEPLOY** merges the PR (your repo's CI/CD does the release). → **you approve** (`DEPLOY n`)

No agent can pass the two approval gates: they are enforced in code (`orchestrator/state.py`).
Claude runs headless (`claude -p`) on your **Claude subscription** (Max plan recommended), or on an API key.

A web dashboard shows what every agent is doing and has a **Start / Stop** button for the whole agency.

## Install (Windows)

Easiest: open Claude Code in an empty folder and ask it to clone this repo and set it up. `CLAUDE.md`
tells it the steps and which ones (logins, tokens) to leave to you.

You need: [Docker Desktop](https://www.docker.com/products/docker-desktop/) and [Git](https://git-scm.com/download/win).

```powershell
git clone https://github.com/Alecs1000/solving-ticket-agency.git
cd solving-ticket-agency
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

The installer creates `.env` (with a random dashboard password) and `config\repos.yaml`, builds the
container and opens http://127.0.0.1:8000/dashboard. Then fill in the three things below and run
`docker compose up -d` again.

macOS / Linux: `sh scripts/install.sh`.

### 1. Claude login (subscription)
On any PC with [Claude Code](https://claude.com/claude-code) installed and logged in to your Max plan:
```
claude setup-token
```
Paste the token into `.env` as `CLAUDE_CODE_OAUTH_TOKEN=...` (`LLM_BACKEND=cli`).
Pay-per-token instead: set `LLM_BACKEND=api` and `ANTHROPIC_API_KEY`.

### 2. GitHub access
Easiest: dashboard → **Repo** → **Connetti GitHub**. It shows a one-time code; enter it at
github.com/login/device. The login is kept in `data/gh` (survives restarts).

Or, to limit access to some repos: a [fine-grained token](https://github.com/settings/personal-access-tokens/new)
with **Contents** and **Pull requests: Read and write**, in `.env` as `GH_TOKEN=...` (wins over the dashboard login).

### 3. Your repos
Add them from the dashboard (**Repo** → **Aggiungi repo**, pick from your GitHub account), or by hand in
`config/repos.yaml`. Each repo is either **Da correggere** (`mode: fix`: agents plan, change code, open PRs)
or **Solo contesto** (`mode: context`: read-only, the planner reads it, e.g. API docs or a shared library):
```yaml
repos:
  portale:
    url: https://github.com/your-org/portale.git
    branch: main
    description: "Customer web portal: invoices, orders, login"   # triage reads this
    test: "python -m pytest -q"                                     # run after every change
    mode: fix                                                       # or: context
```
The test command runs inside the container. The image has Python, Node.js and git; if a repo needs
other tools (Java, .NET, ...), add them to the `Dockerfile`.

Keep `DRY_RUN=true` for a first try: agents plan and write code in a throwaway copy, nothing is pushed.
Set `DRY_RUN=false` when you want real branches, PRs and merges.

## Use it

- **Dashboard** http://127.0.0.1:8000/dashboard: **Avvia** starts the agency (sources checked every
  `POLL_MINUTES`), **Ferma** stops it and kills any running Claude job. The on/off state survives restarts.
  **Controlla ora** checks the sources once.
- **Approve from the dashboard**: each plan card has *Leggi il piano completo*, **Approva ed esegui**,
  **Chiedi modifiche** (write what to change; the planner rewrites the plan) and **Salta**. Finished work has
  **Apri la PR**, **Unisci la PR** and **Respingi**; merged tickets have **Annulla il rilascio**. Merge, skip and
  rollback ask for a second click. Telegram stays in sync.
- **Note e ticket** (second tab of the dashboard): write a *Problema*, a *Da fare* or a plain *Nota*.
  Each entry is a Markdown note in `data/vault/Tickets/<date>/`, so the folder opens in Obsidian as a
  day-by-day log. Problems and to-dos go to the agents at once; plain notes stay in the vault until you
  press *Manda agli agenti*. The agents write their progress (ticket, status, priority, plan, PR) into
  each note's front matter; your text is never changed.
- **Add a ticket by hand**: **＋ Nuovo ticket** in the dashboard, `NEW <title>` (description on the next lines)
  on Telegram, or from any program:
  `curl -X POST http://127.0.0.1:8000/api/tickets -H "X-Dashboard-Token: …" -H "Content-Type: application/json" -d '{"title":"…","body":"…","repo":"portale"}'`.
  It is triaged and planned right away, without waiting for the next poll.
- **Telegram** (optional, free): plans arrive with ✅ OK / ⏭ SKIP buttons, finished work with 🚀 DEPLOY.
  Commands: `OK n` · `EDIT n: note` · `SKIP n` · `DEPLOY n` · `REJECT n: reason` · `ROLLBACK n` · `STATUS`.
  While the agency is stopped, only `STATUS` and `HELP` are answered.

### Telegram setup
1. In Telegram, open @BotFather → `/newbot`. Put the token in `.env` as `TG_BOT_TOKEN`, set `MESSENGER=telegram`.
2. Open your bot and send `/start`.
3. `docker compose exec agency python scripts/tg_smoke.py` prints `TG_CHAT_ID=…`. Put it in `.env`.
4. `docker compose up -d`. Messages from anyone else are ignored.

Only one process can poll a bot token at a time (a second one gets `409 Conflict`): run one agency per bot.

### Ticket sources
- **Gmail** (IMAP, read-only): easiest from the dashboard, **Fonti dei ticket → Collega Gmail** (address, app
  password, Gmail search; *Prova* checks the login before saving). The app password is then kept in
  `data/agency.db` (git-ignored). Or set `GMAIL_USER`, `GMAIL_APP_PASSWORD` (app password, needs 2-step verification),
  `GMAIL_QUERY` (Gmail search syntax). One Gmail thread = one ticket: replies attach to it. Quoted text,
  signatures and auto-replies are removed before any LLM sees the mail.
- **Obsidian**: one note per ticket; mount the vault in `docker-compose.yml`, set `OBSIDIAN_VAULT=/vault`.
- **Sample tickets**: `FIXTURE_TICKETS=fixtures/tickets.json`. Empty it once a real source is on.

## How the code changes stay safe
- Each repo gets a private clone in `data/repos/`, reset to `origin/<branch>` before every plan. Nobody's
  working copy is touched; only pushed work is visible.
- The plan records the commit it was made on. If the planned files change on GitHub before you approve,
  the agent re-plans instead of overwriting the other change.
- The executor can read and edit files only: no shell, no web (ticket text is untrusted input).
  Tests are run by the orchestrator with the command from `repos.yaml`.
- `ROLLBACK n` opens and merges a revert PR.

## Security notes
- `.env` holds the Claude token, `GH_TOKEN` and the bot token. It is git-ignored; never commit it.
- Scope `GH_TOKEN` to the listed repos only. Protect `main` in those repos if you want CI to pass before a merge.
- The dashboard listens on `127.0.0.1` only. To open it to your LAN, change the port line in
  `docker-compose.yml`, and keep `DASHBOARD_TOKEN` long and random.
- Repo tests run code the agent wrote. They run inside the container, with access to the mounted
  `data/` and `config/` folders and the environment in `.env`.

## Develop without Docker
```bash
uv venv && uv pip install -e ".[dev]"
cp .env.example .env && cp config/repos.example.yaml config/repos.yaml
pytest                                  # fake LLM, fake GitHub, no network
python scripts/demo_dashboard.py        # http://127.0.0.1:8000/dashboard  password: demo
uvicorn orchestrator.app:app --port 8000
```
Needs `git`, [`gh`](https://cli.github.com/) and `claude` on the PATH.

## Layout
| Path | What |
|---|---|
| `orchestrator/state.py` | SQLite state machine, approval gates, agent runs, audit log |
| `orchestrator/agency.py` | Start / Stop, polling loop |
| `orchestrator/pipeline.py` | Calls the agents in order, opens PRs, merges |
| `orchestrator/repos.py` | `repos.yaml`, clones, conflict check |
| `orchestrator/telegram.py`, `dispatcher.py`, `reply_parser.py` | Telegram bot and commands |
| `orchestrator/main.py`, `static/dashboard.html` | Dashboard and its API |
| `agents/` | Triage, planner, executor prompts; `llm.py` runs `claude -p` or the API |
| `agents/workspace.py` | Worktree per ticket, push, `gh pr create` |
| `deploy/github.py` | Merge and revert |
| `collectors/` | Ticket sources |

License: MIT.
