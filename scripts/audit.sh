#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

TOOLS_DIR="$REPO_ROOT/.agents/tools"
if [ ! -d "$TOOLS_DIR/node_modules" ]; then
    echo "Audit tools not installed in $TOOLS_DIR. Installing..." >&2
    mkdir -p "$TOOLS_DIR"
    (cd "$TOOLS_DIR" && npm init -y >/dev/null && npm install --no-audit --no-fund playwright @axe-core/playwright lighthouse html-validate && npx playwright install chromium)
fi

PROD_DIR="$(mktemp -d)"
cleanup() {
    rm -rf "$PROD_DIR"
}
trap cleanup EXIT

echo "==> Building production site into temporary directory..."
hugo --destination "$PROD_DIR" --cleanDestinationDir --panicOnWarning

HUGO_OUTPUT_DIR="$PROD_DIR" NODE_PATH="$TOOLS_DIR/node_modules" node "$REPO_ROOT/scripts/audit.mjs"
