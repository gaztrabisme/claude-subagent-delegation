"""Shared pieces of the scale-gate harness: audit log writer, run config, plan builder.

The audit log contract is LOG_SCHEMA.md. Every record here is a counted id, a number or a
fixed word; nothing reads or prints a key or an environment value.
"""

from __future__ import annotations

import gc
import hashlib
import itertools
import json
import os
import stat
import threading
import time
from pathlib import Path
from typing import Any

CONTROL_QUEUE = "gate-control"
ROOTS = ("root-1", "root-2")
REQUESTS_PER_ROOT = 100
L2_PER_ROOT = 10
PAUSED_WORKFLOW = "root-1/l2-00/l3-0"
PAUSE_AFTER = 6  # requests k < 6 in the paused level-3 workflow run before the pause


def lane_queue(lane: str) -> str:
    return f"lane-{lane}"


REAL_BAR = "real mode is barred until package N3f merges (decisions S140)"


ABSENT = "absent"  # the recorded digest of a config path that did not exist


def snapshot_file(path: str | Path) -> bytes | None:
    """The bytes of a regular file read once, with no link followed; None when it is absent.
    A symlink or a non-regular file raises OSError."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise OSError(f"{Path(path).name} is not a regular file")
        return handle.read()


def digest_of(data: bytes | None) -> str:
    return ABSENT if data is None else hashlib.sha256(data).hexdigest()


def file_sha256(path: str | Path) -> str | None:
    """Hex sha256 of a regular file (no link followed), or None when it does not exist."""
    data = snapshot_file(path)
    return None if data is None else hashlib.sha256(data).hexdigest()


def verified_config_snapshots(cfg: dict[str, Any]) -> list[tuple[Path, bytes | None]]:
    """Read each config path once and check it against the recorded digest. Every path must have
    a digest (and no other key may); a missing file is recorded as ABSENT, never as None.
    Raises RuntimeError (file names only) on any mismatch; returns the verified bytes."""
    paths = [str(p) for p in cfg.get("config_paths") or []]
    recorded = cfg.get("config_sha256", {})  # absent is {}; null, a list or a string is refused
    if not isinstance(recorded, dict) or set(recorded) != set(paths):
        raise RuntimeError("config.json holds no matching sha256 for every config file")
    out: list[tuple[Path, bytes | None]] = []
    for path in paths:
        try:
            data = snapshot_file(path)
        except OSError as exc:
            raise RuntimeError(f"config file {Path(path).name} cannot be read safely") from exc
        if recorded[path] != digest_of(data):
            raise RuntimeError(f"config file {Path(path).name} changed since the gate "
                               "resolved it; refusing to start")
        out.append((Path(path), data))
    return out


def real_barred(cfg: dict[str, Any] | None) -> bool:
    """True when the run config asks for real dispatch, which nothing may start yet."""
    return bool(cfg) and cfg.get("dispatch") == "real"


try:
    from subagent.secrets import MIN_SECRET, secret_variants  # noqa: F401 - MIN_SECRET re-exported
except ImportError:  # run as a script from a checkout: the package is under REPO/src
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
    from subagent.secrets import MIN_SECRET, secret_variants  # noqa: F401


_CACHE: dict[Any, Any] = {}


def _config_literals(cfg: dict[str, Any]) -> list[str]:
    """Literal provider api_key values (secrets too). Any failure propagates: no fail-open."""
    if cfg.get("dispatch") != "real":
        return []
    try:
        from subagent import config
    except ImportError:
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
        from subagent import config
    if "config_sha256" in cfg:
        snapshots = verified_config_snapshots(cfg)
    else:  # a config.json from before digests: the redactor only adds secrets, so one read is safe
        snapshots = [(Path(p), snapshot_file(p)) for p in cfg.get("config_paths") or []]
    settings = config.load_blobs(snapshots)
    return [c.api_key_default for c in settings.providers.values()
            if getattr(c, "api_key_default", None)]


_CLAIMS: list[tuple[int, str]] = []  # (token, GATE_CONFIG value) per live real Gate
_CLAIM_BASE: list[str | None] = [None]  # the GATE_CONFIG that was set before the first claim
_CLAIM_LOCK = threading.Lock()
_CLAIM_COUNTER = itertools.count(1)


def claim_gate_config(value: str) -> int:
    """A live real Gate owns GATE_CONFIG: remember what was set before the first Gate, set ours."""
    gc.collect()  # Gates that are already garbage hand their claim back before this one is taken
    with _CLAIM_LOCK:
        if not _CLAIMS:
            _CLAIM_BASE[0] = os.environ.get("GATE_CONFIG")
        token = next(_CLAIM_COUNTER)
        _CLAIMS.append((token, value))
        os.environ["GATE_CONFIG"] = value
        return token


def release_gate_config(token: int) -> None:
    """A Gate went away. Only if the variable still holds its value is it touched: the newest
    remaining Gate's value comes back, or, when none is left, the value from before the first."""
    with _CLAIM_LOCK:
        mine = next((v for t, v in _CLAIMS if t == token), None)
        if mine is None:
            return
        _CLAIMS[:] = [(t, v) for t, v in _CLAIMS if t != token]
        if os.environ.get("GATE_CONFIG") != mine:
            return
        if _CLAIMS:
            os.environ["GATE_CONFIG"] = _CLAIMS[-1][1]
        elif _CLAIM_BASE[0] is None:
            del os.environ["GATE_CONFIG"]
        else:
            os.environ["GATE_CONFIG"] = _CLAIM_BASE[0]


