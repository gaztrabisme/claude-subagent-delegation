# PIN-1 round 2 (M-G, from the Fable and Opus PIN-1 reviews, 2026-11-28)

tests/pin1/SPEC.md still holds. This round adds three items.

1. **Newline safety.** The launcher refuses with exit 78 and one `subagent-mcp launcher: refused:` stderr line when
   the session root (after `SUBAGENT_SESSION_ROOT` or the default), the resolved `install_path`, or the entry-point
   path contains a newline or carriage return. In no case does it exec a path other than
   `<root>/installs/<commit>/venv/bin/subagent-mcp` exactly. Both reviewers' probe must refuse: a root of
   `<dir>/nl` + newline + `b`, with a decoy executable at `<dir>/nl`.
2. **A refusal always has a reason.** If the validator dies or prints nothing (for example, a `python3` that exits 1
   with no output), the stderr line still names a non-empty reason after the prefix, and the exit is 78.
3. **Fixed tool paths.** The launcher calls its text tools by absolute path (`/usr/bin/sed`, `/usr/bin/head`, or
   none at all). A `PATH` set by the env file that puts fake `sed`, `head` or `printf` binaries first does not
   change what is exec'd: it either runs the real pin or refuses with 78.
