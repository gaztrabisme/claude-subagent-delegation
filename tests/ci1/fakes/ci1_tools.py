"""GNU-flavoured `tar`, `find` and `chown` for the CI-1 fake helper container.

The CI-1 fake (`ci1_container.py`) runs every `container exec` command for real on the
host, inside a Seatbelt profile that confines writes to the volume directory and makes the
volume-root `lost+found` behave like the root-owned directory a fresh ext4 volume has.
These three tools stand in for the image's GNU tar, GNU findutils and GNU coreutils
`chown` (the worker image is Debian based), because the host's BSD tools differ in the
places that matter here: bsdtar `--exclude ./x` also drops `sub/x`, BSD find words its
errors differently, and a non-root user cannot `chown` to uid 1000 on the host.

Supported (anything else exits 64 with a `fake:` message, so a gap is loud, not silent):

tar   -c/-x (also --create/--extract), -f - (stdin/stdout only), -C DIR, -v, -p, -o,
      --exclude=PAT / --exclude PAT (GNU defaults: unanchored, wildcards),
      --anchored/--no-anchored, --wildcards/--no-wildcards (apply to later excludes),
      --no-recursion, --ignore-failed-read, and the no-op options in TAR_NOOPS.
      An unreadable directory or file is reported as GNU tar does and the exit is 2.
find  start paths, then -mindepth N, -maxdepth N, -depth, -xdev/-mount, -name, -iname,
      -path/-wholename, -type [fdl], -empty, -true, -false, -prune, -print, -print0,
      -delete, !/-not, -a/-and, -o/-or, ( ). -delete turns on -depth, so -prune does
      nothing with it (GNU behaviour). Errors use GNU's wording; the exit is 1.
chown [-R] [-h] [-f] [-v] [-c] [-H|-L|-P] [--] OWNER PATH...: ownership is changed to the
      calling user (the host stand-in for uid 1000); a path the profile protects fails
      with "Operation not permitted" and the exit is 1.
"""
from __future__ import annotations

import errno
import fnmatch
import io
import os
import stat
import sys
import tarfile

TAR_NOOPS = {
    "--numeric-owner", "--no-same-owner", "--same-owner", "--no-same-permissions",
    "--same-permissions", "--preserve-permissions", "--one-file-system", "--no-xattrs",
    "--no-acls", "--no-selinux", "--overwrite", "--no-overwrite-dir", "--unlink-first",
    "--recursive-unlink", "--sparse", "--totals", "--verbose", "--delay-directory-restore",
}


def _say(tool: str, text: str) -> None:
    sys.stderr.write(f"{tool}: {text}\n")


def _why(exc: OSError) -> str:
    # The volume on the real helper is ext4 under Linux; the host profile answers EPERM.
    if exc.errno in (errno.EPERM, errno.EACCES):
        return "Permission denied"
    return exc.strerror or str(exc)


# --- tar ---------------------------------------------------------------------------

def _tar(args: list[str]) -> int:
    mode = None
    archive = None
    cdir = "."
    excludes: list[tuple[str, bool, bool]] = []
    anchored, wildcards = False, True
    recursive, ignore_failed = True, False
    members: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        if i == 0 and arg and not arg.startswith("-") and arg.isalpha():
            arg = "-" + arg  # old-style bundle: `tar cf - .`
        if arg == "--":
            members.extend(args[i + 1:])
            break
        if arg.startswith("--"):
            name, eq, value = arg.partition("=")
            needs = name in ("--file", "--directory", "--exclude")
            if needs and not eq:
                i += 1
                if i >= len(args):
                    _say("tar", f"option '{name}' requires an argument")
                    return 64
                value = args[i]
            if name == "--create":
                mode = "c"
            elif name in ("--extract", "--get"):
                mode = "x"
            elif name == "--file":
                archive = value
            elif name == "--directory":
                cdir = value
            elif name == "--exclude":
                excludes.append((value, anchored, wildcards))
            elif name == "--anchored":
                anchored = True
            elif name == "--no-anchored":
                anchored = False
            elif name == "--wildcards":
                wildcards = True
            elif name == "--no-wildcards":
                wildcards = False
            elif name == "--no-recursion":
                recursive = False
            elif name == "--recursion":
                recursive = True
            elif name == "--ignore-failed-read":
                ignore_failed = True
            elif name in TAR_NOOPS or name in ("--warning", "--format"):
                pass
            else:
                _say("tar", f"fake: unsupported option {name}")
                return 64
        elif arg.startswith("-") and len(arg) > 1:
            letters = arg[1:]
            for pos, ch in enumerate(letters):
                if ch in "fC":
                    rest = letters[pos + 1:]
                    if rest:
                        value = rest
                    else:
                        i += 1
                        if i >= len(args):
                            _say("tar", f"option requires an argument -- '{ch}'")
                            return 64
                        value = args[i]
                    if ch == "f":
                        archive = value
                    else:
                        cdir = value
                    break
                if ch == "c":
                    mode = "c"
                elif ch == "x":
                    mode = "x"
                elif ch in "vpo":
                    pass
                else:
                    _say("tar", f"fake: unsupported option -{ch}")
                    return 64
        else:
            members.append(arg)
        i += 1
    if mode is None:
        _say("tar", "You must specify one of the '-Acdtrux' options")
        return 64
    if archive != "-":
        _say("tar", "fake: only -f - (stdin/stdout) is supported")
        return 64
    if mode == "c":
        return _tar_create(cdir, members, excludes, recursive, ignore_failed)
    return _tar_extract(cdir)


