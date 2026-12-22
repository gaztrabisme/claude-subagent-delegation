"""images/Containerfile.dsh, the npm lockfile and package.json it installs from, and the [dsh]
pin in images/pins.toml (SPEC section 7). Files are parsed only; nothing is built or
downloaded."""

from __future__ import annotations

import json
import re
import tomllib

import pytest

from tests.img1_r2.test_injection import run_lines, unquoted_expansions

from .conftest import (
    GUARD_NAMES,
    IMAGES,
    NPM_REGISTRY,
    PROBE_INTEGRITY,
    PROBE_LOCK_PACKAGES_SHA256,
    PROBE_VERSION,
    ROLE_NAMES,
    packages_digest,
    tarball_url,
)

CONTAINERFILE = IMAGES / "Containerfile.dsh"
LOCK = IMAGES / "dsh-package-lock.json"
PACKAGE = IMAGES / "dsh-package.json"
DSH_ARGS = {"DSH_VERSION", "DSH_INTEGRITY"}
VERSION_RE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*)?")
INTEGRITY_RE = re.compile(r"sha512-[A-Za-z0-9+/]{86}==")
SHELL_PIPE = re.compile(r"\|\s*(?:sudo\s+)?(?:/usr)?(?:/bin/)?(?:sh|bash|dash|zsh|ash)\b")
HOST_VALUES = re.compile(r"100\.106\.|192\.168\.|Tailscale|\.omlx|/Users/|/home/(?!worker\b)")
DSH_PKG = "node_modules/@deepseek-ai/dsh"


def instructions(text: str) -> list[tuple[str, str]]:
    """(KEYWORD, rest) per logical line; comments dropped, continuations joined."""
    out, buf = [], ""
    for raw in text.splitlines():
        line = raw.strip()
        if not buf and (not line or line.startswith("#")):
            continue
        if line.endswith("\\"):
            buf += line[:-1] + " "
            continue
        buf += line
        word, _, rest = buf.partition(" ")
        out.append((word.upper(), rest.strip()))
        buf = ""
    return out


@pytest.fixture(scope="module")
def text() -> str:
    assert CONTAINERFILE.is_file(), "images/Containerfile.dsh does not exist"
    return CONTAINERFILE.read_text(encoding="utf-8")


def _pins() -> dict:
    return tomllib.loads((IMAGES / "pins.toml").read_text(encoding="utf-8"))


def _lock() -> dict:
    assert LOCK.is_file(), "images/dsh-package-lock.json does not exist"
    return json.loads(LOCK.read_text(encoding="utf-8"))


def _package() -> dict:
    assert PACKAGE.is_file(), "images/dsh-package.json does not exist"
    return json.loads(PACKAGE.read_text(encoding="utf-8"))


# --- Containerfile.dsh -----------------------------------------------------------------


def test_the_header_marks_the_image_experimental(text):
    header = [line for line in text.splitlines()[:8] if line.startswith("#")]
    assert header, "no header comment"
    assert re.search(r"(?i)experimental", "\n".join(header))


def test_it_builds_from_the_pinned_base_and_declares_exactly_the_dsh_pins(text):
    ins = instructions(text)
    args = [rest.split("=")[0].strip() for word, rest in ins if word == "ARG"]
    assert set(args) == {"BASE_IMAGE"} | DSH_ARGS
    froms = [rest for word, rest in ins if word == "FROM"]
    assert froms and froms[0].split()[0] in ("${BASE_IMAGE}", "$BASE_IMAGE")


def test_the_build_check_accepts_it():
    from subagent import vm_build

    declared = vm_build._check_containerfile("Containerfile.dsh",
                                             CONTAINERFILE.read_text(encoding="utf-8"))
    assert set(declared) == {"BASE_IMAGE"} | DSH_ARGS


