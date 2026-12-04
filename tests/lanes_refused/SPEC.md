# lanes and list show refused lanes closed

Defect: a lane whose driver `os_boundary_refusal(driver)` refuses on this platform (RR-17) is reported `open`/`unknown` by
`subagent lanes --json` and the MCP `list` tool. Both read `LaneStatusStore.snapshot` (cli.py `cmd_lanes`; mcp_server.py `list_agents`
calls `registry.lane_status.snapshot`), so the fix belongs in ONE place: `LaneStatusStore.snapshot` in src/subagent/lane_status.py.
For a provider whose driver is refused, set `state` to "closed" and `reason` to the RR-17 text (`os_boundary_refusal(cfg.driver)`),
computed at read time from the live `sys.platform`. Do not write it to lane_status.json or lane_state.json.

Probe: `probe_stale_lanes` already skips such a lane today, because `_probe_allowed` returns False when `cfg.unavailable()` is set (it
includes the same refusal). The probe tests are therefore regression pins that pass today; they must keep passing. If the fix marks the
lane in the snapshot, keep the probe behaviour: no prompt, no `_probe_local`, no network.

Tests (test_lanes_refused.py, offline; sys.platform patched; the probes are stubs that record or raise):
- fail today: `test_snapshot_reports_a_refused_lane_closed_with_the_rr17_reason[linux|win32]` (state closed, reason names RR-17 and
  the platform); `test_the_lanes_command_prints_the_refused_lane_closed` (`lanes --json` row); `test_the_stored_status_is_not_changed_and_the_lane_reopens_on_darwin`
  (after a darwin probe record, a linux snapshot is closed, the stored record for the lane is byte-for-byte the same after a linux
  snapshot and a linux probe pass and has no RR-17 text, and a darwin snapshot shows the lane open again).
- pass today (pins): `test_snapshot_leaves_a_lane_that_is_not_refused_alone`, `test_on_darwin_nothing_changes`, the two stale-probe tests
  (remote lane not prompted, local lane not health-checked, the open lane is still probed), `test_on_darwin_the_same_lane_is_probed`.

The MCP `list` tool itself is not driven (it needs a running registry); it shares `snapshot`, so the snapshot tests cover it.
Conflicts: none found. Existing lane-status tests run on darwin where nothing changes; none patches sys.platform for a hook driver.
