#!/usr/bin/env bash
# Run every check, list the failures, and exit 1 if there were any.
#
#   scripts/check.sh          everything CI runs
#   scripts/check.sh --fast   lint, format and types only: a few seconds
#
# CI and Claude's Stop hook both run this file, so there is one definition of "the checks pass".
set -u
cd "$(dirname "$0")/.." || exit 1

fast=false
case "${1:-}" in
  "") ;;
  --fast) fast=true ;;
  *) echo "usage: scripts/check.sh [--fast]" >&2; exit 2 ;;
esac

failed=()
check() {
  local name="$1"
  shift
  echo "==> $name"
  "$@" || failed+=("$name")
}

# --locked fails if uv.lock is out of date with pyproject.toml, where a plain sync would quietly
# re-resolve and check different versions. Nothing below means much if this fails, so stop here.
echo "==> dependencies"
uv sync --locked --quiet || { echo "FAILED: dependencies"; exit 1; }

check "lint" uv run --locked ruff check .
check "format" uv run --locked ruff format --check .
check "types" uv run --locked pyright
if ! "$fast"; then
  # Uses the Node inside pyright[nodejs]. Also type-checks the page.
  check "web page" uv run --locked python web/build.py
  # -ra prints the reason for every skip. It is also in pyproject.toml; repeated so it stays.
  check "tests" uv run --locked pytest -ra
fi

if ((${#failed[@]})); then
  printf 'FAILED: %s\n' "${failed[@]}"
  exit 1
fi
if "$fast"; then echo "Fast checks passed. Tests did not run."; else echo "All checks passed."; fi