def test_no_fetch_tool_installer_or_unlocked_npm_install(text):
    lowered = text.lower()
    assert "install.sh" not in lowered
    assert not SHELL_PIPE.search(text), SHELL_PIPE.search(text)
    assert not [w for w, _ in instructions(text) if w == "ADD"], "ADD fetches unchecked"
    for cmd in run_lines(CONTAINERFILE):
        assert not re.search(r"\b(curl|wget)\b", cmd), cmd
        assert not re.search(r"\bnpm\s+(install|i|add|update|exec)\b", cmd), cmd
        assert not re.search(r"\b(npx|yarn|pnpm|corepack)\b", cmd), cmd
        assert "--registry" not in cmd, cmd


def test_dsh_is_installed_by_npm_ci_from_the_lockfile_with_scripts_off(text):
    runs = [r for r in run_lines(CONTAINERFILE) if re.search(r"\bnpm\s+ci\b", r)]
    assert len(runs) == 1, runs
    (cmd,) = runs
    assert "--ignore-scripts" in cmd, cmd
    # Every step is &&-chained, so a failed check or install stops the build.
    assert ";" not in cmd and "||" not in cmd, cmd


def test_the_pinned_integrity_is_checked_no_later_than_the_install():
    runs = run_lines(CONTAINERFILE)
    ci = next(i for i, r in enumerate(runs) if re.search(r"\bnpm\s+ci\b", r))
    checks = [i for i, r in enumerate(runs) if '"${DSH_INTEGRITY}' in r]
    assert checks, "DSH_INTEGRITY is declared but no RUN checks it"
    assert min(checks) <= ci
    for i in checks:
        assert ";" not in runs[i] and "||" not in runs[i], runs[i]


def test_every_variable_in_a_run_line_is_double_quoted():
    runs = run_lines(CONTAINERFILE)
    assert runs
    for cmd in runs:
        assert not unquoted_expansions(cmd), cmd
    assert any("${DSH_VERSION}" in cmd for cmd in runs), "DSH_VERSION is declared but unused"


def test_the_lockfile_package_json_entry_script_and_canary_are_copied_in(text):
    raw = [rest.split() for word, rest in instructions(text) if word == "COPY"]
    assert not [c for c in raw if any(p.startswith("--from") for p in c)]
    copies = [[p for p in c if not p.startswith("--")] for c in raw]
    assert any(c[:1] == ["dsh-package-lock.json"] and c[-1].endswith("package-lock.json")
               for c in copies), copies
    assert any(c[:1] == ["dsh-package.json"] and c[-1].endswith("/package.json")
               for c in copies), copies
    assert any(c[:2] == ["subagent-dsh", "/usr/local/bin/subagent-dsh"] for c in copies)
    assert any(c[:2] == ["subagent-canary", "/usr/local/bin/subagent-canary"] for c in copies)
    assert re.search(r"\bpython3\b", text), "the canary is a python3 script"


def test_dsh_is_reachable_on_the_worker_path(text):
    """The worker PATH is /usr/local/bin:/usr/bin:/bin; the image puts dsh there."""
    assert re.search(r"/usr/(?:local/)?bin/dsh\b", text), "no dsh under /usr/local/bin or /usr/bin"


def test_no_route_secret_guard_or_proxy_names_are_baked_into_the_image(text):
    for word, rest in instructions(text):
        if word == "ENV":
            names = re.findall(r"([A-Za-z_][A-Za-z0-9_]*)=", rest) or [rest.split()[0]]
            for name in names:
                assert name not in ROLE_NAMES | GUARD_NAMES, name
                assert not re.search(r"(?i)key|token|secret|proxy|deepseek|dsh_home", name), name
    for word in ("dsh-guard", "SUBAGENT_DSH", "credentials", "deepseek-account"):
        assert word not in text, word


def test_it_runs_as_the_unprivileged_worker_in_the_workspace(text):
    ins = instructions(text)
    users = [rest for word, rest in ins if word == "USER"]
    assert users and users[-1] == "1000:1000"
    assert [rest for word, rest in ins if word == "WORKDIR"][-1] == "/workspace"