def _excluded(name: str, excludes: list[tuple[str, bool, bool]]) -> bool:
    name = name.rstrip("/") or name
    for pattern, anchored, wild in excludes:
        pattern = pattern.rstrip("/") or pattern
        candidates = [name]
        if not anchored:
            candidates += [name[k + 1:] for k, ch in enumerate(name) if ch == "/"]
        for cand in candidates:
            if (fnmatch.fnmatchcase(cand, pattern) if wild else cand == pattern):
                return True
    return False


def _tar_create(cdir: str, members: list[str], excludes, recursive: bool,
                ignore_failed: bool) -> int:
    if not members:
        _say("tar", "Cowardly refusing to create an empty archive")
        return 2
    try:
        os.chdir(cdir)
    except OSError as exc:
        _say("tar", f"{cdir}: Cannot open: {_why(exc)}")
        return 2
    failed = False
    buf = io.BytesIO()
    out = tarfile.open(fileobj=buf, mode="w", format=tarfile.GNU_FORMAT)  # noqa: SIM115

    def warn(name: str, what: str, exc: OSError) -> None:
        nonlocal failed
        _say("tar", f"{name}: {what}: {_why(exc)}")
        if not ignore_failed:
            failed = True

    def add(name: str, top: bool) -> None:
        if not top and _excluded(name, excludes):
            return
        try:
            info = out.gettarinfo(name, arcname=name)
        except OSError as exc:
            warn(name, "Cannot stat", exc)
            return
        if info is None:
            _say("tar", f"{name}: socket ignored")
            return
        if info.isreg():
            try:
                with open(name, "rb") as handle:
                    out.addfile(info, handle)
            except OSError as exc:
                warn(name, "Cannot open", exc)
            return
        if info.isdir():
            info.name = name.rstrip("/") + "/" if name not in (".", "./") else "./"
            out.addfile(info)
            if not recursive and not top:
                return
            try:
                children = sorted(os.listdir(name))
            except OSError as exc:
                warn(name, "Cannot open", exc)
                return
            base = "." if name in (".", "./") else name.rstrip("/")
            for child in children:
                add(f"{base}/{child}", False)
            return
        out.addfile(info)

    for member in members:
        add(member, True)
    out.close()
    sys.stdout.buffer.write(buf.getvalue())
    sys.stdout.buffer.flush()
    if failed:
        _say("tar", "Exiting with failure status due to previous errors")
        return 2
    return 0


def _tar_extract(cdir: str) -> int:
    data = sys.stdin.buffer.read()
    try:
        os.chdir(cdir)
    except OSError as exc:
        _say("tar", f"{cdir}: Cannot open: {_why(exc)}")
        return 2
    failed = False
    dir_modes: list[tuple[str, int]] = []
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
        for member in archive:
            name = member.name.lstrip("/")
            parts = [p for p in name.split("/") if p not in ("", ".")]
            if ".." in name.split("/"):
                _say("tar", f"{member.name}: Member name contains '..'")
                failed = True
                continue
            dest = os.path.join(".", *parts) if parts else "."
            try:
                if member.isdir():
                    os.makedirs(dest, exist_ok=True)
                    dir_modes.append((dest, member.mode & 0o7777))
                elif member.isreg():
                    parent = os.path.dirname(dest)
                    if parent:
                        os.makedirs(parent, exist_ok=True)
                    if os.path.lexists(dest) and not os.path.isdir(dest):
                        os.unlink(dest)
                    with open(dest, "wb") as handle:
                        handle.write(archive.extractfile(member).read())
                    os.chmod(dest, member.mode & 0o7777)
                elif member.issym():
                    if os.path.lexists(dest):
                        os.unlink(dest)
                    os.symlink(member.linkname, dest)
                else:
                    _say("tar", f"{member.name}: fake: unsupported member type")
                    failed = True
            except OSError as exc:
                _say("tar", f"{member.name}: Cannot open: {_why(exc)}")
                failed = True
    for dest, mode in reversed(dir_modes):  # GNU tar restores directory modes last
        try:
            os.chmod(dest, mode)
        except OSError as exc:
            _say("tar", f"{dest}: Cannot change mode to {oct(mode)}: {_why(exc)}")
            failed = True
    if failed:
        _say("tar", "Exiting with failure status due to previous errors")
        return 2
    return 0


