"""S0 step 1 review round 2, F2 (wiki/status/s0/findings-step1.md).

Class rule: a check the backend REFUSED before it ran never ends as LANE_DEGRADED or
REJECTED_ORACLE. The run records a blocked VerificationResult (blocked=True, passed=False,
exit_code=None) and ends VERIFY_MISCONFIGURED. The worker's files are not copied out.
Other backend failures during verification stay LANE_DEGRADED.
"""
from __future__ import annotations

from subagent import vm as vm_mod
from subagent.statuses import EndStatus

from .test_container_run import go


def _raise(exc):
    def verify(self, *_a, **_k):
        raise exc
    return verify


def test_refused_check_is_verify_misconfigured(
    make_lane_settings, lane_env, tmp_path, worktree, monkeypatch
):
    monkeypatch.setattr(vm_mod.AppleContainerBackend, "verify",
                        _raise(vm_mod.SpawnRefused("env_refused", "X")))
    run, _ = go(tmp_path, make_lane_settings(), worktree)
    assert run.verification_result is not None
    assert run.verification_result.blocked is True
    assert run.verification_result.passed is False
    assert run.verification_result.exit_code is None
    assert run.end_status is EndStatus.VERIFY_MISCONFIGURED
    assert not (worktree / "src" / "new.py").exists()


def test_other_verify_failure_stays_lane_degraded(
    make_lane_settings, lane_env, tmp_path, worktree, monkeypatch
):
    monkeypatch.setattr(vm_mod.AppleContainerBackend, "verify",
                        _raise(vm_mod.IsolationError("vm_died", "X")))
    run, _ = go(tmp_path, make_lane_settings(), worktree)
    assert run.end_status is EndStatus.LANE_DEGRADED
