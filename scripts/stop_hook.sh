#!/usr/bin/env bash
# Claude Code runs this when Claude finishes a turn (see .claude/settings.json).
#
# A failed check goes back to Claude once. If it still fails after that, the person is told and
# Claude stops: one repair attempt, then a clear message (rule 9 in CLAUDE.md).
set -u
input=$(cat)

# CLAUDE_PROJECT_DIR stays at the folder the session started in, even after Claude moves into a
# worktree. `cwd` follows Claude, so it names the copy of the code that was actually changed.
cwd=$(jq -r '.cwd // empty' <<<"$input") || exit 1
root=$(git -C "${cwd:-.}" rev-parse --show-toplevel 2>/dev/null) || exit 0

# Only this repository and its worktrees. Claude may have moved to some other project, and its
# scripts are not ours to run. A worktree from before this file existed has nothing to run.
shared_git_dir() { git -C "$1" rev-parse --path-format=absolute --git-common-dir; }
[[ "$(shared_git_dir "$root")" == "$(shared_git_dir "$(dirname "$0")")" ]] || exit 0
[[ -x "$root/scripts/check.sh" ]] || exit 0

output=$("$root/scripts/check.sh" --fast 2>&1) && exit 0

# True when Claude is only still working because a Stop hook sent it back.
if [[ "$(jq -r '.stop_hook_active // false' <<<"$input")" == true ]]; then
  failures=$(grep '^FAILED: ' <<<"$output" | sed 's/^FAILED: //' | paste -sd, -)
  jq -n --arg failures "${failures:-unknown}" \
    '{systemMessage: "Checks still fail after one repair attempt: \($failures). Run scripts/check.sh --fast to see why."}'
  exit 0
fi

# Exit code 2 keeps Claude working, with stderr as the reason.
{
  echo "scripts/check.sh --fast failed. Fix what your changes broke, once. If you did not cause a"
  echo "failure, leave it alone and tell the user about it."
  echo
  tail -n 80 <<<"$output"
} >&2
exit 2
