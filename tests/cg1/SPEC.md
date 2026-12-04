# CG-1: codex and grok refused in code until they run in a container lane

Owner decisions S208 and S210. Today codex and grok are closed only by quota or config. Required:

- `src/subagent/providers/base.py`: module constant `UNCONTAINED_REFUSED = frozenset({DRIVER_CODEX, DRIVER_GROK})`.
- `ProviderConfig.unavailable()`: after the `os_boundary_refusal` check, returns a non-empty reason for any driver in that set,
  regardless of `extra["auth"]`. The reason contains the driver name and the exact text `container lane` ("... refused until it
  runs in a container lane"). It must read the constant through the module at call time (`base.UNCONTAINED_REFUSED` or a module
  global of base.py), because the test fixture patches `subagent.providers.base.UNCONTAINED_REFUSED`. No `from .base import
  UNCONTAINED_REFUSED` copy elsewhere may feed the check.
- claude, dsh, antigravity: `unavailable()` and `as_dict()["available"]` are unchanged (claude keeps its "no base URL" reason).
- off darwin, codex still reports the RR-17 reason (it comes first); grok, which has no RR-17 reason, reports the container reason.
- `as_dict()["available"]` is False for codex and grok.

## Paths that must refuse (all already call `unavailable()`, so the one change covers them)

- `Registry.select_provider` / `create_agent` (explicit provider, default provider, any fallback mode "none"/"local"/"full"):
  raises `RegistryError` containing the driver name and `container lane`, before any agent is created and before any child starts.
  No run or hop record is written; the work is not rerouted to another provider.
- Hop loop (`Registry._route`, runs.py ~2135): a refused provider reached in the chain (glm primary closed, fallback full) is
  skipped with a hop whose outcome is not "ran" and whose message contains `container lane`; nothing is spawned; the run fails
  (state FAILED) and `run.lane` is not codex.
- MCP `delegate` (also through the deprecated `lane=` alias): returns `{"state": "rejected", "error": ... "container lane" ...}`
  with `provider` the requested name, creating no agent and starting no child.
- MCP `list`: `providers[i]["available"]` is False for codex and grok and `status.state == "closed"` with the container reason;
  glm stays available and not closed.

## Lanes

`LaneStatusStore.snapshot` (used by `subagent lanes --json`, `list`): for a refused driver `state == "closed"` and `reason`
contains the driver and `container lane`, whatever the stored record says. Computed at read time, never written back to
lane_status.json. Today it consults only `os_boundary_refusal`, so the builder must make it consult the CG-1 refusal as well
(e.g. `cfg.unavailable()`); lanes whose only unavailable reason is "no base URL" are outside this package and must not change
state. `probe_stale_lanes` must not prompt or health-check a refused lane (`_probe_allowed` already uses `unavailable()`).

## Doctor

`_doctor_row` (cli.py) must treat codex/grok like an RR-17-refused lane: row `available` False, `reason` containing the driver
and `container lane`, `health == "skipped: refused"`, `health_ok` not True, no `prompt`, and neither `health_check` nor
`_prompt_turn` is called for it. A missing binary still counts as a hard failure when probing; being refused does not (exit 0
with binaries present, also with `--prompt` and `--no-probe`). Other lanes (glm) are probed as before. The text table shows
`skipped: refused` and stderr prints `<name>: unavailable: <reason>`.

## Tests (test_cg1.py, offline; every test carries `@pytest.mark.uncontained_refusal` via module `pytestmark`)

44 test items, 36 fail on the current code and 8 are regression pins that pass today (open drivers unchanged, claude no-base-URL
reason, RR-17 first for codex, as_dict available for open drivers). The tests run with `sys.platform` pinned to darwin where the
CG-1 reason must be the one seen, `Process._start` and `_spawn_claude` replaced by recorders that fail the test if called.

## Test change request

TCR-CG1-1 (wiki/status/cg1/) adds the `uncontained_refusal` marker and an autouse fixture that empties `UNCONTAINED_REFUSED`
for every unmarked test, so the 59 existing codex/grok tests keep exercising the sandbox, egress and watchdog code. Until the
coordinator applies it, those 59 tests will fail once the refusal lands; this folder does not depend on it, but the builder's
full-suite run does.
