#!/usr/bin/env bash
# check_secrets.sh — refuse to commit/ship real env files or API keys.
#
# Usage:
#   scripts/check_secrets.sh --staged   # pre-commit: check the staged changes
#   scripts/check_secrets.sh --tracked  # CI: check every tracked file
#
# Enable the pre-commit hook once per clone:
#   git config core.hooksPath .githooks

set -euo pipefail

mode="${1:---staged}"
fail=0

if [ "$mode" = "--staged" ]; then
  files=$(git diff --cached --name-only --diff-filter=ACMR)
else
  files=$(git ls-files)
fi

# 1. Real env files must never be tracked; only *.example templates are allowed.
for f in $files; do
  base=$(basename "$f")
  case "$base" in
    *.example) ;;
    .env|.env.*)
      echo "ERROR: $f is an env file and must not be committed (use $base.example)." >&2
      fail=1 ;;
  esac
done

# 2. No non-empty API keys / tokens / passwords assigned in tracked content.
# Matches literal values only (quoted string, or a bare token up to end of line),
# so code like `KEY = os.environ.get(...)` is not flagged.
pattern='^[[:space:]]*(export[[:space:]]+)?[A-Za-z0-9_]*(API_KEY|TOKEN|SECRET|PASSWORD)[A-Za-z0-9_]*[[:space:]]*[:=][[:space:]]*(["'\''][^"'\''[:space:]]{8,}["'\'']|[A-Za-z0-9_./+=-]{8,}[[:space:]]*(#.*)?$)'
if [ "$mode" = "--staged" ]; then
  hits=$(git diff --cached -U0 --diff-filter=ACMR | grep -E '^\+' | grep -vE '^\+\+\+' | sed 's/^+//' | grep -E "$pattern" || true)
else
  hits=$(git grep -nE "$pattern" -- . ':!*.example' ':!scripts/check_secrets.sh' || true)
fi
if [ -n "$hits" ]; then
  echo "ERROR: possible secret values found (values not shown):" >&2
  echo "$hits" | sed -E 's/=.*/=<redacted>/' >&2
  fail=1
fi

if [ "$fail" -ne 0 ]; then
  echo "Commit/build blocked. Move secrets into an untracked .env.* file." >&2
  exit 1
fi
