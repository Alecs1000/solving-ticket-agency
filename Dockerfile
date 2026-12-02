# SolvingTicketAgency: orchestrator + Claude Code CLI + git + GitHub CLI in one image.
# GH_CONFIG_DIR in the data volume: "Connetti GitHub" in the dashboard survives restarts.
FROM python:3.12-slim

ARG NODE_MAJOR=22
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    DISABLE_AUTOUPDATER=1 GIT_TERMINAL_PROMPT=0 \
    GH_CONFIG_DIR=/app/data/gh

# git, GitHub CLI, Node.js (for Claude Code)
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl gnupg git \
 && install -d -m 0755 /etc/apt/keyrings \
 && curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg -o /etc/apt/keyrings/githubcli.gpg \
 && echo "deb [signed-by=/etc/apt/keyrings/githubcli.gpg] https://cli.github.com/packages stable main" > /etc/apt/sources.list.d/github-cli.list \
 && curl -fsSL https://deb.nodesource.com/setup_${NODE_MAJOR}.x | bash - \
 && apt-get install -y --no-install-recommends gh nodejs \
 && npm install -g @anthropic-ai/claude-code \
 && apt-get purge -y gnupg && apt-get autoremove -y && rm -rf /var/lib/apt/lists/* /root/.npm

RUN useradd --create-home --uid 1000 agent
WORKDIR /app
COPY pyproject.toml README.md ./
COPY orchestrator orchestrator
COPY agents agents
COPY collectors collectors
COPY deploy deploy
RUN pip install .
COPY fixtures fixtures
COPY config/repos.example.yaml config/repos.example.yaml
COPY scripts scripts
RUN mkdir -p data config && chown -R agent:agent /app

USER agent
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD curl -fsS http://127.0.0.1:8000/health || exit 1
ENTRYPOINT ["sh", "scripts/entrypoint.sh"]
