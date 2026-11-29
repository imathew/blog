#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

HOST="${HUGO_LAN_HOST:-10.0.0.11}"
PORT="${HUGO_LAN_PORT:-1313}"

exec hugo server \
    --bind 0.0.0.0 \
    --port "$PORT" \
    --baseURL "http://${HOST}" \
    --buildDrafts \
    --buildFuture \
    --disableFastRender \
    --printPathWarnings \
    --printI18nWarnings
