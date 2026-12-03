"""CLAUDE_CODE_TMPDIR must point to the claude child's private agent temp dir on macOS."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

from subagent.runs import COMPLETED, Registry

from .conftest import make_settings

_FAKE_CLAUDE = """\
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
if "--version" in args:
    print("2.1.325 (fake)")
    sys.exit(0)

Path("env.json").write_text(json.dumps(dict(os.environ)), encoding="utf-8")

for event in (
    {
        "type": "system",
        "subtype": "init",
        "session_id": "fake-session",
        "model": "claude-test",
        "cwd": os.getcwd(),
    },
    {
        "type": "assistant",
        "session_id": "fake-session",
        "message": {"content": [{"type": "text", "text": "done"}]},
    },
    {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "result": "done",
        "session_id": "fake-session",
        "num_turns": 1,
        "usage": {"input_tokens": 10, "output_tokens": 5},
    },
):
    print(json.dumps(event), flush=True)
"""


@pytest.mark.skipif(sys.platform != "darwin", reason="requires macOS Seatbelt")
def test_claude_driver_sets_claude_code_tmpdir_to_agent_tmp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Claude workers receive CLAUDE_CODE_TMPDIR pointing at their private agent tmp dir."""
    monkeypatch.delenv("CLAUDE_CODE_TMPDIR", raising=False)

    ws = tmp_path / "ws"
    ws.mkdir()
    fake_claude = tmp_path / "bin" / "claude"
    fake_claude.parent.mkdir()
    fake_claude.write_text(f"#!{sys.executable}\n{_FAKE_CLAUDE}", encoding="utf-8")
    fake_claude.chmod(0o755)

    settings = make_settings(
        tmp_path,
        providers={
            "glm": {
                "driver": "claude",
                "binary": str(fake_claude),
                "base_url": "http://127.0.0.1:1",
                "model": "claude-sonnet-test",
                "api_key": "test-key",
            },
        },
        workspace=str(ws),
        supervisor="off",
    )

    registry = Registry(settings, start_reaper=False)
    try:
        agent = registry.create_agent("t", ws, provider="glm", fallback="none")
        run = agent.delegate("record environment", verification="true")
        assert run.done.wait(15), f"run did not finish: {run.state} {run.error}"
        assert run.state == COMPLETED, run.error
    finally:
        registry.shutdown()

    recorded = json.loads((ws / "env.json").read_text(encoding="utf-8"))
    claude_tmpdir = recorded.get("CLAUDE_CODE_TMPDIR")
    tmpdir = recorded.get("TMPDIR")

    assert claude_tmpdir, f"CLAUDE_CODE_TMPDIR missing from child env: {sorted(recorded)}"
    assert tmpdir, f"TMPDIR missing from child env: {sorted(recorded)}"
    assert claude_tmpdir == tmpdir

    agent_dir = (settings.session_root / "agents" / agent.agent_id).resolve()
    resolved = Path(claude_tmpdir).resolve()
    assert resolved.is_relative_to(agent_dir), f"{resolved} is not inside {agent_dir}"

    shared = Path(tempfile.gettempdir()).resolve()
    assert resolved != shared, "CLAUDE_CODE_TMPDIR is the shared temp root"
    claude_shared = Path(f"/private/tmp/claude-{os.getuid()}").resolve()
    assert not resolved.is_relative_to(claude_shared), f"{resolved} is under {claude_shared}"
