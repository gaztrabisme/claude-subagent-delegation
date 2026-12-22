"""The CLI must preserve cancellation and keep private verifier output in the parent."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from subagent.loop import loop
from subagent.report import _run_row
from subagent.verify import VerificationResult
from tests.conftest import make_settings
from tests.g1u import helpers


@pytest.mark.parametrize("parallel", [False, True])
def test_cancellation_after_verification_never_reports_done(tmp_path, monkeypatch, parallel):
    class CancelledWorker(helpers.worker_class({})):
        def run_round(self, *args, **kwargs):
            super().run_round(*args, **kwargs)
            self.run.verification_result = VerificationResult("test -f marker", True, "exit 0", 0)
            self.run.state = "cancelled"
            self.run.pre_verify_result["changed_files"] = ["src/a.txt", "src/b.txt"]
            return self

    monkeypatch.setattr(helpers, "worker_class", lambda credits: CancelledWorker)
    monkeypatch.setattr(loop, "run_verification", lambda *a: pytest.fail("checked after cancel"))
    if parallel:
        result = helpers.parallel_work(tmp_path, monkeypatch, {})
        assert not result.get("changed_files")
        assert all(task["status"] == "cancelled" for task in result["tasks"])
    else:
        result = helpers.single_round(tmp_path, monkeypatch, None)
        assert result["tests"]["passed"]
    assert result["status"] == "cancelled"
    assert not loop._verified(result)


def test_autopilot_does_not_forward_private_assertions(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    settings = replace(settings, vm=replace(settings.vm, verify_only=("tests/test_hidden.py",)))
    server = SimpleNamespace(settings=settings)
    monkeypatch.setattr(loop, "_set_delegation_id", lambda *a: None)
    monkeypatch.setattr(loop, "open_live_view", lambda *a: None)
    monkeypatch.setattr(loop, "_prepare_tests", lambda *a: (None, {
        "test_review": None, "credits": [], "test_writer": None, "blocks": [],
    }))
    monkeypatch.setattr(loop, "_write_delegation", lambda *a: None)
    rounds = iter([{
        "status": "tests_failed", "_runs": [],
        "tests": {"cmd": "pytest", "passed": False, "output_tail": "private assertion"},
    }])
    monkeypatch.setattr(loop, "run_round", lambda *a, **kw: next(rounds))
    result = loop.autopilot(tmp_path, server, helpers.round_args(plan="plan.md"), "private")
    assert result["stopped_because"] == "private_verification"
    assert result["status"] == "tests_failed"
    assert result["verified"] is False
    assert result["tests"]["output_tail"] == "private assertion"


def test_report_interprets_legacy_and_explicit_verdicts():
    record = {"verification_passed": True}
    assert _run_row(record, None, None, {})["verification_passed"] is True
    record["extra"] = {"verified": False}
    assert _run_row(record, None, None, {})["verification_passed"] is False


@pytest.mark.parametrize("cmd", ["true", "true;", ":", "/bin/true", "/usr/bin/true", ""])
def test_parallel_noop_round_cannot_count_as_verified(cmd):
    from subagent.report import _run_roles

    runs = [{"run_id": name, "verification_passed": False} for name in ("a", "b")]
    delegation = {
        "mode": "parallel", "verified_pass": False,
        "rounds": [
            {"run_id": name, "status": "done", "status_source": "worker",
             "tests": {"passed": True, "cmd": cmd}} for name in ("a", "b")
        ],
    }
    counts = _run_roles(runs, [delegation])["builder"]
    assert counts["verified_passed"] == 0
    assert counts["unresolved"] == 2
