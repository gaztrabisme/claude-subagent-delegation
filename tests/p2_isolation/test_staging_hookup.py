"""copy_in and copy_out through the slot volume, and the BridgeProxy hookup (S228b).

Files reach the VM only inside the per-slot volume (a helper container streams a tar over
`container exec`; there is no host bind mount) and come back only into the one dedicated
worktree named at create time, through staging.copy_out.
"""

from __future__ import annotations

import contextlib
import inspect
import re

import pytest

from subagent.bridge_proxy import BridgeProxy, Route, _source_allowed
from subagent.staging import CopyOutReport, Manifest, SecretFound, StagingError
from subagent.vm import AppleContainerBackend, IsolationError
from tests.conftest import git_add_all

from .conftest import TOKEN, new_slot


@pytest.fixture
def vm(backend, worktree):
    return new_slot(backend, worktree)


def leftovers(backend_cfg):
    state = backend_cfg.state_dir
    return sorted(p.name for p in state.rglob("*")) if state and state.exists() else []


def test_copy_in_puts_the_files_in_the_volume_and_returns_the_manifest(backend, vm, fake):
    manifest = backend.copy_in(vm)
    assert isinstance(manifest, Manifest)
    assert set(manifest) == {"src/a.py", "src/b.py", "tests/test_a.py", "README.md"}
    vol = fake.volume_dir(vm.volume)
    assert (vol / "src" / "a.py").read_text() == "print('a')\n"
    assert not (vol / ".git").exists()
    assert vm.baseline is manifest


def test_copy_in_hands_ownership_to_the_worker_user_after_extracting(backend, vm, fake):
    backend.copy_in(vm)
    execs = fake.subs("exec")
    kinds = [c["command"][0] for c in execs]
    assert kinds.index("tar") < kinds.index("chown")
    chown = fake.state_json()["chown"]
    assert chown and chown[-1]["args"] == ["-h", "-R", "1000:1000", "/workspace"]


def test_transfer_helper_is_networkless_volume_only_and_gone_afterwards(backend, vm, fake):
    backend.copy_in(vm)
    (helper,) = fake.named_runs("subagent-xfer-")
    parsed = helper["parsed"]
    assert parsed["other"]["network"] == "none"
    assert "-d" in parsed["bools"]
    assert parsed["volumes"] == ["subagent-vol-1:/workspace"] and parsed["mounts"] == []
    assert parsed["image"] == "subagent-claude:v1"
    assert "subagent-xfer-1" not in fake.state_json()["containers"]


def test_copy_in_refuses_a_worktree_holding_a_secret_and_nothing_reaches_the_volume(
        backend, vm, fake, worktree, cfg):
    (worktree / "src" / "oops.py").write_text("KEY = 'AKIAABCDEFGHIJKLMNOP'\n")
    git_add_all(worktree)
    with pytest.raises(SecretFound):
        backend.copy_in(vm)
    assert list(fake.volume_dir(vm.volume).rglob("*")) == []
    assert fake.subs("exec") == []
    assert fake.state_json()["containers"] == {}
    assert vm.baseline is None
    assert leftovers(cfg) == []


def test_copy_in_leaves_no_staging_copy_on_the_host(backend, vm, cfg):
    backend.copy_in(vm)
    assert leftovers(cfg) == []


def test_copy_in_skips_the_dotenv_the_staging_layer_excludes(backend, vm, fake, worktree):
    (worktree / ".env").write_text("A=1\n")
    manifest = backend.copy_in(vm)
    assert ".env" not in manifest
    assert not (fake.volume_dir(vm.volume) / ".env").exists()


def test_copy_out_has_no_destination_parameter(backend):
    params = set(inspect.signature(AppleContainerBackend.copy_out).parameters)
    assert not params & {"dst", "dest", "destination", "target", "path", "worktree"}
    assert {"vm", "allowed_write_paths"} <= params


def test_copy_out_applies_allowed_changes_to_the_dedicated_worktree_only(
        backend, vm, fake, worktree, decoy):
    backend.copy_in(vm)
    vol = fake.volume_dir(vm.volume)
    (vol / "src" / "a.py").write_text("print('changed')\n")
    (vol / "src" / "new.py").write_text("print('new')\n")
    (vol / "tests" / "test_a.py").write_text("def test_a():\n    assert False\n")
    report = backend.copy_out(vm, allowed_write_paths=["src/**"])
    assert isinstance(report, CopyOutReport)
    assert (worktree / "src" / "a.py").read_text() == "print('changed')\n"
    assert (worktree / "src" / "new.py").read_text() == "print('new')\n"
    assert (worktree / "tests" / "test_a.py").read_text() == "def test_a():\n    assert True\n"
    assert "tests/test_a.py" in report.refused
    assert sorted(report.applied) == ["src/a.py", "src/new.py"]
    assert (decoy / "keep.txt").read_text() == "untouched\n"
    assert sorted(p.name for p in decoy.iterdir()) == ["keep.txt"]


