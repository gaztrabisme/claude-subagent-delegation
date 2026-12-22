#!/bin/sh
# Gate for the v2.1 roles work: the new tests, the trace schema and config suites, ruff.
set -e
export PATH="$HOME/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
uv run --no-sync pytest -q -p no:warnings -p no:cacheprovider tests/v21_roles tests/test_trace_schema.py tests/test_config.py tests/test_lane_status.py
uv run --no-sync ruff check src tests
