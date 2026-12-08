# P3-BIND r7 test change requests

Writer: Claude Opus (not a builder of this package). Raised under the r7 ruling that holder
ownership is decided by the label alone (SPEC.md).

I found the conflicts by running every suite that drives `AppleContainerBackend` against a
label-only reference fix held outside the worktree:
`tests/p2_isolation`, `_r2`, `_r3`, `tests/p3_driver`, `_r2` to `_r5`, `tests/p3_bind`, `_r2` to `_r6`.
On 39adbda all 689 tests pass. On the reference fix, 9 fail, all listed below. Nothing else in
those suites conflicts.

Line numbers are at db349f7 (tests/p3_bind_r6) and the earlier lock commits; the files are
byte-identical to their LOCK manifests.

---

## TCR-R7-1: the shared fake's `container inspect` prints the labels the holder was run with

**Tests affected** (tests/p3_bind, locked by `tests/p3_bind/gates/P3BIND.LOCK.txt`):

| Test | Lines |
|---|---|
| `test_holder.py::test_destroy_removes_holder_network_and_volume` | 130-135 |
| `test_holder.py::test_destroy_is_safe_to_repeat_after_the_holder_is_gone` | 138-144 |
| `test_holder.py::test_session_context_removes_the_holder` | 147-152 |
| `test_holder.py::test_destroy_still_removes_network_and_volume_when_holder_removal_fails` | 155-164 |
| `test_holder.py::test_destroy_finds_a_holder_left_by_an_earlier_process` | 167-174 |
| `test_holder.py::test_ensure_gateway_can_be_retried_after_a_failure` | 190-199 |
| `test_runs_order.py::test_a_finished_run_leaves_no_holder` | 46-48 |

**Why they conflict.** Each one makes the holder through `ensure_gateway`, so the `run -d` argv
carries `--label subagent.holder=<slot>`. The tests then expect `destroy` to remove it.
`tests/fakes/fake_container` drops labels: its `container inspect` prints only
`{"configuration": {"id": ...}, "status": <state>}`. Under label-only ownership `destroy`
therefore cannot prove the holder is ours. It leaves the holder, and the tests' `EMPTY` and
`removed` assertions fail. The tests are right about the behaviour (our own holder must be
removed). Only the fake's output is short of the real CLI's.

**Proposed change.** Edit no test file. Change the shared fake `tests/fakes/fake_container`
(it is in no LOCK manifest, but every locked suite depends on it, hence this TCR):
- `run`/`create` store every `--label`/`-l`/`--label=` `key=value` on the container;
- `container inspect <name>` prints them as `configuration.labels`.

The `status` stays the legacy string, so the r2 legacy-string test keeps its meaning. Full diff:

```diff
@@ def make_tar(...)  (after it, before cmd_run)
+def run_labels(args: list[str]) -> dict:
+    """Every --label/-l k=v of a run, in order (P3-BIND r7 TCR-R7-1)."""
+    labels: dict = {}
+    for i, arg in enumerate(args):
+        if not arg.startswith("-") or arg == "-":
+            if i == 0 or args[i - 1] not in VALUE_FLAGS:
+                break
+            continue
+        value = None
+        if arg in ("--label", "-l") and i + 1 < len(args):
+            value = args[i + 1]
+        elif arg.startswith("--label="):
+            value = arg.split("=", 1)[1]
+        if value is not None:
+            key, _, val = value.partition("=")
+            labels[key] = val
+    return labels
@@ cmd_run: the container record
         "env": parsed["env"], "user": parsed["other"].get("user"),
+        "labels": run_labels(args),
     }
@@ cmd_lifecycle: inspect
-        print(json.dumps([{"configuration": {"id": names[-1]}, "status": cont["state"]}]))
+        print(json.dumps([{"configuration": {"id": names[-1], "labels": cont.get("labels", {})},
+                           "status": cont["state"]}]))
```

The fallback, if changing the shared fake is refused, is the coordinator's example: in each test
above, give the fake holder our label after it is made. For instance, a helper sets
`state["containers"]["subagent-hold-<slot>"]["labels"] = {"subagent.holder": "<slot>"}` and the
test file prints it. That route needs edits to the locked test files and a fake that prints
labels anyway, so TCR-R7-1 as proposed is the smaller change.

