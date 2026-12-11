import json
import subprocess
import sys

import pytest

from .helpers import ROOT, SCRIPT

sys.path.insert(0, str(ROOT / "scripts"))


@pytest.fixture
def write_reg(tmp_path):
    def _w(data, name="reg.json"):
        p = tmp_path / name
        p.write_text(data if isinstance(data, str) else json.dumps(data))
        return p
    return _w


@pytest.fixture
def run_cli(tmp_path):
    def _r(*args, cwd=None):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *map(str, args)],
            capture_output=True, text=True, cwd=str(cwd or tmp_path), timeout=120,
        )
    return _r


@pytest.fixture
def lib():
    import owner_conditions
    return owner_conditions
