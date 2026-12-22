"""S0 step 3b: cut the whole-suite verification default (END-STATE section 9, S0 Cuts; G8).

Contract:
- `subagent.loop.detect.task_check(cfg, verification, detected_cmd)` returns the command
  that decides pass/fail for a `subagent run` round:
    1. the task's own `verification` when given (always wins);
    2. else `cfg.test_cmd` when the owner configured one explicitly in [loop];
    3. else the detected whole-suite command ONLY when `cfg.whole_suite` is True;
    4. else None (no check: the round must not report a pass).
- `[loop] whole_suite` is a bool config key, default False.
- `subagent run` accepts `--verification CMD`.
"""
from __future__ import annotations

from dataclasses import replace

from subagent import config
from subagent.cli import _parser
from subagent.loop.detect import task_check


def _cfg(**kw):
    return replace(config.LoopSettings(), **kw)


def test_task_verification_always_wins():
    cfg = _cfg(test_cmd="make test", whole_suite=True)
    assert task_check(cfg, "pytest -q tests/test_a.py", "pytest -q") == "pytest -q tests/test_a.py"


def test_explicit_config_command_beats_detection():
    assert task_check(_cfg(test_cmd="make check"), None, "pytest -q") == "make check"


def test_detected_whole_suite_is_not_the_default():
    """G8: a detected project suite must not silently decide a task."""
    assert task_check(_cfg(), None, "uv run pytest -q") is None


def test_detected_whole_suite_only_when_opted_in():
    assert task_check(_cfg(whole_suite=True), None, "uv run pytest -q") == "uv run pytest -q"


def test_whole_suite_defaults_false():
    assert config.LoopSettings().whole_suite is False


def test_whole_suite_is_read_from_the_loop_table(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text("[loop]\nwhole_suite = true\n")
    assert config.load_paths([p]).loop.whole_suite is True


def test_run_accepts_a_task_verification():
    args = _parser().parse_args(["run", "--plan", "p.md", "--verification", "pytest -q t.py"])
    assert args.verification == "pytest -q t.py"
