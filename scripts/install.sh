#!/bin/sh
# SolvingTicketAgency installer for macOS / Linux.  Run:  sh scripts/install.sh
set -e
cd "$(dirname "$0")/.."
echo "== SolvingTicketAgency setup =="

command -v docker >/dev/null 2>&1 || { echo "Install Docker first: https://docs.docker.com/get-docker/"; exit 1; }
docker info >/dev/null 2>&1 || { echo "Docker is installed but not running. Start it and run this again."; exit 1; }

if [ ! -f .env ]; then
  cp .env.example .env
  token=$(LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c 32)
  sed -i.bak "s/^DASHBOARD_TOKEN=.*/DASHBOARD_TOKEN=$token/" .env && rm -f .env.bak
  echo "Created .env (dashboard password generated)."
fi
[ -f config/repos.yaml ] || { cp config/repos.example.yaml config/repos.yaml; echo "Created config/repos.yaml: list your GitHub repos there."; }
mkdir -p data

grep -Eq '^(CLAUDE_CODE_OAUTH_TOKEN|ANTHROPIC_API_KEY)=.+' .env || \
  echo "Claude login missing: run 'claude setup-token' and put the token in .env as CLAUDE_CODE_OAUTH_TOKEN=..."
grep -Eq '^GH_TOKEN=.+' .env || echo "GH_TOKEN missing in .env: needed to push branches and open pull requests."

docker compose up -d --build
port=${PORT:-8000}
echo
echo "Running. Dashboard: http://127.0.0.1:$port/dashboard"
echo "Password (DASHBOARD_TOKEN): $(sed -n 's/^DASHBOARD_TOKEN=//p' .env)"
