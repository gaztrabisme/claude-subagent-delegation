# Negative controls: wrong implementations these tests must catch

1. Lenient loader: a bad or empty register is treated as "no conditions" (exit 0, or
   skips invalid entries). Caught by test_load.py: test_load_*_raises, test_cli_missing_field_exit2,
   test_cli_wrong_type_or_empty_exit2, test_cli_duplicate_id_exit2, test_cli_unknown_condition_field_exit2,
   test_load_empty_condition_list_is_error_not_none, test_allows_bad_register_exit2_not_allowed_zero.
2. Optimistic evaluator: a failing, missing or erroring check is ignored, only the first check is
   run, or a lifted_by with an empty quote lifts. Caught by test_check.py: test_failing_check_is_open_exit1,
   test_one_failing_among_passing_is_open,
   test_lifted_with_empty_quote_does_not_lift, test_mixed_states_exit1_and_one_line_each;
   test_allows_lift.py: test_allows_timed_out_or_erroring_check_blocks.
3. Sloppy allows/lift: allows matches kinds by substring or blocks every kind or ignores LIFTED/MET;
   lift rewrites the whole condition (drops checks or blocks), accepts an empty quote or unknown id,
   or leaves a temp file. Caught by test_allows_kind_match_is_exact, test_allows_other_kind_exit0,
   test_allows_lifted_condition_does_not_block, test_allows_met_condition_does_not_block,
   test_lift_leaves_checks_blocks_and_others_untouched, test_lift_refuses_empty_quote,
   test_lift_refuses_unknown_id, test_lift_leaves_no_temp_files.

Not tested: the 60 s timeout (a fixed spec value; a test would take a minute). It is covered only
by the spec; the failing-command tests above assert the fail-closed direction.
