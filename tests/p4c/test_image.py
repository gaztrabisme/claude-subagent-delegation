"""images/Containerfile.agy, the entry script images/subagent-agy and the [agy] pin in
images/pins.toml (SPEC section 6). Files are parsed or run with a fake agy; nothing is built
or downloaded."""

from __future__ import annotations

import json
import re
import stat
import subprocess
import tomllib

import pytest

from tests.img1_r2.test_injection import run_lines, unquoted_expansions

from .conftest import (
    IMAGES,
    ROLE_NAMES,
    SHA_PREFIX,
    SHA_SUFFIX,
    SPIKE_URL,
    SPIKE_VERSION,
)

CONTAINERFILE = IMAGES / "Containerfile.agy"
ENTRY = IMAGES / "subagent-agy"
AGY_ARGS = {"AGY_VERSION", "AGY_URL", "AGY_SHA512"}
SHA512_RE = re.compile(r"[0-9a-f]{128}")
VERSION_RE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
SHELL_PIPE = re.compile(r"\|\s*(?:sudo\s+)?(?:/usr)?(?:/bin/)?(?:sh|bash|dash|zsh|ash)\b")
HOST_VALUES = re.compile(r"100\.106\.|192\.168\.|Tailscale|\.omlx|AIza|/Users/|/home/(?!worker\b)")


def url_re(version: str) -> re.Pattern[str]:
    return re.compile(
        r"https://storage\.googleapis\.com/antigravity-public/antigravity-cli/"
        + re.escape(version) + r"-[0-9]+/linux-arm/cli_linux_arm64\.tar\.gz")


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
    assert CONTAINERFILE.is_file(), "images/Containerfile.agy does not exist"
    return CONTAINERFILE.read_text(encoding="utf-8")


# --- Containerfile.agy -----------------------------------------------------------------


def test_the_header_marks_the_image_experimental(text):
    header = [line for line in text.splitlines()[:8] if line.startswith("#")]
    assert header, "no header comment"
    assert re.search(r"(?i)experimental", "\n".join(header))


def test_it_builds_from_the_pinned_base_and_declares_exactly_the_agy_pins(text):
    ins = instructions(text)
    args = [rest.split("=")[0].strip() for word, rest in ins if word == "ARG"]
    assert set(args) == {"BASE_IMAGE"} | AGY_ARGS
    froms = [rest for word, rest in ins if word == "FROM"]
    assert froms and froms[0].split()[0] in ("${BASE_IMAGE}", "$BASE_IMAGE")


def test_the_build_check_accepts_it():
    from subagent import vm_build

    declared = vm_build._check_containerfile("Containerfile.agy",
                                             CONTAINERFILE.read_text(encoding="utf-8"))
    assert set(declared) == {"BASE_IMAGE"} | AGY_ARGS


def test_no_installer_script_no_pipe_to_a_shell_no_add(text):
    lowered = text.lower()
    assert "install.sh" not in lowered
    assert "agy install" not in lowered
    assert not SHELL_PIPE.search(text), SHELL_PIPE.search(text)
    assert not [w for w, _ in instructions(text) if w == "ADD"], "ADD fetches without sha512"


def test_the_tarball_is_checked_against_the_pinned_sha512_before_it_is_unpacked(text):
    runs = [r for r in run_lines(CONTAINERFILE) if "AGY_URL" in r]
    assert len(runs) == 1, runs
    (cmd,) = runs
    assert '"${AGY_URL}"' in cmd
    assert "sha512sum" in cmd and '"${AGY_SHA512}' in cmd
    assert re.search(r"sha512sum\b[^&]*\s(?:-c|--check)\b", cmd), cmd
    tar = cmd.find("tar ")
    assert tar != -1, "the RUN that fetches does not unpack"
    assert cmd.find("sha512sum") < tar
    # Every step is &&-chained, so a failed fetch or checksum stops the build.
    assert ";" not in cmd and "||" not in cmd, cmd


def test_every_variable_in_a_run_line_is_double_quoted():
    runs = run_lines(CONTAINERFILE)
    assert runs
    for cmd in runs:
        assert not unquoted_expansions(cmd), cmd
    assert any("${AGY_VERSION}" in cmd for cmd in runs), "AGY_VERSION is declared but unused"


def test_the_entry_script_and_canary_are_copied_in(text):
    copies = [rest for word, rest in instructions(text) if word == "COPY"]
    assert any(c.split()[:2] == ["subagent-agy", "/usr/local/bin/subagent-agy"] for c in copies)
    assert any(c.split()[:2] == ["subagent-canary", "/usr/local/bin/subagent-canary"]
               for c in copies)
    assert re.search(r"\bpython3\b", text), "the canary is a python3 script"


def test_no_route_or_secret_names_are_baked_into_the_image(text):
    for word, rest in instructions(text):
        if word == "ENV":
            names = re.findall(r"([A-Za-z_][A-Za-z0-9_]*)=", rest) or [rest.split()[0]]
            for name in names:
                assert name not in ROLE_NAMES, name
                assert not re.search(r"(?i)key|token|secret|proxy", name), name


def test_it_runs_as_the_unprivileged_worker_in_the_workspace(text):
    ins = instructions(text)
    users = [rest for word, rest in ins if word == "USER"]
    assert users and users[-1] == "1000:1000"
    assert [rest for word, rest in ins if word == "WORKDIR"][-1] == "/workspace"


