"""Direct MCP review must cite the exact delivered files and never copy back."""

import importlib
import json

import anyio
import pytest

from subagent.direct_review import _parse
from subagent.runs import Registry

from .conftest import LANE, container_provider, wait

CITATION = {"kind": "checked", "path": "src/new.py", "line": 1,
            "quote": "VALUE = 42", "reason": "Matches the required constant."}


def answer(**overrides):
    return json.dumps({"verdict": "pass", "findings": [{**CITATION, **overrides}]})


@pytest.mark.parametrize("text", [
    "", "PASS", "{}", "[]", '{"verdict":"pass","findings":[]}', answer(quote="VALUE = 1"),
    answer(path="../../fake"), answer(line=2), answer(line=True), answer(kind="issue"),
    answer(reason=""), answer(extra="not allowed"), answer() + " trailing",
    answer().replace('"pass"', '"pass", "verdict":"pass"'),
])
def test_invalid_or_ungrounded_review(text):
    with pytest.raises(ValueError):
        _parse(text, {"src/new.py": ["VALUE = 42"]})


@pytest.fixture
def reviewed(tmp_path, make_lane_settings, lane_env, worktree, monkeypatch):
    mcp = importlib.import_module("subagent.mcp_server")
    settings = make_lane_settings(providers={
        LANE: container_provider(family="builder"),
        "other": container_provider(family="other", roles=["reviewer"], model="other"),
        "related": container_provider(family="builder", roles=["reviewer"], model="sibling"),
        "unknown": container_provider(roles=["reviewer"], model="unknown"),
        "unavailable": container_provider(family="third", roles=["reviewer"], model="third",
                                          health={"kind": "llamacpp"}),
    })
    registry = Registry(settings, start_reaper=False)
    monkeypatch.setattr(mcp, "registry", registry)
    monkeypatch.setattr(mcp, "settings", settings)
    agent = registry.create_agent("builder", worktree, provider=LANE, fallback="none")
    source = wait(agent.delegate("set VALUE to 42", "grep -q 42 src/new.py"))
    assert source.verified, source.error
    script = tmp_path / "review.sh"

    def request(output=None, edit="", provider="other"):
        if output is None:
            output = answer()
        script.write_text(
            f"{edit}\ncat > .subagent/fake_message.txt <<'END'\n{output}\nEND\n"
        )
        lane_env.scenario(claude_script=str(script))
        return anyio.run(mcp.review, source.run_id, provider)

    try:
        yield source, request
    finally:
        registry.shutdown()


def test_cross_family_review(reviewed, lane_env):
    source, request = reviewed
    result = request()
    assert result["approved"] and result["evidence_verified"], result
    assert result["source_run_id"] == source.run_id
    assert result["review_run_id"] != source.run_id
    assert result["findings"] == [CITATION]
    assert result["sha256"] == source.delivered_sha256
    assert len(lane_env.worker_runs()) == 2


def test_reviewer_cannot_replace_delivery(reviewed, worktree):
    source, request = reviewed
    result = request(edit="echo bad > src/new.py")
    assert result["status"] == "unavailable" and not result["approved"]
    assert (worktree / "src/new.py").read_text() == "VALUE = 42\n"
    assert source.verified


def test_same_family_unknown_or_stale_refused_without_dispatch(reviewed, lane_env, worktree):
    source, request = reviewed
    assert request(provider=LANE)["status"] == "unavailable"
    assert request(provider="absent")["status"] == "unavailable"
    assert request(provider="related")["status"] == "unavailable"
    assert request(provider="unknown")["status"] == "unavailable"
    assert request(provider="unavailable")["status"] == "unavailable"
    (worktree / "src/new.py").write_text("VALUE = 3")
    assert request()["status"] == "unavailable"
    assert len(lane_env.worker_runs()) == 1


def test_invalid_answer_is_not_a_pass(reviewed):
    _, request = reviewed
    result = request(output=answer(line=8))
    assert result["status"] == "invalid" and not result["approved"], result


def test_supported_findings_can_reject_a_verified_delivery(reviewed):
    source, request = reviewed
    result = request(output=answer(kind="issue").replace('"pass"', '"changes_requested"'))
    assert result["status"] == "reviewed" and result["evidence_verified"], result
    assert result["verdict"] == "changes_requested" and not result["approved"]
    assert source.verified