@pytest.mark.parametrize("name", ["Containerfile.dsh", "subagent-dsh", "dsh-package.json",
                                  "dsh-package-lock.json", "pins.toml"])
def test_no_host_value_in_the_image_files(name):
    body = (IMAGES / name).read_text(encoding="utf-8")
    assert not HOST_VALUES.search(body), (name, HOST_VALUES.search(body))


# --- the [dsh] pin and the base --------------------------------------------------------


def test_pins_toml_pins_dsh_by_version_and_npm_integrity():
    dsh = _pins()["dsh"]
    assert set(dsh) == {"version", "integrity"}
    assert VERSION_RE.fullmatch(dsh["version"]), dsh["version"]
    assert INTEGRITY_RE.fullmatch(dsh["integrity"]), dsh["integrity"]


def test_the_probe_version_pins_the_probe_integrity():
    dsh = _pins()["dsh"]
    if dsh["version"] != PROBE_VERSION:
        pytest.skip(f"pinned {dsh['version']}, not the probe's {PROBE_VERSION}")
    assert dsh["integrity"] == PROBE_INTEGRITY


def test_the_dsh_image_base_is_a_digest_pinned_node_24_slim():
    from subagent import vm_build

    (spec,) = [s for s in vm_build.IMAGES if s.name == "dsh"]
    ref = _pins()["base"][spec.base_key]
    assert re.fullmatch(r"node:24-slim@sha256:[0-9a-f]{64}", ref), ref


def test_the_other_bases_are_unchanged_by_the_dsh_base():
    from subagent import vm_build

    by_name = {s.name: s for s in vm_build.IMAGES}
    base = _pins()["base"]
    assert by_name["dsh"].base_key not in (by_name["claude"].base_key,
                                           by_name["verify-py"].base_key)
    assert base[by_name["claude"].base_key].startswith("node:22-slim@sha256:")


# --- the lockfile and package.json -----------------------------------------------------


def test_the_lockfile_pins_exactly_the_pinned_dsh_tarball():
    pins = _pins()["dsh"]
    entry = _lock()["packages"][DSH_PKG]
    assert entry["version"] == pins["version"]
    assert entry["integrity"] == pins["integrity"]
    assert entry["resolved"] == tarball_url(pins["version"])


def test_every_locked_package_comes_from_the_npm_registry_with_a_sha512():
    lock = _lock()
    assert lock.get("lockfileVersion") in (2, 3)
    packages = lock["packages"]
    assert len(packages) > 2
    for name, entry in packages.items():
        if name == "":
            continue
        assert name.startswith("node_modules/"), name
        assert not entry.get("link"), name
        assert str(entry.get("resolved", "")).startswith(NPM_REGISTRY), (name, entry.get("resolved"))
        assert INTEGRITY_RE.fullmatch(str(entry.get("integrity", ""))), name


def test_the_lockfile_root_and_package_json_ask_for_dsh_only():
    lock_root = _lock()["packages"][""]
    package = _package()
    assert set(lock_root.get("dependencies", {})) == {"@deepseek-ai/dsh"}
    assert package.get("dependencies") == lock_root["dependencies"]
    assert "scripts" not in package and "scripts" not in lock_root
    assert not {"devDependencies", "optionalDependencies", "overrides"} & set(package)
    spec = package["dependencies"]["@deepseek-ai/dsh"]
    assert spec in (_pins()["dsh"]["version"], "^" + _pins()["dsh"]["version"]), spec


def test_the_probe_version_ships_the_probe_lockfile():
    """The lockfile L-DSH0 generated for 0.2.2-rc.5 (741 packages), carried over unchanged."""
    if _pins()["dsh"]["version"] != PROBE_VERSION:
        pytest.skip("not the probe's version")
    assert packages_digest(_lock()["packages"]) == PROBE_LOCK_PACKAGES_SHA256
