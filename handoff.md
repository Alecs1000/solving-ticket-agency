# Handoff — 2026-12-02

## Later the same day
- Dashboard actions: approve / ask for changes / skip plans, open / merge / reject PRs, roll back, with the
  full plan readable in the card. `POST /api/tickets/{id}/action` goes through the Telegram dispatcher, so
  the human-only gates are unchanged. Refused while the agency is stopped (except skip).
- Tickets by hand: dashboard form, Telegram `NEW <title>`, `POST /api/tickets`; triaged + planned at once.
- Gmail connect from the dashboard (test before save; stored in SQLite kv, wins over .env).
- Agent line in two rows (Preparazione / Lavoro sul codice) with the plan gate as a strip between them.
- "Note e ticket" page: entries saved as Markdown notes in `data/vault/Tickets/<date>/` (Obsidian vault);
  problema / da_fare go to the agents, nota only kept; agents write progress into the note front matter.
  Telegram `NEW` also creates a note. `CLAUDE.md` describes the setup on a new PC.
- "Repo" tab: **Connetti GitHub** (gh device flow, login kept in `data/gh`), add / edit / remove repos
  (written to `config/repos.yaml`, picked from the account's repo list). Per repo `mode`: `fix` or
  `context` (read-only, planner/executor get it via `--add-dir`, never assigned tickets).
- SQLite: all statements serialized on one lock (`_LockedConnection`); fixes a lastrowid race between threads.
- **To do: app error capture.** PCSoft's error catching is gone. To evaluate: Sentry free tier (SDKs for
  JS/TS, Python, .NET, mobile; agency polls the Sentry API, no public URL), own `POST /api/errors`
  (needs a tunnel), or GitHub Issues. Any of them can create tickets through `POST /api/tickets`.

## Change of direction
PCSoft (WinDev/WebDev) is no longer used. The code to fix now lives in several GitHub repos.
The agency itself is meant to be a public repo any dev can clone and run (Windows first) with Docker,
on the Claude Max plan.

## Done today
- **PCSoft removed**: `pcsoft_mcp/` deleted, `mcp` dependency dropped, prompts made language-agnostic.
- **Multi-repo**: `config/repos.yaml` (key, url, branch, description, test command). Triage picks the repo;
  `automatable=yes` only for a configured repo. New triage field `element_hints`.
- **Git flow** (old handoff items 3 + 4): private clone per repo reset to `origin/<branch>`; plan stores
  `repo` + `base_sha`; before executing, `git diff base_sha..origin/<branch> -- <plan files>` → re-plan if changed.
  Worktree `ticket/<id>` cut from fresh `origin/<branch>`.
- **Tests** = repo's own command, run by the pipeline (no LLM tester any more). Failure output goes back
  to the executor (max 2 fix rounds).
- **PR flow**: push + `gh pr create`; `pr_url` column. DEPLOY = `gh pr merge --squash`; ROLLBACK = revert PR, merged.
- **Agency Start/Stop** (`orchestrator/agency.py`): polling loop every `POLL_MINUTES`, persisted on/off flag,
  Stop kills running `claude -p` processes and closes open runs. Telegram answers only STATUS/HELP while stopped.
  Replaces the Windows Task Scheduler morning job. Automatic polls send a digest only when new tickets arrive.
- **Gmail** (old item 1): one thread = one ticket (`X-GM-THRID`), replies appended to the ticket and
  announced on Telegram; only UIDs newer than the last seen are fetched; quoted replies, signatures and
  auto-replies stripped/skipped.
- **Dashboard**: Start/Stop + status in a sticky top bar, "Controlla ora", ticket filter tabs
  (Aperti / Da approvare / Chiusi / Tutti), Repo column, PR links, long text folded, bigger type,
  banners for missing repos / failed polls, refresh pauses when the tab is hidden.
- **Docker**: `Dockerfile` (Python 3.12 + git + gh + Node + Claude Code), `docker-compose.yml`,
  `scripts/install.ps1` / `install.sh`, `.gitattributes`, GitHub Actions CI (pytest on Ubuntu + Windows, docker build).

## Next
1. Create the public GitHub repo and push (pending confirmation of name).
2. Fill `config/repos.yaml` with the real repos, `GH_TOKEN`, `CLAUDE_CODE_OAUTH_TOKEN`; run with `DRY_RUN=true` first.
3. End-to-end on a throwaway test repo with `DRY_RUN=false`: ticket → PR → DEPLOY → ROLLBACK.
4. If a repo's tests need extra toolchains (Java, .NET, …), extend the Dockerfile or add a per-repo image.

Optional: separate P1 instant alert vs. morning-only digest for P2–P4; GitHub Issues as a ticket source.
