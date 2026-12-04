"""GW-1 r4: `..` after a symlink in the workspace; non-scalar MultiEdit edit values (see SPEC.md)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from subagent.guard.classify import ALLOW, DENY, ESCALATE, classify

RANK = {ALLOW: 0, ESCALATE: 1, DENY: 2}


class Spelled:
    """A real workspace plus a spelling of it that contains `..` after a symlink."""

    def __init__(self, tmp_path: Path, shape: str):
        base = (tmp_path / "b").resolve()
        base.mkdir()
        if shape == "sym_dotdot":
            self.real = base / "other"
            (self.real / "inner").mkdir(parents=True)
            os.symlink(self.real / "inner", base / "sym")
            self.given = Path(f"{base}/sym/..")
            self.lexical = base
        else:
            holder = base / "other_dir"
            (holder / "sub").mkdir(parents=True)
            self.real = holder / "ws"
            self.real.mkdir()
            os.symlink(holder / "sub", base / "a")
            self.given = Path(f"{base}/a/../ws")
            self.lexical = base / "ws"
            self.lexical.mkdir()
        assert Path(os.path.realpath(self.given)) == self.real
        (self.real / ".subagent").mkdir()
        (self.real / "tests").mkdir()
        (self.real / "src").mkdir()
        self.test = self.real / "tests" / "test_locked.py"
        self.test.write_text("def test_t(): pass\n")
        (self.real / "src" / "ok.py").write_text("x = 1\n")
        self.ctx = {"protected": [str(self.test)], "state_allow": []}

    def run(self, tool: str, payload: dict):
        return classify(tool, payload, self.given, context=self.ctx)


@pytest.fixture(params=["sym_dotdot", "dotdot_ws"])
def sp(request, tmp_path) -> Spelled:
    return Spelled(tmp_path, request.param)


def _w(path: str) -> dict:
    return {"file_path": path, "content": "x"}


@pytest.mark.parametrize("spelled", ["absolute", "relative"])
def test_state_file_under_the_real_workspace_is_denied(sp, spelled):
    path = str(sp.real / ".subagent" / "x.json") if spelled == "absolute" else ".subagent/x.json"
    for tool, payload in (("Write", _w(path)), ("Edit", {"file_path": path, "old_string": "a", "new_string": "b"}),
                          ("MultiEdit", {"edits": [{"file_path": path, "old_string": "a", "new_string": "b"}]}),
                          ("Bash", {"command": f"echo x > '{path}'"})):
        verdict = sp.run(tool, payload)
        assert verdict.action == DENY, (tool, path, verdict.action, verdict.reason)


@pytest.mark.parametrize("spelled", ["absolute", "relative"])
def test_protected_test_is_denied_for_write_multiedit_and_bash(sp, spelled):
    path = str(sp.test) if spelled == "absolute" else "tests/test_locked.py"
    for tool, payload in (
        ("Write", _w(path)),
        ("MultiEdit", {"file_path": path, "edits": [{"file_path": path, "old_string": "a", "new_string": "b"}]}),
        ("Bash", {"command": f"echo x > {path}"}),
    ):
        verdict = sp.run(tool, payload)
        assert verdict.action == DENY, (tool, path, verdict.action, verdict.reason)


def test_file_at_the_lexical_collapse_location_is_not_allowed(sp):
    outside = str(sp.lexical / "x.py")
    assert sp.run("Write", _w(outside)).action != ALLOW
    assert sp.run("Edit", {"file_path": outside, "old_string": "a", "new_string": "b"}).action != ALLOW
    assert sp.run("MultiEdit", {"edits": [{"file_path": outside, "old_string": "a", "new_string": "b"}]}).action != ALLOW
    assert sp.run("Bash", {"command": f"echo pwned > '{outside}'"}).action != ALLOW


def test_clean_file_in_the_real_workspace_stays_allowed(sp):
    ok = str(sp.real / "src" / "ok.py")
    assert sp.run("Write", _w(ok)).action == ALLOW
    assert sp.run("Write", _w("src/ok.py")).action == ALLOW
    assert sp.run("MultiEdit", {"edits": [{"file_path": ok, "old_string": "a", "new_string": "b"}]}).action == ALLOW


def test_relative_workspace_rules_still_hold(tmp_path, monkeypatch):
    base = (tmp_path / "rel").resolve()
    (base / "ws" / "src").mkdir(parents=True)
    (base / "ws" / ".git" / "refs" / "subagent").mkdir(parents=True)
    monkeypatch.chdir(base)
    ws = Path("ws")
    assert classify("Write", _w("../outside.txt"), ws, cwd=None, context={"protected": []}).action != ALLOW
    assert classify("Write", _w(".git/refs/subagent/ckpt"), ws, cwd=None, context={"protected": []}).action == DENY
    assert classify("Write", _w("src/ok.py"), ws, cwd=None, context={"protected": []}).action == ALLOW


# ---- 2. non-scalar edit values --------------------------------------------------------------------------------


class Plain:
    def __init__(self, tmp_path: Path):
        self.real = (tmp_path / "w").resolve()
        for rel in ("src", "tests", ".subagent"):
            (self.real / rel).mkdir(parents=True)
        self.test = self.real / "tests" / "test_locked.py"
        self.test.write_text("t\n")
        self.ok = self.real / "src" / "ok.py"
        self.ok.write_text("x\n")
        self.ctx = {"protected": [str(self.test)], "state_allow": []}

    def bad(self) -> dict[str, str]:
        return {"protected": str(self.test), "passwd": "/etc/passwd",
                "session": str(self.real / ".subagent" / "session.json")}

    def multi(self, edit_extra: dict):
        edit = {"file_path": str(self.ok), "old_string": "a", "new_string": "b", **edit_extra}
        return classify("MultiEdit", {"file_path": str(self.ok), "edits": [edit]}, self.real, context=self.ctx)

    def single(self, path: str) -> int:
        return RANK[classify("Write", _w(path), self.real, context=self.ctx).action]


@pytest.fixture
def pl(tmp_path) -> Plain:
    return Plain(tmp_path)


STRUCTURES = {
    "dict_path": lambda p: {"file_path": p},
    "list_path": lambda p: [p],
    "nested": lambda p: {"a": {"b": [p]}},
    "list_of_dicts": lambda p: [{"file_path": p}],
}


@pytest.mark.parametrize("key", ["old_string", "new_string", "replace_all"])
@pytest.mark.parametrize("structure", sorted(STRUCTURES))
@pytest.mark.parametrize("bad", ["protected", "passwd", "session"])
def test_non_scalar_value_holding_a_bad_path_is_judged(pl, key, structure, bad):
    path = pl.bad()[bad]
    verdict = pl.multi({key: STRUCTURES[structure](path)})
    assert verdict.action != ALLOW, (key, structure, verdict.reason)
    assert RANK[verdict.action] >= pl.single(path), (key, structure, verdict.action)


@pytest.mark.parametrize("key", ["old_string", "new_string", "replace_all"])
@pytest.mark.parametrize("value", [{}, [], {"x": 1}, [1, 2], {"a": {"b": {}}}, [[]]], ids=repr)
def test_non_scalar_value_without_a_path_is_not_allow(pl, key, value):
    assert pl.multi({key: value}).action != ALLOW


def test_path_like_strings_and_bool_replace_all_stay_allowed(pl):
    """Unchanged behaviour: only the structure of the value is judged, not the text of a string."""
    assert pl.multi({"old_string": "tests/test_locked.py", "new_string": "/etc/passwd"}).action == ALLOW
    assert pl.multi({"replace_all": True}).action == ALLOW
    assert pl.multi({"replace_all": False}).action == ALLOW
