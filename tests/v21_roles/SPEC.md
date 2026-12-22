# v2.1 lane roles, families, profiles and role routing

Goal: wiki/goals/2026-12-19-lanes.md, step 3. A `delegate` call may name a role
(builder / reviewer / security-attacker ...) instead of a provider; the server picks an
open, contained lane for that role, never one whose family is excluded, and prefixes the
brief with the lane's profile block. No learning loop.

## Config (src/subagent/config.py)

- Provider keys (additive; configs without them load exactly as before):
  - `roles = ["builder", "reviewer"]`: list of strings, each matching `^[a-z][a-z0-9-]{0,39}$`.
    Stored as `cfg.extra["roles"]` (a tuple). Absent: no `"roles"` key in `extra`.
  - `family = "qwen"`: one string matching the same pattern. Stored as `cfg.extra["family"]`.
  - `profile = "~/x/omlx.md"`: a path; `~` is expanded; after expansion it must be absolute,
    otherwise ConfigError. Stored as `cfg.extra["profile"]` (str). A missing file is not an
    error at load (it may be read on dispatch); add a warning to `settings.warnings`.
  - Bad types or values raise `ConfigError` naming the provider.
- `[routing]` table: `<role> = ["provider", ...]`, the preference order for that role.
  Stored as `Settings.routing: dict[str, tuple[str, ...]]` (default empty). Each name must be a
  configured provider that declares that role, else ConfigError.

## New module src/subagent/roles.py

- `PROFILE_BLOCK_MAX_CHARS = 1500`.
- `class ProfileError(ValueError)`, `class RouteError(ValueError)` (with `.skipped`).
- `lane_roles(cfg) -> tuple[str, ...]`, `lane_family(cfg) -> str | None`,
  `lane_profile(cfg) -> str | None` read `cfg.extra`.
- `profile_block(path) -> str`: the text under the heading line `## Worker brief`
  (case-insensitive) up to the next line starting with `# ` or `## `, stripped. Missing file,
  missing section, empty section, or a block longer than PROFILE_BLOCK_MAX_CHARS raise
  ProfileError (the message names the path; the over-cap message names the cap).
- `prefix_brief(provider, block, prompt) -> str`: the block first, then the prompt, e.g.
  `"## Lane profile (<provider>)\n\n<block>\n\n---\n\n<prompt>"`.
- `role_order(settings, role) -> list[str]`: the `[routing]` order for the role first, then the
  other providers declaring the role in config order.
- `pick_lane(settings, snapshot, role, exclude_family=None, check=None) -> LanePick`.
  `snapshot` is `LaneStatusStore.snapshot()` output. Walk `role_order`; skip a lane, recording
  `{"provider": name, "reason": ...}`, when: its family equals `exclude_family`
  (reason contains "excluded"); it is uncontained, i.e. `container_driver.is_container_lane(cfg)`
  is False (reason contains "uncontained"); its state is not "open" (reason contains the state);
  `slots.free` is 0 (reason contains "no free slot"); `check(cfg)` returns a string (that reason).
  The first lane not skipped is the pick. No provider declares the role: RouteError whose message
  contains "no lane declares role". Every candidate skipped: RouteError whose message contains
  "no open contained lane for role" and each skipped provider with its reason.
- `LanePick` dataclass: `role, provider, family, exclude_family, reason, skipped, order`;
  `as_dict()` returns those keys. `reason` names the provider and says why it was chosen.
- `check_explicit(cfg, role, exclude_family) -> str | None`: refusal text when a caller-named
  provider lacks the role or its family is excluded.
- `role_coverage(settings, snapshot) -> dict`: `{"roles": {role: {"lanes": [...], "open": [...]}},
  "uncovered": [...]}`; "open" lists lanes `pick_lane` would accept (no exclusion); "uncovered"
  lists roles with an empty "open", sorted.

## Lane status (src/subagent/lane_status.py, src/subagent/cli.py, src/subagent/mcp_server.py)

- Each `snapshot()` view gains `roles` (list), `family` (str or None), `contained` (bool),
  `profile` (str or None).
- `subagent lanes --json`: unchanged top-level keys when no provider declares roles; otherwise
  one more top-level key `role_coverage` = `role_coverage(settings, snapshot)`.
  The text table prints a line naming uncovered roles.
- MCP `list` adds `role_coverage` under the same rule.

## Delegate (src/subagent/mcp_server.py, src/subagent/runs.py)

- `delegate` gains `role: str | None = None` and `exclude_family: str | None = None`.
- With `role` and no `provider`: `registry.pick_lane(role, exclude_family)` (Registry method:
  live counts from its agents, `self.lane_status.snapshot(...)`, `check` = select_provider's
  refusal) chooses the provider. RouteError/RegistryError -> result `state = "rejected"` with
  `error`, `role`; nothing is spawned.
- With `role` and/or `exclude_family` and a `provider`: `check_explicit` must pass, else rejected.
- `exclude_family` without `role` or `provider`: rejected.
- Role routing never moves to another lane: `fallback` other than None/"none" with `role` or
  `exclude_family` is rejected; the agent is created with fallback "none" (review finding: an
  explicit provider plus `exclude_family` must not walk the chain into the excluded family).
- The response carries `lane_pick` (LanePick.as_dict()) when a role was given.
- If the chosen lane has a `profile`, the prompt sent to `Agent.delegate` is
  `prefix_brief(provider, profile_block(path), prompt)` (also for an explicitly named provider);
  a ProfileError rejects the call. A lane without a profile gets the prompt unchanged.
- `Registry.create_agent(..., lane_pick=None)` stores it on `Agent.lane_pick`; every `Run` the
  agent creates carries `lane_pick` (new Run field, default None; the existing boolean `route`
  field is unrelated).
- Trace: the `run` record gains optional `lane_pick` (dict) when set. Additive; schema stays 3.

## Rules

No machine values under src/ (AGENTS.md rule 2). Existing tests stay green. ruff clean.