def secret_values() -> list[str]:
    """Key values this process holds, longest first: the env of every declared key name.

    Fails closed: an unreadable or unparsable GATE_CONFIG, or config literals that cannot be
    read, raise (so audit() writes nothing), and a failure is never cached."""
    # with a live real Gate the variable cannot silently vanish: its config still redacts
    path = os.environ.get("GATE_CONFIG") or (_CLAIMS[-1][1] if _CLAIMS else None)
    names: list[str] = []
    literals: list[str] = []
    if path:
        stamp = (path, os.stat(path).st_mtime_ns)
        if stamp not in _CACHE:
            cfg = json.loads(Path(path).read_text(encoding="utf-8"))
            _CACHE[stamp] = (list(cfg.get("key_names") or []), _config_literals(cfg))
        names, literals = _CACHE[stamp]
    values = {os.environ[n] for n in names if os.environ.get(n)} | set(literals)
    return secret_variants(values)


def redact_obj(obj: Any) -> Any:
    """Return obj with every key value in any string replaced (keys of dicts included)."""
    secrets = secret_values()
    if not secrets:
        return obj

    def walk(x: Any) -> Any:
        if isinstance(x, str):
            for secret in secrets:
                x = x.replace(secret, "[redacted]")
            return x
        if isinstance(x, dict):
            return {walk(k): walk(v) for k, v in x.items()}
        if isinstance(x, (list, tuple)):
            return [walk(v) for v in x]
        return x

    return walk(obj)


def audit(kind: str, **fields: Any) -> None:
    """Append one JSONL record. One O_APPEND write per line, safe across processes."""
    path = os.environ["GATE_AUDIT_LOG"]
    record = redact_obj({"ts": time.time(), "type": kind, **fields})
    line = json.dumps(record, separators=(",", ":")) + "\n"
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o644)
    try:
        os.write(fd, line.encode("utf-8"))
    finally:
        os.close(fd)


def load_config() -> dict[str, Any]:
    """The run config the orchestrator wrote; its path is in GATE_CONFIG."""
    return json.loads(Path(os.environ["GATE_CONFIG"]).read_text(encoding="utf-8"))


def build_plan(deepseek_total: int = 20) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Plan entries for every request, and the workflow spec per root.

    Shape per root: root workflow -> 10 level-2 child workflows -> one level-3 child
    workflow each, holding 10 role requests. The level-3 workflow ``root-1/l2-00/l3-0``
    holds the owner decision: requests 0-5 run first, the rest wait for the owner.
    """
    deepseek_idx: dict[str, set[int]] = {}
    for n, root in enumerate(ROOTS):
        share = deepseek_total // len(ROOTS) + (1 if n < deepseek_total % len(ROOTS) else 0)
        deepseek_idx[root] = {
            min(REQUESTS_PER_ROOT - 1, (j * REQUESTS_PER_ROOT) // max(share, 1) + 5)
            for j in range(share)
        }
    entries: list[dict[str, Any]] = []
    specs: dict[str, dict[str, Any]] = {}
    for root in ROOTS:
        l2_nodes = []
        for a in range(L2_PER_ROOT):
            l2_name = f"l2-{a:02d}"
            wf3 = f"{root}/{l2_name}/l3-0"
            ungated: list[dict[str, Any]] = []
            gated: list[dict[str, Any]] = []
            for k in range(REQUESTS_PER_ROOT // L2_PER_ROOT):
                i = a * 10 + k
                is_gated = wf3 == PAUSED_WORKFLOW and k >= PAUSE_AFTER
                entry = {
                    "request_id": f"{root}-r{i:03d}",
                    "lane": "deepseek" if i in deepseek_idx[root] else "omlx",
                    "root_id": root, "workflow_id": wf3, "depth": 3,
                    "gated_by_owner": is_gated,
                }
                entries.append(entry)
                # Mixed priorities as in the spike: root-2's first 30 requests are urgent.
                priority = 1 if root == "root-2" and i < 30 else 4
                (gated if is_gated else ungated).append({**entry, "priority": priority})
            steps: list[dict[str, Any]] = [{"type": "requests", "items": ungated}]
            if gated:
                steps += [{"type": "owner_decision"}, {"type": "requests", "items": gated}]
            l3 = {"name": "l3-0", "steps": steps}
            l2_nodes.append({"name": l2_name, "steps": [{"type": "children", "items": [l3]}]})
        specs[root] = {"root_id": root, "is_root": True,
                       "steps": [{"type": "children", "items": l2_nodes}]}
    return entries, specs
