"""Operator-only image build: `subagent vm build-images`.

Builds the locked worker and verify images from local bases (never pulls) and writes the
tag-to-digest lock `vm.load_image_lock` reads. Any failure leaves the lock untouched.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .vm import load_image_lock

CANARY = "subagent-canary"
_ENV_KEEP = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "USER", "LOGNAME", "XDG_RUNTIME_DIR")


class BuildError(Exception):
    pass


@dataclass(frozen=True)
class ImageSpec:
    name: str
    tag: str
    containerfile: str
    base_key: str
    needs_canary: bool
    default: bool = True  # built by a run with no --only
    extra_files: tuple[str, ...] = ()  # more build-context files beside the Containerfile


IMAGES = (
    ImageSpec("claude", "subagent-claude:v1", "Containerfile.claude", "claude", True),
    ImageSpec("verify-py", "subagent-verify-py:v1", "Containerfile.verify-py", "verify_py", False),
    # EXPERIMENTAL (S276): opt-in with `--only agy`, never part of the default run.
    ImageSpec("agy", "subagent-agy:v1", "Containerfile.agy", "claude", True,
              default=False, extra_files=("subagent-agy",)),
    # v2.1 login lane: opt-in with `--only codex`.
    ImageSpec("codex", "subagent-codex:v1", "Containerfile.codex", "claude", True,
              default=False, extra_files=("subagent-codex",)),
    # EXPERIMENTAL: opt-in with `--only dsh`. DeepSeek Harness from npm on node:24-slim.
    ImageSpec("dsh", "subagent-dsh:v1", "Containerfile.dsh", "dsh", True, default=False,
              extra_files=("subagent-dsh", "dsh-package.json", "dsh-package-lock.json")),
)


def _child_env() -> dict[str, str]:
    """No host credentials reach the container CLI: only a short allowlist."""
    return {k: os.environ[k] for k in _ENV_KEEP if k in os.environ}


def _run(argv: list[str]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(argv, capture_output=True, text=True, env=_child_env(), check=False)
    except OSError as exc:
        raise BuildError(f"cannot run {argv[0]}: {exc}") from exc


_BASE_RE = re.compile(
    r"(?P<name>[A-Za-z0-9][A-Za-z0-9._/:-]*)@(?P<digest>sha256:[0-9a-f]{64})")
_VERSION_RE = re.compile(r"[0-9A-Za-z][0-9A-Za-z._+-]*")
_VERSION_KEYS = ("CLAUDE_VERSION", "UV_VERSION", "PYTHON_VERSION", "PYTEST_VERSION")
_AGY_VERSION_RE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
_AGY_SHA512_RE = re.compile(r"[0-9a-f]{128}")
_AGY_URL_PREFIX = "https://storage.googleapis.com/antigravity-public/antigravity-cli/"
_AGY_URL_TAIL = r"-[0-9]+/linux-arm/cli_linux_arm64\.tar\.gz"
_CODEX_VERSION_RE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
_CODEX_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_CODEX_URL = ("https://github.com/openai/codex/releases/download/rust-v{version}/"
              "codex-aarch64-unknown-linux-musl.tar.gz")
_PYTEST_RE = re.compile(r"(?P<major>[0-9]+)\.[0-9]+\.[0-9]+")
_DSH_VERSION_RE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*)?")
_SHA512_INTEGRITY_RE = re.compile(r"sha512-[A-Za-z0-9+/]{86}==")
_NPM_REGISTRY = "https://registry.npmjs.org/"
_DSH_PACKAGE = "@deepseek-ai/dsh"
_DSH_LOCK_KEY = "node_modules/" + _DSH_PACKAGE


def _split_base(ref: object) -> tuple[str, str]:
    """A base is NAME[:TAG]@sha256:<64 hex>; anything else is refused."""
    if not isinstance(ref, str) or (m := _BASE_RE.fullmatch(ref)) is None:
        raise BuildError(f"base image must be NAME[:TAG]@sha256:<64 hex>, got {ref!r}")
    return m.group("name"), m.group("digest")


def _check_values(values: dict) -> None:
    _split_base(values["BASE_IMAGE"])
    if "AGY_VERSION" in values:
        _check_agy(values)
    if "CODEX_VERSION" in values:
        _check_codex(values)
    for key in _VERSION_KEYS:
        if key == "PYTEST_VERSION" and key not in values:
            continue  # only a Containerfile that declares the ARG needs the pin
        v = values.get(key)
        if not isinstance(v, str) or _VERSION_RE.fullmatch(v) is None:
            raise BuildError(f"{key} is not a valid version: {v!r}")
        if key == "PYTEST_VERSION":
            m = _PYTEST_RE.fullmatch(v)
            if m is None or int(m.group("major")) < 8:
                raise BuildError(f"{key} must be an exact X.Y.Z version, major 8 or later: {v!r}")


def _check_agy(values: dict) -> None:
    version = values.get("AGY_VERSION")
    if not isinstance(version, str) or _AGY_VERSION_RE.fullmatch(version) is None:
        raise BuildError(f"AGY_VERSION must be an exact X.Y.Z version: {version!r}")
    url = values.get("AGY_URL")
    pattern = re.escape(_AGY_URL_PREFIX + version) + _AGY_URL_TAIL
    if not isinstance(url, str) or re.fullmatch(pattern, url) is None:
        raise BuildError(f"AGY_URL must be the pinned version's linux arm64 tarball: {url!r}")
    digest = values.get("AGY_SHA512")
    if not isinstance(digest, str) or _AGY_SHA512_RE.fullmatch(digest) is None:
        raise BuildError("AGY_SHA512 must be 128 lower-case hex characters")


def _check_codex(values: dict) -> None:
    version = values.get("CODEX_VERSION")
    if not isinstance(version, str) or _CODEX_VERSION_RE.fullmatch(version) is None:
        raise BuildError(f"CODEX_VERSION must be an exact X.Y.Z version: {version!r}")
    url = values.get("CODEX_URL")
    if url != _CODEX_URL.format(version=version):
        raise BuildError(
            f"CODEX_URL must be the pinned version's linux arm64 musl tarball: {url!r}")
    digest = values.get("CODEX_SHA256")
    if not isinstance(digest, str) or _CODEX_SHA256_RE.fullmatch(digest) is None:
        raise BuildError("CODEX_SHA256 must be 64 lower-case hex characters")
def _check_dsh_pin(values: dict) -> None:
    version = values.get("DSH_VERSION")
    if not isinstance(version, str) or _DSH_VERSION_RE.fullmatch(version) is None:
        raise BuildError(f"DSH_VERSION must be an exact npm version: {version!r}")
    integrity = values.get("DSH_INTEGRITY")
    if not isinstance(integrity, str) or _SHA512_INTEGRITY_RE.fullmatch(integrity) is None:
        raise BuildError("DSH_INTEGRITY must be one npm sha512 integrity value")


def _read_json_object(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BuildError(f"cannot read {path.name}: {exc}") from exc
    if not isinstance(data, dict):
        raise BuildError(f"{path.name} is not a JSON object")
    return data


def _check_dsh_npm(values: dict, images_dir: Path) -> None:
    """The lockfile and package.json the image installs from agree with the [dsh] pin, and
    every locked package comes from the npm registry pinned by one sha512 integrity."""
    version, integrity = values["DSH_VERSION"], values["DSH_INTEGRITY"]
    lock = _read_json_object(images_dir / "dsh-package-lock.json")
    if lock.get("lockfileVersion") not in (2, 3):
        raise BuildError("dsh-package-lock.json must be an npm lockfile v2 or v3")
    packages = lock.get("packages")
    if not isinstance(packages, dict):
        raise BuildError("dsh-package-lock.json has no packages map")
    dsh = packages.get(_DSH_LOCK_KEY)
    if not isinstance(dsh, dict):
        raise BuildError(f"dsh-package-lock.json does not lock {_DSH_PACKAGE}")
    tarball = f"{_NPM_REGISTRY}{_DSH_PACKAGE}/-/dsh-{version}.tgz"
    if (dsh.get("version"), dsh.get("integrity"), dsh.get("resolved")) != (
            version, integrity, tarball):
        raise BuildError(f"the locked {_DSH_PACKAGE} is not the pinned version and integrity")
    for name, entry in packages.items():
        if name == "":
            continue
        if not isinstance(name, str) or not name.startswith("node_modules/") \
                or not isinstance(entry, dict) or entry.get("link"):
            raise BuildError(f"locked package {name!r} is not a registry package")
        resolved = entry.get("resolved")
        if not isinstance(resolved, str) or not resolved.startswith(_NPM_REGISTRY):
            raise BuildError(f"locked package {name!r} is not resolved on {_NPM_REGISTRY}")
        found = entry.get("integrity")
        if not isinstance(found, str) or _SHA512_INTEGRITY_RE.fullmatch(found) is None:
            raise BuildError(f"locked package {name!r} has no sha512 integrity")
    root = packages.get("")
    if not isinstance(root, dict):
        raise BuildError("dsh-package-lock.json has no root package")
    deps = root.get("dependencies")
    if not isinstance(deps, dict) or set(deps) != {_DSH_PACKAGE} or "scripts" in root:
        raise BuildError(f"the lockfile root must depend on {_DSH_PACKAGE} only")
    package = _read_json_object(images_dir / "dsh-package.json")
    if {"scripts", "devDependencies", "optionalDependencies", "overrides"} & set(package):
        raise BuildError("dsh-package.json may hold dependencies only")
    if package.get("dependencies") != deps:
        raise BuildError("dsh-package.json dependencies differ from the lockfile root")
    if deps[_DSH_PACKAGE] not in (version, "^" + version):
        raise BuildError(f"dsh-package.json asks for {deps[_DSH_PACKAGE]!r}, not {version!r}")


def _logical_lines(text: str) -> list[str]:
    out, cur = [], ""
    for raw in text.splitlines():
        line = raw.rstrip()
        if not cur and line.lstrip().startswith("#"):
            continue
        if line.endswith("\\"):
            cur += line[:-1] + " "
            continue
        out.append((cur + line).strip())
        cur = ""
    if cur.strip():
        out.append(cur.strip())
    return [x for x in out if x]


def _check_containerfile(name: str, text: str) -> list[str]:
    """Return the declared ARG names; refuse a FROM or COPY --from outside the pinned base."""
    aliases: set[str] = set()
    declared: list[str] = []
    for line in _logical_lines(text):
        parts = line.split()
        kw = parts[0].upper()
        if kw == "ARG" and len(parts) > 1:
            declared.append(re.split(r"[=\s]", parts[1], maxsplit=1)[0])
        elif kw == "FROM":
            rest = [p for p in parts[1:] if not p.startswith("--")]
            if not rest or rest[0] not in ("${BASE_IMAGE}", "$BASE_IMAGE") \
                    and rest[0].lower() not in aliases:
                raise BuildError(f"{name}: FROM must name ${{BASE_IMAGE}} or an earlier stage")
            if len(rest) >= 3 and rest[1].upper() == "AS":
                aliases.add(rest[2].lower())
        elif kw == "COPY":
            for p in parts[1:]:
                if p.lower().startswith("--from=") and p[7:].lower() not in aliases:
                    raise BuildError(f"{name}: COPY --from must name an earlier stage")
    return declared


def _digest_of(ref: str) -> str:
    proc = _run(["container", "image", "inspect", "--", ref])
    if proc.returncode != 0:
        raise BuildError(f"image {ref} is not available locally: {proc.stderr.strip()}")
    try:
        digest = json.loads(proc.stdout)[0]["configuration"]["descriptor"]["digest"]
    except (ValueError, LookupError, TypeError) as exc:
        raise BuildError(f"cannot read the digest of {ref}") from exc
    if not isinstance(digest, str) or re.fullmatch(r"sha256:[0-9a-f]{64}", digest) is None:
        raise BuildError(f"malformed digest for {ref}: {digest!r}")
    return digest


def _pin_values(pins: dict, spec: ImageSpec) -> dict[str, str]:
    try:
        values = {
            "BASE_IMAGE": pins["base"][spec.base_key],
            "CLAUDE_VERSION": pins["claude"]["version"],
            "UV_VERSION": pins["uv"]["version"],
            "PYTHON_VERSION": pins["python"]["version"],
        }
        if "pytest" in pins:
            values["PYTEST_VERSION"] = pins["pytest"]["version"]
        if spec.name == "agy":
            values["AGY_VERSION"] = pins["agy"]["version"]
            values["AGY_URL"] = pins["agy"]["url"]
            values["AGY_SHA512"] = pins["agy"]["sha512"]
        if spec.name == "codex":
            values["CODEX_VERSION"] = pins["codex"]["version"]
            values["CODEX_URL"] = pins["codex"]["url"]
            values["CODEX_SHA256"] = pins["codex"]["sha256"]
        if spec.name == "dsh":
            values["DSH_VERSION"] = pins["dsh"]["version"]
            values["DSH_INTEGRITY"] = pins["dsh"]["integrity"]
    except (KeyError, TypeError) as exc:
        raise BuildError(f"pins.toml is missing {exc}") from exc
    return values


def build_images(images_dir: Path, lock_path: Path, only: str | None = None) -> dict[str, str]:
    images_dir = Path(images_dir)
    lock_path = Path(lock_path)
    specs = [s for s in IMAGES if (s.default if only is None else s.name == only)]
    if not specs:
        raise BuildError(f"unknown image {only!r}")
    if shutil.which("container") is None:
        raise BuildError("the container CLI is not on PATH")
    try:
        pins = tomllib.loads((images_dir / "pins.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BuildError(f"cannot read pins.toml: {exc}") from exc
    for spec in specs:
        for needed in (spec.containerfile, *spec.extra_files):
            if not (images_dir / needed).is_file():
                raise BuildError(f"missing {images_dir / needed}")
    if any(s.needs_canary for s in specs) and not (images_dir / CANARY).is_file():
        raise BuildError(f"missing {images_dir / CANARY}")
    existing: dict[str, str] = {}
    if lock_path.exists():
        try:
            existing = load_image_lock(lock_path)
        except Exception as exc:
            raise BuildError(f"existing lock is invalid: {exc}") from exc
    plans = []
    for spec in specs:
        values = _pin_values(pins, spec)
        text = (images_dir / spec.containerfile).read_text(encoding="utf-8")
        declared = _check_containerfile(spec.containerfile, text)
        if "BASE_IMAGE" not in declared:
            raise BuildError(f"{spec.containerfile} does not declare ARG BASE_IMAGE")
        if "PYTEST_VERSION" in declared and "PYTEST_VERSION" not in values:
            raise BuildError("pins.toml is missing the [pytest] pin")
        unknown = [a for a in declared if a not in values]
        if unknown:
            raise BuildError(f"{spec.containerfile} declares unpinned ARG {unknown[0]}")
        _check_values(values)
        if spec.name == "dsh":
            _check_dsh_pin(values)
            _check_dsh_npm(values, images_dir)
        plans.append((spec, {a: values[a] for a in declared}))
    for _, args in plans:  # refuse the whole run before any build starts
        name, pinned = _split_base(args["BASE_IMAGE"])
        local = _digest_of(args["BASE_IMAGE"])
        if local != pinned:
            raise BuildError(f"local {name} is {local}, the pin is {pinned}")
    for spec, args in plans:
        with tempfile.TemporaryDirectory(prefix="subagent-build-") as ctx:
            shutil.copy2(images_dir / spec.containerfile, Path(ctx) / spec.containerfile)
            if spec.needs_canary:
                shutil.copy2(images_dir / CANARY, Path(ctx) / CANARY)
            for extra in spec.extra_files:
                shutil.copy2(images_dir / extra, Path(ctx) / extra)
            argv = ["container", "build", "-f", str(Path(ctx) / spec.containerfile),
                    "-t", spec.tag]
            for key, value in args.items():
                argv += ["--build-arg", f"{key}={value}"]
            argv += ["--", ctx]
            proc = _run(argv)
        if proc.returncode != 0:
            raise BuildError(f"build of {spec.tag} failed: {proc.stderr.strip()}")
    built = {spec.tag: _digest_of(spec.tag) for spec, _ in plans}
    merged = {**existing, **built}
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".vm_images.", dir=lock_path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(merged, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(tmp, lock_path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return built
