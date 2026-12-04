# N3f round 5: an append-only redaction registry (design D-r5)

Tests only, by a non-builder. Sources: wiki/status/graph/REVIEW-N3f-deepseek-r4.md (B1 released claim dropped, B2 unlocked iteration, B3 value
equality is not ownership, B4 deleted optional predecessor) and REVIEW-N3f-neon-r4.md (B1 unlocked iteration, B2 value-based predecessor
rewrite). The claim/restore design is replaced:

- (a) `gate_common` keeps an append-only registry. A real Gate registers its config when it is set up: read once, under a lock, its key
  names and literals join a process-lifetime set. Nothing is ever removed.
- (b) `secret_values()` = the registered set (snapshotted under the lock) plus the current GATE_CONFIG's secrets when that variable is set.
  An unreadable current GATE_CONFIG raises, and so does a config that cannot be read at registration.
- (c) Gates never write or restore the parent's `os.environ["GATE_CONFIG"]`; children get it through `Gate.env`.

File: test_n3f_r5.py. The tests observe behaviour and use no registry name. A fixture gives each test a fresh `gate_common`.
The conflicts with earlier locked tests are listed in wiki/status/graph/N3f-r5-conflicts.md (19 tests, no TCR drafted here).

1. **A released or collected Gate stays redacted** (DS B1). Its literal and its key-name value are redacted after the Gate is collected;
   two Gates on the same config file never lose redaction as either goes; a Gate whose config path equals an externally set GATE_CONFIG
   never loses redaction (DS B3, Neon B2). Tests: `test_a_collected_gates_literal_and_key_name_value_are_still_redacted`,
   `test_two_gates_with_the_same_config_file_never_lose_redaction`,
   `test_a_gate_whose_config_path_equals_an_externally_set_value_never_loses_redaction`.
2. **Deleted configs** (DS B4). A deleted config.json of a released Gate does not make `audit()` raise and its literal is still redacted;
   a deleted or unreadable (garbage, empty) *current* GATE_CONFIG makes `audit()` raise and write nothing. Tests:
   `test_a_deleted_config_of_a_released_gate_does_not_stop_audit`, `test_a_deleted_current_gate_config_stops_audit`,
   `test_an_unreadable_current_gate_config_stops_audit[...]`.
3. **Snapshot under the lock** (DS B2, Neon B1). Structural: a `with <module lock>:` is reachable from `secret_values` through module
   functions (`test_secret_values_takes_a_snapshot_under_a_lock`); and a stress test redacts a registered literal in a thread while Gates are
   built and collected (`test_a_registered_secret_is_never_skipped_while_gates_come_and_go`; it may pass today, the structural test is
   the one that fails).
4. **The parent's GATE_CONFIG is untouched** (c). An existing value (even a path that does not exist) is the same after Gate setup and
   after teardown; an unset variable stays unset; `Gate.env` and `Gate.worker_env` still carry the Gate's own config.json; no gate script
   assigns `os.environ['GATE_CONFIG']`. Tests: `test_gate_setup_and_teardown_leave_an_existing_gate_config_alone`,
   `test_gate_setup_and_teardown_do_not_create_gate_config`, `test_the_gate_scripts_do_not_assign_the_parents_variable`.
5. **r3 and r4 redaction cases still hold.** An older live Gate's literal is redacted beside a newer one; a vanished GATE_CONFIG with two live
   Gates redacts both; a config set externally between two Gates stays redacted while it is set, and the harness's value is not changed.
   Tests: `test_the_older_live_gates_literal_is_redacted_beside_a_newer_one`,
   `test_with_two_live_gates_and_no_variable_both_keys_are_redacted`,
   `test_a_config_set_externally_between_two_gates_stays_redacted_while_it_is_set`.

Not pinned: a config unreadable at registration raises (the Gate's own config.json is written by the Gate itself; the SUBAGENT_CONFIG
files are already read and refused by `resolve_config` before registration); the registry's names and shape.
Lock: gates/graph_n3f_r5.LOCK.txt (sha256 and repo-relative path of each .py file).
