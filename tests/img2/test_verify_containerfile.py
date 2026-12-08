"""SPEC 2-4: static checks on images/Containerfile.verify-py. The file is parsed, never built.

The image keeps a virtual environment at /opt/verify made by uv from the pinned
PYTHON_VERSION, installs exactly pytest==${PYTEST_VERSION} into it, links
/usr/local/bin/python and /usr/local/bin/python3 to /opt/verify/bin/python, and makes
/opt/verify world-readable (root-owned, not writable by the worker), all before the final
USER 1000:1000."""

from __future__ import annotations

import re
import tomllib

import pytest

from .conftest import IMAGES

FILE = IMAGES / "Containerfile.verify-py"
VENV = "/opt/verify"
VENV_PY = "/opt/verify/bin/python"
LINKS = ("/usr/local/bin/python", "/usr/local/bin/python3")
PIN_TOKEN = re.compile(r'"pytest==\$(\{PYTEST_VERSION\}|PYTEST_VERSION)"')
READ_MODE = re.compile(r"(?:[ugoa]*[oa][ugoa]*)\+(?:rX|Xr)|0?755")
WRITE_MODE = re.compile(r"[ugoa]*[oa][ugoa]*\+[rxX]*w|0?[0-7]{2}[2367]$")


def instructions() -> list[tuple[str, str]]:
    """(INSTRUCTION, rest) pairs; comments dropped, backslash continuations joined."""
    assert FILE.is_file(), f"{FILE} does not exist"
    out, buf = [], ""
    for raw in FILE.read_text().splitlines():
        line = raw.strip()
        if line.startswith("#") or (not buf and not line):
            continue
        if line.endswith("\\"):
            buf += line[:-1] + " "
            continue
        buf += line
        word, _, rest = buf.partition(" ")
        out.append((word.upper(), rest.strip()))
        buf = ""
    return out


def commands() -> list[tuple[int, str]]:
    """Simple commands of every RUN, in order: (instruction index, command text)."""
    out = []
    for idx, (word, rest) in enumerate(instructions()):
        if word != "RUN":
            continue
        for part in re.split(r"&&|\|\||;", rest):
            part = part.strip().strip("()").strip()
            if part:
                out.append((idx, part))
    return out


def last_user_index() -> int:
    users = [i for i, (w, _) in enumerate(instructions()) if w == "USER"]
    assert users, "no USER instruction"
    return users[-1]


def is_install(cmd: str) -> bool:
    return bool(re.search(r"\b(pip3?|uv\s+pip|uv\s+tool|pipx)\s+install\b|\buv\s+add\b", cmd))


def pytest_installs() -> list[tuple[int, int, str]]:
    """(position, instruction index, command) of every pip/uv install that names pytest."""
    return [(pos, idx, cmd) for pos, (idx, cmd) in enumerate(commands())
            if is_install(cmd) and re.search(r"pytest", cmd, re.I)]


def args_of(cmd: str) -> list[str]:
    return cmd.split()


# --- SPEC 1: the pin reaches the file as an ARG -----------------------------------------


def test_verify_containerfile_declares_pytest_version_without_a_default():
    args = [r for w, r in instructions() if w == "ARG"]
    names = [a.partition("=")[0].strip() for a in args]
    assert "PYTEST_VERSION" in names, names
    for a in args:
        if a.partition("=")[0].strip() == "PYTEST_VERSION":
            assert "=" not in a or not a.partition("=")[2].strip(), \
                "ARG PYTEST_VERSION must have no default: the build command supplies it"


def test_verify_containerfile_declares_exactly_the_pinned_args():
    names = {r.partition("=")[0].strip() for w, r in instructions() if w == "ARG"}
    assert names == {"BASE_IMAGE", "UV_VERSION", "PYTHON_VERSION", "PYTEST_VERSION"}, names


def test_pytest_is_installed_version_exact_from_the_pin_and_double_quoted():
    installs = pytest_installs()
    assert installs, "no pip/uv install of pytest in any RUN"
    for _, _, cmd in installs:
        tokens = [t for t in args_of(cmd) if re.search(r"pytest", t, re.I)]
        assert tokens, cmd
        for token in tokens:
            assert PIN_TOKEN.fullmatch(token), \
                f'pytest must be installed as "pytest==${{PYTEST_VERSION}}", got {token!r} in {cmd}'


def test_no_unpinned_or_ranged_pytest_anywhere_in_run_lines():
    body = " ".join(r for w, r in instructions() if w == "RUN")
    for m in re.finditer(r"pytest\s*(==|>=|<=|~=|!=|>|<|===|@)?\s*(\S*)", body, re.I):
        op, rest = m.group(1), m.group(2)
        if op is None:
            continue  # a bare mention such as `python -m pytest --version` (a build self-check)
        assert op == "==" and re.match(r'\$\{?PYTEST_VERSION\}?"', rest), m.group(0)


def test_pytest_is_not_hard_coded_and_not_from_apt():
    pins = tomllib.loads((IMAGES / "pins.toml").read_text())
    text = FILE.read_text()
    body = " ".join(f"{w} {r}" for w, r in instructions())
    version = pins.get("pytest", {}).get("version")
    assert version, "images/pins.toml has no [pytest] version"
    assert version not in text, f"pytest {version} is hard-coded; it must come from pins.toml"
    assert not re.search(r"pytest==\d", body), "a literal pytest version in the Containerfile"
    for _, cmd in commands():
        if re.search(r"\b(apt-get|apt|apk|dnf|yum)\b", cmd):
            assert not re.search(r"pytest", cmd, re.I), f"pytest from the distribution: {cmd}"


# --- SPEC 2: the interpreter and the `python` command -----------------------------------


