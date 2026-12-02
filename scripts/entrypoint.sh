#!/bin/sh
# Container start: let git push over HTTPS with GH_TOKEN, then run the app.
set -e
if [ -n "$GH_TOKEN" ]; then
  gh auth setup-git >/dev/null 2>&1 || echo "warning: gh auth setup-git failed (check GH_TOKEN)"
fi
if [ ! -f config/repos.yaml ]; then
  echo "warning: config/repos.yaml missing; copy config/repos.example.yaml and list your repos"
fi
exec uvicorn orchestrator.app:app --host 0.0.0.0 --port 8000
