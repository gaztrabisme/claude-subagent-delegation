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


IMAGES = (
    ImageSpec("claude", "subagent-claude:v1", "Containerfile.claude", "claude", True),
    ImageSpec("verify-py", "subagent-verify-py:v1", "Containerfile.verify-py", "verify_py", False),
)


def _child_env() -> dict[str, str]:
    """No host credentials reach the container CLI: only a short allowlist."""
    return {k: os.environ[k] for k in _ENV_KEEP if k in os.environ}


def _run(argv: list[str]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(argv, capture_output=True, text=True, env=_child_env(), check=False)
    except OSError as exc:
        raise BuildError(f"cannot run {argv[0]}: {exc}") from exc


def _digest_of(ref: str) -> str:
    proc = _run(["container", "image", "inspect", ref])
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
        return {
            "BASE_IMAGE": pins["base"][spec.base_key],
            "CLAUDE_VERSION": pins["claude"]["version"],
            "UV_VERSION": pins["uv"]["version"],
            "PYTHON_VERSION": pins["python"]["version"],
        }
    except (KeyError, TypeError) as exc:
        raise BuildError(f"pins.toml is missing {exc}") from exc


def build_images(images_dir: Path, lock_path: Path, only: str | None = None) -> dict[str, str]:
    images_dir = Path(images_dir)
    lock_path = Path(lock_path)
    specs = [s for s in IMAGES if only in (None, s.name)]
    if not specs:
        raise BuildError(f"unknown image {only!r}")
    if shutil.which("container") is None:
        raise BuildError("the container CLI is not on PATH")
    try:
        pins = tomllib.loads((images_dir / "pins.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BuildError(f"cannot read pins.toml: {exc}") from exc
    for spec in specs:
        if not (images_dir / spec.containerfile).is_file():
            raise BuildError(f"missing {images_dir / spec.containerfile}")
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
        declared = re.findall(r"^\s*ARG\s+(\w+)", text, re.M)
        unknown = [a for a in declared if a not in values]
        if unknown:
            raise BuildError(f"{spec.containerfile} declares unpinned ARG {unknown[0]}")
        plans.append((spec, {a: values[a] for a in declared}))
    for _, args in plans:
        _digest_of(args["BASE_IMAGE"])  # refuse the whole run before any build starts
    for spec, args in plans:
        with tempfile.TemporaryDirectory(prefix="subagent-build-") as ctx:
            shutil.copy2(images_dir / spec.containerfile, Path(ctx) / spec.containerfile)
            if spec.needs_canary:
                shutil.copy2(images_dir / CANARY, Path(ctx) / CANARY)
            argv = ["container", "build", "-f", str(Path(ctx) / spec.containerfile),
                    "-t", spec.tag]
            for key, value in args.items():
                argv += ["--build-arg", f"{key}={value}"]
            argv.append(ctx)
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
