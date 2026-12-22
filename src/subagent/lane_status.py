"""Persistent lane health, usage and capacity snapshots.

The status file is deliberately separate from ``lane_state.json``. Lane state
contains authoritative quota closures; this file keeps observations from runs
and probes. Updates are atomic and serialized across threads and processes.
"""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import fcntl
import hashlib
import inspect
import json
import os
import re
import stat
import subprocess
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import container_driver, envelope, health
from .config import log
from .lane_state import LaneState
from .providers.base import lane_refusal, os_boundary_refusal
from .roles import lane_family, lane_profile, lane_roles
from .router import clip
from .secrets import redact_secrets
from .telemetry.cost import _offpeak_multiplier
from .telemetry.trace import Trace, open_trace

FILENAME = "lane_status.json"
DETAIL_LIMIT = 300
LOCK_TIMEOUT_SECONDS = 0.75
FUTURE_SKEW_SECONDS = 3600


def _datetime(value: datetime | str | float | int | None = None) -> datetime:
    if value is None:
        return datetime.now(UTC)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(value, UTC)
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        value = value.astimezone()
    return value.astimezone(UTC)


def _iso(value: datetime | str | float | int | None = None) -> str:
    return _datetime(value).isoformat()


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return _datetime(value)
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _reason(code: str | None, detail: str | None, fallback: str) -> str:
    parts = [part.strip() for part in (code, detail) if isinstance(part, str) and part.strip()]
    return ": ".join(parts) if parts else fallback


def _safe_detail(value: Any, redact_keys: tuple[str, ...] = ()) -> str | None:
    if value is None:
        return None
    text = redact_secrets(str(value), redact_keys)
    home = str(Path.home())
    if home and home != "/":
        text = text.replace(home, "~")
    return clip(text, DETAIL_LIMIT)


def _safe_json(value: Any, redact_keys: tuple[str, ...] = ()) -> Any:
    if isinstance(value, str):
        return _safe_detail(value, redact_keys)
    if isinstance(value, list):
        return [_safe_json(item, redact_keys) for item in value]
    if isinstance(value, dict):
        return {
            _safe_detail(str(key), redact_keys): _safe_json(item, redact_keys)
            for key, item in value.items()
        }
    return value


def _refusal_closes(finish_reason: str, code: str | None, detail: str | None) -> bool:
    if finish_reason.lower() == "auth":
        return True
    if finish_reason.lower() != "refused":
        return False
    value = f"{code or ''} {detail or ''}".lower()
    return any(term in value for term in (
        "auth", "401", "403", "api key", "unauthorized", "usage limit", "quota",
        "balance", "1308", "1310", "1313_exhausted", "402", "codex_usage_limit",
        "deepseek_balance",
    ))


