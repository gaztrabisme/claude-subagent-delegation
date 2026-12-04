# N3f round 3: the GATE_CONFIG lifetime and the empty config_paths rule

Tests only, by a non-builder. Source: wiki/status/graph/REVIEW-N3f-deepseek-r2.md (blocking B1, non-blocking 1). The `weakref.finalize` in
orchestrate.py removes GATE_CONFIG when a Gate is collected without restoring an earlier or outer value, and equality of the value is not
ownership. File: test_n3f_r3.py. Real mode stays barred; Gates are only constructed. The tests observe behaviour, so a builder may
restore a saved value, count live Gates, or stop mutating the global environment from a finalizer.

## 1. Collecting a Gate (B1)
- A GATE_CONFIG set before the Gate is built is restored when the Gate is collected (a live Gate still owns the variable meanwhile).
  Test: `test_a_value_set_before_the_gate_is_restored_when_it_is_collected`.
- Collecting Gate B while Gate A is alive leaves A's GATE_CONFIG in place; when the last Gate is gone and nothing was set before, the
  variable is absent. Test: `test_collecting_one_gate_keeps_the_config_of_another_live_gate`.

## 2. audit() never writes unredacted because GATE_CONFIG vanished (B1)
With a live real-dispatch Gate whose GATE_CONFIG is removed from the environment, `audit()` either raises or writes a record without the
key value (the key variable is still set). Test: `test_audit_with_a_live_gate_never_writes_the_key_when_the_variable_vanishes`.
Not required: a process with no Gate at all, where an absent GATE_CONFIG is the normal state of fake mode.

## 3. Empty config_paths (non-blocking 1)
Pinned: with `config_paths == []`, an explicit `config_sha256 == {}` is accepted; a `config_sha256` that is `null`, a list, a string,
or a map with a digest for a path that is not listed is refused. Tests: `test_an_empty_path_list_with_an_explicit_empty_digest_map_is_accepted`,
`test_an_empty_path_list_never_accepts_a_malformed_or_extra_digest_field[...]`.
Not pinned (open, needs a decision): DeepSeek's preferred stricter rule, that an empty path list must still carry an explicit empty
digest map. `RealDispatcher` is built with no `config_sha256` key and empty `config_paths` by locked tests that must keep passing
(tests/graph_gate/n3d/test_n3_review2.py `RealDispatcher({"run_dir": ...})`, tests/graph_gate/n3port/test_n3port.py `_real_cfg`).
Making that a refusal requires a test change request for those two tests; until then absent-with-empty-paths stays accepted.

Lock: gates/graph_n3f_r3.LOCK.txt (sha256 and repo-relative path of each .py file).
