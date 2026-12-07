"""`subagent graph worker` with its default dispatcher builds the Registry-backed production worker and
refuses nothing: there is no real-mode switch to flip. The Temporal worker itself is replaced by a stub
module, so nothing connects anywhere."""

from __future__ import annotations

import argparse
import sys
import types

import pytest

from subagent import cli
from subagent.graph import cli as graph_cli

from ..conftest import make_settings


def _parse(*argv: str) -> argparse.Namespace:
    return cli._parser().parse_args(["graph", "worker", *argv])


@pytest.fixture
def stub_worker(monkeypatch):
    """`subagent.graph.worker` replaced by a recorder (the real one needs a Temporal server)."""
    calls: list[tuple[str, tuple, dict]] = []
    module = types.ModuleType("subagent.graph.worker")

    async def run_registry_worker(*args, **kwargs):
        calls.append(("registry", args, kwargs))

    async def run_worker(*args, **kwargs):
        calls.append(("fake", args, kwargs))

    module.run_registry_worker = run_registry_worker
    module.run_worker = run_worker
    monkeypatch.setitem(sys.modules, "subagent.graph.worker", module)
    monkeypatch.setattr("subagent.graph.temporal_available", lambda: True)
    return calls


def test_the_parser_default_is_the_registry_dispatcher_and_needs_no_extra_flag():
    args = _parse()
    assert args.dispatcher == "registry"
    assert args.fake_script is None
    assert args.command_handler is graph_cli.cmd_graph
    assert vars(args).keys() >= {"dispatcher", "fake_script", "max_tasks", "address", "state_dir",
                                 "task_queue_prefix", "json"}


def test_the_only_dispatcher_choices_are_registry_and_fake():
    worker = _worker_parser()
    action = next(a for a in worker._actions if a.dest == "dispatcher")
    assert tuple(action.choices) == ("registry", "fake")
    with pytest.raises(SystemExit):
        _parse("--dispatcher", "real")


def _worker_parser() -> argparse.ArgumentParser:
    top = cli._parser()
    graph = next(a for a in top._actions if isinstance(a, argparse._SubParsersAction)).choices["graph"]
    verbs = next(a for a in graph._actions if isinstance(a, argparse._SubParsersAction))
    return verbs.choices["worker"]


def test_worker_with_the_default_dispatcher_runs_the_registry_worker_and_refuses_nothing(
        tmp_path, stub_worker):
    settings = make_settings(tmp_path)
    rc = graph_cli._worker(_parse(), settings)
    assert rc == 0
    assert [kind for kind, _a, _k in stub_worker] == ["registry"], stub_worker
    _kind, args, _kwargs = stub_worker[0]
    assert args[0] is settings, "the registry worker did not receive this process's settings"
    assert args[1].state_dir == settings.session_root / "graph"


def test_the_parents_resolved_values_reach_the_registry_worker(tmp_path, stub_worker):
    settings = make_settings(tmp_path)
    state = tmp_path / "state"
    rc = graph_cli._worker(_parse("--address", "127.0.0.1:9", "--state-dir", str(state),
                                  "--task-queue-prefix", "h11", "--max-tasks", "3"), settings)
    assert rc == 0 and len(stub_worker) == 1 and stub_worker[0][0] == "registry"
    gsettings = stub_worker[0][1][1]
    assert (gsettings.address, gsettings.state_dir, gsettings.task_queue_prefix,
            gsettings.worker_max_tasks) == ("127.0.0.1:9", state, "h11", 3)


def test_the_fake_dispatcher_is_the_only_other_path_and_it_never_builds_a_registry(
        tmp_path, stub_worker):
    settings = make_settings(tmp_path)
    script = tmp_path / "fake.json"
    script.write_text("{}")
    with pytest.raises(ValueError, match="--fake-script"):
        graph_cli._worker(_parse("--dispatcher", "fake"), settings)
    assert stub_worker == []
    rc = graph_cli._worker(_parse("--dispatcher", "fake", "--fake-script", str(script)), settings)
    assert rc == 0 and [kind for kind, _a, _k in stub_worker] == ["fake"]


def test_without_the_graph_extra_the_worker_fails_with_an_install_hint_not_a_real_mode_bar(
        tmp_path, monkeypatch):
    monkeypatch.setattr("subagent.graph.temporal_available", lambda: False)
    from subagent.graph import GraphUnavailable

    with pytest.raises(GraphUnavailable, match="graph extra"):
        graph_cli._worker(_parse(), make_settings(tmp_path))
