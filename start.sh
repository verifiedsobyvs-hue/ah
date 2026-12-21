#!/usr/bin/env bash
# One-command start for macOS and Linux. Run: ./start.sh
set -e
cd "$(dirname "$0")"
command -v uv >/dev/null || { echo "Installing uv (one time)..."; curl -LsSf https://astral.sh/uv/install.sh | sh; export PATH="$HOME/.local/bin:$PATH"; }
if [ ! -f backend/src/alpha_harness/web/index.html ]; then
  command -v pnpm >/dev/null || { echo "Built screen missing and pnpm not installed."; exit 1; }
  (cd frontend && pnpm install && pnpm exec vite build)
fi
echo "Alpha Harness opens at http://127.0.0.1:8000 (Ctrl+C to stop)"
cd backend && exec uv run alpha-harness