# --- find --------------------------------------------------------------------------

class _FindError(Exception):
    pass


def _find(args: list[str]) -> int:
    starts: list[str] = []
    i = 0
    while i < len(args) and not (args[i].startswith("-") or args[i] in ("!", "(", ")")):
        starts.append(args[i])
        i += 1
    if not starts:
        starts = ["."]
    opts = {"mindepth": 0, "maxdepth": None, "depth": False}
    tokens: list[str] = []
    rest = args[i:]
    k = 0
    while k < len(rest):
        tok = rest[k]
        if tok in ("-mindepth", "-maxdepth"):
            if k + 1 >= len(rest):
                _say("find", f"missing argument to `{tok}'")
                return 1
            opts[tok[1:]] = int(rest[k + 1])
            k += 2
            continue
        if tok in ("-depth", "-d"):
            opts["depth"] = True
        elif tok in ("-xdev", "-mount", "-noleaf", "-ignore_readdir_race"):
            pass
        else:
            tokens.append(tok)
        k += 1
    try:
        expr, pos = _parse_or(tokens, 0)
    except _FindError as exc:
        _say("find", str(exc))
        return 1
    if pos != len(tokens):
        _say("find", f"fake: unexpected `{tokens[pos]}'")
        return 1
    actions = {"-delete", "-print", "-print0"}
    if not any(t in actions for t in tokens):
        expr = ("and", expr, ("-print",)) if expr is not None else ("-print",)
    if expr is None:
        expr = ("-true",)
    if "-delete" in tokens:
        opts["depth"] = True
    state = {"rc": 0}

    def walk(path: str, depth: int) -> None:
        try:
            st = os.lstat(path)
        except OSError as exc:
            _say("find", f"'{path}': {_why(exc)}")
            state["rc"] = 1
            return
        is_dir = stat.S_ISDIR(st.st_mode)
        maxd = opts["maxdepth"]
        visit = depth >= opts["mindepth"]
        ctx = {"prune": False}
        if not opts["depth"] and visit:
            _eval(expr, path, st, ctx, state)
        if is_dir and (maxd is None or depth < maxd) and not (ctx["prune"] and not opts["depth"]):
            try:
                children = sorted(os.listdir(path))
            except OSError as exc:
                _say("find", f"'{path}': {_why(exc)}")
                state["rc"] = 1
                children = []
            for child in children:
                walk(os.path.join(path, child), depth + 1)
        if opts["depth"] and visit:
            _eval(expr, path, st, ctx, state)

    for start in starts:
        walk(start, 0)
    return state["rc"]


def _parse_or(tokens, pos):
    left, pos = _parse_and(tokens, pos)
    while pos < len(tokens) and tokens[pos] in ("-o", "-or"):
        right, pos = _parse_and(tokens, pos + 1)
        left = ("or", left, right)
    return left, pos


def _parse_and(tokens, pos):
    left, pos = _parse_not(tokens, pos)
    while pos < len(tokens) and tokens[pos] not in ("-o", "-or", ")"):
        if tokens[pos] in ("-a", "-and"):
            pos += 1
        right, pos = _parse_not(tokens, pos)
        left = ("and", left, right)
    return left, pos


def _parse_not(tokens, pos):
    if pos < len(tokens) and tokens[pos] in ("!", "-not"):
        inner, pos = _parse_not(tokens, pos + 1)
        return ("not", inner), pos
    return _parse_primary(tokens, pos)


