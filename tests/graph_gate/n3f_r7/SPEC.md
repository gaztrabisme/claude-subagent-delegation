# N3f round 7: path spelling of a registered config; a registered config edited after setup

Tests only, by a non-builder. Source: wiki/status/graph/REVIEW-N3f-deepseek-r6.md (B2a, B2b). Builds on n3f_r5 and n3f_r6.
File: test_n3f_r7.py. Real mode stays barred; Gates are only constructed. Tests observe behaviour, not registry names.

1. **B2a: spelling.** A relative, `..` or symlinked spelling of a registered Gate's config.json counts as that Gate's config. With such a
   GATE_CONFIG, deleting one of its SUBAGENT_CONFIG files does not make `audit()` raise, and the registered literal and key value stay
   redacted. Test: `test_another_spelling_of_a_registered_config_is_not_re_read[relative|dotdot|symlink]`.
2. **B2b: edited after setup.** With the current GATE_CONFIG registered: (a) config.json edited to declare a new key name, a value of
   that name is redacted (`test_a_key_name_added_to_the_registered_config_json_is_redacted`); (b) a SUBAGENT_CONFIG file edited to add a
   literal key, that literal is redacted and `audit()` does not raise because the file changed
   (`test_a_literal_added_to_a_config_file_of_the_registered_gate_is_redacted`; also through a `..` spelling:
   `test_the_edited_literal_is_redacted_through_another_spelling_too`). How the builder gets there (re-read with its own digest, or
   another route) is not pinned.
3. **Unregistered stays strict.** A current GATE_CONFIG no Gate registered, whose SUBAGENT_CONFIG file changed or vanished, still raises and
   writes nothing, also while some other Gate is registered. Tests: `test_an_unregistered_current_config_whose_file_changed_still_stops_audit`,
   `..._whose_file_vanished_still_stops_audit`, `test_a_registered_gate_does_not_make_an_unrelated_config_registered`.

At a7f4ecd: 6 fail (3 spellings, key name added, literal added, literal added via `..`), 3 pass (the item 3 pins).
