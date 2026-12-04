# CG-1 r2: adopt, Agent._spawn and loop --continue refuse codex and grok

Gap found by two reviewers (wiki/status/cg1/REVIEW-CG1-fable.md, REVIEW-CG1-deepseek.md): `loop --continue` calls `Registry.adopt`
(runs.py ~3284), which checks only `os_boundary_refusal`; the follow-up then runs non-routed (`_execute` ~1898), so `_route`'s
`unavailable()` never runs; `Agent._spawn` (~1681) also checks only `os_boundary_refusal`.

Required:
- (a) `Registry.adopt(record)` for a codex or grok provider raises `RegistryError` containing the driver name and `container lane`
  (use `chosen.unavailable()` after the existing `os_boundary_refusal` check). It must refuse before anything is created: no agent
  registered, no `agents/<id>` directory or approval key written, whatever `fallback` the record carries.
- (b) `Agent._spawn` raises (`RuntimeError` or `RegistryError`) with the driver name and `container lane` for a refused driver,
  before `_start_egress_proxy`, `driver.spawn` or `Process._start`. A non-routed `follow_up` on an agent that slipped through (built
  while the constant was emptied, then the production value restored) ends FAILED with that text in `error`/`error_detail`, no spawn.
- (c) `loop.loop.Worker.follow_up(record, prompt)` (the `--continue` path, loop.py:273) with a codex or grok record raises
  `RegistryError` (container lane), leaves `worker.agent`/`worker.run` None, registers no agent, starts no child.
- (d) claude, dsh and antigravity: `adopt` still succeeds (darwin, valid record) and `_spawn` is not refused on container grounds.
  Note `_spawn` is reached with the proxy and `driver.spawn` stubbed.

Tests (test_cg1_r2.py, offline, platform pinned to darwin, `Process._start` replaced by a failing recorder, every test marked
`uncontained_refusal`): 19 items; 12 fail on the current code (adopt does not raise, `_spawn` starts the egress proxy, the
non-routed follow-up reaches driver.spawn, Worker.follow_up adopts), 7 are regression pins for (d) and the constant.
Where a test needs a codex/grok Agent to exist it sets `base.UNCONTAINED_REFUSED` to `frozenset()` for the adopt and then back to
`frozenset({"codex","grok"})`; the check must therefore read the constant through `base` at call time (as `unavailable()` does).
