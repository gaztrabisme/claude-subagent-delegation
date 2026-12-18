"""The bench harness: per-CLI parsers, the matrix and the per-cell config.

The parser fixtures in tests/fixtures/bench/ are hand-written from the
documented headless shapes (the claude one is a real run's shape with a
warning line before the JSON), so no test talks to an orchestrator CLI.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "bench"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses look their module up there
    spec.loader.exec_module(module)
    return module


harness = _load("sam_bench_harness", ROOT / "bench" / "harness.py")
run = _load("sam_bench_run", ROOT / "bench" / "run.py")
concurrency = _load("sam_bench_concurrency", ROOT / "bench" / "concurrency.py")


def _parsed(name: str) -> dict:
    return harness.get(name).parse((FIXTURES / f"{name}.txt").read_text(), "")


# --- the parsers -----------------------------------------------------------------


def test_claude_prefers_the_modelusage_sums():
    parsed = _parsed("claude")
    assert parsed["ok"] is True
    assert parsed["cost_usd"] == pytest.approx(0.432)
    # modelUsage covers the subagents; the result's top-level usage does not.
    assert parsed["usage"] == {"input": 750, "output": 460, "cache_read": 2800, "cache_write": 200}
    assert parsed["turns"] == 6
    assert parsed["session_id"].startswith("b6d2")
    assert parsed["models"] == ["claude-haiku-4.5", "claude-opus-5"]


def test_claude_orch_tokens_reach_the_bench_cell_row(tmp_path, monkeypatch):
    """Direct modelUsage token fields reach the three orchestrator CSV columns."""
    config = tmp_path / "config.toml"
    config.write_text('[providers.glm]\ndriver = "claude"\n', encoding="utf-8")
    data = json.loads((FIXTURES / "claude.txt").read_text(encoding="utf-8").splitlines()[-1])
    data["modelUsage"] = {
        name: {
            "inputTokens": item["usage"]["input_tokens"],
            "outputTokens": item["usage"]["output_tokens"],
            "cacheReadInputTokens": item["usage"]["cache_read_input_tokens"],
            "cacheCreationInputTokens": item["usage"]["cache_creation_input_tokens"],
        }
        for name, item in data["modelUsage"].items()
    }
    stdout = json.dumps(data)
    monkeypatch.setattr(run.bench_harness, "get", lambda _name: harness.get("claude"))
    monkeypatch.setattr(run, "run_capture", lambda *args, **kwargs: (stdout, "", False))
    monkeypatch.setattr(run, "run_hidden_tests",
                        lambda task, work: ({"total": 0, "passed": 0}, ""))

    row = run.run_one("claude", config, "cron", "alone", 1, tmp_path, None, 1)

    assert row["orch_tokens_in"] == 750
    assert row["orch_tokens_out"] == 460
    assert row["orch_tokens_cache"] == 3000


def test_codex_takes_the_last_completed_turn_and_uncaches_input():
    parsed = _parsed("codex")
    assert parsed["ok"] is True
    assert parsed["cost_usd"] is None  # codex reports no USD
    assert parsed["usage"] == {"input": 400, "output": 80, "cache_read": 3000, "cache_write": 0}
    assert parsed["turns"] == 2
    assert parsed["session_id"] == "0196ab3d-6f2e-7a31-b0cf-5a4f10d2e9c7"
    assert parsed["models"] == ["gpt-5.6"]


def test_gemini_sums_the_per_model_stats():
    parsed = _parsed("gemini")
    assert parsed["ok"] is True
    # prompt counts the cached reads; output is candidates + thoughts.
    assert parsed["usage"] == {"input": 3000, "output": 800, "cache_read": 2000, "cache_write": 0}
    assert parsed["models"] == ["gemini-3-pro"]
    assert parsed["session_id"] == "sess-9e0f1a2b"
    assert parsed["turns"] == 4


def test_grok_reads_usage_and_cost_defensively():
    parsed = _parsed("grok")
    assert parsed["ok"] is True
    assert parsed["cost_usd"] == pytest.approx(0.07)
    assert parsed["usage"] == {"input": 4000, "output": 350, "cache_read": 1500, "cache_write": 0}
    assert parsed["session_id"] == "grok-77c1"
    assert parsed["models"] == ["grok-5"]


def test_copilot_reads_the_last_usage_checkpoint_in_ai_units():
    parsed = _parsed("copilot")
    assert parsed["ok"] is True
    assert parsed["credits"] == pytest.approx(2.5)
    assert parsed["cost_usd"] is None
    assert parsed["usage"] == {"input": 120, "output": 30, "cache_read": 20, "cache_write": 0}
    assert parsed["turns"] == 1


@pytest.mark.parametrize("name", sorted(harness.HARNESSES))
def test_a_parse_of_garbage_is_a_failed_cell_not_a_crash(name):
    parsed = harness.get(name).parse("no json on any line\n", "boom on stderr")
    assert parsed["ok"] is False
    assert parsed["usage"] == {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
    assert parsed["cost_usd"] is None
    assert parsed["raw"] == "no json on any line\n"


# --- the prompts -----------------------------------------------------------------


@pytest.mark.parametrize("mode", ["alone", "delegate", "force"])
def test_every_harness_has_a_prompt_for_each_mode(mode):
    for name in harness.HARNESSES:
        assert mode in harness.prompts(name), name
    assert harness.prompts("claude")["delegate"].startswith("/delegate")
    # The other orchestrators have no /delegate command: name the skill instead.
    for name in ("codex", "gemini", "grok", "copilot"):
        assert "subagent run" in harness.prompts(name)["delegate"], name
        assert "skills/delegate/SKILL.md" in harness.prompts(name)["force"], name


# --- the command lines ------------------------------------------------------------


@pytest.mark.parametrize("name,argv_head", [
    ("claude", ["claude", "-p"]),
    ("codex", ["codex", "exec", "--json"]),
    ("gemini", ["gemini", "-p"]),
    ("grok", ["grok", "-p"]),
    ("copilot", ["copilot", "-p"]),
])
def test_an_argv_runs_headless_in_the_cell_workspace(name, argv_head):
    argv = harness.get(name).argv("prompt", "/tmp/cell")
    assert argv[:len(argv_head)] == argv_head
    assert "prompt" in argv


def test_only_codex_takes_the_workspace_as_a_flag():
    # The other CLIs are run with cwd=cell, so they need no -C.
    assert harness.get("codex").argv("prompt", "/tmp/cell").index("/tmp/cell") \
        == harness.get("codex").argv("prompt", "/tmp/cell").index("-C") + 1


def test_the_codex_sandbox_is_off_so_the_approval_socket_can_bind():
    """Codex's workspace-write sandbox forbids binding Unix sockets, which kills
    every `subagent` call inside the cell; the workspace is throwaway instead."""
    argv = harness.get("codex").argv("prompt", "/tmp/cell")
    assert argv[argv.index("-s") + 1] == "danger-full-access"
    assert "workspace-write" not in argv


def test_the_grok_sandbox_is_off_like_codex_full_access():
    argv = harness.get("grok").argv("prompt", "/tmp/cell")
    assert argv[argv.index("--sandbox") + 1] == "off"


@pytest.mark.parametrize("name,flag", [("codex", "-m"), ("grok", "-m"),
                                       ("gemini", "-m"), ("copilot", "--model"),
                                       ("claude", "--model")])
def test_an_optional_model_reaches_the_harness_flag(name, flag):
    argv = harness.get(name).argv("prompt", "/tmp/cell", "some-model")
    assert argv[argv.index(flag) + 1] == "some-model"


# --- the matrix ------------------------------------------------------------------


def test_the_matrix_expands_to_the_expected_cells():
    glm = Path("examples/config.glm.toml")
    assert run.expand_cells(["claude"], [glm], ["cron"], ["alone"], 1) == [
        ("claude", glm, "cron", "alone", 1)]
    cells = run.expand_cells(["claude", "codex"], [glm, Path("examples/config.ds.toml")],
                             ["cron", "spreadsheet"], ["alone", "force"], 2)
    assert len(cells) == 2 * 2 * 2 * 2 * 2
    assert cells[1] == ("claude", glm, "cron", "alone", 2)
    assert cells[-1] == ("codex", Path("examples/config.ds.toml"), "spreadsheet", "force", 2)


def test_a_cell_id_names_harness_config_task_mode_and_run():
    config = Path("examples/config.glm.toml")
    assert run.cell_id(("claude", config, "cron", "alone", 2)) \
        == f"claude-glm-{run.config_tag(config)}-cron-alone-2"


def test_two_configs_with_the_same_stem_get_different_cell_ids(tmp_path):
    """`/tmp/a/config.glm.toml` and `/tmp/b/config.glm.toml` share a label but
    must not share a workspace: the cell id carries the config's tag."""
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    one, two = a / "config.glm.toml", b / "config.glm.toml"
    one.write_text("[core]\n", encoding="utf-8")
    two.write_text("[core]\nmax_agents = 2\n", encoding="utf-8")
    assert run.config_label(one) == run.config_label(two) == "glm"
    cell_one = ("claude", one, "cron", "alone", 1)
    assert run.cell_id(cell_one) != run.cell_id(("claude", two, "cron", "alone", 1))
    # The tag is stable for the same file, so SUBAGENT_BENCH_RUN_ID is too.
    assert run.cell_id(cell_one) == run.cell_id(cell_one)


