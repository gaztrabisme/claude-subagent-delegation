# CI-1 r2b: the root helper's chown argv is pinned exactly

Adds to `tests/ci1/SPEC.md` and `tests/ci1_r2/SPEC.md`, which still hold.

The `tests/ci1_r2` chown checks parse option letters before the owner. Neon's review of
TCR-CI1-R2-1 (`TCR-CI1-R2-neon.md`) showed that this shape of check passes a bare `-` and
never looks at arguments between the owner and `/workspace`. These tests close that gap.

## Required behaviour

- `copy_in` runs exactly one `chown` exec, and its command is exactly
  `["chown", "-h", "-R", "<[vm].user>", "/workspace"]`.
- `restore_protected` runs exactly one `chown` exec, with the same exact command.
- The owner operand is the configured `[vm].user` (default `1000:1000`; tested with
  `1234:1234` too). Nothing comes between the owner and `/workspace`, and no other option is
  present.

## How it is tested

Through the locked `tests/ci1_r2` fixtures, which use the `tests/ci1` fake: exec commands run
for real (sandboxed) on the volume directory, so the pinned chown must also succeed. The
recorded exec command (`calls.jsonl`, `command`) is compared by list equality.

`TCR.md` in this folder asks for the same exact pin on the locked P2 test (not applied).