@pytest.mark.parametrize("path", [CONTAINERFILE, ENTRY], ids=lambda p: p.name)
def test_no_host_value_or_sandbox_flag(path):
    body = path.read_text(encoding="utf-8")
    assert not HOST_VALUES.search(body), HOST_VALUES.search(body)
    assert "--sandbox" not in body


# --- the entry script ------------------------------------------------------------------


FAKE_AGY = """#!/bin/sh
printf '%s\\n' "$@" > "$P4C_OUT/args"
printf '%s' "$GEMINI_API_KEY" > "$P4C_OUT/key"
cp "$HOME/.gemini/antigravity-cli/settings.json" "$P4C_OUT/settings.json"
exit 5
"""


@pytest.fixture
def entry(tmp_path):
    assert ENTRY.is_file(), "images/subagent-agy does not exist"
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    agy = fakebin / "agy"
    agy.write_text(FAKE_AGY)
    agy.chmod(0o755)
    out = tmp_path / "out"
    out.mkdir()
    home = tmp_path / "tmpfs" / "agy-home"  # does not exist yet, as on the fresh tmpfs

    def call(*args: str, env: dict[str, str] | None = None):
        base = {"PATH": f"{fakebin}:/usr/bin:/bin", "HOME": str(home), "P4C_OUT": str(out),
                "GEMINI_API_KEY": "slot-token-for-test"}
        if env is not None:
            base = {k: v for k, v in {**base, **env}.items() if v is not None}
        return subprocess.run(["/bin/sh", str(ENTRY), *args], env=base, capture_output=True,
                              text=True, timeout=30)

    call.home = home  # type: ignore[attr-defined]
    call.out = out  # type: ignore[attr-defined]
    return call


def test_the_entry_script_is_an_executable_posix_shell_script():
    assert ENTRY.read_text(encoding="utf-8").splitlines()[0] in ("#!/bin/sh", "#!/usr/bin/env sh")
    assert ENTRY.stat().st_mode & stat.S_IXUSR


def test_it_writes_gemini_api_key_mode_settings_and_execs_agy_with_the_args(entry):
    proc = entry("-p", "two words", "--model", "Gemini 3.6 Flash (Low)")
    assert proc.returncode == 5, proc.stderr
    assert (entry.out / "args").read_text().splitlines() == [
        "-p", "two words", "--model", "Gemini 3.6 Flash (Low)"]
    assert json.loads((entry.out / "settings.json").read_text()) == {"modelProvider": "gemini"}
    settings = entry.home / ".gemini" / "antigravity-cli" / "settings.json"
    assert stat.S_IMODE(settings.stat().st_mode) == 0o600
    assert (entry.out / "key").read_text() == "slot-token-for-test"


def test_it_replaces_an_existing_settings_file(entry):
    target = entry.home / ".gemini" / "antigravity-cli"
    target.mkdir(parents=True)
    (target / "settings.json").write_text('{"modelProvider": "google-oauth"}')
    (target / "settings.json").chmod(0o644)
    proc = entry("-p", "x")
    assert proc.returncode == 5, proc.stderr
    assert json.loads((target / "settings.json").read_text()) == {"modelProvider": "gemini"}
    assert stat.S_IMODE((target / "settings.json").stat().st_mode) == 0o600


def test_without_home_it_fails_and_does_not_start_agy(entry):
    proc = entry("-p", "x", env={"HOME": None})
    assert proc.returncode != 0
    assert not (entry.out / "args").exists()


def test_the_entry_script_sets_no_route_value_and_fetches_nothing():
    body = ENTRY.read_text(encoding="utf-8")
    for name in sorted(ROLE_NAMES) + ["HTTPS_PROXY", "HTTP_PROXY"]:
        assert not re.search(rf"\b{name}=", body), name
    assert not re.search(r"\b(curl|wget|nc|python3?)\b", body)
    assert re.search(r'exec\s+agy\s+"\$@"', body)


# --- the [agy] pin ---------------------------------------------------------------------


def _pins() -> dict:
    return tomllib.loads((IMAGES / "pins.toml").read_text(encoding="utf-8"))


def test_pins_toml_pins_agy_by_version_url_and_sha512():
    agy = _pins()["agy"]
    assert VERSION_RE.fullmatch(agy["version"]), agy["version"]
    assert url_re(agy["version"]).fullmatch(agy["url"]), agy["url"]
    assert SHA512_RE.fullmatch(agy["sha512"]), "sha512 must be 128 lower-case hex"


def test_the_spike_version_pins_the_spike_tarball():
    agy = _pins()["agy"]
    if agy["version"] != SPIKE_VERSION:
        pytest.skip(f"pinned {agy['version']}, not the spike's {SPIKE_VERSION}")
    assert agy["url"] == SPIKE_URL
    assert agy["sha512"].startswith(SHA_PREFIX) and agy["sha512"].endswith(SHA_SUFFIX)


def test_the_agy_image_base_is_the_digest_pinned_node_base():
    from subagent import vm_build

    (spec,) = [s for s in vm_build.IMAGES if s.name == "agy"]
    ref = _pins()["base"][spec.base_key]
    assert re.fullmatch(r"node:22-slim@sha256:[0-9a-f]{64}", ref), ref


def test_the_fixture_sha512_is_not_in_the_repository_pins():
    """The tests' stand-in checksum must never be committed as the real pin."""
    from .conftest import FIXTURE_SHA512

    assert _pins()["agy"]["sha512"] != FIXTURE_SHA512
