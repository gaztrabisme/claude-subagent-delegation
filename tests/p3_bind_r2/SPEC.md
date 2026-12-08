# P3-BIND r2: read the real `container inspect` status shape

Defect (live, wiki/status/p2-canary/P3-BIND-LIVE.md): `AppleContainerBackend._holder_running`
(src/subagent/vm.py ~1597) tests `rows[0].get("status") == "running"`. The real Apple `container`
CLI 1.7.1 prints `status` as an object: `{"networks": [...], "startedDate": "...", "state":
"running" | "stopped"}`. The comparison is always False on the real CLI, so `ensure_gateway`
always ends in `holder_failed` and the bridge proxy never binds.

## Required behaviour
1. A holder is running only when `container inspect <name>` returns a JSON list whose first row
   is an object with `status` an object whose `state` is exactly the string `"running"`.
2. Everything else is not running: `state` "stopped", any other or differently-cased state, a
   non-string, null or missing `state`, a non-object `status` (other than the legacy string,
   item 3), a missing status, unparsable or empty output, an empty list, a non-object row. A
   holder that is not running is removed and re-run; if it still does not read as running after
   the run, `ensure_gateway` removes it and raises `IsolationError` reason `holder_failed`
   (fail-closed; no holder left behind).
3. Compatibility decision: the legacy string form `"status": "running"` stays accepted. The
   locked `tests/p3_bind` suite runs against `tests/fakes/fake_container`, which prints
   `"status": <state string>` (fake_container lines ~635, ~638), and `tests/p3_bind` may not
   change. Any other string (for example "stopped") is not running. If a later change updates
   the fake to the real shape, the string form may be dropped by a test change request.
4. Audit of `src/subagent/vm.py`: the only `container inspect` status parse is
   `_holder_running`. `_exists` (line ~1146) uses the exit code only; the network inspect parse
   (~1295) reads `status` as an object and is correct; image and volume inspect read other keys.
   No other fix is required.

Fixtures in `conftest.py` are the live capture, redacted (addresses, dates, environment).
Run: `uv run pytest tests/p3_bind_r2 tests/p3_bind -q`. Expected on a4ff94d: the
real-shape-running tests fail (status object never equals "running"); the fail-closed and
legacy tests pass there and guard against an over-loose fix.
