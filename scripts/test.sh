#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

PROD_DIR="$(mktemp -d)"
DRAFT_DIR="$(mktemp -d)"
cleanup() {
    rm -rf "$PROD_DIR" "$DRAFT_DIR"
}
trap cleanup EXIT

echo "==> Hugo version: $(hugo version)"

echo "==> 1/3 Strict production build..."
hugo \
    --destination "$PROD_DIR" \
    --cleanDestinationDir \
    --panicOnWarning \
    --printPathWarnings \
    --printI18nWarnings \
    --printUnusedTemplates

echo "==> 2/3 Strict draft build..."
hugo \
    -D \
    --destination "$DRAFT_DIR" \
    --cleanDestinationDir \
    --panicOnWarning \
    --printPathWarnings \
    --printI18nWarnings \
    --printUnusedTemplates

echo "==> 3/3 Running static site verification tests..."
HUGO_OUTPUT_DIR="$PROD_DIR" python3 -m unittest discover -s tests -v

echo "==> All builds and tests passed."
