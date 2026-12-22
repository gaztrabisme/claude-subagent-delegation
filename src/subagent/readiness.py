"""Read-only setup checks for doctor/list and a separate live dispatch gate."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import container_driver, health, login_lanes, staging
from .config import Settings
from .providers.base import ProviderConfig
from .vm import ImageLockError, VmConfig, WorktreeRegistry, load_image_lock


def _start_local(command: str, workspace: Path, timeout: float) -> bool:
    """Invoke one owner-installed launcher, without a shell, workspace or provider secrets."""
    root = Path.home() / ".config" / "subagent" / "start.d"
    path = Path(command)
    try:
        if (path.parent != root or path.resolve(strict=True) != path
                or path.is_relative_to(workspace.resolve())):
            return False
        for item in (root, path):
            info = item.stat()
            if info.st_uid != os.getuid() or info.st_mode & 0o022:
                return False
        if not stat.S_ISREG(info.st_mode):
            return False
        result = subprocess.run(
            [str(path)], cwd="/", env={"PATH": os.defpath, "HOME": str(Path.home())},
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=min(10.0, timeout),
        )
        return result.returncode == 0
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return False


def _has_model(payload: object, model: str | None) -> bool:
    data = payload.get("data") if isinstance(payload, dict) else None
    return bool(model) and isinstance(data, list) and any(
        isinstance(item, dict) and item.get("id") == model for item in data
    )


def container_admission(
    cfg: ProviderConfig, workspace: Path, model: str | None, *,
    remaining: Callable[[], float | None], cancelled: Callable[[], bool],
) -> health.Health:
    """Check an upstream before allocation. Only explicit dispatch can start a service."""
    spec = cfg.health
    gate = health.check(cfg)
    budget = remaining()
    seconds = min(spec.cold_load_seconds, budget) if budget is not None else spec.cold_load_seconds
    if gate.unreachable and spec.start_command and seconds > 0 and not cancelled():
        end = time.monotonic() + seconds
        if not _start_local(spec.start_command, workspace, seconds):
            return health.Health(False, None, f"{cfg.name}: owner startup refused or failed")
        while not cancelled() and time.monotonic() < end:
            gate = health.check(cfg)
            if gate.ok:
                break
            time.sleep(max(0.0, min(1.0, end - time.monotonic())))
    elif (gate.ok and gate.cold_load and spec.kind == health.KIND_LLAMACPP
          and spec.warm and gate.base_url and not cancelled()):
        gate = health.warm(cfg, gate.base_url, seconds)
    if not gate.ok or not spec.require_model or cancelled():
        return gate
    key = cfg.api_key()
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    if gate.base_url:
        found = health._http_get(f"{gate.base_url.rstrip('/')}/v1/models", headers)
        if found and found[0] == 200:
            try:
                if _has_model(json.loads(found[1]), model or cfg.model):
                    return gate
            except (ValueError, RecursionError):
                pass
    return health.Health(False, None, f"{cfg.name}: requested model unavailable in /v1/models")


def configured_worktrees(vm: VmConfig) -> WorktreeRegistry:
    """The owner's registry, also used for production dispatch."""
    registry = WorktreeRegistry()
    for path in vm.package_worktrees:
        registry.register(path)
    for path in vm.package_repos:
        registry.register_repo(path)
    return registry


def uses_container(cfg: ProviderConfig) -> bool:
    """Grok and implicit Codex have no container harness."""
    return container_driver.is_container_lane(cfg) and (
        cfg.driver in ("claude", "dsh", "antigravity") or login_lanes.is_codex_lane(cfg)
    )


def _provider_refusal(cfg: ProviderConfig) -> str | None:
    if reason := cfg.unavailable():
        return reason
    if cfg.driver == "dsh" and cfg.extra.get("auth") == "login":
        return "dsh_login_in_container: configure API key authentication for DSH"
    if login_lanes.needs_upstream_key(cfg):
        if not cfg.base_url:
            return "no_base_url: configure base_url for this container provider"
        if not cfg.api_key():
            names = ", ".join(cfg.api_key_envs)
            hint = f"set one of {names}" if names else "configure api_key_env"
            return f"missing API key for provider {cfg.name!r}: {hint}"
    return None


def _image_refusal(vm: VmConfig, workspace: Path, images: tuple[str, str]) -> str | None:
    try:
        lock = vm.lock_path.resolve()
        if lock.is_relative_to(workspace.resolve()) or not lock.is_file():
            return "lock_invalid: set [vm].lock_path to an image lock outside the worktree"
        locked = load_image_lock(lock)
    except (OSError, RuntimeError, ValueError, ImageLockError):
        return "lock_invalid: cannot read the image lock configured in [vm].lock_path"
    for tag in images:
        if tag not in locked:
            return f"image_unlocked: build and lock {tag} with subagent vm build-images"
    return None


def container_setup(
    settings: Settings, workspace: Path, worktrees: WorktreeRegistry | None = None,
) -> dict[str, dict[str, Any]]:
    """Report setup for this target separately from provider availability."""
    providers = [cfg for cfg in settings.providers.values() if uses_container(cfg)]
    if not providers:
        return {}
    vm = settings.vm
    if worktrees is None:
        worktrees = configured_worktrees(vm)
    refusal = settings.workspace_refusal(workspace)
    if not refusal and not workspace.is_dir():
        refusal = f"worktree_missing: {workspace} is not a directory"
    if not refusal and (rejected := worktrees.refusal(workspace)):
        code, detail = rejected
        refusal = (
            f"{code}: {detail}. Use git worktree add and list the main repository "
            "in [vm].package_repos in the owner config."
        )
    target_reason = refusal or staging.verify_only_refusal(workspace, vm.verify_only)
    rows = {}
    for cfg in providers:
        provider_reason = _provider_refusal(cfg)
        setup_reason = provider_reason or target_reason
        verify_image = container_driver.verify_image_tag(cfg, vm)
        if not setup_reason:
            if shutil.which(vm.container_bin) is None:
                setup_reason = f"cli_unavailable: {vm.container_bin!r} is not on PATH"
            else:
                try:
                    worker_image = container_driver.harness_for(cfg).image(cfg, vm)
                except ValueError as exc:
                    setup_reason = str(exc)
                else:
                    setup_reason = _image_refusal(vm, workspace, (worker_image, verify_image))
        row = {
            "workspace_accepted": refusal is None,
            "workspace_reason": refusal,
            "verify_image": verify_image,
            "setup_ready": setup_reason is None,
            "setup_reason": setup_reason,
        }
        if provider_reason:
            row.update(available=False, reason=provider_reason)
        rows[cfg.name] = row
    return rows
