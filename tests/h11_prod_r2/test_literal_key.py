"""A provider key given as a literal (`api_key = "..."`, no environment variable) is redacted, with the
positive assertions the round-1 test lacked: the child received it, the child emitted it, and it was
replaced by a marker, not dropped."""

from __future__ import annotations

import json

from ..h11_prod._helpers import build, claude_provider, request, run_task
from ._helpers import _Proc, leaks

LITERAL = "h11r2-literal-key-77aa88bb99cc00dd"


class _Sink:
    def __init__(self):
        self.spawned: list = []
        self.emitted: list[str] = []

    def snapshot_midflight(self) -> None:
        pass


def test_a_literal_key_is_given_to_the_child_emitted_by_it_and_redacted_from_the_outcome(
        tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    sink = _Sink()
    text = f"echo {LITERAL} done"
    monkeypatch.setattr("subagent.providers.claude._spawn_claude",
                        lambda argv, env, cwd: _Proc(argv, env, cwd, [text], f"note {LITERAL}", {}, sink))
    monkeypatch.delenv("H11R2_UNSET_KEY_ENV", raising=False)
    _s, registry, dispatcher = build(
        tmp_path, {"glm": claude_provider("glm", "H11R2_UNSET_KEY_ENV", api_key=LITERAL)})
    try:
        outcome = run_task(dispatcher, request(ws, "glm"))
    finally:
        registry.shutdown()
    # positive: a child ran, it was handed the literal, and it emitted the literal
    assert len(sink.spawned) == 1
    assert sink.spawned[0].env["ANTHROPIC_AUTH_TOKEN"] == LITERAL
    assert all(LITERAL in t for t in sink.emitted) and len(sink.emitted) == 2
    # negative: the text arrived, with the literal replaced by a marker
    assert outcome.status == "completed", outcome
    assert outcome.result_text.startswith("echo ") and outcome.result_text.endswith(" done")
    assert "[REDACTED]" in outcome.result_text
    assert not leaks(json.dumps(outcome.as_dict(), default=str), LITERAL)
    trace = (tmp_path / "trace.jsonl").read_text()
    assert '"kind": "run"' in trace and LITERAL not in trace