def test_copy_out_without_copy_in_is_refused(backend, vm):
    with pytest.raises(IsolationError) as err:
        backend.copy_out(vm, allowed_write_paths=["src/**"])
    assert err.value.reason == "no_baseline"


def test_copy_out_only_reads_from_the_volume(backend, vm, fake):
    backend.copy_in(vm)
    before = len(fake.subs("exec"))
    backend.copy_out(vm, allowed_write_paths=["src/**"])
    new = fake.subs("exec")[before:]
    assert new and all(c["command"][0] == "tar" for c in new)
    extract = re.compile(r"^-?[a-zA-Z]*x[a-zA-Z]*$|^--extract$")
    assert not any(extract.match(a) for c in new for a in c["command"][1:])
    assert "subagent-xfer-1" not in fake.state_json()["containers"]


def test_copy_out_leaves_no_staging_copy_on_the_host(backend, vm, fake, cfg):
    backend.copy_in(vm)
    (fake.volume_dir(vm.volume) / "src" / "a.py").write_text("changed\n")
    backend.copy_out(vm, allowed_write_paths=["src/**"])
    assert leftovers(cfg) == []


@pytest.mark.parametrize("member", [
    {"name": "../escape.txt", "data": "pwned"},
    {"name": "src/../../escape.txt", "data": "pwned"},
    {"name": "ABSOLUTE", "data": "pwned"},
    {"name": "src/link", "type": "symlink", "linkname": "/etc/passwd"},
    {"name": "src/pipe", "type": "fifo"},
])
def test_hostile_tar_members_never_escape_or_land_in_the_worktree(
        backend, vm, fake, worktree, tmp_path, cfg, member):
    backend.copy_in(vm)
    if member["name"] == "ABSOLUTE":
        member = {**member, "name": str(tmp_path / "escape.txt")}
    fake.scenario(evil_members=[member])
    snapshot = {p.relative_to(worktree): (p.read_text() if p.is_file() else None)
                for p in worktree.rglob("*") if not p.is_symlink()}
    with contextlib.suppress(IsolationError, StagingError):
        backend.copy_out(vm, allowed_write_paths=["**"])
    assert not list(tmp_path.rglob("escape.txt"))
    assert not any(p.is_symlink() for p in worktree.rglob("*"))
    after = {p.relative_to(worktree): (p.read_text() if p.is_file() else None)
             for p in worktree.rglob("*")}
    assert after == snapshot
    assert leftovers(cfg) == []


def test_copy_out_refuses_to_follow_the_worktree_onto_a_main_checkout_later(
        backend, vm, worktree, fake):
    # the dedicated worktree is fixed at create time: swapping .git for a directory afterwards
    # (a main checkout) must make copy_out refuse rather than write into it
    backend.copy_in(vm)
    (worktree / ".git").unlink()
    (worktree / ".git").mkdir()
    (fake.volume_dir(vm.volume) / "src" / "a.py").write_text("changed\n")
    with pytest.raises(IsolationError):
        backend.copy_out(vm, allowed_write_paths=["src/**"])
    assert (worktree / "src" / "a.py").read_text() == "print('a')\n"


def test_bridge_proxy_binds_the_slot_gateway_with_the_slot_token_and_subnet(backend, vm):
    routes = [Route(name="api", upstream_base="https://api.example.com", allow=[],
                    inject_headers={})]
    proxy = backend.bridge_proxy(vm, routes, max_request_bytes=1 << 20,
                                 max_response_bytes=1 << 22, max_requests=100, max_tokens=10_000)
    assert isinstance(proxy, BridgeProxy)
    assert (proxy.bind_host, proxy.bind_port) == ("10.77.1.1", 8787)
    assert proxy.slot_token == TOKEN
    assert proxy.allowed_sources == ["10.77.1.0/29"]
    assert _source_allowed(proxy, "10.77.1.2") is True
    for stranger in ("10.77.2.2", "10.77.1.9", "192.0.2.5", "127.0.0.1"):
        assert _source_allowed(proxy, stranger) is False
    assert not proxy._server, "the backend builds the proxy, the caller starts it"


def test_bridge_proxy_requires_explicit_caps(backend, vm):
    with pytest.raises(TypeError):
        backend.bridge_proxy(vm, [])


def test_the_only_route_the_worker_is_given_is_that_proxy(backend, vm, fake):
    backend.run(vm, ["true"])
    env = dict(e.split("=", 1) for e in fake.worker_runs()[0]["parsed"]["env"])
    assert env["ANTHROPIC_BASE_URL"] == f"http://{vm.gateway}:{vm.proxy_port}"
    assert not [n for n in env if n.upper() in {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"}]
    assert fake.worker_runs()[0]["parsed"]["other"]["network"] == vm.network
