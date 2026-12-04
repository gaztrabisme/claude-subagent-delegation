# N3f round 9: dict and nested shapes of key_names and config_paths

Tests only, by a non-builder. Source: wiki/status/graph/REVIEW-N3f-deepseek-r8.md, blocking items 2 and 3. File: test_n3f_r9.py.
Each behaviour is tested for a registered current config (a Gate's own config.json, edited) and an unregistered hand-made one.
Not tested: item 1 (a file deleted before any audit read it); that limit is accepted.

1. A dict `key_names` or `config_paths` counts its KEYS as the entries (as r7 did): the new name's value and the new literal (and a key
   name found in a listed file) are redacted. Tests: `test_a_dict_key_names_counts_its_keys`,
   `test_a_dict_config_paths_counts_its_keys`, `test_a_dict_config_paths_also_yields_a_key_name_in_its_file`.
2. A LIST ENTRY that is a dict or a list makes `audit()` raise and write nothing (fail closed, as r7), for `key_names` and for
   `config_paths`. Tests: `test_a_non_string_entry_in_key_names_stops_audit[kind-dict|list]`,
   `test_a_non_string_entry_in_config_paths_stops_audit[...]`, and the review's concrete input
   `test_a_dict_entry_naming_the_real_file_does_not_leak_it` (config_paths = [{file: x}] with a new literal in that file).
3. Scalar non-string entries (int, bool, null) stay skipped. Nothing here or in n3f_r8 pins them either way, so they are not tested.

At 78560b4 all 16 collected tests fail.
