"""Lane roles, families, profiles and role routing (v2.1).

A delegate call may name a role instead of a provider; ``pick_lane`` walks the
role's routing order and returns the first open, contained lane whose family is
not excluded. Profiles are markdown files whose ``## Worker brief`` section is
sent to the worker ahead of the brief.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import container_driver
from .lane_features import cost_key, features

PROFILE_BLOCK_MAX_CHARS = 1500


class ProfileError(ValueError):
    """A lane profile that cannot be read or has no usable worker brief."""


class RouteError(ValueError):
    """No lane can serve a role, with every skipped lane and its reason."""

    def __init__(self, message: str, skipped: list[dict[str, str]] | None = None):
        super().__init__(message)
        self.skipped = list(skipped or [])


@dataclass(frozen=True)
class LanePick:
    role: str | None
    provider: str
    family: str | None
    exclude_family: str | None
    reason: str
    skipped: list[dict[str, str]]
    order: list[str]

    def as_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "provider": self.provider,
            "family": self.family,
            "exclude_family": self.exclude_family,
            "reason": self.reason,
            "skipped": [dict(item) for item in self.skipped],
            "order": list(self.order),
        }


def lane_roles(cfg: Any) -> tuple[str, ...]:
    extra = getattr(cfg, "extra", None) or {}
    return tuple(extra.get("roles") or ())


def lane_family(cfg: Any) -> str | None:
    extra = getattr(cfg, "extra", None) or {}
    family = extra.get("family")
    return family if isinstance(family, str) else None


def lane_profile(cfg: Any) -> str | None:
    extra = getattr(cfg, "extra", None) or {}
    profile = extra.get("profile")
    return profile if isinstance(profile, str) else None


def profile_block(path: str | Path) -> str:
    """The text under the case-insensitive ``## Worker brief`` heading."""
    target = Path(path)
    try:
        text = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ProfileError(f"{target}: cannot read profile: {exc}") from exc
    lines = text.splitlines()
    start = None
    for index, line in enumerate(lines):
        if line.strip().casefold() == "## worker brief":
            start = index + 1
            break
    if start is None:
        raise ProfileError(f"{target}: no '## Worker brief' section")
    body: list[str] = []
    for line in lines[start:]:
        if line.startswith(("# ", "## ")):
            break
        body.append(line)
    block = "\n".join(body).strip()
    if not block:
        raise ProfileError(f"{target}: '## Worker brief' section is empty")
    if len(block) > PROFILE_BLOCK_MAX_CHARS:
        raise ProfileError(
            f"{target}: Worker brief is {len(block)} chars, over the cap of "
            f"{PROFILE_BLOCK_MAX_CHARS}"
        )
    return block


def prefix_brief(provider: str, block: str, prompt: str) -> str:
    return f"## Lane profile ({provider})\n\n{block}\n\n---\n\n{prompt}"


def role_order(settings: Any, role: str) -> list[str]:
    providers = settings.providers
    routing = getattr(settings, "routing", {}) or {}
    order: list[str] = []
    for name in routing.get(role, ()):
        if name in providers and role in lane_roles(providers[name]) and name not in order:
            order.append(name)
    for name, cfg in providers.items():
        if role in lane_roles(cfg) and name not in order:
            order.append(name)
    return order


def _skip_reason(
    cfg: Any,
    view: Mapping[str, Any],
    exclude_family: str | None,
    check: Any,
) -> str | None:
    family = lane_family(cfg)
    if exclude_family is not None and family == exclude_family.strip().casefold():
        return f"family {family!r} is excluded"
    if not container_driver.is_container_lane(cfg):
        return "lane is uncontained (isolation = host)"
    state = view.get("state")
    if state != "open":
        return f"lane state is {state or 'unknown'}"
    slots = view.get("slots")
    free = slots.get("free") if isinstance(slots, Mapping) else None
    if not isinstance(free, int) or isinstance(free, bool) or free <= 0:
        return "no free slot"
    if check is not None:
        refusal = check(cfg)
        if refusal:
            return refusal
    return None


def pick_lane(
    settings: Any,
    snapshot: Mapping[str, Mapping[str, Any]],
    role: str | None,
    exclude_family: str | None = None,
    check: Any = None,
    *,
    require: list[str] | None = None,
    prefer: str = "configured",
) -> LanePick:
    order = role_order(settings, role) if role is not None else list(settings.providers)
    if prefer not in ("configured", "cost"):
        raise RouteError("prefer must be 'configured' or 'cost'")
    if prefer == "cost":
        order.sort(key=lambda name: cost_key(settings.providers[name]))
    if not order:
        raise RouteError(f"no lane declares role {role!r}")
    skipped: list[dict[str, str]] = []
    for name in order:
        cfg = settings.providers[name]
        view = snapshot.get(name) if isinstance(snapshot, Mapping) else None
        view = view if isinstance(view, Mapping) else {}
        missing = sorted(set(require) - set(features(cfg))) if require else []
        if missing:
            reason = "missing capabilities: " + ", ".join(missing)
        else:
            reason = _skip_reason(cfg, view, exclude_family, check)
        if reason is None:
            purpose = f" for role {role!r}" if role is not None else ""
            return LanePick(
                role=role,
                provider=name,
                family=lane_family(cfg),
                exclude_family=exclude_family,
                reason=f"picked {name}: open contained lane{purpose} ({prefer} order)",
                skipped=skipped,
                order=order,
            )
        skipped.append({"provider": name, "reason": reason})
    detail = "; ".join(f"{item['provider']}: {item['reason']}" for item in skipped)
    raise RouteError(
        f"no open contained lane for role {role!r}: {detail}", skipped=skipped
    )


def check_explicit(cfg: Any, role: str | None, exclude_family: str | None) -> str | None:
    if role is not None and role not in lane_roles(cfg):
        return f"provider {cfg.name!r} does not declare role {role!r}"
    if exclude_family is not None and lane_family(cfg) == exclude_family.strip().casefold():
        return f"provider {cfg.name!r} family {lane_family(cfg)!r} is excluded"
    return None


def role_coverage(settings: Any, snapshot: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    roles = sorted({
        role for cfg in settings.providers.values() for role in lane_roles(cfg)
    })
    coverage: dict[str, dict[str, list[str]]] = {}
    for role in roles:
        lanes = role_order(settings, role)
        open_lanes = []
        for name in lanes:
            cfg = settings.providers[name]
            view = snapshot.get(name) if isinstance(snapshot, Mapping) else None
            view = view if isinstance(view, Mapping) else {}
            if _skip_reason(cfg, view, None, None) is None:
                open_lanes.append(name)
        coverage[role] = {"lanes": lanes, "open": open_lanes}
    uncovered = sorted(role for role, info in coverage.items() if not info["open"])
    return {"roles": coverage, "uncovered": uncovered}
