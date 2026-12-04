# N3f round 6: the registry keeps key names; a registered current config is not re-read

Tests only, by a non-builder. Source: wiki/status/graph/REVIEW-N3f-deepseek-r5.md (B1, B2). Builds on n3f_r5 (SPEC there).
File: test_n3f_r6.py. Real mode stays barred; Gates are only constructed. Tests observe behaviour, not registry names.

1. **B1: key names, not values, are registered.** A real Gate registers the key NAMES of its config (lane and non-lane) and its
   literals. `secret_values()` resolves each registered name against `os.environ` on every call, so a value set or changed after Gate
   setup is redacted, also after the Gate is collected. A name that is unset (or empty) contributes nothing, and must not make ordinary
   text be redacted. Tests: `test_a_value_changed_after_gate_setup_is_redacted`,
   `test_a_declared_lane_key_unset_at_setup_and_set_later_is_redacted`, `test_a_non_lane_key_name_declared_in_the_config_is_redacted`,
   `test_a_collected_gates_key_name_still_redacts_a_later_value`, `test_an_unset_registered_name_adds_nothing_and_does_not_fail`.
2. **B2: a registered current config is not re-read.** When the current GATE_CONFIG is the config of a Gate registered in this process,
   deleting one of its SUBAGENT_CONFIG files does not make `audit()` raise; the registered literal and key values (also a value changed
   afterwards) are still redacted, and GATE_CONFIG is not changed. A current GATE_CONFIG that no Gate registered, whose config file was
   deleted, still raises and writes nothing. Tests: `test_deleting_a_config_file_of_the_current_registered_gate_does_not_stop_audit`,
   `test_a_value_changed_after_the_config_file_vanished_is_still_redacted`,
   `test_an_unregistered_current_config_with_a_deleted_file_still_stops_audit`.
3. **r5 still holds.** Collected literal still redacted; a deleted current config.json still stops audit; the parent's GATE_CONFIG is
   untouched and `Gate.env` carries the Gate's own file. Tests: `test_a_collected_gates_literal_is_still_redacted`,
   `test_a_deleted_current_gate_config_json_still_stops_audit`, `test_the_parents_gate_config_is_still_untouched`.

At 7d1aee0: 6 fail (all of items 1 and 2 that differ), 5 pass (the unset-name, unregistered-raises, and the three r5 pins).
Not pinned: how a config counts as registered (path or content); a registered current config whose file is changed rather than deleted.
