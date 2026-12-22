"""S0 step 3b review (omlx run-f0b58553840e): the prompt leaked the detected suite.

Class rule: the worker is told exactly the check the engine runs, never the raw detected
command. `build_prompt` takes a keyword `check: str | None` (the `task_check` result);
`info["test_cmd"]` is not shown unless it IS that check. Every `build_prompt` call in
loop.py passes `check=`.
"""
from __future__ import annotations

import ast
from pathlib import Path

from subagent.loop import loop

DETECTED = "uv run pytest -q"
INFO = {"test_cmd": DETECTED, "test_globs": ["tests/**"]}


def test_no_check_never_shows_the_detected_suite():
    prompt = loop.build_prompt("plan", None, INFO, [], check=None)
    assert DETECTED not in prompt


def test_given_check_is_shown_and_detected_is_not():
    prompt = loop.build_prompt("plan", None, INFO, [], check="pytest -q tests/test_a.py")
    assert "pytest -q tests/test_a.py" in prompt
    assert DETECTED not in prompt


def test_parallel_task_without_own_check_does_not_fall_back_to_detected():
    par = {"name": "t1", "files": ["a.py"], "others": [], "test_cmd": None}
    prompt = loop.build_prompt("plan", None, INFO, [], par, check=None)
    assert DETECTED not in prompt


def test_check_equal_to_detected_is_shown():
    prompt = loop.build_prompt("plan", None, INFO, [], check=DETECTED)
    assert DETECTED in prompt


def test_every_call_site_passes_check():
    tree = ast.parse(Path(loop.__file__).read_text())
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and getattr(n.func, "id", None) == "build_prompt"]
    assert calls
    assert all(any(k.arg == "check" for k in c.keywords) for c in calls)
