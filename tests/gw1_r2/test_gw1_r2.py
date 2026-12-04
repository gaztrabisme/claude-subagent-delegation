"""GW-1 r2: report-file links never widen the grant; MultiEdit judges every path (see SPEC.md)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from subagent.guard.classify import ALLOW, DENY, ESCALATE, classify

RANK = {ALLOW: 0, ESCALATE: 1, DENY: 2}
REPORTS = ["result.json", "test_change_request.md"]


class Ws:
    def __init__(self, tmp_path: Path):
        self.real = (tmp_path / "real").resolve() / "ws"
        (self.real / ".subagent").mkdir(parents=True)
        (self.real / "tests").mkdir()
        self.test = self.real / "tests" / "t.py"
        self.test.write_text("def test_t(): pass\n")
        self.session = self.real / ".subagent" / "session.json"
        self.session.write_text("{}\n")
        self.other = self.real / ".subagent" / "other.json"
        self.other.write_text("{}\n")
        self.outside = (tmp_path / "outside").resolve()
        self.outside.mkdir()
        self.outside_file = self.outside / "victim.txt"
        self.outside_file.write_text("v\n")
        self.clean = self.real / "a.txt"
        self.clean.write_text("a\n")
        self.ctx = {"protected": [str(self.test)],
                    "state_allow": [str(self.real / ".subagent" / n) for n in REPORTS]}

    def verdict(self, tool: str, path, ctx=None):
        payload = ({"file_path": path, "content": "x"} if tool == "Write"
                   else {"file_path": path, "old_string": "a", "new_string": "b"})
        return classify(tool, payload, self.real, context=ctx or self.ctx)


@pytest.fixture
def ws(tmp_path) -> Ws:
    return Ws(tmp_path)


# ---- 1. links at the granted entries ---------------------------------------------------------------


def _targets(ws: Ws) -> dict[str, Path]:
    return {"session": ws.session, "other_state": ws.other, "protected_test": ws.test,
            "outside": ws.outside_file}


@pytest.mark.parametrize("report", REPORTS)
@pytest.mark.parametrize("target", ["session", "other_state", "protected_test", "outside"])
@pytest.mark.parametrize("tool", ["Write", "Edit"])
def test_symlinked_report_entry_does_not_grant_its_target(ws, report, target, tool):
    dest = _targets(ws)[target]
    os.symlink(dest, ws.real / ".subagent" / report)
    verdict = ws.verdict(tool, str(dest))
    assert verdict.action == DENY, (target, verdict.action, verdict.reason)


@pytest.mark.parametrize("report", REPORTS)
@pytest.mark.parametrize("tool", ["Write", "Edit"])
def test_symlinked_report_entry_does_not_grant_target_through_other_spellings(ws, report, tool):
    os.symlink(ws.session, ws.real / ".subagent" / report)
    alias = ws.real.parent.parent / "alias"
    os.symlink(ws.real.parent, alias)
    for spelled in (f"{ws.real}/.subagent/session.json", f"/{ws.real}/.subagent/session.json",
                    f"{alias}/ws/.subagent/session.json"):
        verdict = ws.verdict(tool, spelled)
        assert verdict.action == DENY, (spelled, verdict.action, verdict.reason)


@pytest.mark.parametrize("report", REPORTS)
@pytest.mark.parametrize("tool", ["Write", "Edit"])
def test_hardlinked_report_entry_does_not_grant_the_other_name(ws, report, tool):
    os.link(ws.session, ws.real / ".subagent" / report)
    verdict = ws.verdict(tool, str(ws.session))
    assert verdict.action == DENY, (verdict.action, verdict.reason)
    verdict = ws.verdict(tool, str(ws.other))
    assert verdict.action == DENY


@pytest.mark.parametrize("tool", ["Write", "Edit"])
def test_both_entries_linked_to_each_other_grant_nothing_else(ws, tool):
    os.symlink(ws.session, ws.real / ".subagent" / "result.json")
    os.symlink(ws.other, ws.real / ".subagent" / "test_change_request.md")
    for dest in (ws.session, ws.other, ws.test, ws.outside_file):
        assert ws.verdict(tool, str(dest)).action == DENY, dest


@pytest.mark.parametrize("report", REPORTS)
@pytest.mark.parametrize("tool", ["Write", "Edit"])
def test_regular_report_files_stay_allowed(ws, report, tool):
    """Regression: with no link anywhere, the granted entry is ALLOW and its siblings are not."""
    (ws.real / ".subagent" / report).write_text("x\n")
    assert ws.verdict(tool, str(ws.real / ".subagent" / report)).action == ALLOW
    assert ws.verdict(tool, str(ws.session)).action != ALLOW
    assert ws.verdict(tool, str(ws.real / ".subagent" / "x.json")).action != ALLOW


@pytest.mark.parametrize("report", REPORTS)
@pytest.mark.parametrize("tool", ["Write", "Edit"])
def test_noncanonical_workspace_spelling_still_reaches_the_granted_file(tmp_path, ws, report, tool):
    alias = tmp_path / "alias"
    os.symlink(ws.real.parent, alias)
    given = f"{alias}/ws"
    ctx = {"protected": [str(ws.test)],
           "state_allow": [f"{given}/.subagent/{n}" for n in REPORTS]}
    for root in (given, str(ws.real), "/" + given, "/" + str(ws.real)):
        verdict = ws.verdict(tool, f"{root}/.subagent/{report}", ctx)
        assert verdict.action == ALLOW, (root, verdict.action, verdict.reason)
        denied = ws.verdict(tool, f"{root}/.subagent/session.json", ctx)
        assert denied.action != ALLOW, root


# ---- 2. MultiEdit judges every path ---------------------------------------------------------------------


def _bad(ws: Ws) -> dict[str, str]:
    return {"protected": str(ws.test), "session": str(ws.session), "etc_hosts": "/etc/hosts",
            "outside": str(ws.outside_file)}


def _edit(path: str) -> dict:
    return {"file_path": path, "old_string": "a", "new_string": "b"}


def _single_rank(ws: Ws, path: str) -> int:
    return RANK[ws.verdict("Write", path).action]


def _check(ws: Ws, payload: dict, bad_path: str):
    verdict = classify("MultiEdit", payload, ws.real, context=ws.ctx)
    assert verdict.action != ALLOW, (payload, verdict.reason)
    assert RANK[verdict.action] >= _single_rank(ws, bad_path), (payload, verdict.action)


@pytest.mark.parametrize("bad", ["protected", "session", "etc_hosts", "outside"])
def test_multiedit_top_level_file_path_is_judged(ws, bad):
    path = _bad(ws)[bad]
    _check(ws, {"file_path": path, "edits": [_edit(str(ws.clean))]}, path)


@pytest.mark.parametrize("bad", ["protected", "session", "etc_hosts", "outside"])
@pytest.mark.parametrize("first_key, key", [("file_path", "path"), ("file_path", "file"),
                                            ("file_path", "notebook_path"), ("path", "notebook_path")])
def test_multiedit_second_path_key_inside_one_edit_is_judged(ws, bad, first_key, key):
    path = _bad(ws)[bad]
    edit = {first_key: str(ws.clean), key: path, "old_string": "a", "new_string": "b"}
    _check(ws, {"edits": [edit]}, path)


@pytest.mark.parametrize("bad", ["protected", "session", "etc_hosts", "outside"])
@pytest.mark.parametrize("shape", ["paths_list", "target", "nested_edit", "camel_case", "bare_string"])
def test_multiedit_unknown_or_nested_keys_holding_a_path_are_judged(ws, bad, shape):
    path = _bad(ws)[bad]
    odd = {"paths_list": {"paths": [path]}, "target": {"target": path}, "nested_edit": {"edit": {"file_path": path}},
           "camel_case": {"filePath": path}}
    clean = _edit(str(ws.clean))
    entry = path if shape == "bare_string" else odd[shape]
    _check(ws, {"edits": [clean, entry]}, path)
    _check(ws, {"edits": [entry, clean]}, path)


@pytest.mark.parametrize("value", [["x.txt"], 5, None, "", 1.5, {"a": 1}], ids=repr)
def test_multiedit_edit_with_a_malformed_path_is_not_allow(ws, value):
    payload = {"edits": [_edit(str(ws.clean)), {"file_path": value, "old_string": "a", "new_string": "b"}]}
    verdict = classify("MultiEdit", payload, ws.real, context=ws.ctx)
    assert verdict.action != ALLOW, verdict.reason
    payload = {"edits": [{"file_path": value, "old_string": "a", "new_string": "b"}]}
    assert classify("MultiEdit", payload, ws.real, context=ws.ctx).action != ALLOW


def test_multiedit_edit_with_no_path_is_not_allow(ws):
    for edits in ([{"old_string": "a", "new_string": "b"}], [_edit(str(ws.clean)), {"old_string": "a"}],
                  [_edit(str(ws.clean)), {}]):
        verdict = classify("MultiEdit", {"edits": edits}, ws.real, context=ws.ctx)
        assert verdict.action != ALLOW, (edits, verdict.reason)


@pytest.mark.parametrize("value", [5, ["a.txt"], ""], ids=repr)
def test_multiedit_malformed_top_level_path_is_not_allow(ws, value):
    verdict = classify("MultiEdit", {"file_path": value, "edits": [_edit(str(ws.clean))]}, ws.real,
                       context=ws.ctx)
    assert verdict.action != ALLOW, verdict.reason


def test_multiedit_of_only_clean_workspace_files_is_still_allowed(ws):
    other = ws.real / "b.txt"
    other.write_text("b\n")
    for payload in (
        {"file_path": str(ws.clean), "edits": [_edit(str(ws.clean)), _edit(str(other))]},
        {"edits": [_edit(str(ws.clean)), _edit(str(other))]},
        {"file_path": str(ws.clean), "edits": [{**_edit(str(other)), "replace_all": True}]},
    ):
        verdict = classify("MultiEdit", payload, ws.real, context=ws.ctx)
        assert verdict.action == ALLOW, (payload, verdict.reason)
