"""Static checks on images/Containerfile.* and images/pins.toml. Files are parsed, never built."""

from __future__ import annotations

import re
import tomllib

import pytest

from subagent.vm import _safe_image_ref

from .conftest import IMAGES

FILES = {"claude": IMAGES / "Containerfile.claude", "verify-py": IMAGES / "Containerfile.verify-py"}
SEMVER = re.compile(r"\d+\.\d+\.\d+")
SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSW|CREDENTIAL|AUTH", re.I)
SECRET_VALUE = re.compile(r"sk-ant-|ghp_|AKIA[0-9A-Z]{8}|-----BEGIN|xox[bp]-")
NETTOOLS = ("netcat", "iproute2", "nmap", "telnet", "socat", "ncat")


def instructions(path) -> list[tuple[str, str]]:
    """(INSTRUCTION, rest) pairs; comments dropped, backslash continuations joined."""
    assert path.is_file(), f"{path} does not exist"
    out, buf = [], ""
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not buf and (not line or line.startswith("#")):
            continue
        if line.startswith("#"):
            continue
        if line.endswith("\\"):
            buf += line[:-1] + " "
            continue
        buf += line
        word, _, rest = buf.partition(" ")
        out.append((word.upper(), rest.strip()))
        buf = ""
    return out


def pins() -> dict:
    path = IMAGES / "pins.toml"
    assert path.is_file(), "images/pins.toml does not exist"
    return tomllib.loads(path.read_text())


def arg_names(path) -> list[str]:
    return [rest.partition("=")[0].strip() for word, rest in instructions(path) if word == "ARG"]


def test_pins_toml_pins_base_by_local_tag_and_exact_versions():
    data = pins()
    for key in ("claude", "verify_py"):
        ref = data["base"][key]
        name, at, digest = ref.partition("@")
        assert at and re.fullmatch(r"sha256:[0-9a-f]{64}", digest), ref
        assert _safe_image_ref(name), ref
        assert not name.endswith(":latest")
    assert re.fullmatch(r"\d+\.\d+\.\d+", data["claude"]["version"])
    assert re.fullmatch(r"\d+\.\d+\.\d+", data["uv"]["version"])
    python = data["python"]["version"]
    assert re.fullmatch(r"3\.\d+\.\d+", python) and int(python.split(".")[1]) >= 11


@pytest.mark.parametrize("name", sorted(FILES))
def test_runs_as_non_root_1000_and_has_a_worker_home(name):
    ins = instructions(FILES[name])
    users = [rest for word, rest in ins if word == "USER"]
    assert users and users[-1] == "1000:1000", users
    last_user_idx = max(i for i, (word, _) in enumerate(ins) if word == "USER")
    assert [r for w, r in ins[last_user_idx + 1:] if w == "USER"] == []
    text = "\n".join(rest for _, rest in ins)
    assert "/home/worker" in text
    assert any(w == "ENV" and re.search(r"HOME[= ]+/home/worker", r) for w, r in ins)


@pytest.mark.parametrize("name", sorted(FILES))
def test_no_pipe_to_shell_download_and_no_add_from_url(name):
    for word, rest in instructions(FILES[name]):
        assert not (word == "ADD" and re.search(r"https?://|ftp://|git@|\.git\b", rest)), rest
        if word == "RUN":
            assert not re.search(r"\b(curl|wget)\b[^|;]*\|\s*(sudo\s+)?(ba|da|z)?sh\b", rest), rest
            assert not re.search(r"\$\(\s*(curl|wget)\b", rest), rest
            assert not re.search(r"\b(ba|da|z)?sh\s+-c\s+[\"']?\$\(\s*(curl|wget)", rest), rest


@pytest.mark.parametrize("name", sorted(FILES))
def test_every_version_comes_from_pins_toml(name):
    path = FILES[name]
    data = pins()
    ins = instructions(path)
    body = "\n".join(f"{w} {r}" for w, r in ins)
    assert not SEMVER.search(body), SEMVER.search(body).group(0)
    assert ":latest" not in body
    for value in (data["claude"]["version"], data["uv"]["version"], data["python"]["version"],
                  data["base"]["claude"], data["base"]["verify_py"]):
        assert value not in body, f"{value} is hard-coded; it must come from pins.toml"
    from_lines = [r for w, r in ins if w == "FROM"]
    assert from_lines and all(re.fullmatch(r"\$\{?BASE_IMAGE\}?(\s+AS\s+\w+)?", r, re.I)
                              for r in from_lines), from_lines
    for arg in arg_names(path):
        raw = [r for w, r in ins if w == "ARG" and r.partition("=")[0].strip() == arg]
        assert all("=" not in r or not r.partition("=")[2].strip() for r in raw), \
            f"ARG {arg} must have no default: the build command supplies it"


def test_claude_image_pins_claude_code_and_declares_only_pinned_args():
    ins = instructions(FILES["claude"])
    assert set(arg_names(FILES["claude"])) == {"BASE_IMAGE", "CLAUDE_VERSION"}
    runs = " ".join(r for w, r in ins if w == "RUN")
    assert re.search(r"@anthropic-ai/claude-code@\$\{?CLAUDE_VERSION\}?", runs), runs
    assert len(re.findall(r"claude-code", runs)) == len(
        re.findall(r"claude-code@\$\{?CLAUDE_VERSION\}?", runs)), "an unpinned claude-code install"


def test_verify_image_pins_python_and_uv_and_declares_only_pinned_args():
    ins = instructions(FILES["verify-py"])
    assert set(arg_names(FILES["verify-py"])) == {"BASE_IMAGE", "UV_VERSION", "PYTHON_VERSION",
                                                  "PYTEST_VERSION"}
    runs = " ".join(r for w, r in ins if w == "RUN")
    assert re.search(r"\$\{?UV_VERSION\}?", runs) and re.search(r"\$\{?PYTHON_VERSION\}?", runs)


def test_canary_is_copied_into_the_worker_image_and_not_writable_by_the_worker():
    ins = instructions(FILES["claude"])
    copies = [r for w, r in ins if w == "COPY" and "subagent-canary" in r]
    assert copies, "the canary must be copied into the image"
    assert any(re.search(r"/usr/(local/)?bin/(subagent-canary)?\s*$", c) for c in copies), copies
    assert not any(re.search(r"--chown=(1000|worker)", c) for c in copies), copies
    assert (IMAGES / "subagent-canary").is_file()
    assert not any(w == "COPY" and "subagent-canary" in r
                   for w, r in instructions(FILES["verify-py"])), "verify has no canary"


@pytest.mark.parametrize("name", sorted(FILES))
def test_no_secrets_and_no_credential_env_or_args(name):
    for word, rest in instructions(FILES[name]):
        assert not SECRET_VALUE.search(rest), rest
        if word in ("ENV", "ARG"):
            for item in re.findall(r"([A-Za-z_][A-Za-z0-9_]*)=", rest) or [rest.split()[0]]:
                assert not SECRET_NAME.search(item), item
                assert not item.upper().startswith(("ANTHROPIC", "GLM", "DEEPSEEK", "OPENAI")), item


@pytest.mark.parametrize("name", sorted(FILES))
def test_no_network_probe_tools_installed(name):
    installs = " ".join(r for w, r in instructions(FILES[name])
                        if w == "RUN" and re.search(r"(apt-get|apt|apk|dnf|yum)\s+.*install|\badd\b", r))
    for tool in NETTOOLS:
        assert not re.search(rf"\b{tool}\b", installs), tool
    if name == "claude":
        assert not re.search(r"\b(curl|wget)\b", installs)
