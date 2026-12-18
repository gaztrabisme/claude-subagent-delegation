import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "scripts" / "step_size_check.py"


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _repo(tmp_path):
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "t.txt").write_text("")
    (tmp_path / "a.txt").write_text("")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "base")
    return tmp_path


def _run(repo, budget):
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--workspace", str(repo),
         "--base", "HEAD", "--budget-lines", str(budget)],
        capture_output=True, text=True,
    )


def _write(repo, n):
    (repo / "a.txt").write_text("x\n" * n)


def test_under_limit(tmp_path):
    repo = _repo(tmp_path)
    _write(repo, 19)
    r = _run(repo, 10)
    assert r.returncode == 0 and "STOP" not in r.stdout


def test_at_limit(tmp_path):
    repo = _repo(tmp_path)
    _write(repo, 20)
    assert _run(repo, 10).returncode == 0


def test_over_limit(tmp_path):
    repo = _repo(tmp_path)
    _write(repo, 21)
    r = _run(repo, 10)
    assert r.returncode == 1
    assert "STOP: over 2x budget, split the step" in r.stdout


def test_tests_dir_excluded(tmp_path):
    repo = _repo(tmp_path)
    (repo / "tests" / "t.txt").write_text("x\n" * 500)
    assert _run(repo, 10).returncode == 0
