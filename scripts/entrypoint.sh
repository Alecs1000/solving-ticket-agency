#!/bin/sh
# Container start: let git push over HTTPS with GH_TOKEN, then run the app.
set -e
# GH_TOKEN from .env, or the login made with "Connetti GitHub" (kept in data/gh).
if gh auth status --hostname github.com >/dev/null 2>&1; then
  gh auth setup-git --hostname github.com >/dev/null 2>&1 || echo "warning: gh auth setup-git failed"
else
  echo "GitHub not connected yet: use 'Connetti GitHub' in the dashboard (Repo tab) or set GH_TOKEN in .env"
fi
if [ ! -f config/repos.yaml ]; then
  echo "no config/repos.yaml yet: add repos from the dashboard (Repo tab)"
fi
exec uvicorn orchestrator.app:app --host 0.0.0.0 --port 8000
