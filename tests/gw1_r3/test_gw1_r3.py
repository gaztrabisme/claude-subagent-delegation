"""GW-1 r3: whole path lists, unknown MultiEdit keys, relative workspace (see SPEC.md)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from subagent.guard.classify import ALLOW, DENY, ESCALATE, classify

RANK = {ALLOW: 0, ESCALATE: 1, DENY: 2}


class Ws:
    def __init__(self, tmp_path: Path):
        self.parent = (tmp_path / "base").resolve()
        self.real = self.parent / "ws"
        for rel in ("src", "tests", ".git/refs/subagent"):
            (self.real / rel).mkdir(parents=True)
        self.test = self.real / "tests" / "test_locked.py"
        self.test.write_text("def test_t(): pass\n")
        self.ok = self.real / "src" / "ok.py"
        self.ok.write_text("x = 1\n")
        self.ctx = {"protected": [str(self.test)]}

    def single(self, path: str) -> int:
        return RANK[classify("Write", {"file_path": path, "content": "x"}, self.real,
                             context=self.ctx).action]

    def multi(self, payload: dict):
        return classify("MultiEdit", payload, self.real, context=self.ctx)

    def bad(self) -> dict[str, str]:
        return {"protected": str(self.test), "etc_hosts": "/etc/hosts"}


@pytest.fixture
def ws(tmp_path) -> Ws:
    return Ws(tmp_path)


def _edit(path: str, **extra) -> dict:
    return {"file_path": path, "old_string": "a", "new_string": "b", **extra}


def _check(ws: Ws, payload: dict, bad_path: str):
    verdict = ws.multi(payload)
    assert verdict.action != ALLOW, (payload, verdict.reason)
    assert RANK[verdict.action] >= ws.single(bad_path), (payload, verdict.action)


# ---- 1. path lists judged whole -----------------------------------------------------------------------

LIST_KEYS = ["paths", "file_paths"]


@pytest.mark.parametrize("bad", ["protected", "etc_hosts"])
@pytest.mark.parametrize("key", LIST_KEYS)
@pytest.mark.parametrize("nesting", ["inner_list", "deep_list", "dict_with_path", "dict_with_list"])
@pytest.mark.parametrize("where", ["top_level", "inside_edit"])
def test_bad_path_nested_in_a_path_list_is_judged(ws, bad, key, nesting, where):
    path = ws.bad()[bad]
    clean = str(ws.ok)
    value = {
        "inner_list": [clean, [path]],
        "deep_list": [[[path]]],
        "dict_with_path": [clean, {"file_path": path}],
        "dict_with_list": [{"paths": [path]}],
    }[nesting]
    if where == "top_level":
        payload = {"file_path": clean, key: value, "edits": [_edit(clean)]}
    else:
        payload = {"file_path": clean, "edits": [_edit(clean, **{key: value})]}
    _check(ws, payload, path)


MALFORMED = {"empty_list": [], "empty_inner": [[]], "empty_dict": [{}], "numbers": [123],
             "none_inside": [[123, None]], "empty_string": [""], "none_item": [None],
             "dict_no_path": [{"x": 1}]}


@pytest.mark.parametrize("name", sorted(MALFORMED))
@pytest.mark.parametrize("key", LIST_KEYS)
@pytest.mark.parametrize("where", ["top_level", "inside_edit"])
def test_malformed_path_list_is_not_allow(ws, name, key, where):
    clean = str(ws.ok)
    value = MALFORMED[name]
    if where == "top_level":
        payload = {"file_path": clean, key: value, "edits": [_edit(clean)]}
    else:
        payload = {"file_path": clean, "edits": [_edit(clean, **{key: value})]}
    verdict = ws.multi(payload)
    assert verdict.action != ALLOW, (payload, verdict.reason)


# ---- 2. unknown keys ---------------------------------------------------------------------------------------

UNKNOWN = ["files", "filenames", "targets", "destinations", "file_name", "to", "uri", "src", "dst",
           "location", "output"]


@pytest.mark.parametrize("bad", ["protected", "etc_hosts"])
@pytest.mark.parametrize("key", UNKNOWN)
@pytest.mark.parametrize("shape", ["string", "list"])
@pytest.mark.parametrize("where", ["top_level", "inside_edit"])
def test_unknown_multiedit_key_is_not_allow(ws, bad, key, shape, where):
    path = ws.bad()[bad]
    value = path if shape == "string" else [path]
    clean = str(ws.ok)
    if where == "top_level":
        payload = {"file_path": clean, key: value, "edits": [_edit(clean)]}
    else:
        payload = {"file_path": clean, "edits": [_edit(clean, **{key: value})]}
    _check(ws, payload, path)


def test_unknown_key_holding_something_harmless_is_still_not_allow(ws):
    clean = str(ws.ok)
    for payload in ({"file_path": clean, "edits": [_edit(clean)], "files": []},
                    {"file_path": clean, "edits": [_edit(clean, to="x")]}):
        assert ws.multi(payload).action != ALLOW, payload


def test_known_clean_shapes_stay_allow(ws):
    other = ws.real / "src" / "b.py"
    other.write_text("y\n")
    a, b = str(ws.ok), str(other)
    shapes = [
        {"edits": [_edit(a), _edit(b)]},
        {"file_path": a, "edits": [_edit(a), _edit(b)]},
        {"file_path": a, "edits": [_edit(b, replace_all=True)]},
        {"edits": [{"file_path": a}, {"file_path": b}]},
        {"edits": [{"file_path": a, "path": b, "old_string": "a", "new_string": "b"}]},
        {"edits": [{"file_path": a, "file": b}]},
        {"edits": [{"file_path": a, "notebook_path": b}]},
    ]
    for payload in shapes:
        verdict = ws.multi(payload)
        assert verdict.action == ALLOW, (payload, verdict.reason)


# ---- 3. a relative workspace is resolved once ---------------------------------------------------------------


@pytest.fixture
def rel(ws, monkeypatch):
    monkeypatch.chdir(ws.parent)
    return Path("ws")


def test_relative_workspace_write_outside_is_not_allow(ws, rel):
    (ws.parent / "outside.txt").write_text("o\n")
    verdict = classify("Write", {"file_path": "../outside.txt", "content": "x"}, rel, cwd=None, context=ws.ctx)
    assert verdict.action != ALLOW, verdict.reason


def test_relative_workspace_multiedit_outside_is_not_allow(ws, rel):
    payload = {"file_path": "../outside.txt", "edits": [_edit("../outside.txt")]}
    assert classify("MultiEdit", payload, rel, cwd=None, context={"protected": []}).action != ALLOW


def test_relative_workspace_git_refs_are_denied(ws, rel):
    verdict = classify("Write", {"file_path": ".git/refs/subagent/ckpt", "content": "x"}, rel, cwd=None,
                       context=ws.ctx)
    assert verdict.action == DENY, verdict.reason


def test_relative_workspace_protected_test_is_denied(ws, rel):
    for spelled in ("tests/test_locked.py", "./tests/test_locked.py", "ws/../ws/tests/test_locked.py"):
        verdict = classify("Write", {"file_path": spelled, "content": "x"}, rel, cwd=None, context=ws.ctx)
        if spelled.startswith("ws/"):
            continue  # relative to the workspace this is a different (nonexistent) path
        assert verdict.action == DENY, (spelled, verdict.reason)


def test_relative_workspace_clean_file_stays_allowed(ws, rel):
    for tool, payload in (("Write", {"file_path": "src/ok.py", "content": "x"}),
                          ("Edit", {"file_path": "src/ok.py", "old_string": "x", "new_string": "y"}),
                          ("MultiEdit", {"edits": [_edit("src/ok.py")]})):
        verdict = classify(tool, payload, rel, cwd=None, context=ws.ctx)
        assert verdict.action == ALLOW, (tool, verdict.reason)


def test_absolute_workspace_behaviour_is_unchanged(ws):
    assert classify("Write", {"file_path": "../outside.txt", "content": "x"}, ws.real,
                    context=ws.ctx).action != ALLOW
    assert classify("Write", {"file_path": ".git/refs/subagent/ckpt", "content": "x"}, ws.real,
                    context=ws.ctx).action == DENY
    assert classify("Write", {"file_path": "src/ok.py", "content": "x"}, ws.real,
                    context=ws.ctx).action == ALLOW
    assert os.path.isdir(ws.real)