class LaneStatusStore:
    """The ``lane_status.json`` store for one shared session root."""

    def __init__(self, session_root: Path, *, redact_keys: tuple[str, ...] = ()):
        self.path = Path(session_root) / FILENAME
        self._thread_lock = threading.Lock()
        self.redact_keys = tuple(redact_keys)
        self.lock_timeout = LOCK_TIMEOUT_SECONDS
        self.probe_timeout = 30.0

    def _load(self) -> dict[str, Any]:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except OSError:
            log.warning("lane status unreadable; update skipped: %s", self.path, exc_info=True)
            raise
        try:
            value = json.loads(raw)
        except (TypeError, ValueError):
            log.warning("lane status is not JSON, treated as empty: %s", self.path)
            return {}
        if not isinstance(value, dict):
            log.warning("lane status is not a JSON object, treated as empty: %s", self.path)
            return {}
        return value

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        acquired = self._thread_lock.acquire(timeout=self.lock_timeout)
        if not acquired:
            raise TimeoutError("timed out acquiring lane status thread lock")
        handle = None
        deadline = time.monotonic() + self.lock_timeout
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handle = open(self.path.with_name(FILENAME + ".lock"), "a")  # noqa: SIM115
            while True:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError as exc:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(
                            "timed out acquiring lane status file lock"
                        ) from exc
                    time.sleep(0.02)
            yield
        finally:
            if handle is not None:
                with contextlib.suppress(OSError):
                    handle.close()
            self._thread_lock.release()

    @staticmethod
    def _lease_path(path: Path, kind: str, lane: str) -> Path:
        token = hashlib.sha256(lane.encode("utf-8")).hexdigest()[:24]
        return path.with_name(f".{FILENAME}.{kind}.{token}.lock")

    @contextlib.contextmanager
    def probe_lease(self, lane: str) -> Iterator[bool]:
        """Claim one stale lane across processes, unless a run currently owns it."""
        probe_handle = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            probe_handle = open(  # noqa: SIM115 - held for the cross-process lease
                self._lease_path(self.path, "probe", lane), "a"
            )
            fcntl.flock(probe_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            if probe_handle is not None:
                probe_handle.close()
            yield False
            return
        busy = self._active_count_locked(lane) > 0
        if busy:
            probe_handle.close()
            yield False
            return
        try:
            yield True
        finally:
            probe_handle.close()

    def _active_count_locked(self, lane: str) -> int:
        """Count live shared active leases; caller holds this lane's probe lock."""
        token = hashlib.sha256(lane.encode("utf-8")).hexdigest()[:24]
        pattern = f".{FILENAME}.active.{token}.*.lock"
        count = 0
        for path in self.path.parent.glob(pattern):
            try:
                handle = open(path, "a")  # noqa: SIM115 - probe active lock state
            except OSError:
                continue
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                count += 1
            finally:
                handle.close()
        return count

    def active_count(self, lane: str) -> int:
        """Best-effort non-blocking count of this lane's runs in all processes."""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            return self._active_count_locked(lane)
        except OSError:
            return 0

    @contextlib.contextmanager
    def active_run(self, lane: str) -> Iterator[None]:
        """Hold a shared lane lease so another process cannot prompt-probe it."""
        probe_handle = active_handle = None
        active_path: Path | None = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            probe_handle = open(  # noqa: SIM115 - held for the cross-process lease
                self._lease_path(self.path, "probe", lane), "a"
            )
            deadline = time.monotonic() + self.probe_timeout + 5.0
            while True:
                try:
                    fcntl.flock(probe_handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    break
                except BlockingIOError as exc:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(
                            "timed out waiting for lane probe to finish"
                        ) from exc
                    time.sleep(0.05)
            active_path = self._lease_path(self.path, "active", lane)
            active_path = active_path.with_name(
                f".{FILENAME}.active.{hashlib.sha256(lane.encode('utf-8')).hexdigest()[:24]}"
                f".{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:12]}.lock"
            )
            active_handle = open(active_path, "a")  # noqa: SIM115 - held for the lane run
            fcntl.flock(active_handle, fcntl.LOCK_SH)
            yield
        finally:
            if active_handle is not None:
                active_handle.close()
                if active_path is not None:
                    with contextlib.suppress(OSError):
                        active_path.unlink(missing_ok=True)
            if probe_handle is not None:
                probe_handle.close()

    def _write(self, value: dict[str, Any]) -> None:
        temporary = self.path.with_name(
            f".{FILENAME}.{os.getpid()}.{threading.get_ident()}.tmp"
        )
        fd = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                fd = None
                json.dump(value, handle, indent=2, ensure_ascii=False)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary, stat.S_IRUSR | stat.S_IWUSR)
            os.replace(temporary, self.path)
        except (OSError, TypeError, ValueError):
            log.warning("could not write lane status %s", self.path, exc_info=True)
            if fd is not None:
                with contextlib.suppress(OSError):
                    os.close(fd)
            with contextlib.suppress(OSError):
                temporary.unlink(missing_ok=True)

    def _update(self, lane: str, update: Callable[[dict[str, Any]], None]) -> None:
        self._update_many({lane: update})

    def _update_many(self, updates: Mapping[str, Callable[[dict[str, Any]], None]]) -> None:
        try:
            with self._locked():
                data = self._load()
                for lane, update in updates.items():
                    entry = data.get(lane)
                    entry = {} if not isinstance(entry, dict) else dict(entry)
                    update(entry)
                    data[lane] = entry
                self._write(_safe_json(data, self.redact_keys))
        except (OSError, TimeoutError):
            log.warning("lane status update skipped after lock/read failure: %s", self.path)

    def harness_record(self, lane: str) -> dict[str, Any]:
        """Return stored harness observations without probing the provider."""
        try:
            record = self._load().get(lane)
        except OSError:
            return {}
        return dict(record) if isinstance(record, dict) else {}

    def record_harness_version(self, lane: str, version: str | None) -> None:
        """Persist the last detected harness version for read-only status views."""
        self._update(lane, lambda entry: entry.update(harness_version=version))

    def record_harness_previous(self, lane: str, version: str | None) -> None:
        """Remember the version present before an operator-triggered update."""
        self._update(lane, lambda entry: entry.update(previous_harness_version=version))

    def record_harness_check(
        self, lane: str, result: Mapping[str, Any], *, version: str | None
    ) -> None:
        """Persist one update check and the version observed alongside it."""
        safe_result = _safe_json(dict(result), self.redact_keys)

        def update(entry: dict[str, Any]) -> None:
            entry["harness_version"] = version
            entry["harness_check"] = safe_result

        self._update(lane, update)

    @staticmethod
    def _observed_time(previous: Any, observed: datetime) -> datetime | None:
        checked = _parse_time(previous)
        if checked is not None and (checked - observed).total_seconds() > FUTURE_SKEW_SECONDS:
            return None
        return checked

    def _run_update(
        self, finish_reason: str, code: str | None, detail: str | None, observed: datetime
    ) -> Callable[[dict[str, Any]], None]:
        safe_detail = _safe_detail(detail, self.redact_keys)
        safe_code = _safe_detail(code, self.redact_keys)
        reason_text = _safe_detail(_reason(safe_code, safe_detail, finish_reason), self.redact_keys)
        success = finish_reason in ("completed", "completed_unverified")
        closed = _refusal_closes(finish_reason, code, detail)

        def update(entry: dict[str, Any]) -> None:
            previous = self._observed_time(entry.get("checked_at"), observed)
            if previous is not None and observed < previous:
                return
            if success or closed:
                entry["checked_at"] = observed.isoformat()
            if success:
                entry.update(state="open", source="run", reason=None)
            elif closed:
                entry.update(state="closed", source="run", reason=reason_text)
            else:
                entry.setdefault("state", "unknown")
                entry["reason"] = reason_text

        return update

    def record_observations(self, observations: list[Mapping[str, Any]]) -> None:
        """Apply several run/probe/usage observations with one locked rewrite."""
        if not observations:
            return
        first = observations[0]
        kind = first.get("kind")
        lane = first.get("lane")
        if not isinstance(lane, str):
            self._apply_observations(observations)
            return
        if kind == "run":
            self.record_run(
                lane, str(first.get("finish_reason") or "error"),
                code=first.get("code"), detail=first.get("detail"), at=first.get("at"),
                _observations=observations,
            )
        elif kind == "probe":
            self.record_probe(
                lane, bool(first.get("ok")), detail=first.get("detail"), at=first.get("at"),
                _observations=observations,
            )
        elif kind == "usage":
            usage = first.get("usage")
            if isinstance(usage, dict):
                self.record_usage(lane, usage, at=first.get("at"), _observations=observations)
            else:
                self._apply_observations(observations)
        else:
            self._apply_observations(observations)

    def _apply_observations(self, observations: list[Mapping[str, Any]]) -> None:
        if not observations:
            return
        by_lane: dict[str, list[Mapping[str, Any]]] = {}
        for observation in observations:
            lane = observation.get("lane")
            if isinstance(lane, str) and lane:
                by_lane.setdefault(lane, []).append(observation)
        updates: dict[str, Callable[[dict[str, Any]], None]] = {}
        for lane, lane_observations in by_lane.items():
            def apply(entry: dict[str, Any], rows=lane_observations) -> None:
                for row in rows:
                    observed = _datetime(row.get("at"))
                    kind = row.get("kind")
                    if kind == "run":
                        self._run_update(
                            str(row.get("finish_reason") or "error"),
                            row.get("code") if isinstance(row.get("code"), str) else None,
                            row.get("detail") if isinstance(row.get("detail"), str) else None,
                            observed,
                        )(entry)
                    elif kind == "probe":
                        previous = self._observed_time(entry.get("checked_at"), observed)
                        if previous is not None and observed < previous:
                            continue
                        ok = bool(row.get("ok"))
                        detail = _safe_detail(row.get("detail"), self.redact_keys)
                        entry.update(
                            checked_at=observed.isoformat(), state="open" if ok else "closed",
                            source="probe", reason=None if ok else (detail or "probe failed"),
                        )
                    elif kind == "usage":
                        previous = self._observed_time(entry.get("usage_at"), observed)
                        if previous is not None and observed < previous:
                            continue
                        usage = row.get("usage")
                        if isinstance(usage, dict):
                            entry["usage"] = _safe_json(usage, self.redact_keys)
                            entry["usage_at"] = observed.isoformat()
            updates[lane] = apply
        self._update_many(updates)

    def record_run(
        self,
        lane: str,
        finish_reason: str,
        *,
        code: str | None = None,
        detail: str | None = None,
        at: datetime | str | float | int | None = None,
        _observations: list[Mapping[str, Any]] | None = None,
    ) -> None:
        """Record a completed run or its latest non-successful observation."""
        observed = _datetime(at)
        self._apply_observations(_observations or [{
            "lane": lane, "kind": "run", "finish_reason": finish_reason,
            "code": code, "detail": detail, "at": observed,
        }])

    def record_probe(
        self,
        lane: str,
        ok: bool,
        *,
        detail: str | None = None,
        at: datetime | str | float | int | None = None,
        _observations: list[Mapping[str, Any]] | None = None,
    ) -> None:
        """Record the outcome of a health or prompt probe."""
        observed = _datetime(at)

        self._apply_observations(_observations or [{
            "lane": lane, "kind": "probe", "ok": ok, "detail": detail, "at": observed,
        }])

    def record_money(self, lane: str, money: Mapping[str, Any]) -> None:
        """Keep the lane's quota money object from the last good agy reading."""
        self._update(lane, lambda entry: entry.__setitem__("money", dict(money)))

    def record_usage(
        self,
        lane: str,
        usage: dict[str, Any],
        *,
        at: datetime | str | float | int | None = None,
        _observations: list[Mapping[str, Any]] | None = None,
    ) -> None:
        """Attach usage data without changing the lane's health state."""
        observed = _datetime(at)

        self._apply_observations(_observations or [{
            "lane": lane, "kind": "usage", "usage": usage, "at": observed,
        }])

    def snapshot(
        self,
        settings: Any,
        *,
        now: datetime | str | float | int | None = None,
        live_by_lane: Mapping[str, int] | None = None,
        count_runs: bool = True,
    ) -> dict[str, dict[str, Any]]:
        """Return one stored status view for every configured provider.

        ``count_runs`` is for callers that do not need the pre-dispatch
        envelope readings: plain lane listings and harness views pass False
        when ``[envelope] lane_plan`` is unset, so they never scan the trace
        just to fill a field nothing reads.
        """
        current = _datetime(now)
        try:
            records = self._load()
        except OSError:
            records = {}
        live = live_by_lane or {}
        ttl = max(0.0, float(getattr(settings, "lane_status_ttl_seconds", 1800)))
        lane_state = LaneState(settings.session_root)
        closures, verified_versions = lane_state.status_entries(now=current)
        spend = _month_spend(settings, current)
        anchors = {}
        for lane_name, lane_cfg in settings.providers.items():
            anchor = _balance_anchor(lane_cfg)
            if anchor is not None and getattr(lane_cfg, "driver", "") != "antigravity":
                anchors[lane_name] = anchor[2].timestamp()
        spent_since = _spend_since(settings, anchors)
        runs = _run_counts(settings, current) if count_runs else None
        result: dict[str, dict[str, Any]] = {}
        for name, cfg in settings.providers.items():
            entry = records.get(name)
            if not isinstance(entry, dict):
                entry = {}
            checked = self._observed_time(entry.get("checked_at"), current)
            state = entry.get("state")
            source = entry.get("source")
            reason = entry.get("reason")
            closed_until = None
            closure = closures.get(name)
            if closure is not None:
                state = "closed"
                source = "closure"
                checked = checked or _parse_time(closure.get("set_at"))
                until = closure.get("closed_until")
                closed_until = until.isoformat() if isinstance(until, datetime) else None
                reason = _reason(closure.get("code"), closure.get("message"), "lane is closed")
            driver = getattr(cfg, "driver", "") or ""
            refusal = os_boundary_refusal(driver) or lane_refusal(cfg)
            if refusal is not None:
                # RR-17 or CG-1: this driver cannot run here, so the lane is
                # closed at read time whatever the stored record says. The
                # refusal is never written back. Only the driver's own name
                # feeds this: a lane whose only gap is "no base URL" stays.
                state = "closed"
                reason = refusal
            if state not in ("open", "closed", "unknown"):
                state = "unknown"
            if source not in ("run", "probe", "closure"):
                source = None
            reason = _safe_detail(reason, self.redact_keys) if isinstance(reason, str) else None
            count = live.get(name, 0)
            count = max(0, int(count)) if isinstance(count, (int, float)) else 0
            count = max(count, self.active_count(name))
            limit = getattr(cfg, "max_agents", None) or settings.max_agents
            cap = getattr(cfg, "extra", {}).get("monthly_usd_cap")
            cap = (
                float(cap)
                if isinstance(cap, (int, float)) and not isinstance(cap, bool)
                else None
            )
            harness_version = entry.get("harness_version")
            if not isinstance(harness_version, str) or not harness_version:
                harness_version = None
            verified_version = verified_versions.get(name)
            harness_state = (
                "unknown" if harness_version is None else
                "verified" if harness_version == verified_version else "unverified"
            )
            result[name] = {
                "state": state,
                "checked_at": checked.isoformat() if checked else None,
                "source": source,
                "reason": reason,
                "closed_until": closed_until,
                "stale": False if closure is not None else (
                    checked is None
                    or (checked - current).total_seconds() > FUTURE_SKEW_SECONDS
                    or (current - checked).total_seconds() > ttl
                ),
                "usage": _safe_json(entry.get("usage"), self.redact_keys)
                if isinstance(entry.get("usage"), dict) else None,
                "slots": {"limit": int(limit), "live": count,
                          "free": max(int(limit) - count, 0)},
                "spend": {"month_usd": spend.get(name), "cap_usd": cap},
                "runs": (
                    runs.get(name, {"day": 0, "week": 0}) if runs is not None
                    else {"day": None, "week": None}
                ),
                "local": bool(getattr(cfg, "local", False)),
                "driver": getattr(cfg, "driver", None),
                "roles": list(lane_roles(cfg)),
                "family": lane_family(cfg),
                "contained": container_driver.is_container_lane(cfg),
                "profile": lane_profile(cfg),
                "harness_version": harness_version,
                "harness_state": harness_state,
                "money": _lane_money(cfg, entry, spent_since, name),
            }
        return result


def lanes_to_probe(snapshot: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """Return stale, idle, non-local lanes for the inexpensive prompt probe."""
    return [
        name
        for name, view in snapshot.items()
        if view.get("stale") is True
        and view.get("source") != "closure"
        and view.get("closed_until") is None
        and view.get("local") is not True
        and isinstance(view.get("slots"), Mapping)
        and int(view["slots"].get("live", 0)) == 0
    ]


def codex_usage(codex_home: Path) -> dict[str, Any] | None:
    """Read a recent Codex rate-limit event, preferring newer session days."""
    root = Path(codex_home) / "sessions"
    try:
        days = sorted((path for path in root.glob("*/*/*") if path.is_dir()), reverse=True)
    except OSError:
        return None
    for day in days:
        try:
            files = sorted(
                day.glob("*.jsonl"), key=lambda path: path.stat().st_mtime_ns, reverse=True
            )
        except OSError:
            continue
        for path in files:
            try:
                size = path.stat().st_size
                with path.open("rb") as handle:
                    handle.seek(max(0, size - 256 * 1024))
                    lines = handle.read().decode("utf-8", "replace").splitlines()
            except OSError:
                continue
            for line in reversed(lines):
                if '"rate_limits"' not in line:
                    continue
                try:
                    record = json.loads(line)
                except (TypeError, ValueError):
                    continue
                if not isinstance(record, dict):
                    continue
                payload = record.get("payload")
                limits = payload.get("rate_limits") if isinstance(payload, dict) else None
                primary = limits.get("primary") if isinstance(limits, dict) else None
                percent = primary.get("used_percent") if isinstance(primary, dict) else None
                if isinstance(percent, bool) or not isinstance(percent, (int, float)):
                    continue
                resets = primary.get("resets_at")
                try:
                    resets_at = datetime.fromtimestamp(float(resets), UTC).isoformat()
                except (TypeError, ValueError, OSError, OverflowError):
                    resets_at = None
                observed = record.get("timestamp")
                try:
                    observed_at = (
                        _iso(observed) if observed is not None else _iso(path.stat().st_mtime)
                    )
                except (TypeError, ValueError, OSError, OverflowError):
                    observed_at = _iso(path.stat().st_mtime)
                return {
                    "kind": "percent",
                    "used_percent": float(percent),
                    "resets_at": resets_at,
                    "observed_at": observed_at,
                }
    return None


# --- the Gemini quota, read from `agy --sandbox -p /usage --output-format json` -----------

GEMINI_USAGE_ARGV = ["agy", "--sandbox", "-p", "/usage", "--output-format", "json"]
GEMINI_USAGE_TIMEOUT_SECONDS = 30.0
GEMINI_USAGE_CACHE_SECONDS = 300.0
GEMINI_STOP_THRESHOLDS = {"weekly": 0.25, "5h": 0.15}
GEMINI_GROUP = "Gemini Models"
# The lane_state.json code a spent-quota closure carries (runs.py writes the
# refusal's own code, e.g. codex_usage_limit).
GEMINI_STOP_CODE = "gemini_quota"
_GEMINI_WINDOWS = ("weekly", "5h")
# window -> (remaining key, reset key) in a parse_gemini_usage result.
_GEMINI_USAGE_KEYS = {
    "weekly": ("weekly_remaining", "weekly_resets_at"),
    "5h": ("five_hour_remaining", "five_hour_resets_at"),
}
_gemini_usage_cache: tuple[float, dict[str, Any]] | None = None
# The groups of the same reading (SV-92), set and dropped together with the cache above.
_agy_groups_cache: list[dict[str, Any]] = []
_gemini_usage_lock = threading.Lock()
# The child allowlist (Settings.base_child_env in config.py): agy needs PATH to be
# found and HOME to read its own login, and nothing else from the server's
# environment. Names carrying a credential are dropped even if allowed.
_GEMINI_ENV_NAMES = ("PATH", "HOME", "LANG", "TERM", "TMPDIR")
_GEMINI_ENV_PREFIXES = ("LC_",)
_GEMINI_SECRET_MARKERS = ("KEY", "TOKEN", "SECRET", "PASSWORD")


def _gemini_child_env() -> dict[str, str]:
    """The minimal environment for the agy probe: the child allowlist, no secrets."""
    return {
        name: value
        for name, value in os.environ.items()
        if value is not None
        and (name in _GEMINI_ENV_NAMES or name.startswith(_GEMINI_ENV_PREFIXES))
        and not any(marker in name.upper() for marker in _GEMINI_SECRET_MARKERS)
    }


def _run_agy_usage(argv: list[str], **kwargs: Any) -> str:
    """stdout of one `agy` call.

    agy runs with its own `--sandbox` and with no outer profile: this probe is not
    wrapped in the server's Seatbelt profile (providers/antigravity.py), so it
    keeps the child environment allowlist instead of the server's whole
    environment, and starts its own session so a signal to the server's process
    group does not reach it. On a timeout `subprocess.run` kills agy itself only;
    a helper process agy started would be left running. `/usage` takes no model
    turn, so agy calls no tools here. None
    of this is wired into anything automatic; see `gemini_usage`.
    """
    timeout = float(kwargs.get("timeout", GEMINI_USAGE_TIMEOUT_SECONDS))
    out = subprocess.run(
        argv, capture_output=True, text=True, timeout=timeout,
        stdin=subprocess.DEVNULL, check=False, env=_gemini_child_env(),
        start_new_session=True,
    )
    return out.stdout or ""


def _gemini_float(value: Any) -> float | None:
    """float(value) for a real number, or None when it is not one or has no
    float form (a 400-digit JSON integer raises OverflowError on float())."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return float(value)
    except OverflowError:
        return None


def _gemini_fraction(value: Any) -> float | None:
    """A real remaining fraction in [0, 1], or None for anything else."""
    fraction = _gemini_float(value)
    if fraction is None or not 0.0 <= fraction <= 1.0:  # also rejects NaN and infinities
        return None
    return fraction


def _group_usage(group: Mapping[str, Any]) -> dict[str, Any] | None:
    """The weekly and 5h reading of one agy usage group, or None for any defect."""
    buckets = group.get("buckets")
    if not isinstance(buckets, list):
        return None
    usage: dict[str, Any] = {"kind": "fraction"}
    for window in _GEMINI_WINDOWS:
        remaining_key, resets_key = _GEMINI_USAGE_KEYS[window]
        bucket = next(
            (item for item in buckets
             if isinstance(item, Mapping) and item.get("window") == window),
            None,
        )
        if bucket is None:
            return None
        fraction = _gemini_fraction(bucket.get("remaining_fraction"))
        resets_at = bucket.get("reset_time")
        if fraction is None or _parse_time(resets_at) is None:
            return None
        usage[remaining_key] = fraction
        usage[resets_key] = resets_at
    return usage


def _usage_groups(obj: Any) -> list[Any] | None:
    """The groups list of a successful agy usage report, or None."""
    if not isinstance(obj, Mapping) or obj.get("status") != "SUCCESS":
        return None
    command = obj.get("command")
    data = command.get("data") if isinstance(command, Mapping) else None
    groups = data.get("groups") if isinstance(data, Mapping) else None
    return groups if isinstance(groups, list) else None


def parse_gemini_usage(obj: Any) -> dict[str, Any] | None:
    """Reduce an agy usage report to the Gemini quota, or None for any defect.

    The "Gemini Models" group is found by name, not position; the "Claude and
    GPT models" group is ignored. Never raises.
    """
    groups = _usage_groups(obj)
    if groups is None:
        return None
    gemini = next(
        (group for group in groups
         if isinstance(group, Mapping) and group.get("name") == GEMINI_GROUP),
        None,
    )
    if gemini is None:
        return None
    return _group_usage(gemini)


def _words(text: str) -> str:
    """Lower-case alphanumeric words joined by one space: 'Claude Opus 5.5' and
    'claude-opus-5-5' both give 'claude opus 5 5'."""
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def parse_agy_groups(obj: Any) -> list[dict[str, Any]]:
    """Every readable group of an agy usage report: name, normalised model
    names (from the description) and its weekly/5h reading. Never raises;
    a defective group is left out, a defective report gives []."""
    result: list[dict[str, Any]] = []
    for group in _usage_groups(obj) or []:
        if not isinstance(group, Mapping) or not isinstance(group.get("name"), str):
            continue
        usage = _group_usage(group)
        if usage is None:
            continue
        description = group.get("description")
        text = description if isinstance(description, str) else ""
        listed = text.split(":", 1)[1] if ":" in text else text
        models = [_words(part) for part in listed.split(",")]
        result.append({
            "name": group["name"], "models": [m for m in models if m], "usage": usage,
        })
    return result


def lane_group(model: Any, groups: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The group whose model list names `model` (words, not position), else the
    Gemini group, else None (S1)."""
    wanted = _words(model) if isinstance(model, str) else ""
    if wanted:
        for group in groups:
            if wanted in group["models"]:
                return group
    return next((group for group in groups if group["name"] == GEMINI_GROUP), None)


def quota_money(group: Mapping[str, Any]) -> dict[str, Any]:
    """The S3 money object of an antigravity lane from its group."""
    usage = group["usage"]
    return {
        "kind": "quota", "group": group["name"],
        "weekly_remaining": usage["weekly_remaining"],
        "weekly_resets_at": usage["weekly_resets_at"],
        "five_hour_remaining": usage["five_hour_remaining"],
        "five_hour_resets_at": usage["five_hour_resets_at"],
    }


def _gemini_below(usage: Mapping[str, Any], window: str) -> bool:
    """True when the bucket's remaining fraction is strictly under its limit.

    An unreadable bucket - a non-number, NaN, a huge integer - is never below.
    """
    remaining_key, _ = _GEMINI_USAGE_KEYS[window]
    remaining = _gemini_float(usage.get(remaining_key))
    return remaining is not None and remaining < GEMINI_STOP_THRESHOLDS[window]


def _gemini_later_reset(usage: Mapping[str, Any]) -> Any:
    """The later of the two reset strings; the lane needs both buckets back."""
    resets = [usage.get(_GEMINI_USAGE_KEYS[window][1]) for window in _GEMINI_WINDOWS]
    known = [value for value in resets if _parse_time(value) is not None]
    if known:
        return max(known, key=_parse_time)
    return next((value for value in resets if isinstance(value, str)), None)


def gemini_stop(usage: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The Gemini lane closure while a quota bucket is under its threshold.

    "Below" is strict, so exactly 0.25 weekly or 0.15 in 5h stays open. When
    both buckets are under, the reason names both and the lane waits for the
    later reset. The input is not mutated.
    """
    if not isinstance(usage, Mapping):
        return None
    under = [window for window in _GEMINI_WINDOWS if _gemini_below(usage, window)]
    if not under:
        return None
    if len(under) == 1:
        window = under[0]
        reason = f"gemini {window} limit below {GEMINI_STOP_THRESHOLDS[window]:.2f}"
        closed_until = usage.get(_GEMINI_USAGE_KEYS[window][1])
    else:
        reason = (
            f"gemini weekly and 5h limits below {GEMINI_STOP_THRESHOLDS['weekly']:.2f}"
            f" and {GEMINI_STOP_THRESHOLDS['5h']:.2f}"
        )
        closed_until = _gemini_later_reset(usage)
    return {"state": "closed", "reason": reason, "closed_until": closed_until}


def gemini_usage(
    *,
    runner: Callable[..., str] | None = None,
    clock: Callable[[], float] | None = None,
) -> dict[str, Any] | None:
    """The Gemini quota from `agy /usage`, or None when it cannot be read.

    `runner(argv, **kwargs)` stands in for the agy child (tests); without one
    the real command runs under a timeout. A good reading is cached for
    GEMINI_USAGE_CACHE_SECONDS; None is never cached, so the next call asks
    agy again. Nothing calls this reader automatically: it is not wired into
    `snapshot`, doctor or `probe_stale_lanes`.
    """
    global _gemini_usage_cache
    tick = clock if clock is not None else time.monotonic
    with _gemini_usage_lock:
        cached = _gemini_usage_cache
    if cached is not None and tick() - cached[0] < GEMINI_USAGE_CACHE_SECONDS:
        return copy.deepcopy(cached[1])
    run = runner if runner is not None else _run_agy_usage
    try:
        text = run(list(GEMINI_USAGE_ARGV), timeout=GEMINI_USAGE_TIMEOUT_SECONDS)
    except Exception:  # noqa: BLE001 - a failed read is simply no reading
        return None
    try:
        # RecursionError: output nested deep enough to exhaust the parser.
        payload = json.loads(text)
    except (TypeError, ValueError, RecursionError):
        return None
    try:
        usage = parse_gemini_usage(payload)
    except Exception:  # noqa: BLE001 - a defect in the report is no reading
        return None
    if usage is None:
        return None
    with _gemini_usage_lock:
        _gemini_usage_cache = (tick(), usage)
        _agy_groups_cache[:] = parse_agy_groups(payload)
    return copy.deepcopy(usage)


def reset_gemini_usage_cache() -> None:
    """Drop the cached Gemini reading so the next call reads agy again."""
    global _gemini_usage_cache
    with _gemini_usage_lock:
        _gemini_usage_cache = None
        _agy_groups_cache.clear()


def _antigravity_lanes(settings: Any) -> list[str]:
    """The configured lane names whose provider driver is antigravity.

    Chosen by driver, never by lane name: a claude lane called "gemini" is not
    one, and an antigravity lane called anything else is.
    """
    providers = getattr(settings, "providers", None)
    if not isinstance(providers, Mapping):
        return []
    return [
        name for name, cfg in providers.items()
        if getattr(cfg, "driver", "") == "antigravity"
    ]


def agy_groups() -> list[dict[str, Any]]:
    """A copy of the groups of the last good agy reading ([] when none)."""
    with _gemini_usage_lock:
        return copy.deepcopy(_agy_groups_cache)


def _close_gemini_quota_lanes(settings: Any, store: LaneStatusStore) -> None:
    """Close each antigravity lane whose own quota group is under a stop limit.

    A lane's group is found from its configured model (lane_group); a lane
    whose group cannot be found is judged by the Gemini group. The reader
    carries its own 300 s cache, so two antigravity lanes in one pass, or two
    passes inside the window, run agy once. A missing reading (agy absent,
    timeout, unparsable output) or no stop changes nothing: no closure is
    written and a healthy reading never reopens a lane. The closure is written
    with close_if_later, so a stop reading only extends: a stale or shorter
    reading cannot reopen a live closure, shorten a longer one, or erase a
    harness_unverified hold. Each lane's quota money object is stored on the
    reading. Called from the lane refresh only.
    """
    lanes = _antigravity_lanes(settings)
    if not lanes:
        return
    usage = gemini_usage()
    if usage is None:
        return
    groups = agy_groups()
    state = LaneState(settings.session_root)
    for name in lanes:
        group = lane_group(getattr(settings.providers[name], "model", None), groups)
        lane_usage = usage
        if group is not None:
            lane_usage = group["usage"]
            store.record_money(name, quota_money(group))
        stop = gemini_stop(lane_usage)
        if not isinstance(stop, Mapping):
            continue
        until = _parse_time(stop.get("closed_until"))
        if until is None:
            continue
        reason = stop.get("reason")
        message = reason if isinstance(reason, str) and reason.strip() else "gemini quota is spent"
        state.close_if_later(name, until, GEMINI_STOP_CODE, message)


def deepseek_balance(payload: Any) -> dict[str, Any] | None:
    """Reduce the DeepSeek balance response to stable usage fields."""
    if not isinstance(payload, Mapping):
        return None
    rows = payload.get("balance_infos")
    if not isinstance(rows, list) or not rows or not isinstance(rows[0], Mapping):
        return None
    row = rows[0]
    try:
        raw_balance = row["total_balance"]
        if isinstance(raw_balance, bool):
            return None
        balance = float(raw_balance)
    except (KeyError, TypeError, ValueError):
        return None
    currency = row.get("currency")
    if not isinstance(currency, str):
        return None
    return {
        "kind": "balance",
        "balance": balance,
        "currency": currency,
        "available": bool(payload.get("is_available")) and balance > 0,
    }


def omlx_usage(payload: Any) -> dict[str, Any] | None:
    """Reduce an oMLX ``/api/status`` object to loaded-model information."""
    if not isinstance(payload, Mapping) or payload.get("status") != "ok":
        return None
    loaded = payload.get("loaded_models")
    loaded_models = [str(model) for model in loaded] if isinstance(loaded, list) else []
    count = payload.get("models_loaded")
    if isinstance(count, bool) or not isinstance(count, int):
        count = len(loaded_models)
    return {"kind": "local", "models_loaded": count, "loaded_models": loaded_models}


def probe_stale_lanes(
    settings: Any,
    store: LaneStatusStore,
    prompt_turn: Callable[[Any, Any], Mapping[str, Any]],
    *,
    live_by_lane: Mapping[str, int] | None = None,
    stop: threading.Event | None = None,
    trace: Trace | None = None,
) -> dict[str, dict[str, Any]]:
    """Refresh stale idle lanes, prompting remote providers and health-checking local ones."""
    store.redact_keys = tuple(dict.fromkeys((
        *store.redact_keys, *getattr(settings, "leaked_keys", ()),
    )))
    # The quota read happens before the first snapshot, on every pass, stale or
    # not, so an antigravity lane is already a closure by the time
    # lanes_to_probe decides what to prompt. It must never stop the refresh.
    try:
        _close_gemini_quota_lanes(settings, store)
    except Exception:  # noqa: BLE001 - an unreadable quota is not a failed refresh
        log.warning("gemini quota closure step skipped", exc_info=True)
    # The probe's own child runs with trace off; its record belongs to the
    # server's trace, so resolve that here rather than from probe_settings.
    probe_trace = trace if trace is not None else open_trace(
        getattr(settings, "trace", None), settings.session_root,
    )
    # Envelope run counts are only consumed by the pre-dispatch check. Keep
    # plain lane probing from scanning the trace when the check is off.
    plan = getattr(settings, "envelope_lane_plan", None)
    count_runs = plan is not None
    envelope_rows = envelope.load_plan(plan) if plan is not None else None
    if not envelope_rows:
        envelope_rows = None
    before = store.snapshot(settings, live_by_lane=live_by_lane, count_runs=count_runs)
    remote = set(lanes_to_probe(before))
    local = {
        name for name, view in before.items()
        if view.get("local") is True and view.get("stale") is True
        and view.get("slots", {}).get("live", 0) == 0
    }
    for name, cfg in settings.providers.items():
        if stop is not None and stop.is_set():
            break
        if name not in remote and name not in local:
            continue
        if name in local and cfg.health.kind == "none":
            continue
        if not _probe_allowed(cfg):
            continue
        with store.probe_lease(name) as leased:
            if not leased or (stop is not None and stop.is_set()):
                continue
            started = time.monotonic()
            latest_snapshot = store.snapshot(
                settings, live_by_lane=live_by_lane, count_runs=count_runs,
            )
            latest = latest_snapshot.get(name, {})
            slots = latest.get("slots", {})
            if (latest.get("stale") is not True or latest.get("source") == "closure"
                    or latest.get("closed_until") is not None
                    or int(slots.get("live", 0)) > 0):
                continue
            if name in local:
                _probe_local(cfg, store, name, trace=probe_trace)
                continue
            # A prompt probe is a run against the same envelope as dispatch.
            # Evaluate it against this lane's latest snapshot, which includes
            # probe records written earlier in this pass, so a shared row
            # spends one budget. A refusal is traced but never observed.
            if envelope_rows is not None:
                row = envelope.row_for(envelope_rows, name)
                if row is not None:
                    reading = envelope.reading_for(row, latest_snapshot)
                    decision = envelope.evaluate(row.rules, reading, lane=name)
                    if decision.level == "refuse":
                        _trace_probe(
                            probe_trace, lane=name, mode="prompt", outcome="refused",
                            tokens=0, cost=None, reason=decision.reason,
                            elapsed=time.monotonic() - started,
                            redact_keys=store.redact_keys,
                        )
                        continue
            timeout = min(float(cfg.run_timeout), store.probe_timeout)
            probe_cfg = dataclasses.replace(cfg, run_timeout=timeout)
            probe_providers = dict(settings.providers)
            probe_providers[name] = probe_cfg
            probe_settings = dataclasses.replace(
                settings, trace="off", providers=probe_providers,
            )
            outcome: Mapping[str, Any] = {}
            try:
                params = inspect.signature(prompt_turn).parameters
                if stop is not None and "stop" in params:
                    outcome = prompt_turn(probe_settings, probe_cfg, stop=stop) or {}
                else:
                    outcome = prompt_turn(probe_settings, probe_cfg) or {}
                if stop is not None and stop.is_set():
                    continue
                ok = bool(outcome.get("ok"))
                detail = outcome.get("error") or outcome.get("state")
                outcome_kind = "ok" if ok else "failed"
            except Exception as exc:  # noqa: BLE001 - a probe failure is a lane observation
                if stop is not None and stop.is_set():
                    continue
                ok, detail = False, str(exc)
                outcome = {}
                outcome_kind = "error"
            tokens, cost = _probe_usage(outcome)
            store.record_probe(name, ok, detail=str(detail) if detail else None)
            _trace_probe(
                probe_trace, lane=name, mode="prompt", outcome=outcome_kind,
                tokens=tokens, cost=cost, reason=None if ok else detail,
                elapsed=time.monotonic() - started,
                redact_keys=store.redact_keys,
            )
            usage = outcome.get("usage") if isinstance(outcome, Mapping) else None
            if cfg.driver == "codex" and not isinstance(usage, dict):
                from .providers.codex import source_codex_home

                usage = codex_usage(source_codex_home())
            if isinstance(usage, dict):
                store.record_usage(name, usage)
    return store.snapshot(settings, live_by_lane=live_by_lane, count_runs=count_runs)


def _probe_allowed(cfg: Any) -> bool:
    """Keep automatic probes away from unavailable, login, or unknown-driver lanes."""
    if cfg.extra.get("auth") == "login":
        return False
    if cfg.unavailable() is not None:
        return False
    try:
        from .providers import for_driver

        for_driver(cfg.driver)
    except (KeyError, ImportError):
        return False
    return True


def _probe_usage(outcome: Mapping[str, Any]) -> tuple[int, dict[str, float] | None]:
    """The probe record's token total and provider cost, from one turn's outcome."""
    total = 0
    for key in ("input_tokens", "output_tokens"):
        value = outcome.get(key)
        if (isinstance(value, (int, float)) and not isinstance(value, bool)
                and value > 0 and value != float("inf")):
            total += int(value)
    cost = None
    raw = outcome.get("cost")
    if isinstance(raw, Mapping):
        amount = raw.get("provider_usd")
        if (isinstance(amount, (int, float)) and not isinstance(amount, bool)
                and amount == amount and amount not in (float("inf"), float("-inf"))):
            cost = {"provider_usd": float(amount)}
    return total, cost


def _trace_probe(
    trace: Trace | None,
    *,
    lane: str,
    mode: str,
    outcome: str,
    tokens: int,
    cost: dict[str, float] | None,
    reason: Any,
    elapsed: float,
    redact_keys: tuple[str, ...] = (),
) -> None:
    """Append one additive probe record; never let a trace problem stop a probe."""
    if trace is None:
        return
    trace.write(
        "probe",
        lane=lane,
        mode=mode,
        outcome=outcome,
        tokens=max(0, int(tokens)),
        cost=cost,
        reason=_safe_detail(reason, redact_keys) if reason else None,
        elapsed_seconds=round(max(0.0, float(elapsed)), 3),
    )


def _probe_local(
    cfg: Any, store: LaneStatusStore, name: str, *, trace: Trace | None = None,
) -> tuple[bool, str | None]:
    """Check a local endpoint without ever starting a model prompt."""
    started = time.monotonic()
    detail = None
    try:
        if cfg.health.kind == "omlx" and cfg.health.url:
            key = cfg.api_key()
            headers = {"Authorization": f"Bearer {key}"} if key else {}
            found = health._http_get(cfg.health.url, headers)
            if found is None:
                ok = False
                detail = f"{name}: status endpoint did not answer"
            elif found[0] != 200:
                ok = False
                detail = f"{name}: status endpoint answered HTTP {found[0]}"
            else:
                try:
                    payload = json.loads(found[1].decode("utf-8", "replace"))
                except (TypeError, ValueError):
                    payload = None
                usage = omlx_usage(payload)
                ok = usage is not None
                detail = None if ok else f"{name}: status is not ok"
                if usage is not None:
                    store.record_usage(name, usage)
        else:
            status = health.check(cfg)
            ok, detail = status.ok, status.message or None
    except Exception as exc:  # noqa: BLE001 - record a health failure, do not stop other lanes
        ok, detail = False, str(exc)
    store.record_probe(name, ok, detail=detail)
    _trace_probe(
        trace, lane=name, mode="health", outcome="ok" if ok else "failed",
        tokens=0, cost=None, reason=None if ok else detail,
        elapsed=time.monotonic() - started, redact_keys=store.redact_keys,
    )
    return ok, detail


_SPEND_CACHE_LOCK = threading.Lock()
_SPEND_CACHE: dict[str, dict[str, Any]] = {}


def _spend_event(line: bytes, providers: Mapping[str, Any]) -> tuple[str, float, float] | None:
    """(lane, epoch seconds, USD) of one trace line that carries provider spend, else None."""
    if b'"kind"' not in line or (b'"run"' not in line and b'"probe"' not in line):
        return None
    try:
        record = json.loads(line)
    except (TypeError, ValueError):
        return None
    if not isinstance(record, dict) or record.get("kind") not in ("run", "probe"):
        return None
    if record.get("kind") == "probe" and record.get("mode") != "prompt":
        return None
    lane = record.get("lane")
    if lane not in providers:
        return None
    try:
        stamp = float(record.get("ts"))
    except (TypeError, ValueError):
        return None
    cost = record.get("cost")
    amount = cost.get("provider_usd") if isinstance(cost, dict) else None
    if amount is None and record.get("native_usage") is True:
        amount = record.get("cash_usd")
    if isinstance(amount, (int, float)) and not isinstance(amount, bool):
        return lane, stamp, float(amount)
    return None


def _spend_record(line: bytes, providers: Mapping[str, Any], now: datetime,
                  totals: dict[str, float]) -> None:
    event = _spend_event(line, providers)
    if event is None:
        return
    lane, stamp, amount = event
    try:
        event_at = datetime.fromtimestamp(stamp, now.tzinfo)
    except (ValueError, OSError, OverflowError):
        return
    if (event_at.year, event_at.month) != (now.year, now.month):
        return
    totals[lane] = totals.get(lane, 0.0) + amount


def _trace_path(settings: Any) -> Path | None:
    """The trace file of the settings, or None when tracing is off."""
    raw_path = settings.trace
    if raw_path is None:
        return Path(settings.session_root) / "trace.jsonl"
    if str(raw_path).strip().lower() in ("off", "0", "false", ""):
        return None
    return Path(raw_path).expanduser()


def _spend_since(settings: Any, anchors: Mapping[str, float]) -> dict[str, float]:
    """USD spent per lane since its anchor (epoch seconds); one pass over the trace."""
    path = _trace_path(settings)
    totals = dict.fromkeys(anchors, 0.0)
    if path is None or not anchors:
        return totals
    try:
        with path.open("rb") as handle:
            for line in handle:
                event = _spend_event(line, anchors)
                if event is not None and event[1] >= anchors[event[0]]:
                    totals[event[0]] += event[2]
    except OSError:
        pass
    return totals


def _balance_anchor(cfg: Any) -> tuple[float, str, datetime] | None:
    """(anchor_usd, anchor_at as configured, parsed time) of a valid [balance] table, else None."""
    table = getattr(cfg, "extra", {}).get("balance")
    if not isinstance(table, Mapping):
        return None
    usd = table.get("anchor_usd")
    at = table.get("anchor_at")
    when = _parse_time(at)
    if isinstance(usd, bool) or not isinstance(usd, (int, float)) or when is None:
        return None
    return float(usd), str(at), when


def _lane_money(
    cfg: Any, entry: Mapping[str, Any], spent: Mapping[str, float], name: str,
) -> dict[str, Any]:
    """The S3 money object of one lane; never raises, never invents a value."""
    if getattr(cfg, "driver", "") == "antigravity":
        stored = entry.get("money")
        if isinstance(stored, dict) and stored.get("kind") == "quota":
            return dict(stored)
        return {"kind": "unknown"}
    anchor = _balance_anchor(cfg)
    if anchor is not None:
        since = spent.get(name, 0.0)
        return {
            "kind": "balance", "anchor_usd": anchor[0], "anchor_at": anchor[1],
            "spent_since_usd": since, "remaining_usd": anchor[0] - since,
        }
    if getattr(cfg, "local", False):
        return {"kind": "local", "remaining_usd": None}
    return {"kind": "unknown"}


_RUN_CACHE_LOCK = threading.Lock()
_RUN_CACHE: dict[str, dict[str, Any]] = {}
_RUN_CHUNK_BYTES = 256 * 1024
_RUN_DAY_SECONDS = 86400.0
_RUN_WEEK_SECONDS = 7 * 86400.0


def _run_event(line: bytes) -> tuple[float, str] | None:
    """(timestamp, lane) for one run-counting record, or None for anything else."""
    if b'"kind"' not in line or (b'"run"' not in line and b'"probe"' not in line):
        return None
    try:
        record = json.loads(line)
    except (TypeError, ValueError):
        return None
    if not isinstance(record, dict):
        return None
    kind = record.get("kind")
    if kind == "probe":
        # A prompt probe that was actually attempted is one run against the
        # lane. A refused probe, a health probe, or an unobserved lease is not.
        if (record.get("mode") != "prompt"
                or record.get("outcome") not in ("ok", "failed", "error")):
            return None
    elif kind == "run":
        codes = record.get("refused_codes")
        if (
            record.get("refusal_code") == "envelope"
            and record.get("finish_reason") == "no_lane"
            and ("refused_codes" not in record
                 or (isinstance(codes, list) and all(c == "envelope" for c in codes)))
        ):
            # Refused at admission by the envelope and no lane took the run: it
            # never ran, so it does not use up any lane's run caps. A fallback
            # lane that ran after an envelope refusal still counts.
            return None
    else:
        return None
    lane = record.get("lane")
    if not isinstance(lane, str):
        return None
    try:
        return float(record.get("ts")), lane
    except (TypeError, ValueError):
        return None


def _run_age(ts: float, now: datetime) -> float | None:
    """Seconds since a run record, or None when its timestamp is unusable."""
    try:
        event_at = datetime.fromtimestamp(ts, now.tzinfo)
        return (now - event_at).total_seconds()
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _run_is_recent(ts: float, now: datetime) -> bool:
    """Whether a run event belongs in the seven-day cache window.

    A record written moments ago can carry a timestamp a fraction of a second
    ahead of ``now`` (its ``ts`` is rounded), so allow the same clock skew the
    status store tolerates instead of dropping it from the cache forever.
    """
    age = _run_age(ts, now)
    return age is not None and -FUTURE_SKEW_SECONDS <= age <= _RUN_WEEK_SECONDS


def _run_counts(settings: Any, now: datetime) -> dict[str, dict[str, int]] | None:
    """Run records per lane in the last day and week, from a cached trace tail.

    Only the last seven days of ``run`` events are kept, so the cache and the
    per-snapshot loop stay bounded no matter how long the trace grows. The
    trace is tailed in bounded chunks; an incomplete last line is carried to
    the next read instead of re-reading the whole file. None means the trace is
    off or unreadable; an empty mapping means it was read and holds no recent
    run records.
    """
    raw_path = settings.trace
    if raw_path is None:
        path: Path | None = Path(settings.session_root) / "trace.jsonl"
    elif str(raw_path).strip().lower() in ("off", "0", "false", ""):
        path = None
    else:
        path = Path(raw_path).expanduser()
    if path is None:
        return None
    try:
        info = path.stat()
    except FileNotFoundError:
        return {}
    except OSError:
        return None
    key = str(path.resolve())
    try:
        with _RUN_CACHE_LOCK:
            cached = _RUN_CACHE.get(key)
            reset = (
                cached is None
                or cached["device"] != info.st_dev
                or cached["inode"] != info.st_ino
                or info.st_size < cached["seen_size"]
                or (info.st_size == cached["seen_size"]
                    and info.st_mtime_ns != cached["mtime_ns"])
            )
            if reset:
                cached = {
                    "device": info.st_dev, "inode": info.st_ino, "offset": 0,
                    "seen_size": 0, "mtime_ns": 0, "pending": b"", "events": [],
                }
            with path.open("rb") as handle:
                # ``offset`` is the start of the incomplete line carried from
                # the previous read; seek there and rebuild it from disk
                # rather than prepending the cached copy as well.
                handle.seek(cached["offset"])
                pending = b""
                while True:
                    chunk = handle.read(_RUN_CHUNK_BYTES)
                    if not chunk:
                        break
                    lines = (pending + chunk).splitlines(keepends=True)
                    pending = b""
                    if lines and not lines[-1].endswith((b"\n", b"\r")):
                        pending = lines.pop()
                    for line in lines:
                        event = _run_event(line)
                        if event is not None and _run_is_recent(event[0], now):
                            cached["events"].append(event)
                    cached["offset"] = handle.tell() - len(pending)
                cached["seen_size"] = handle.tell()
                cached["pending"] = pending
                cached["mtime_ns"] = os.fstat(handle.fileno()).st_mtime_ns
            # Prune on read as well as on append: a snapshot later than the
            # one that filled the cache must not keep older events around.
            cached["events"] = [
                event for event in cached["events"] if _run_is_recent(event[0], now)
            ]
            _RUN_CACHE[key] = cached
            events = list(cached["events"])
    except OSError:
        return None
    counts: dict[str, dict[str, int]] = {}
    for ts, lane in events:
        age = _run_age(ts, now)
        if age is None or age < -FUTURE_SKEW_SECONDS or age > _RUN_WEEK_SECONDS:
            continue
        entry = counts.setdefault(lane, {"day": 0, "week": 0})
        if age <= _RUN_DAY_SECONDS:
            entry["day"] += 1
        if age <= _RUN_WEEK_SECONDS:
            entry["week"] += 1
    return counts


def _month_spend(settings: Any, now: datetime) -> dict[str, float | None]:
    """Read current-month lane costs, tailing only bytes added since last snapshot."""
    providers = settings.providers
    priced: dict[str, bool] = {name: _has_price(cfg) for name, cfg in providers.items()}
    path = _trace_path(settings)
    totals: dict[str, float] = {}
    if path is not None:
        key = str(path.resolve())
        month = (now.year, now.month)
        try:
            info = path.stat()
            with _SPEND_CACHE_LOCK:
                cached = _SPEND_CACHE.get(key)
                reset = (
                    cached is None
                    or cached["month"] != month
                    or cached["device"] != info.st_dev
                    or cached["inode"] != info.st_ino
                    or info.st_size < cached["offset"]
                    or (info.st_size == cached["seen_size"]
                        and info.st_mtime_ns != cached["mtime_ns"])
                )
                if reset:
                    cached = {
                        "month": month, "device": info.st_dev, "inode": info.st_ino,
                        "offset": 0, "seen_size": 0, "mtime_ns": 0,
                        "pending": b"", "totals": {},
                    }
                with path.open("rb") as handle:
                    handle.seek(cached["offset"])
                    chunk = handle.read()
                raw = cached["pending"] + chunk
                lines = raw.splitlines(keepends=True)
                pending = b""
                if lines and not lines[-1].endswith((b"\n", b"\r")):
                    pending = lines.pop()
                for line in lines:
                    _spend_record(line, providers, now, cached["totals"])
                cached["offset"] = info.st_size - len(pending)
                cached["seen_size"] = info.st_size
                cached["mtime_ns"] = info.st_mtime_ns
                cached["pending"] = pending
                _SPEND_CACHE[key] = cached
                totals = dict(cached["totals"])
        except OSError:
            pass
    return {
        name: totals[name] if name in totals else (0.0 if priced[name] else None)
        for name in providers
    }


def _has_price(cfg: Any) -> bool:
    """Whether configured pricing contains enough information to price a run."""
    kind = cfg.pricing.kind
    values = cfg.pricing.values
    fields = {
        "per_token": ("input", "output", "cache_read"),
        "credits": ("usd_per_credit",),
        "local": ("usd",),
    }.get(kind)
    if fields is None:
        return False
    for field in fields:
        value = values.get(field)
        try:
            if value is None or float(value) < 0:
                return False
        except (TypeError, ValueError):
            return False
    # A present but invalid multiplier prices no run: the lane is unpriced
    # and its month spend fails closed (None), never 0.0.
    return not (kind == "per_token" and "offpeak_multiplier" in values
                and _offpeak_multiplier(values["offpeak_multiplier"]) is None)