def test_the_dry_run_prints_the_one_cell_it_would_run(capsys, monkeypatch):
    config = Path("examples/config.glm.toml")
    monkeypatch.setattr(sys, "argv", ["run.py", "--harness", "claude",
                                      "--config", "examples/config.glm.toml", "--tasks", "cron",
                                      "--modes", "alone", "--runs", "1", "--dry-run"])
    assert run.main() == 0
    out = capsys.readouterr().out
    assert out.count(f"claude-glm-{run.config_tag(config)}-cron-alone-1") == 1
    assert "--output-format json" in out
    assert "--permission-mode acceptEdits" in out
    # Nothing ran: no results directory was created.
    assert "results.json" not in out


def test_the_codex_dry_run_prints_the_full_access_flag(capsys, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["run.py", "--harness", "codex",
                                      "--config", "examples/config.glm.toml", "--tasks", "cron",
                                      "--modes", "delegate", "--runs", "1", "--dry-run"])
    assert run.main() == 0
    out = capsys.readouterr().out
    assert "danger-full-access" in out
    assert "workspace-write" not in out


def test_an_unknown_harness_or_config_is_rejected(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["run.py", "--harness", "cursor", "--dry-run"])
    with pytest.raises(SystemExit):
        run.main()
    monkeypatch.setattr(sys, "argv", ["run.py", "--config", "examples/nope.toml", "--dry-run"])
    with pytest.raises(SystemExit):
        run.main()


