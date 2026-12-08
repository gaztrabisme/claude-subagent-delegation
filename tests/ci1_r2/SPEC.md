# CI-1 r2: fold-aware volume-root lost+found, no stage mkdir, restore_protected rule, root ownership flags

Follows the reviews of builder commit 909164e (`REVIEW-CI1-neon.md`, `REVIEW-CI1-qwen4.md`).
`tests/ci1/SPEC.md` still holds in full; this adds to it.

"Root entry" means the first component of a normalised tar member name (after `./` is
stripped). "Folds to lost+found" means NFC then casefold equals `lost+found`, the same fold
model `_folded_member_path` uses for collisions.

## Live facts (measured on Apple `container` 1.7.1, 2026-12-08, by the coordinator)

- `container exec -u 0 <helper> id -u` prints `0`: `exec -u 0` is honoured.
- A helper started with `--cap-drop ALL --cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add
  FOWNER` has `CapEff` `0x0b` (exactly those three).

## Required behaviour

1. **copy_out, fold-aware** (Neon HIGH, Qwen4 MEDIUM 1). Any root entry that folds to
   `lost+found` in a spelling other than exact lowercase (`LOST+FOUND/x.py`, `Lost+Found` as
   a file, directory, empty directory or symlink), and any exact `lost+found` that is not a
   directory or has anything below it, is refused and reported in `CopyOutReport.refused`
   under its own spelling (the key's first component is the member's own root name), never
   applied, even with `allowed_write_paths` `["**"]` or one naming the spelling; no other
   path gains a refusal and the worker's other changes still apply. These entries take part
   in fold-collision detection: two root spellings (`lost+found/` and `Lost+Found/`) are a
   collision and both spellings are refused. Only an exact lowercase `lost+found` directory
   with nothing below it, and no fold twin, is dropped silently (`refused == {}`,
   `applied == []`). The ext4 twin case (`lost+found/` beside `LOST+FOUND/pwn.py`) never
   produces `lost+found/pwn.py` in the worktree. A deeper entry in any case
   (`src/LOST+FOUND/x.py`, `src/Lost+Found`) is ordinary and is copied out normally.
2. **No lost+found in the host stage** (Neon HIGH, Qwen4 LOW 1). Neither extraction pass
   creates any root entry that folds to `lost+found` in the host staging tree. Checked by a
   spy on the staging directory when `_extract_host_tar` returns and when `staging.copy_out`
   is called (both are module attributes the code already calls through).
3. **restore_protected** (Qwen4 MEDIUM 2). The protected-path removal never targets a root
   entry that folds to `lost+found` or anything below it, whatever the protected patterns
   (`**`, or patterns naming `lost+found`, `Lost+Found/**`, `LOST+FOUND/**`): no `rm` argv
   names it, and the directory and its contents are still in the volume afterwards.
   Ordinary protected paths are still restored to the host's bytes.
   Narrowed by TCR-CI1-R3-1: only the exact lowercase root directory is kept; see `tests/ci1_r3/SPEC.md`.
4. **Root helper ownership and modes** (Neon LOW).
   - Every `chown` exec (copy_in and restore_protected) has `-h` (or `--no-dereference`)
     and `-R` (or `--recursive`) as options **before** the owner operand, so it does not
     rely on GNU argument permutation (BusyBox/musl and POSIX `chown` stop at the first
     operand). Owner and path stay `1000:1000` and `/workspace`.
   - Every `tar` extract exec has `--no-same-owner`.
   - No set-id or sticky bit from the staged tar lands in the volume, by
     `--no-same-permissions` on the extract or by masking modes on the host before the tar
     is built (`_tar_dir`). A host file with mode 04755 must not arrive with 04000, through
     copy_in or restore_protected.

## How the tests model it (offline)

`fakes/r2_container.py` wraps the locked `tests/ci1/fakes/ci1_container.py` unchanged:

- Scenario `r2_extra_members` appends members to every `tar -c` archive the helper writes.
  The macOS volume directory is case-insensitive and cannot hold both `lost+found` and
  `LOST+FOUND`; real ext4 can, so the twin is injected.
- The host sandbox silently strips set-id bits, so the volume cannot show them. The wrapper
  instead records, in `<state>/r2_setid.jsonl`, each member with any 0o7000 bit in an
  archive that a `tar -x` exec receives without `--no-same-permissions` (GNU tar run as root
  keeps those bits by default). With the option, it masks the modes to 0o777 first and
  records nothing.

The tests' own fixture `staged` spies on `subagent.vm._extract_host_tar` and
`subagent.staging.copy_out` to list the staging tree.

## Locked-test conflict

Item 4's portable `chown -h -R 1000:1000 /workspace` cannot meet the locked
`tests/p2_isolation/test_staging_hookup.py::test_copy_in_hands_ownership_to_the_worker_user_after_extracting`
(`args[:2] == ["-R", "1000:1000"]`). The GNU-only form `chown -R 1000:1000 -h /workspace`
meets that test but fails the locked `tests/ci1` fake, whose `chown` does not permute
(`chown: '-h': No such file or directory`), and is not portable anyway. See `TCR.md`.
