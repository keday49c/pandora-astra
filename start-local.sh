#!/usr/bin/env bash
# Teste local (Linux/macOS). No Windows use infrastructure/windows/Start-Pandora.ps1
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv
  .venv/bin/pip install -r requirements.txt
fi
export PANDORA_HOST="${PANDORA_HOST:-127.0.0.1}"
export PANDORA_PORT="${PANDORA_PORT:-8123}"
echo "Pandora Astra em http://${PANDORA_HOST}:${PANDORA_PORT}"
exec .venv/bin/python -m uvicorn app.main:app --host "$PANDORA_HOST" --port "$PANDORA_PORT"
