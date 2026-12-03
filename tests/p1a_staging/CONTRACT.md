# Staging Contract (`subagent.staging`)

Public API specification for `src/subagent/staging.py` (P1a staging for containerised workers).

## Constants

- `DEFAULT_QUOTA_BYTES: int = 2 * 1024 * 1024 * 1024` (2 GiB)
- `DEFAULT_MAX_FILE_BYTES: int = 10 * 1024 * 1024` (10 MiB)
- `REPORT_FILE_CAP_BYTES: int = 64 * 1024` (64 KiB)
- `DEFAULT_EXCLUDES: tuple[str, ...]` containing:
  `".git/"`, `".subagent/"`, `".env"`, `".env.*"`, `".npmrc"`, `".pypirc"`, `".netrc"`, `"*.pem"`, `"*.key"`, `"id_rsa*"`, `"credentials.json"`
- `AGENT_INSTRUCTION_FILES: frozenset[str]` = `frozenset({"CLAUDE.md", "AGENTS.md", "GEMINI.md", ".mcp.json"})`
- `REPORT_FILE_PATHS: frozenset[str]` = `frozenset({".subagent/result.json", ".subagent/test_change_request.md"})`

## Exceptions

- `StagingError(Exception)`: Base exception for staging errors.
- `SecretFound(StagingError)`: Raised by `copy_in` when a file to be copied contains a secret pattern.
  - Attribute `path: str`: POSIX relative path of the offending file.
  - `str(exc)` MUST contain `path` and MUST NEVER contain the matched secret text.
- `QuotaExceeded(StagingError)`: Raised by `copy_in` when cumulative copied bytes exceed `quota_bytes`.

## Data Types

- `ManifestEntry` (frozen dataclass):
  - `sha256: str` — lowercase hex SHA-256 of file content bytes (or UTF-8 target string for symlinks).
  - `mode: int` — POSIX mode bits (`st_mode`).
  - `kind: Literal["file", "symlink"]`
- `Manifest` (dataclass implementing `Mapping[str, ManifestEntry]`):
  - `entries: dict[str, ManifestEntry]` keyed by normalized POSIX relative path (e.g. `"src/app.py"`).
  - Supports `manifest[path]`, `path in manifest`, `len(manifest)`, and `iter(manifest)`.
- `CopyOutReport` (dataclass):
  - `applied: list[str]` — relative paths created, modified, or deleted in `dst`.
  - `refused: dict[str, str]` — relative path to human-readable refusal reason.
  - `result_json: bytes | None = None` — untrusted raw bytes of `.subagent/result.json` if valid, not written to `dst`.
  - `test_change_request: bytes | None = None` — untrusted raw bytes of `.subagent/test_change_request.md` if valid, not written to `dst`.

## Functions

### `copy_in(src: Path, dst: Path, *, exclude: Sequence[str] = DEFAULT_EXCLUDES, quota_bytes: int = DEFAULT_QUOTA_BYTES) -> Manifest`

Copies the working tree of `src` into an empty directory `dst` and returns a `Manifest` of every copied entry (`file` or `symlink`).

- `dst` must be an existing empty directory (raises `StagingError` otherwise).
- Symlinks are never followed during traversal.
- Always excludes `DEFAULT_EXCLUDES` (even if custom `exclude` is supplied) plus any caller-provided `exclude` patterns, and any symlink whose resolved target is outside `src` (including broken external symlinks).
  - Directory patterns ending with `/` (such as `.git/`, `.subagent/`) exclude matching directories at any depth.
  - File patterns (`.env`, `.env.*`, `.npmrc`, `.pypirc`, `.netrc`, `*.pem`, `*.key`, `id_rsa*`, `credentials.json`) match basenames at any depth (or relative paths when containing `/`).
- Internal symlinks (whose resolved target is inside `src`) are copied as symlinks (`kind="symlink"`).
- Runs a mandatory fail-closed secret scan on every regular file that would be copied (after exclusions) for:
  - `AKIA[0-9A-Z]{16}`
  - `-----BEGIN [A-Z ]*PRIVATE KEY-----`
  - `sk-[A-Za-z0-9]{20,}`
  - `ghp_[A-Za-z0-9]{36}`
  - `xox[bap]-`
- On `SecretFound` or `QuotaExceeded`, `copy_in` removes any partial copies so `dst` is left empty before raising.

### `copy_out(staged: Path, dst: Path, baseline: Manifest, *, allowed_write_paths: Sequence[str], allow_agent_files: bool = False, max_file_bytes: int = DEFAULT_MAX_FILE_BYTES) -> CopyOutReport`

Compares `staged` against `baseline` (not `dst`, leaving excluded files in `dst` untouched) and applies only allowed changes to `dst`.

- Change detection covers create, modify (content/type change vs `baseline`), and delete (`baseline` entry absent in `staged`; renames appear as delete + create).
- `allowed_write_paths` uses relative POSIX globs (`*` matches within one path segment, `**` matches zero or more path segments). Any change not matching `allowed_write_paths` is refused (`report.refused`) and never applied.
- Always refused regardless of `allowed_write_paths`:
  - Any path under `.git/` (or `.git` itself).
  - Any path under `.subagent/` except `.subagent/result.json` and `.subagent/test_change_request.md`.
    - Those two report files, if regular non-symlink files `<= REPORT_FILE_CAP_BYTES` (64 KiB), are returned as `bytes` in `report.result_json` / `report.test_change_request` and NOT written to `dst` (not listed in `applied` or `refused`). If symlinked or `> 64 KiB`, they are refused in `report.refused` and the corresponding field remains `None`.
  - Any symlink created, modified, or replacing a baseline entry in `staged`.
  - Any path (from `staged` or `baseline`) that is absolute or has a `..` component.
  - Any regular file larger than `max_file_bytes`.
  - Agent instruction files (`CLAUDE.md`, `AGENTS.md`, `GEMINI.md`, `.mcp.json` at any depth) unless `allow_agent_files=True` (and matching `allowed_write_paths`).
- Writes and deletes in `dst` MUST NOT follow symlinks: every path component (intermediate directories and leaf) in `dst` is verified/opened with `O_NOFOLLOW` semantics; if any component in `dst` is a symlink, the change is refused (`report.refused`) and nothing outside `dst` is touched.