**Classification: fail-closed.** No assertion is deleted, loosened or skipped. Every test still
demands that our own holder is removed, the network and volume go, a repeat destroy is clean, a
failed holder removal is reported, and session cleanup and a finished run leave nothing. The
fake now reports what the real CLI 1.7.1 reports (labels under `configuration.labels`, as used
since r3). The worst case is a false failure, if a build mis-reads the labels. Two side effects
were checked:
- Locked tests that relied on the same-object record (`_holders`) to replace a stopped holder,
  such as `test_ensure_gateway_replaces_a_holder_that_stopped`, now also see our label. They
  still demand replacement, and they still pass on 39adbda with the patched fake.
- No locked test uses the shared fake to prove that an unlabelled holder is refused. Those
  tests all run on the r3 fake, whose labels are its own.

**Compensating check.**
- With the patched fake, the reference fix passes every suite listed above plus r7: 747 tests.
  The only failures were the two TCR-R7-2 tests, and those pass once TCR-R7-2 is applied.
- 39adbda passes all 689 earlier tests with the patched fake and TCR-R7-2 applied, so neither
  change alters a verdict for the current build.
- The r7 suite runs on the r3 fake and is independent of this change.
- The next live check on the real CLI must confirm that `container inspect` shows
  `configuration.labels["subagent.holder"]` for a holder made by `ensure_gateway` (the r3 SPEC
  assumption, not yet captured live).

---

## TCR-R7-2: r6's stale-record tests observe the record through a by-name sweep

**Tests affected** (tests/p3_bind_r6, locked by `tests/p3_bind_r6/gates/R6.LOCK.txt`, file
`test_r6_conflict_record.py`):

| Test or helper | Lines |
|---|---|
| helper `_destroy_with_unreadable_holder_inspect` | 166-177 |
| `test_holder_failed_after_an_earlier_conflict_leaves_no_stale_record` | 180-203 |
| `test_holder_failed_when_the_seen_foreign_holder_vanished_leaves_no_record` | 206-229 |

**Why they conflict.** These tests make our labelled holder stand on the name. They then call
`destroy` with its first holder inspect unreadable and require `NAME in report.removed`. They
use the unrecorded by-name sweep of an unreadable holder as the sign that no stale record is
left. Label-only ownership forbids removing a holder whose inspect cannot prove the label, so
these tests now demand the unsafe outcome.

**Proposed change.** Drop the unreadable-inspect hook in both tests: `destroy` is called plainly,
in place of `_destroy_with_unreadable_holder_inspect(...)`. They keep
`assert NAME in report.removed` and `assert fake.resources() == EMPTY`. The helper can then be
deleted. Everything before `destroy` stays as it is: the conflict, the freed name, and the
`holder_failed` retry or the vanish-then-fail.

**Classification: fail-closed.**
- The changed tests demand the same or safer behaviour. They still require `holder_failed` and
  the removal of our labelled holder.
- They no longer require removing a holder whose ownership is unreadable, which was the less
  safe demand. The worst case is a false failure.
- What the edited tests no longer observe is whether the conflict record was cleared. Under
  label-only ownership the record no longer decides anything in `destroy`, so a stale record
  cannot cause a wrong removal or a wrong keep there.
- This narrows what the r6 tests protect only for a mechanism r7 makes irrelevant to safety.

**Compensating check.**
- r7 `test_destroy_after_create_leaves_it_and_reports_it[unreadable-inspect-*]` (with no record,
  an unreadable holder is kept) and
  `test_runs_early_cleanup_leaves_a_not_proven_holder[*-unreadable-inspect]` pin that an
  unreadable holder is never swept, with or without a record.
- r7 `test_destroy_removes_our_stopped_holder_left_by_an_earlier_process` and
  `test_destroy_removes_our_running_holder[fresh-object]` pin that our labelled holder is
  removed without any record.
- If the record is kept as a second guard, a reviewer pass should confirm that `destroy`
  consults it only to keep a holder, never to remove one.

---

## Verification run (scratch copies outside the worktree)

| Source | Fake | r6 tests | Suites | Result |
|---|---|---|---|---|
| 39adbda | current | locked | all earlier | 689 passed |
| reference fix | current | locked | all earlier | 9 failed, 680 passed (the 9 above) |
| reference fix | TCR-R7-1 | locked | all earlier + r7 | 2 failed (TCR-R7-2), 745 passed |
| reference fix | TCR-R7-1 | TCR-R7-2 | r6 | 30 passed |
| 39adbda | TCR-R7-1 | TCR-R7-2 | all earlier | 689 passed |
