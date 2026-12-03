# Security Review: P1a staging (`src/subagent/staging.py`), reviewer: Claude (Sonnet 5.5)

Scope: `src/subagent/staging.py` at 977642d, locked tests `tests/p1a_staging*`, CONTRACT.md. Bar: S198/SIMPLE-SHAPE (copy_out runs only after the container is gone; no live-worker races). Earlier Neon rounds (B1-B6, N1, N2, r3 notes) were read and are not repeated except where I re-verified a closure by probe.

Tests: `uv run pytest -q tests/p1a_staging tests/p1a_staging_r2 tests/p1a_staging_r3` gives 33 passed.

## Verdict: REVISE (1 blocking)

The escape-class defences hold under every probe I tried (no write, delete or read outside `dst`/`staged`; no symlink followed; protected names and report files safe, including APFS case/normalization aliases). The one blocking item is a silent loss of a real change on APFS (the v1 host): a case-only rename deletes the file.

## Findings

| ID | Sev | Where | What goes wrong | Repro | Fix |
|---|---|---|---|---|---|
| C1 | blocking | staging.py:624-650 (sorted `changes`), 661-673 (apply loop), `_apply_delete` 501-511 | Changes are applied in plain `sorted()` order and case/normalization variants of one path are treated as different paths. A rename `foo.py` -> `Foo.py` (or NFC `é.py` -> NFD `é.py`) is delete(`foo.py`) + create(`Foo.py`). `"Foo.py" < "foo.py"`, so the create runs first, then the delete resolves (case-insensitive APFS) to the file just written and unlinks it. Result: the file is gone from `dst`, and `report.applied` lists both paths as success. Two creates differing only in case (`New.py`, `new.py`) likewise collapse to one file with the other change reported applied. | probe P1: baseline `foo.py`; staged rename to `Foo.py`; `copy_out(..., ["**"])` gives applied `['Foo.py','foo.py']`, `os.listdir(dst) == []`. P2 (NFC to NFD) same. P3: `New.py` + `new.py` created, applied `['New.py']`, dst holds only content `two`. | Apply all deletes before any writes; and detect folded-path collisions (`NFC(p).casefold()`) across changes and baseline, refusing every colliding path with a clear reason. |
| C2 | non-blocking | staging.py:610-622 | Only content (sha256) and kind are compared. A mode-only change (`chmod +x script.sh`) is dropped silently: nothing in `applied` or `refused`. Same for empty directories created or emptied by the worker (dirs are not tracked; a deleted directory's files are removed but the empty dir stays). | probe: `chmod-only` and `empty dir` give applied `[]`, refused `{}`. | Include the permission bits (`mode & 0o111`) in the comparison, or document that mode and dir changes are not carried. |
| C3 | non-blocking | staging.py:33-35, CONTRACT.md agent-file list | "Agent instruction files" covers only 4 names. With `allowed_write_paths=["**"]` a worker can plant `.claude/settings.json` (hooks), `.claude/commands/*`, `.gemini/settings.json`, `.codex/config.toml`, `.cursor/rules`, `.github/copilot-instructions.md`, `.githooks/*`, `.envrc`, `.vscode/tasks.json`. These run host-side the next time the orchestrator or the user opens the project. It is inside the allowed paths, so not an escape, but it defeats the purpose of the agent-file refusal. | probe: `.claude/settings.json` applied with `["**"]`. | Contract note below: extend the refused set (or refuse any dot-directory unless explicitly allowed by a non-`**` glob). |
| C4 | non-blocking | staging.py:162-180, 202 | A hard link in `src` to a file inside an excluded directory is copied: `_excluded_inodes` records only entries that match a pattern themselves, not their descendants (already noted as carry-over by Neon r3; confirmed by probe). `ln .git/config gitcfg` copies `.git/config` (remote URLs with tokens, `[credential]` lines) into staging as `gitcfg`. The secret scan does not catch `https://user:pass@host`. | probe `links`: `gitcfg` is in the staged output. | Propagate the "excluded" flag to all descendants of an excluded directory when collecting inodes. |
| C5 | non-blocking | staging.py:204-213 | Internal symlinks with an absolute target are copied verbatim (`absint -> /Users/.../src/a.txt`): host path leaked into staging, dangling in the container. No file content leaks. | probe `links`: `absint` is a symlink. | Relativize or skip absolute internal symlinks. |
| C6 | non-blocking | staging.py:43-52, 19-31 | Secret heuristics are narrow: Stripe `sk_live_...`, `rk_live_`, AWS secret access key lines, JWTs and `.aws/credentials`, `.envrc`, `*.p12`/`*.pfx`, `secrets.yml`, `.git-credentials`, `*.tfstate` pass both exclusion and scan. | probe `stripe`, `jwt/aws secret`, `custom exclude`: all copied. | Add patterns/excludes; consider a configurable extra list in the caller. |
| C7 | non-blocking | staging.py:206, 223, 143 | Unreadable (`chmod 000`) file or a non-UTF-8 symlink name/target in `src` raises raw `PermissionError` / `UnicodeEncodeError` instead of `StagingError`. Cleanup of `dst` still happens (probe confirms `dst` empty). | probe `unreadable`, `nonutf8 symlink`. | Wrap in `StagingError`. |
| C8 | non-blocking | staging.py:464 | The temp name is `.<name>.<pid>.<16hex>.tmp`, so any file whose name is longer than about 215 bytes fails `ENAMETOOLONG`. It is reported in `refused` (not silent) but is a real change that cannot be carried. | probe `names`: 250-char name refused ("File name too long"). | Use a fixed short temp name (`.tmp.<hex>`). |
| C9 | non-blocking | staging.py:661-673 | No drift check: `dst` is overwritten or deleted without comparing its current content with baseline. A host edit made after `copy_in` is clobbered if the worker also touched that file. Acceptable if the caller guarantees a quiet `dst`; otherwise this silently drops a real (human) change. | by inspection. | Compare `dst` hash with the baseline entry and refuse as "conflict" on mismatch. |
| C10 | non-blocking | staging.py:624-650 | Directory replaced by a file (`p/q` becomes file `p`): `p` is refused ("Is a directory") but `p/q` is deleted; partial application. Reported, not silent. | probe `dir->file`. | Treat a type swap atomically or refuse both. |
| C11 | non-blocking | staging.py:314-338, 376-379 | (carry-over, confirmed by inspection) `_glob_match` is recursive; unreadable staged root makes every baseline entry look deleted. Neither reaches host harm under the bar (fail-closed crash before any write; deletes limited to allowed paths). | n/a | Iterative matcher; refuse all when the root scan fails. |

## Probes run (all under /private/tmp/claude-501/p1a-probe/, APFS, case-insensitive)

copy_out:
- Symlink new, and symlink replacing a baseline file pointing at a host file: both refused; `dst/a.txt` unchanged. OK.
- Directory symlink in staged (`sub -> /out`): refused, nothing written. OK.
- `dst` intermediate dir is a symlink to an outside dir, staged writes `sub/x.txt`: refused ("Not a directory"), outside dir empty. OK.
- `dst` leaf is a symlink to an outside file, staged writes same name: refused, outside file unchanged. OK.
- FIFO, unix socket in staged, FIFO replacing a baseline file: refused as non-regular, baseline file not deleted, no hang. OK.
- `CLAUDE.md`, `sub/agents.MD`, `.MCP.json`: refused when `allow_agent_files=False`; `CLAUDE.md` applied when True. `.git/hooks/pre-commit`, `.GIT/x`, nested `sub/.git`, `.subagent/evil`, `.SubAgent/x`: refused. OK.
- Report files: valid ones returned as bytes, not written; `result.json` symlink to a host file refused (no host bytes returned); `test_change_request.md` hardlinked to another file refused (`st_nlink`); `.subagent` itself a symlink to a host dir holding `result.json`: nothing read. OK.
- Sparse 1 TiB files (new and replacing baseline): refused on size before hashing; baseline file not deleted. OK.
- Deletions: allowed-path delete applied, out-of-scope delete refused. Glob scope `src/*.py`: sub-dir and root changes refused. OK.
- Mode bits `0o6777` on a new file: written as `0o777` (setuid/setgid stripped; world-write kept). `chmod +x` only: dropped silently (C2).
- Names with newline, leading `-`, `..hidden`, backslash: applied normally, no traversal. 250-char name: refused (C8).
- `dst` hardlink to an outside file, staged modifies it: outside file untouched (temp + rename). OK.
- Dir<->file swap: partial (C10).
- Case/normalization: rename `foo.py`->`Foo.py`, NFC->NFD, case-colliding creates: file lost / collapsed (C1).
- Alias sweep: for `.git`, `.subagent`, `CLAUDE.md`, `AGENTS.md`, `GEMINI.md`, `.mcp.json`, I tried every single-codepoint insertion and substitution across U+0020-U+2FFFF on this APFS volume and found no name that APFS resolves to the protected file but whose `NFC.casefold()` differs. The folded comparison is sufficient on this host.

copy_in:
- Symlink to an outside file, `/etc/passwd`, `..`: excluded. Internal relative: kept as symlink. Absolute internal: kept verbatim (C5). Dangling `.env` link: kept dangling, no content.
- `.env` plus hardlink `notes.txt`: excluded (inode match). `sub/.ENV`: excluded. `.git/config` hardlink: copied (C4).
- `sk-ant-api03-...`: SecretFound with `dst` left empty. Secret straddling the 1 MiB chunk boundary: caught. Stripe/AWS secret key: not caught (C6).
- FIFO in src: skipped. 1 TiB sparse with 1 MiB quota: QuotaExceeded fast, `dst` empty. Unreadable file, non-UTF-8 symlink: raw exception but `dst` cleaned (C7).
- Setuid source mode is carried into staging (harmless inside the container).

## Contract notes (test change request notes, not edits)

1. CONTRACT.md copy_out: add "all deletes are applied before any create or modify, and two paths that are equal after NFC + casefold are never applied independently". Needs a locked test for the rename case (P1 above is a ready-made test). Strengthens, fail-closed.
2. CONTRACT.md `AGENT_INSTRUCTION_FILES`: widen to the executable-config set in C3, or add a rule that dot-directories need an explicit non-`**` allow.
3. CONTRACT.md change detection: state whether mode-only and empty-directory changes are carried (C2).
4. CONTRACT.md copy_in excludes: decide whether `.envrc`, `*.p12`, `.aws/`, `.git-credentials` belong in `DEFAULT_EXCLUDES` (C6).