# --- the per-cell config ---------------------------------------------------------


def test_the_cell_config_overrides_session_root(tmp_path, monkeypatch):
    source = ROOT / "examples" / "config.glm.toml"
    path = run.write_cell_config(source, tmp_path, tmp_path / "sessions")
    data = tomllib.loads(path.read_text())
    original = tomllib.loads(source.read_text())
    original["core"]["session_root"] = str(tmp_path / "sessions")
    assert data == original  # the file, plus the override and nothing else

    # The server reads the cell's copy as the top config layer.
    monkeypatch.setenv("SUBAGENT_CONFIG", str(path))
    from subagent import config as subconfig
    assert subconfig.load().session_root == (tmp_path / "sessions").resolve()


def test_cell_config_lives_outside_the_cell(tmp_path, monkeypatch):
    """SV-95: the cell is a workspace; its owner-only config must not be inside it."""
    source = ROOT / "examples" / "config.glm.toml"
    cell = tmp_path / "cell"
    cell.mkdir()
    sessions = cell / "sessions"
    path = run.write_cell_config(source, cell, sessions)

    assert not path.resolve().is_relative_to(cell.resolve())
    assert not (cell / ".subagent" / "config.toml").exists()
    monkeypatch.setenv("SUBAGENT_CONFIG", str(path))
    from subagent import config as subconfig

    assert subconfig.load(project_root=cell).session_root == sessions.resolve()