def test_the_verify_venv_is_made_by_uv_from_the_pinned_python():
    venvs = [cmd for _, cmd in commands() if re.search(r"\buv\s+venv\b", cmd)]
    assert venvs, "no `uv venv` in any RUN"
    good = [c for c in venvs
            if re.search(r'(--python|-p)[= ]"\$\{?PYTHON_VERSION\}?"', c)
            and VENV in args_of(c)]
    assert good, f'need `uv venv --python "${{PYTHON_VERSION}}" {VENV}`, got {venvs}'
    for c in good:
        assert "--system-site-packages" not in c, c


def test_pytest_is_installed_into_the_verify_venv_not_the_user_or_system():
    installs = pytest_installs()
    assert installs, "no pip/uv install of pytest in any RUN"
    for _, _, cmd in installs:
        assert VENV in cmd, f"pytest must be installed into {VENV}: {cmd}"
        assert not re.search(r"--user\b|--system\b|--break-system-packages|--target\b|--prefix\b",
                             cmd), cmd


def test_the_venv_exists_before_pytest_is_installed_into_it():
    order = commands()
    venv_pos = [p for p, (_, c) in enumerate(order)
                if re.search(r"\buv\s+venv\b", c) and VENV in args_of(c)]
    installs = pytest_installs()
    assert venv_pos and installs
    assert min(venv_pos) < min(p for p, _, _ in installs)


@pytest.mark.parametrize("link", LINKS)
def test_python_and_python3_on_the_default_path_run_the_verify_interpreter(link):
    found = []
    for _, cmd in commands():
        parts = args_of(cmd)
        if not parts or parts[0] != "ln":
            continue
        flags = [p for p in parts[1:] if p.startswith("-")]
        rest = [p for p in parts[1:] if not p.startswith("-")]
        if any("s" in f for f in flags) and rest == [VENV_PY, link]:
            found.append(cmd)
    assert found, f"need `ln -s {VENV_PY} {link}` in a RUN"


@pytest.mark.parametrize("link", LINKS)
def test_nothing_else_writes_the_python_links(link):
    writers = [cmd for _, cmd in commands()
               if link in args_of(cmd)[1:] and not (args_of(cmd)[0] == "ln"
                                                and args_of(cmd)[-2:] == [VENV_PY, link])]
    assert writers == [], writers
    for _, cmd in commands():
        assert not re.search(r"\bpython-is-python3\b|update-alternatives", cmd), cmd


def test_env_path_if_set_keeps_usr_local_bin_first_for_python():
    allowed_before = {"/usr/local/sbin", VENV + "/bin"}
    for word, rest in instructions():
        if word != "ENV" or not re.search(r"\bPATH\b", rest):
            continue
        m = re.search(r'PATH[= ]"?([^"\s]+)', rest)
        assert m, rest
        entries = m.group(1).split(":")
        assert "/usr/local/bin" in entries, f"ENV PATH drops /usr/local/bin: {rest}"
        before = entries[:entries.index("/usr/local/bin")]
        assert set(before) <= allowed_before, \
            f"ENV PATH puts {before} ahead of /usr/local/bin: {rest}"


# --- SPEC 3: readable by uid 1000, writable only by root --------------------------------


def chmods_covering(path: str) -> list[tuple[int, str]]:
    out = []
    for pos, (_, cmd) in enumerate(commands()):
        parts = args_of(cmd)
        if not parts or parts[0] != "chmod":
            continue
        if not any(p in ("-R", "--recursive") for p in parts[1:]):
            continue
        targets = [p for p in parts[1:] if not p.startswith("-")][1:]
        if any(path == t.rstrip("/") or path.startswith(t.rstrip("/") + "/") for t in targets):
            out.append((pos, cmd))
    return out


def test_the_verify_venv_is_made_world_readable_after_pytest_is_installed():
    covering = [(p, c) for p, c in chmods_covering(VENV)
                if READ_MODE.fullmatch([x for x in args_of(c)[1:] if not x.startswith("-")][0])]
    assert covering, f"need `chmod -R a+rX {VENV}` (or o+rX) in a RUN"
    installs = pytest_installs()
    assert installs
    assert max(p for p, _ in covering) > max(p for p, _, _ in installs), \
        "the chmod must come after the last pytest install"


def test_the_pinned_interpreter_stays_world_readable():
    covering = [(p, c) for p, c in chmods_covering("/opt/python")
                if READ_MODE.fullmatch([x for x in args_of(c)[1:] if not x.startswith("-")][0])]
    assert covering, "need `chmod -R a+rX /opt/python` in a RUN"


def test_the_worker_cannot_write_the_verify_venv():
    for _, cmd in commands():
        parts = args_of(cmd)
        if not parts:
            continue
        if parts[0] == "chown" and any(VENV in p or p.rstrip("/") == "/opt" for p in parts):
            raise AssertionError(f"{VENV} must stay root-owned: {cmd}")
        if parts[0] == "chmod" and any(VENV in p or p.rstrip("/") == "/opt" for p in parts):
            mode = [p for p in parts[1:] if not p.startswith("-")][0]
            assert not WRITE_MODE.search(mode), f"{VENV} must not be group/other-writable: {cmd}"


def test_venv_pytest_link_and_chmod_run_as_root_before_the_final_user():
    last = last_user_index()
    idxs = [i for i, c in commands() if VENV in c]
    assert idxs, f"no RUN mentions {VENV}"
    assert all(i < last for i in idxs), "all /opt/verify work must precede the final USER"
    users_before = [r for i, (w, r) in enumerate(instructions()) if w == "USER" and i < min(idxs)]
    assert not users_before or users_before[-1] in ("root", "0", "0:0"), users_before
