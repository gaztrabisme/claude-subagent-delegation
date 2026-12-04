# N3f round 2: the blocking findings of the round-1 security reviews

Tests only, by a non-builder. Sources: wiki/status/graph/REVIEW-N3f-deepseek.md (DS) and REVIEW-N3f-neon.md (Neon). Real mode stays
barred; the gate objects are only constructed and `Gate.report()` is run with the recording Shim. File: test_n3f_r2.py. Where the
reviews leave the mechanism open (key name, exception type, sentinel for a missing file) the tests observe behaviour only.

## 1. One snapshot for hash and parse (DS B1, Neon B1)
- The digest in config.json and the secrets the orchestrator redacts come from the same bytes. A file that changes between its first
  and second read (any read: `io.open`, `builtins.open`, `os.open`; the changer is `ChangingFile`) must end with the recorded digest
  being of a version whose literal key is in `Gate.secrets`. Test: `test_orchestrator_secrets_and_recorded_digest_come_from_the_same_bytes`.
- `RealDispatcher` hashes and parses the same bytes: if the file changes after its first read, the constructor raises, or its settings
  hold nothing from the later content. Test: `test_dispatcher_does_not_load_a_file_it_did_not_hash`.
- A missing file never passes: a path recorded missing that now exists is refused (true today, pinned:
  `test_dispatcher_refuses_a_path_recorded_missing_that_now_exists`), and `None` is never accepted as a digest, so a config path with
  digest `None` is refused (`test_dispatcher_never_accepts_none_as_the_digest_of_a_missing_file`; a design that drops missing paths
  from `config_paths` or records another sentinel also satisfies it). A Gate's own cfg stays accepted (round-1 control test).
- Every config path has a digest (coverage, DS NB2, Neon B1.3): a `config_sha256` field that is absent, empty or lacks one path is
  refused. Test: `test_every_config_path_must_have_a_digest[...]`.
- The worker-side literal read (`gate_common.secret_values` -> `_config_literals`) never loads a file that no longer matches its
  recorded digest (Neon B1.4): it raises. Test: `test_worker_side_literals_are_not_read_from_an_unverified_file`.

## 2. The scan skip filter (DS B2, Neon B3)
- Only the exact database names at the run-dir root, plus their SQLite sidecars (`-wal`, `-shm`, `-journal`), are skipped.
  `leak.scrub` (root and nested), `temporal.db.bak`, `temporal.db.txt`, `ledger.sqlite3.notes` and files named like a database inside
  workspaces are scanned: report() is non-zero and the file is repaired or named. Test: `test_only_the_exact_databases_at_the_run_dir_root_are_skipped[...]`.
  The sidecars and databases at the root are skipped and not rewritten: `test_the_databases_and_their_sidecars_at_the_root_are_skipped[...]` (true today).
- The scrub temp cannot clobber an existing file (`out.log.scrub` survives the scrub of `out.log`) and its name is not
  `<name>.scrub`/`<name>.tmp`. Tests: `test_the_scrub_temp_cannot_clobber_an_existing_file`, `test_the_scrub_temp_name_is_not_predictable`.

## 3. No link is followed in the scan (DS NB4, Neon B2)
Observed with `FollowSpy`: any open of a path that goes through a symlink without O_NOFOLLOW is a failure.
- A symlinked file in the run dir pointing at a file with a secret is never read and is reported (report() non-zero, the name in the
  output, the target untouched, the value not printed). Test: `test_a_symlinked_file_in_the_run_dir_is_never_read_and_is_reported`.
- `scrub_file` on a path behind a symlinked parent, or on a link, never falls back to `read_bytes` and returns True (unrepairable).
  Tests: `test_a_symlinked_parent_directory_is_never_read_through`, `test_scrub_file_never_falls_back_to_reading_a_link`.
- `ingest_errors` does not follow a symlinked log, and nothing from the link's target reaches the audit log. Test:
  `test_ingest_errors_does_not_follow_a_symlinked_log`.
- Non-blocking, cheap: the digest helper `gate_common.file_sha256` follows no link (raises or returns something other than the target's
  digest): `test_the_digest_helper_follows_no_link` (DS NB4). A directory the scan cannot read (`chmod 000`) is not silently skipped:
  report() is non-zero (DS NB6): `test_an_unreadable_run_dir_directory_is_not_silently_skipped`.

Not pinned (left to review): DS NB1 (printed names), NB3 (hard links), NB5 (demo decides XDG twice), NB7; Neon NB1-NB7.
Lock: gates/graph_n3f_r2.LOCK.txt (sha256 and repo-relative path of each .py file).