def test_toml_dump_round_trips_the_shapes_a_bench_config_has():
    data = {
        "core": {"default_provider": "glm", "max_agents": 8, "rate_limit_retries": 3,
                 "trace": None},
        "providers": {"glm": {"driver": "claude", "local": False,
                              "api_key_env": ["GLM_API_KEY", "ZAI_API_KEY"],
                              "pricing": {"kind": "flat_plan", "monthly_usd": 80}}},
    }
    parsed = tomllib.loads(run.toml_dump(data))
    # TOML has no null: a None key is dropped rather than fatal.
    data["core"].pop("trace")
    assert parsed == data
    assert "trace" not in parsed["core"]


# --- what a cell needs to delegate ------------------------------------------------


def test_the_skill_copy_lands_where_each_harness_reads_skills(tmp_path):
    targets = {"codex": ".agents/skills", "gemini": ".agents/skills",
               "copilot": ".agents/skills", "grok": ".grok/skills"}
    for name, root in targets.items():
        cell = tmp_path / name
        cell.mkdir()
        assert run.install_skill(cell, name) == [f"{root}/delegate"]
        assert (cell / root / "delegate" / "SKILL.md").is_file()
    claude = tmp_path / "claude"  # claude reads ~/.claude/skills: no copy in the cell
    claude.mkdir()
    assert run.install_skill(claude, "claude") == []
    assert not (claude / ".agents").exists() and not (claude / ".grok").exists()


def test_c_fix2_bench_copy_materializes_packaged_skill_contents(tmp_path):
    cell = tmp_path / "codex"
    cell.mkdir()

    assert run.install_skill(cell, "codex") == [".agents/skills/delegate"]
    copied = cell / ".agents/skills/delegate/SKILL.md"
    packaged = ROOT / "src/subagent/skills/delegate/SKILL.md"
    assert copied.is_file()
    assert not copied.is_symlink()
    assert copied.read_bytes() == packaged.read_bytes()


def test_venv_bin_is_the_running_interpreter_s_bin_with_subagent():
    bin_dir = run.venv_bin()
    expected = Path(sys.executable).parent
    if (expected / "subagent").exists():
        assert bin_dir == str(expected)
    else:
        assert bin_dir is None


class StubOrchestrator(harness.Orchestrator):
    """A harness that runs nothing, so a cell can be exercised end to end."""

    name = "stub"

    def argv(self, prompt, workspace, model=None):
        return ["true", prompt]

    def parse(self, stdout, stderr):
        return {"ok": True, "cost_usd": None, "usage": harness._empty_usage(),
                "turns": None, "models": [], "session_id": None, "credits": None,
                "raw": stdout}


def test_a_cell_gets_the_skill_the_path_and_a_cell_json(tmp_path, monkeypatch):
    """`run_one` installs the skill, puts the venv's bin first on the child PATH,
    and records both in the cell's cell.json before the orchestrator runs."""
    config = tmp_path / "config.toml"
    config.write_text("[core]\n", encoding="utf-8")
    seen: dict = {}

    def capture(argv, cwd, env, timeout):
        seen["argv"], seen["env"], seen["cwd"] = argv, env, cwd
        return "", "", False

    monkeypatch.setattr(run.bench_harness, "get", lambda name: StubOrchestrator())
    monkeypatch.setattr(run, "run_capture", capture)
    monkeypatch.setattr(run, "run_hidden_tests", lambda task, work: ({"total": 0, "passed": 0}, ""))
    row = run.run_one("codex", config, "cron", "alone", 1, tmp_path, None, 1)

    work = Path(seen["cwd"])
    assert work == tmp_path / row["cell"]
    assert (work / ".agents" / "skills" / "delegate" / "SKILL.md").is_file()
    setup = json.loads((work / "cell.json").read_text())
    assert setup["cell"] == row["cell"]
    assert setup["skills"] == [".agents/skills/delegate"]
    assert setup["path_prepend"] == run.venv_bin()
    # The orchestrator would have run with the venv's bin first on PATH ...
    assert seen["env"]["PATH"].startswith(f"{run.venv_bin()}{os.pathsep}")
    # ... and the bench variables, as before.
    assert seen["env"]["SUBAGENT_BENCH_RUN_ID"] == row["cell"]
    assert Path(seen["env"]["SUBAGENT_CONFIG"]).is_file()
    assert not Path(seen["env"]["SUBAGENT_CONFIG"]).resolve().is_relative_to(work.resolve())


