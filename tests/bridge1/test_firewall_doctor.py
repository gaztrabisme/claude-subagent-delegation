"""SPEC 2: `subagent doctor` reports whether the macOS Application Firewall blocks the running
interpreter. socketfilterfw is never run: a fake runner answers. Offline, no sudo."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from subagent import config
from subagent.cli import main

SFW = "/usr/libexec/ApplicationFirewall/socketfilterfw"
INTERPRETER = os.path.realpath(sys.executable)


class FakeRunner:
    """Answers socketfilterfw queries like the real tool; records every argv."""

    def __init__(self, *, state: int = 1, blocked: bool = False, missing: bool = False,
                 garbage: bool = False, exit_code: int = 0) -> None:
        self.state = state
        self.blocked = blocked
        self.missing = missing
        self.garbage = garbage
        self.exit_code = exit_code
        self.calls: list[list[str]] = []

    def __call__(self, argv):
        argv = [str(a) for a in argv]
        self.calls.append(argv)
        if self.missing:
            raise FileNotFoundError(2, "No such file or directory", argv[0])
        if self.garbage:
            return self.exit_code, "socketfilterfw: something unexpected happened\n"
        if "--getglobalstate" in argv:
            word = "disabled" if self.state == 0 else "enabled"
            return self.exit_code, f"Firewall is {word}. (State = {self.state})\n"
        if "--getblockall" in argv:
            word = "enabled" if self.state == 2 else "disabled"
            return self.exit_code, f"Firewall has block all state set to {word}.\n"
        if "--getappblocked" in argv:
            path = argv[argv.index("--getappblocked") + 1]
            verdict = "blocked" if self.blocked else "permitted"
            return self.exit_code, f"Incoming connection to {path} is {verdict}.\n"
        if "--listapps" in argv:
            mode = "Block" if self.blocked else "Allow"
            return self.exit_code, f"ALF: total number of apps = 1\n\n1 : {INTERPRETER}\n" \
                                   f"\t ( {mode} incoming connections )\n"
        return 1, "unknown option\n"


def assert_read_only(runner: FakeRunner) -> None:
    for argv in runner.calls:
        assert os.path.basename(argv[0]) == "socketfilterfw", argv
        assert "sudo" not in argv and not any(os.path.basename(a) == "sudo" for a in argv), argv
        for arg in argv[1:]:
            if arg.startswith("--"):
                assert arg.startswith("--get") or arg == "--listapps", f"changing flag {arg}"


def status(runner, executable=None, platform="darwin"):
    from subagent import firewall

    return firewall.app_firewall_status(executable, runner=runner, platform=platform)


# --- app_firewall_status ---------------------------------------------------------------------------


def test_the_tool_path_is_the_system_socketfilterfw():
    from subagent import firewall

    assert firewall.SOCKETFILTERFW == SFW


def test_blocked_interpreter_gives_a_warning_with_the_unblock_command():
    runner = FakeRunner(blocked=True)
    row = status(runner)
    assert row["state"] == "blocked"
    assert row["executable"] == INTERPRETER
    expected = f"sudo {SFW} --unblockapp {INTERPRETER}"
    assert row["unblock_command"] == expected
    assert row["warning"] and expected in row["warning"] and INTERPRETER in row["warning"]
    assert any("--getappblocked" in a and INTERPRETER in a for a in runner.calls), runner.calls
    assert_read_only(runner)


def test_allowed_interpreter_has_no_warning():
    runner = FakeRunner(blocked=False)
    row = status(runner)
    assert row["state"] == "allowed"
    assert row["warning"] is None and row["unblock_command"] is None
    assert_read_only(runner)


def test_firewall_off_is_reported_as_off():
    runner = FakeRunner(state=0, blocked=True)
    row = status(runner)
    assert row["state"] == "off"
    assert row["warning"] is None and row["unblock_command"] is None
    assert_read_only(runner)


def test_block_all_incoming_counts_as_blocked():
    runner = FakeRunner(state=2, blocked=False)
    row = status(runner)
    assert row["state"] == "blocked"
    assert row["warning"]
    assert_read_only(runner)


def test_missing_tool_is_unknown_not_a_crash():
    runner = FakeRunner(missing=True)
    row = status(runner)
    assert row["state"] == "unknown"
    assert row["unblock_command"] is None


@pytest.mark.parametrize("kind", ["garbage", "nonzero"])
def test_unreadable_answers_are_unknown(kind):
    runner = FakeRunner(garbage=True) if kind == "garbage" else FakeRunner(exit_code=1)
    row = status(runner)
    assert row["state"] == "unknown"
    assert row["unblock_command"] is None
    assert_read_only(runner)


def test_not_darwin_is_not_applicable_and_runs_nothing():
    runner = FakeRunner(blocked=True)
    row = status(runner, platform="linux")
    assert row["state"] == "not_applicable"
    assert runner.calls == []


def test_the_real_binary_path_is_checked(tmp_path):
    real = tmp_path / "real-python3.11"
    real.write_text("")
    link = tmp_path / "python"
    link.symlink_to(real)
    runner = FakeRunner(blocked=True)
    row = status(runner, executable=str(link))
    resolved = os.path.realpath(real)
    assert row["executable"] == resolved
    assert any(resolved in a for a in runner.calls)
    assert not any(str(link) in a for a in runner.calls)
    assert row["unblock_command"].endswith(f"--unblockapp {resolved}")


def test_the_default_runner_is_looked_up_at_call_time(monkeypatch):
    from subagent import firewall

    runner = FakeRunner(blocked=True)
    monkeypatch.setattr(firewall, "run_socketfilterfw", runner)
    row = firewall.app_firewall_status(platform="darwin")
    assert row["state"] == "blocked"
    assert runner.calls


# --- subagent doctor -------------------------------------------------------------------------------


def _config(tmp_path: Path, monkeypatch) -> None:
    binary = tmp_path / "bin" / "grok"
    binary.parent.mkdir(exist_ok=True)
    binary.write_text(f"#!{sys.executable}\nimport sys\nsys.exit(0)\n", encoding="utf-8")
    binary.chmod(0o755)
    text = (
        "[core]\n"
        'default_provider = "g"\n'
        f'session_root = "{tmp_path / "sessions"}"\n\n'
        "[providers.g]\n"
        'driver = "grok"\n'
        f'binary = "{binary}"\n'
    )
    path = tmp_path / "doctor.toml"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setenv(config.CONFIG_ENV, str(path))


@pytest.fixture
def doctor(tmp_path, monkeypatch):
    _config(tmp_path, monkeypatch)

    def run(runner, *args, platform="darwin"):
        from subagent import firewall

        monkeypatch.setattr(firewall, "run_socketfilterfw", runner)
        monkeypatch.setattr(sys, "platform", platform)
        return main(["doctor", "--no-probe", *args])

    return run


def test_doctor_json_reports_a_blocked_interpreter_as_a_warning(doctor, capsys):
    baseline = doctor(FakeRunner(blocked=False), "--json")
    allowed = json.loads(capsys.readouterr().out)
    code = doctor(FakeRunner(blocked=True), "--json")
    out = json.loads(capsys.readouterr().out)
    row = out["app_firewall"]
    assert row["state"] == "blocked"
    assert row["executable"] == INTERPRETER
    assert row["unblock_command"] == f"sudo {SFW} --unblockapp {INTERPRETER}"
    assert code == baseline, "a blocked interpreter is a warning, not a doctor failure"
    assert out["ok"] == allowed["ok"]
    assert allowed["app_firewall"]["state"] == "allowed"


@pytest.mark.parametrize("runner,state", [
    (FakeRunner(state=0), "off"),
    (FakeRunner(missing=True), "unknown"),
])
def test_doctor_json_reports_off_and_missing(doctor, capsys, runner, state):
    code = doctor(runner, "--json")
    out = json.loads(capsys.readouterr().out)
    assert out["app_firewall"]["state"] == state
    assert isinstance(code, int)


def test_doctor_table_prints_the_unblock_command_to_stderr(doctor, capsys):
    doctor(FakeRunner(blocked=True))
    err = capsys.readouterr().err
    assert f"--unblockapp {INTERPRETER}" in err, err


def test_doctor_never_runs_sudo_or_changes_the_firewall(doctor, capsys):
    runner = FakeRunner(blocked=True)
    doctor(runner, "--json")
    capsys.readouterr()
    assert runner.calls, "doctor must query the firewall on darwin"
    assert_read_only(runner)


def test_doctor_off_darwin_does_not_query_the_firewall(doctor, capsys):
    runner = FakeRunner(blocked=True)
    doctor(runner, "--json", platform="linux")
    capsys.readouterr()
    assert runner.calls == []