def _parse_primary(tokens, pos):
    if pos >= len(tokens):
        return None, pos
    tok = tokens[pos]
    if tok == "(":
        inner, pos = _parse_or(tokens, pos + 1)
        if pos >= len(tokens) or tokens[pos] != ")":
            raise _FindError("invalid expression; I was expecting to find a ')'")
        return inner, pos + 1
    if tok in ("-name", "-iname", "-path", "-wholename", "-type"):
        if pos + 1 >= len(tokens):
            raise _FindError(f"missing argument to `{tok}'")
        return (tok, tokens[pos + 1]), pos + 2
    if tok in ("-delete", "-print", "-print0", "-prune", "-true", "-false", "-empty"):
        return (tok,), pos + 1
    raise _FindError(f"fake: unsupported find primary `{tok}'")


def _eval(node, path, st, ctx, state) -> bool:
    kind = node[0]
    if kind == "and":
        return _eval(node[1], path, st, ctx, state) and _eval(node[2], path, st, ctx, state)
    if kind == "or":
        return _eval(node[1], path, st, ctx, state) or _eval(node[2], path, st, ctx, state)
    if kind == "not":
        return not _eval(node[1], path, st, ctx, state)
    if kind == "-true":
        return True
    if kind == "-false":
        return False
    if kind == "-name":
        return fnmatch.fnmatchcase(os.path.basename(path.rstrip("/")) or path, node[1])
    if kind == "-iname":
        base = os.path.basename(path.rstrip("/")) or path
        return fnmatch.fnmatchcase(base.lower(), node[1].lower())
    if kind in ("-path", "-wholename"):
        return fnmatch.fnmatchcase(path, node[1])
    if kind == "-type":
        want = {"f": stat.S_ISREG, "d": stat.S_ISDIR, "l": stat.S_ISLNK}.get(node[1])
        if want is None:
            raise _FindError(f"fake: unsupported -type {node[1]}")
        return bool(want(st.st_mode))
    if kind == "-empty":
        if stat.S_ISDIR(st.st_mode):
            try:
                return not os.listdir(path)
            except OSError:
                return False
        return stat.S_ISREG(st.st_mode) and st.st_size == 0
    if kind == "-prune":
        ctx["prune"] = True
        return True
    if kind == "-print":
        sys.stdout.write(path + "\n")
        return True
    if kind == "-print0":
        sys.stdout.write(path + "\0")
        return True
    if kind == "-delete":
        try:
            if stat.S_ISDIR(st.st_mode):
                os.rmdir(path)
            else:
                os.unlink(path)
        except OSError as exc:
            _say("find", f"cannot delete '{path}': {_why(exc)}")
            state["rc"] = 1
            return False
        return True
    raise _FindError(f"fake: unsupported find primary `{kind}'")


# --- chown -------------------------------------------------------------------------

def _chown(args: list[str]) -> int:
    recursive = False
    owner = None
    paths: list[str] = []
    only_paths = False
    for arg in args:
        if not only_paths and arg == "--":
            only_paths = True
            continue
        if not only_paths and owner is None and arg.startswith("-") and len(arg) > 1:
            if arg == "--recursive":
                recursive = True
            elif arg in ("--no-dereference", "--verbose", "--changes", "--silent", "--quiet"):
                pass
            elif arg.startswith("--"):
                _say("chown", f"fake: unsupported option {arg}")
                return 64
            else:
                for ch in arg[1:]:
                    if ch == "R":
                        recursive = True
                    elif ch not in "hfvcHLP":
                        _say("chown", f"fake: unsupported option -{ch}")
                        return 64
            continue
        if owner is None:
            owner = arg
        else:
            paths.append(arg)
    if owner is None or not paths:
        _say("chown", "missing operand")
        return 1
    state = {"rc": 0}

    def one(path: str) -> None:
        try:
            os.lchown(path, os.getuid(), os.getgid())
        except OSError as exc:
            _say("chown", f"changing ownership of '{path}': Operation not permitted"
                 if exc.errno in (errno.EPERM, errno.EACCES) else f"'{path}': {_why(exc)}")
            state["rc"] = 1
        if recursive and os.path.isdir(path) and not os.path.islink(path):
            try:
                children = sorted(os.listdir(path))
            except OSError as exc:
                _say("chown", f"cannot read directory '{path}': {_why(exc)}")
                state["rc"] = 1
                return
            for child in children:
                one(os.path.join(path, child))

    for path in paths:
        one(path)
    return state["rc"]


def main() -> int:
    tool, args = sys.argv[1], sys.argv[2:]
    if tool == "tar":
        return _tar(args)
    if tool == "find":
        return _find(args)
    if tool == "chown":
        return _chown(args)
    _say(tool, "fake: no such tool")
    return 127


if __name__ == "__main__":
    sys.exit(main())