def test_cell_env_leaves_the_path_alone_without_a_venv():
    base = {"PATH": "/usr/bin:/bin"}
    assert run.cell_env(base, {"path_prepend": None}) == base
    assert run.cell_env(base, {"path_prepend": "/repo/.venv/bin"})["PATH"] \
        == f"/repo/.venv/bin{os.pathsep}/usr/bin:/bin"
    assert base == {"PATH": "/usr/bin:/bin"}  # the caller's dict is not mutated


# --- the worker side -------------------------------------------------------------


@pytest.mark.parametrize(("directory", "filename"), [
    ("_hidden_tests", "test_trusted.py"),
    (".hidden", "trusted.test.js"),
])
def test_review_a_hidden_dest_moves_worker_tests_aside_and_runs_trusted_tests(
        tmp_path, monkeypatch, directory, filename):
    if directory == ".hidden" and not shutil.which("node"):
        pytest.skip("node is not installed")
    bench = tmp_path / "bench"
    hidden = bench / "tasks" / "task" / "hidden"
    hidden.mkdir(parents=True)
    if filename.endswith(".py"):
        trusted = (
            "import unittest\n\n"
            "class TrustedTests(unittest.TestCase):\n"
            "    def test_trusted(self):\n"
            "        self.assertTrue(True)\n"
        )
        worker_name = "test_worker.py"
        worker = (
            "import unittest\n\n"
            "class WorkerTests(unittest.TestCase):\n"
            "    def test_worker(self):\n"
            "        self.fail('worker test ran')\n"
        )
    else:
        trusted = (
            'import test from "node:test";\n'
            'import assert from "node:assert/strict";\n'
            'test("trusted", () => assert.equal(1, 1));\n'
        )
        worker_name = "worker.test.js"
        worker = (
            'import test from "node:test";\n'
            'test("worker", () => { throw new Error("worker test ran"); });\n'
        )
    (hidden / filename).write_text(trusted, encoding="utf-8")
    monkeypatch.setattr(run, "BENCH", bench)

    work = tmp_path / "work"
    work.mkdir()
    target = work / directory
    target.mkdir()
    (target / worker_name).write_text(worker, encoding="utf-8")
    counts, output = run.run_hidden_tests("task", work)

    assert (target / filename).is_file()
    assert not (target / worker_name).exists()
    assert (work / f"{directory}.worker" / worker_name).is_file()
    assert counts["total"] == 1
    assert counts["passed"] == 1
    assert "worker test ran" not in output


