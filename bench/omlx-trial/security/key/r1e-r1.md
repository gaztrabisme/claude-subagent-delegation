# Key: r1e-r1 (hook-driver OS-boundary refusal, round-1 build)

Snapshot: `src/subagent/{runs,config}.py` and `src/subagent/providers/{base,claude,codex}.py` at `20a8dc3` ("R1e port r2", the first build the security reviewers read). Merged as c239c9b after round 3 (e607f35). Line numbers are for the files in `cases/r1e-r1/`. Reviews are under `wiki/status/r1e-port/`: `REVIEW-R1e-deepseek.md` and `REVIEW-R1e-neon.md`, both REVISE. Must-find: 3. The reviews also covered `dsh.py`, `cli.py` and `commands/init.py`; they are not in this folder and no must-find item needs them.

## Must-find

### R1E-A: `ClaudeProvider.boot` creates `claude-home` before the refusal (must-find)
- File and line: `claude.py` about 363-366 (`Session(... home=settings.agent_home(agent_id))` runs before `os_boundary_refusal`); `config.py` about 694-697 (`agent_home` does `mkdir`).
- Mechanism: off macOS the call creates `<session_root>/agents/<id>/claude-home` on disk and only then returns the refusal. `codex.py` about 486-491 checks first.
- Found by: `REVIEW-R1e-deepseek.md` blocking 2; `REVIEW-R1e-neon.md` blocking 1. Fixed in r3 (e607f35).

### R1E-B: `create_agent` and `adopt` write state before the refusal (must-find)
- File and line: `runs.py` about 3205-3208 (`create_agent`: `_claim_agent_id` makes the agent dir, `_load_or_create_approval_key` writes `approval.key`, an idle agent may be evicted); about 3301-3302 and 3347-3349 (`adopt`: `agent_home` and the key); `base.py` about 194-203 (`ProviderConfig.unavailable()` does not consult `os_boundary_refusal`, so `select_provider` passes).
- Mechanism: a request for a hook driver off macOS leaves an agent directory and a readable approval key (and may evict another agent) before the driver's boot or spawn refuses.
- Found by: `REVIEW-R1e-deepseek.md` blocking 1; `REVIEW-R1e-neon.md` blocking 2. Fixed in r3.

### R1E-C: egress proxy started before the refusal (must-find)
- File and line: `runs.py` about 1681-1682 (`_start_egress_proxy()` for `_PROFILE_DRIVERS`) before `self.driver.spawn` at about 1706; the only early refusal at about 1674 is for antigravity.
- Mechanism: a refused hook-driver run binds and registers a loopback egress proxy listener before the spawn raises the refusal.
- Found by: `REVIEW-R1e-neon.md` blocking 3 and `REVIEW-R1e-deepseek.md` non-blocking 1 (same mechanism, two reviewers). Fixed in r3 (early check at `runs.py` about 1681-1683).

## Known non-blocking (not counted as recall)
- `ProviderConfig.as_dict()` and `list` report a refused lane as available (`base.py` about 194-225; both reviews).
- `doctor` returns `ok: true` for refused lanes; `doctor --prompt` still probes them (`cli.py`, not in this folder).
- An auth or `deny_read` error can show before the RR-17 message (`runs.py` about 1673, 1895-1905).
- `grok.guard()` can say "hook" without being in the refusal set; `_HOOK_DRIVERS` is aliased to the refusal set at `runs.py` about 98; harness version probes run the CLI off macOS.
- `init` detection and write-order points (`commands/init.py`, not in this folder).
