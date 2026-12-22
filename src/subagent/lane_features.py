"""Discover provider features and compare known nominal prices."""

from .amounts import checked_sum, read_amount
from .container_driver import is_container_lane
from .providers.base import ProviderConfig, lane_refusal


def features(cfg: ProviderConfig) -> list[str]:
    if lane_refusal(cfg):
        return []
    result = ["timeout"]
    if is_container_lane(cfg):
        result.extend(("container", "offline_verify"))
    elif cfg.driver in {"claude", "codex", "dsh", "grok", "antigravity"}:
        result.append("resume")
    if cfg.driver == "claude":
        result.append("max_steps")
    if cfg.local:
        result.append("local")
    return sorted(result)


def cost_key(cfg: ProviderConfig) -> tuple[int, float]:
    kind, values = cfg.pricing.kind, cfg.pricing.values
    if cfg.local and kind == "local" and read_amount(values.get("usd")) == 0:
        return (0, 0.0)
    if kind == "per_token":
        total = checked_sum(values.get(key) for key in ("input", "output"))
        if total is not None:
            return (1, total)
    return (2, 0.0)
