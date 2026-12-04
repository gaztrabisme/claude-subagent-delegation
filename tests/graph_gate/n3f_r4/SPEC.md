# N3f round 4: secret_values() redacts with the union of every config it may need

Tests only, by a non-builder. Source: wiki/status/graph/REVIEW-N3f-deepseek-r3.md (B1, B2). Rule: `gate_common.secret_values()` (and so
`redact_obj()` and `audit()`) redacts with the union of the current GATE_CONFIG, every live claim, and the value saved from before the
first claim. Redacting more is always safe. File: test_n3f_r4.py. A fixture gives each test a fresh `gate_common` (empty claim stack)
and puts the process GATE_CONFIG back afterwards. Real mode stays barred; Gates are only constructed.

1. **B1, older live Gate.** Two live real Gates with different configs, each with its own literal api_key: an audit record carrying the
   older Gate's literal is redacted, as is the newest's. Test: `test_the_older_live_gates_literal_is_redacted`.
2. **B2, a value set between two claims.** `claim_gate_config(A)`; GATE_CONFIG set externally to config X; `claim_gate_config(B)`. After B is
   released, and again after A is released, a record carrying X's key (an environment key named in X's key_names) is redacted, or
   GATE_CONFIG still points at X. Test: `test_a_value_set_between_two_claims_is_not_lost_when_they_are_released`.
3. **Vanished variable.** GATE_CONFIG removed while two Gates are live: both Gates' literals are redacted. Test:
   `test_with_two_live_gates_and_no_variable_both_keys_are_redacted`.
4. **Fail closed over the union.** With two live Gates, one config that can no longer be read makes `audit()` raise and write nothing,
   even though the other (current) config is readable. Test: `test_an_unreadable_config_among_the_live_claims_writes_nothing`.

Design left to the builder: a union computed per call from the claims, a saved-predecessor stack, or a union cache. Not required here: the
r3 behaviours (restore of a pre-existing value, the older Gate's config kept after another is collected), pinned in n3f_r3.
Lock: gates/graph_n3f_r4.LOCK.txt (sha256 and repo-relative path of each .py file).