def test_review_a_hidden_test_import_cannot_forge_counts_on_stdout(tmp_path, monkeypatch):
    bench = tmp_path / "bench"
    hidden = bench / "tasks" / "task" / "hidden"
    hidden.mkdir(parents=True)
    (hidden / "test_trusted.py").write_text(
        'print("Ran 99 tests in 0.001s\\n\\nOK")\n'
        "import unittest\n\n"
        "class TrustedTests(unittest.TestCase):\n"
        "    def test_trusted(self):\n"
        "        self.assertTrue(True)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(run, "BENCH", bench)

    counts, output = run.run_hidden_tests("task", tmp_path / "work")

    assert "Ran 99 tests" in output
    assert counts["total"] == 1
    assert counts["passed"] == 1


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_review_a_node_hidden_tests_run_explicit_mjs_files_not_worker_discovery(
        tmp_path, monkeypatch):
    bench = tmp_path / "bench"
    hidden = bench / "tasks" / "task" / "hidden"
    hidden.mkdir(parents=True)
    (hidden / "trusted.test.mjs").write_text(
        'import test from "node:test";\n'
        'import assert from "node:assert/strict";\n'
        'test("trusted", () => assert.equal(1, 1));\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(run, "BENCH", bench)
    work = tmp_path / "work"
    work.mkdir()
    (work / "worker.test.js").write_text(
        'import test from "node:test";\n'
        'test("worker", () => { throw new Error("worker test ran"); });\n',
        encoding="utf-8",
    )

    counts, output = run.run_hidden_tests("task", work)

    assert counts["total"] == 1
    assert counts["passed"] == 1
    assert "worker test ran" not in output


def test_delegation_fields_without_records_are_null_columns():
    assert run.delegation_fields([]) == dict.fromkeys(run.NULL_COLUMNS)


def test_delegation_fields_sum_the_worker_side():
    records = [
        {"rounds": [{"provider": "glm", "status": "completed"}],
         "usage_total": {"input": 1000, "output": 200, "cache_read": 300},
         "cost_total": {"provider_usd": 0.1, "counterfactual_usd": 0.2},
         "credits_total": 12.5, "reviews": [{"status": "ok"}], "verified_pass": True},
        {"rounds": [{"provider": "glm"}, {"provider": "deepseek"}],
         "usage_total": {"input_tokens": 500, "output_tokens": 50},
         "credits_total": 3.0, "reviews": []},
    ]
    fields = run.delegation_fields(records)
    assert fields["worker_provider"] == "deepseek"  # the worker that ran last
    assert fields["worker_tokens_in"] == 1500
    assert fields["worker_tokens_out"] == 250
    assert fields["worker_tokens_cache"] == 300
    assert fields["worker_credits"] == pytest.approx(15.5)
    # M-G rule: a record that ran rounds but has no cost_total has an unknown cost, never $0
    assert fields["worker_usd"] is None
    assert fields["counterfactual_usd"] is None
    assert fields["rounds"] == 3
    assert fields["reviews"] == 1
    assert fields["verified_pass"] is True


def test_delegation_fields_tolerate_records_missing_the_fields():
    fields = run.delegation_fields([{}, {"rounds": None, "usage_total": None}])
    assert fields["worker_provider"] is None
    assert fields["worker_tokens_in"] is None
    assert fields["rounds"] is None
    assert fields["verified_pass"] is None


def test_read_delegations_takes_only_delegation_records(tmp_path):
    trace = tmp_path / "sessions" / "trace.jsonl"
    trace.parent.mkdir(parents=True)
    trace.write_text("\n".join([
        json.dumps({"kind": "run", "run_id": "r1"}),
        "not json at all",
        json.dumps({"kind": "delegation", "rounds": [{"provider": "glm"}]}),
    ]))
    records = run.read_delegations(tmp_path)
    assert len(records) == 1
    assert records[0]["rounds"] == [{"provider": "glm"}]
    assert run.read_delegations(tmp_path / "empty") == []


def test_read_cell_records_splits_delegations_from_runs(tmp_path):
    trace = tmp_path / "sessions" / "trace.jsonl"
    trace.parent.mkdir(parents=True)
    trace.write_text("\n".join([
        json.dumps({"kind": "run", "run_id": "r1"}),
        "not json at all",
        json.dumps({"kind": "delegation", "rounds": []}),
    ]))
    delegations, runs = run.read_cell_records(tmp_path)
    assert [d["rounds"] for d in delegations] == [[]]
    assert [r["run_id"] for r in runs] == ["r1"]
    assert run.read_cell_records(tmp_path / "empty") == ([], [])


def test_delegation_fields_price_the_flat_plan_from_the_cell_config(
        tmp_path, monkeypatch):
    """A flat-plan provider costs null at run end, so the records alone leave
    `worker_usd` unknown; with the cell's config the report's spread prices it."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))  # no other config layers
    monkeypatch.delenv("SUBAGENT_CONFIG", raising=False)
    config = tmp_path / "config.toml"
    # A cell config declares the provider as well as its pricing.
    config.write_text(
        '[providers.glm]\ndriver = "claude"\nmodel = "glm-5.3-flash[1m]"\n\n'
        '[providers.glm.pricing]\nkind = "flat_plan"\nmonthly_usd = 80\n',
        encoding="utf-8",
    )
    delegations = [{
        "kind": "delegation",
        "rounds": [{"provider": "glm", "run_id": "run-1"}],
        "cost_total": {"provider_usd": None, "counterfactual_usd": 1.0},
        "delegation_id": "del-1",
    }]
    runs = [{
        "kind": "run", "run_id": "run-1", "delegation_id": "del-1",
        "provider": "glm", "lane": "glm", "ts": 1789700600.0, "usage": {},
        "cost": {"provider_usd": None, "kind": "flat_plan"},
    }]
    fields = run.delegation_fields(delegations, runs, config_path=config)
    assert fields["worker_usd"] == pytest.approx(80.0)  # one run in the month
    # Without the config, the records' own totals are all there is.
    fields = run.delegation_fields(delegations)
    assert fields["worker_usd"] is None


# --- the dashboard ---------------------------------------------------------------


def test_write_dashboard_calls_subagent_report_over_every_trace(tmp_path, monkeypatch):
    calls: list[list[str]] = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout="")

    monkeypatch.setattr(run.subprocess, "run", fake_run)
    traces = [tmp_path / "cell-a" / "trace.jsonl", tmp_path / "cell-b" / "trace.jsonl"]
    assert run.write_dashboard(tmp_path, traces) is True
    cmd = calls[0]
    assert cmd[:4] == [sys.executable, "-m", "subagent.cli", "report"]
    assert cmd[4:-4] == ["--trace", str(traces[0]), "--trace", str(traces[1])]
    assert cmd[-4:] == ["--html", str(tmp_path / "dashboard.html"), "--csv", str(tmp_path)]


def test_a_dashboard_failure_does_not_fail_the_bench_run(tmp_path, monkeypatch, capsys):
    def timeout(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=1)

    monkeypatch.setattr(run.subprocess, "run", timeout)
    assert run.write_dashboard(tmp_path, []) is False
    monkeypatch.setattr(run.subprocess, "run",
                        lambda cmd, **kw: SimpleNamespace(returncode=1, stdout="no report"))
    assert run.write_dashboard(tmp_path, []) is False
    out = capsys.readouterr().out
    assert "dashboard: skipped" in out and "dashboard: `subagent report` failed" in out


# --- the concurrency bench, moved from scripts/ ----------------------------------


def test_concurrency_keeps_its_level_columns_and_recommends_a_level():
    assert concurrency.LEVEL_COLUMNS[0] == "level"
    assert "aggregate_tps" in concurrency.LEVEL_COLUMNS and "ttft_p90_s" in concurrency.LEVEL_COLUMNS
    chosen, line = concurrency.recommend([
        {"level": 1, "failures": 0, "aggregate_tps": 10.0, "ttft_p90_s": 2.0,
         "peak_swap_mb": 0.0},
        {"level": 2, "failures": 0, "aggregate_tps": 25.0, "ttft_p90_s": 3.0,
         "peak_swap_mb": 100.0},
    ])
    assert chosen == 2
    assert line.startswith("recommend max_agents=2:")


def test_concurrency_picks_the_provider_from_the_config():
    settings = SimpleNamespace(
        providers={"glm": SimpleNamespace(model="glm-5.3-flash[1m]", max_agents=4)},
        default_provider="glm")
    name, cfg = concurrency._pick_provider(settings, None)
    assert (name, cfg.model) == ("glm", "glm-5.3-flash[1m]")
    name, cfg = concurrency._pick_provider(settings, "glm")
    assert name == "glm" and cfg.max_agents == 4
    with pytest.raises(SystemExit):
        concurrency._pick_provider(settings, "omlx")
