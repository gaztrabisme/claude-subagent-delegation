#!/bin/sh
# pre-commit: no lint error on any branch; no failing staged test on main.
# Added 2026-12-20 after a failed check was committed three times (ruff twice, a red test
# once) because the check's exit status was lost in a pipe or a separate line.
# Step branches may commit locked red tests (tests first), so tests run on main only.
# Install: cp scripts/pre_commit_check.sh .git/hooks/pre-commit && chmod +x .git/hooks/pre-commit
# Bypass for an emergency: git commit --no-verify (say why in the message).
set -eu
staged=$(git diff --cached --name-only --diff-filter=ACMR -- '*.py')
[ -n "$staged" ] || exit 0
# shellcheck disable=SC2086
uv run ruff check $staged || { echo "pre-commit: ruff failed" >&2; exit 1; }
branch=$(git rev-parse --abbrev-ref HEAD)
[ "$branch" = "main" ] || exit 0
tests=$(printf '%s\n' $staged | grep -E '^tests/.*test_[^/]*\.py$' || true)
[ -n "$tests" ] || exit 0
# Git exports GIT_DIR/GIT_INDEX_FILE to hooks; tests that make their own repos must not see them.
unset GIT_DIR GIT_INDEX_FILE GIT_WORK_TREE GIT_PREFIX GIT_OBJECT_DIRECTORY
# shellcheck disable=SC2086
uv run pytest -q -p no:cacheprovider $tests >/dev/null 2>&1 || {
  echo "pre-commit: staged tests fail on main: $tests" >&2
  exit 1
}
