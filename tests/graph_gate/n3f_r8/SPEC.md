# N3f round 8: the DeepSeek r7 sweep leaks

Tests only, by a non-builder. Source: wiki/status/graph/SWEEP-N3f-deepseek-r7.md (41 items) and REVIEW r7 B2a. File: test_n3f_r8.py.
Real mode stays barred; Gates are only constructed. Behaviour only, no registry names. Expected fixes:
literals are extracted whatever `dispatch` says; a string `key_names` / `config_paths` is one entry and non-string entries are skipped;
`api_key_env` names of the current config files are resolved on every call; registered paths are matched by file identity after
`expanduser`; the stale-mtime cache no longer hides an edit (of config.json or of a listed file).

| Test | Sweep item |
|---|---|
| test_a_hard_link_to_a_registered_config_counts_as_registered | 1 (and 21, 23, 24 by the same fix), r7 B2a |
| test_a_tilde_spelling_of_a_registered_config_counts_as_registered | 2, r7 B2a |
| test_item4_..._whatever_the_registered_dispatch_says[fake, None, 0, absent] | 4 |
| test_item5_a_string_key_names_is_one_name_in_a_registered_config | 5 |
| test_item7_a_string_config_paths_is_one_path_in_a_registered_config | 7 |
| test_item10_a_key_name_in_a_new_config_file_of_a_registered_config | 10 |
| test_item26_a_key_name_added_in_place_to_a_config_file_of_a_registered_config | 26 |
| test_item27_a_new_key_name_beside_a_short_literal_is_still_redacted | 27 (key-name half only) |
| test_item28_a_key_name_seen_in_a_config_file_stays_redacted_after_the_file_is_deleted | 28 (needs names learned from a current config to outlive the file) |
| test_item22_a_spelled_registered_config_without_a_digest_is_edited_after_setup[hard_link, tilde] | 22 |
| test_item16_an_unregistered_configs_literal_..._whatever_its_dispatch[fake, None, absent] | 16 |
| test_item17_an_unregistered_configs_new_key_name_is_resolved | 17 |
| test_item19_an_unregistered_string_config_paths_is_one_path | 19 |
| test_item20_an_unregistered_string_key_names_is_one_name | 20 |
| test_item15_a_key_name_added_to_an_unregistered_config_json_at_the_same_mtime | 15 |
| test_item15_a_literal_added_to_a_config_file_of_an_unregistered_config | 15 (edit of a listed file; config.json unchanged) |
| test_item30_dispatch_flipped_to_real_at_the_same_mtime_is_seen | 30 |

Items covered: 1, 2, 4, 5, 7, 10, 15, 16, 17, 19, 20, 22, 26, 27, 28, 30 (21, 23, 24 are RAISE items fixed with 1/2).
Skipped: 11, 18, 25 (value under MIN_SECRET; library-wide rule), the short-literal half of 27 and 30's short variant; RAISE items
3, 6, 8, 9, 14, 29, 31-36, 41 (fail closed); not-a-finding items 12, 13, 37-40.
At fa8443f all 23 collected tests fail.
