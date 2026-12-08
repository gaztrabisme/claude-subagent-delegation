"""R2 item 4: pins cannot inject flags or shell into the container CLI or the RUN lines.
BASE_IMAGE and the version pins must be strings of a strict form; `--` ends the options
before every positional ref or path; the Containerfiles quote "${...}" in RUN lines."""

from __future__ import annotations

import re

import pytest

from subagent import cli
from subagent.vm_build import BuildError, build_images

from .conftest import CLAUDE_BASE, CLAUDE_DIGEST, IMAGES, VERIFY_BASE, name_of

FILES = {"claude": IMAGES / "Containerfile.claude", "verify-py": IMAGES / "Containerfile.verify-py"}
PINNED_ARGS = ("BASE_IMAGE", "CLAUDE_VERSION", "UV_VERSION", "PYTHON_VERSION")


def refused(build, **pins) -> None:
    build.write_pins(**pins)
    with pytest.raises(BuildError):
        build_images(build.images_dir, build.lock)
    assert build.builds() == []
    assert not build.lock.exists()
    assert cli.main(build.argv()) != 0
    assert build.builds() == []
    assert not build.lock.exists()


def no_call_carries(build, value: str) -> None:
    for call in build.calls():
        assert not any(value in arg for arg in call["argv"]), call["argv"]


# --- BASE_IMAGE ------------------------------------------------------------------------

@pytest.mark.parametrize("bad", [
    "-evil:1@" + CLAUDE_DIGEST,
    "--debug@" + CLAUDE_DIGEST,
    "node:22 slim@" + CLAUDE_DIGEST,
    "node:22-slim@" + CLAUDE_DIGEST + " --pull",
    "node:22-slim\t@" + CLAUDE_DIGEST,
    "node:22-slim\n@" + CLAUDE_DIGEST,
])
def test_an_unsafe_base_ref_is_refused_before_the_cli_sees_it(build, bad):
    build.add_base(bad, CLAUDE_DIGEST)
    refused(build, claude_base=bad)
    no_call_carries(build, bad)


@pytest.mark.parametrize("bad", [5, ["node:22-slim@" + CLAUDE_DIGEST], True])
def test_a_non_string_base_is_a_build_error(build, bad):
    refused(build, claude_base=bad)


# --- version pins ----------------------------------------------------------------------

BAD_VERSIONS = [
    "",
    "-1.0.0",
    "--registry=http://evil.example",
    "1.0.0 --registry=http://evil.example",
    "1.0.0;id",
    "1.0.0&&id",
    "1.0.0|id",
    "1.0.0$(id)",
    "1.0.0`id`",
    "1.0.0\nRUN id",
    "1.0.0 ",
    "1.0.0'",
    '1.0.0"',
    "../1.0.0",
    "1.0.0/x",
    "http://evil.example/pkg.tgz",
]


@pytest.mark.parametrize("key", ["claude", "uv", "python"])
@pytest.mark.parametrize("bad", BAD_VERSIONS)
def test_an_unsafe_version_pin_is_refused(build, key, bad):
    refused(build, **{key: bad})
    if bad:
        no_call_carries(build, bad)


@pytest.mark.parametrize("key", ["claude", "uv", "python"])
@pytest.mark.parametrize("bad", [1, 3.12, True, ["1.0.0"]])
def test_a_non_string_version_pin_is_a_build_error(build, key, bad):
    refused(build, **{key: bad})


def test_ordinary_version_pins_are_accepted(build):
    build.write_pins(claude="2.1.332", uv="0.6.11", python="3.12.8")
    assert cli.main(build.argv()) == 0
    assert len(build.builds()) == 2


# --- end of options --------------------------------------------------------------------

def test_image_inspect_ends_options_before_the_ref(build):
    assert cli.main(build.argv()) == 0
    inspects = [c["argv"] for c in build.calls() if c.get("sub") == "image inspect"]
    assert inspects
    for argv in inspects:
        assert "--" in argv, argv
        cut = argv.index("--")
        assert set(argv[:cut]) <= {"image", "i", "inspect", "--debug"}, argv
        assert argv[cut + 1:], "no ref after --"
        assert not any(a.startswith("-") for a in argv[cut + 1:]), argv
    refs = {r for argv in inspects for r in argv[argv.index("--") + 1:]}
    assert {CLAUDE_BASE, VERIFY_BASE} <= refs or {name_of(CLAUDE_BASE), name_of(VERIFY_BASE)} <= refs


def test_build_ends_options_before_the_context_dir(build):
    assert cli.main(build.argv()) == 0
    calls = build.builds()
    assert len(calls) == 2
    for call in calls:
        argv = call["argv"]
        assert "--" in argv, argv
        cut = argv.index("--")
        assert argv[cut + 1:] == [call["context"]], \
            "the context directory must be the only argument after --"
        assert "--build-arg" in argv[:cut] or any(a.startswith("--build-arg=") for a in argv[:cut])


# --- the Containerfiles ----------------------------------------------------------------

def run_lines(path) -> list[str]:
    out, buf = [], ""
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if line.startswith("#") or (not buf and not line):
            continue
        if line.endswith("\\"):
            buf += line[:-1] + " "
            continue
        buf += line
        word, _, rest = buf.partition(" ")
        if word.upper() == "RUN":
            out.append(rest)
        buf = ""
    return out


EXPANSION = re.compile(r"\$\{(\w+)[^}]*\}|\$(\w+)")


def unquoted_expansions(cmd: str) -> list[str]:
    """Variable expansions not inside a double-quoted shell word."""
    found, in_dq, in_sq, i = [], False, False, 0
    while i < len(cmd):
        ch = cmd[i]
        if ch == "\\" and not in_sq:
            i += 2
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
        elif ch == '"' and not in_sq:
            in_dq = not in_dq
        elif ch == "$" and not in_dq and not in_sq:
            m = EXPANSION.match(cmd, i)
            if m:
                found.append(m.group(0))
                i = m.end()
                continue
        i += 1
    return found


@pytest.mark.parametrize("name", sorted(FILES))
def test_run_lines_double_quote_every_variable_expansion(name):
    runs = run_lines(FILES[name])
    assert runs, f"{name} has no RUN lines"
    for cmd in runs:
        bad = unquoted_expansions(cmd)
        assert not bad, f"{name}: unquoted {bad} in RUN {cmd}"


@pytest.mark.parametrize("name", sorted(FILES))
def test_every_pinned_arg_used_in_a_run_line_is_double_quoted(name):
    text = " ".join(run_lines(FILES[name]))
    used = [a for a in PINNED_ARGS if re.search(rf"\$\{{?{a}\b", text)]
    assert used, f"{name} uses no pinned ARG in RUN; the check would be empty"
    for cmd in run_lines(FILES[name]):
        for arg in PINNED_ARGS:
            for bad in unquoted_expansions(cmd):
                assert arg not in bad, f"{name}: {arg} unquoted in RUN {cmd}"


def test_quote_scanner_self_check():
    assert unquoted_expansions('pip install uv==${UV_VERSION}') == ["${UV_VERSION}"]
    assert unquoted_expansions('pip install "uv==${UV_VERSION}"') == []
    assert unquoted_expansions('npm i -g "@a/b@${V}" && echo $X') == ["$X"]
    assert unquoted_expansions("echo '$X'") == []
    assert unquoted_expansions('echo $(id)') == []
