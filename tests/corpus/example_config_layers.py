"""Adapter example: the config owner (layers) runs the input-shape and path-identity
classes (plus who-can-act) against `subagent.config`.

An adapter is: (1) a probe per question the package answers, (2) a map from fixture
name to probe, (3) an OVERRIDES table for policies that differ from the corpus default,
each with a reason, (4) N/A names with a reason. Nothing else.

Run:   python -m tests.corpus.example_config_layers          (prints a table)
       pytest tests/corpus/example_config_layers.py          (fails on any wrong handling)
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

from tests.corpus import holes as H

from subagent import config


def outcome(fn, seconds: int = 5) -> str:
    """refuse = domain refusal; allow = accepted; HANG / CRASH:<Type> = a failed refusal."""
    try:
        H.run_bounded(fn, seconds)
        return "allow"
    except TimeoutError:
        return "HANG"
    except (config.ConfigError, ValueError):
        return "refuse"
    except Exception as exc:  # noqa: BLE001 - a stray exception is itself the finding
        return f"CRASH:{type(exc).__name__}"


def probe_layer(path: Path, tmp: Path) -> str:
    """Would this file be admitted as a config layer? The same steps spawn takes:
    one hard link, a resolvable kernel path, then the loader."""
    def admit():
        config.check_single_link([path])
        config.kernel_path(path)
        config.load_paths([path])
    return outcome(admit)


def probe_inside_workspace(path: Path, tmp: Path) -> str:
    """Is this owner layer recognised as inside the worker workspace (so Seatbelt denies it)?
    'refuse' = detected, by any spelling, whether or not it exists."""
    old = os.environ.get(config.CONFIG_ENV)
    os.environ[config.CONFIG_ENV] = str(path)
    try:
        def detect():
            found = config.owner_layers_inside(tmp / "ws")
            if not any(Path(f).name.casefold() == Path(path).name.casefold() for f in found):
                raise AssertionError("not detected")
        try:
            H.run_bounded(detect, 5)
            return "refuse"
        except AssertionError:
            return "allow"
        except TimeoutError:
            return "HANG"
        except Exception as exc:  # noqa: BLE001
            return f"CRASH:{type(exc).__name__}"
    finally:
        if old is None:
            os.environ.pop(config.CONFIG_ENV, None)
        else:
            os.environ[config.CONFIG_ENV] = old


PROBE_B = {
    "path_identity/case_variant", "path_identity/private_symlink_spelling",
    "path_identity/data_volume_spelling", "who_can_act/nonexistent_in_workspace",
    "who_can_act/path_in_worker_worktree", "who_can_act/forged_worktree_link",
}
# world_writable_*: config has no mode or ownership check, so probe_layer (admission) is the
# honest probe: an "allow" there is a policy gap to decide, not a loader bug.

NOT_APPLICABLE = {
    "path_identity/rename_into_place": "the loader opens by path once; there is no vet-then-use pin to flip (the sandbox deny covers it)",
}

# Policies where this package deliberately differs from the corpus default.
OVERRIDES: dict[str, tuple[str, str]] = {
    # none declared: the report below lists every difference as a finding to decide
}

CLASSES = ("input_shape", "path_identity", "who_can_act")


def run(classes=CLASSES):
    rows = []
    for name, setup, expected in H.all_fixtures(classes):
        with tempfile.TemporaryDirectory(prefix="corpus-cfg-") as d:
            tmp = Path(os.path.realpath(d))
            if name in NOT_APPLICABLE:
                rows.append((name, expected, "n/a", NOT_APPLICABLE[name]))
                continue
            try:
                path = setup(tmp)
            except H.FixtureUnavailable as exc:
                rows.append((name, expected, "skipped", str(exc)))
                continue
            probe = probe_inside_workspace if name in PROBE_B else probe_layer
            got = probe(path, tmp)
            want = OVERRIDES.get(name, (expected, ""))[0]
            # world-writable / modes are restored so the temp dir can be removed
            for p in tmp.rglob("*"):
                try:
                    if p.is_dir() and not p.is_symlink():
                        os.chmod(p, 0o755)
                except OSError:
                    pass
            rows.append((name, want, got, "" if got == want else "WRONG"))
    return rows


def test_config_layers_handle_every_fixture():
    wrong = [r for r in run() if r[3] == "WRONG"]
    assert not wrong, wrong


if __name__ == "__main__":
    rows = run()
    w = max(len(r[0]) for r in rows)
    for name, want, got, note in rows:
        print(f"{name:<{w}}  want={want:<7} got={got:<24} {note}")
    print(f"\nsubagent.config from {config.__file__}")
    sys.exit(1 if any(r[3] == "WRONG" for r in rows) else 0)
