"""allows, lift, and the real register."""
import json
from pathlib import Path
from .helpers import ROOT, cond, reg


def test_allows_blocked_kind_exit1_prints_id_and_words(run_cli, write_reg):
    c = cond(checks=["false"], owner_words="Resume only after the kit.")
    r = run_cli("allows", "v2", "--register", write_reg(reg([c])))
    assert r.returncode == 1
    assert "KIT-FIRST" in r.stdout
    assert "Resume only after the kit." in r.stdout


def test_allows_other_kind_exit0(run_cli, write_reg):
    r = run_cli("allows", "docs", "--register", write_reg(reg([cond(checks=["false"])])))
    assert r.returncode == 0


def test_allows_met_condition_does_not_block(run_cli, write_reg):
    assert run_cli("allows", "v2", "--register", write_reg(reg([cond(checks=["true"])]))).returncode == 0


def test_allows_lifted_condition_does_not_block(run_cli, write_reg):
    c = cond(checks=["false"], lifted_by={"owner_words": "q", "date": "2026-12-12"})
    assert run_cli("allows", "v2", "--register", write_reg(reg([c]))).returncode == 0


def test_allows_kind_match_is_exact(run_cli, write_reg):
    p = write_reg(reg([cond(checks=["false"], blocks=["v2"])]))
    assert run_cli("allows", "v", "--register", p).returncode == 0
    assert run_cli("allows", "v22", "--register", p).returncode == 0




def test_allows_lists_every_blocking_id(run_cli, write_reg):
    cs = [cond(id="A", checks=["false"]), cond(id="B", checks=["false"]), cond(id="C", checks=["true"])]
    r = run_cli("allows", "v2", "--register", write_reg(reg(cs)))
    assert r.returncode == 1
    assert "A" in r.stdout.split() or "A" in r.stdout
    assert "B" in r.stdout
    assert " C " not in f" {r.stdout} "


def test_allows_timed_out_or_erroring_check_blocks(run_cli, write_reg):
    # a check that cannot run (missing command) counts as failed
    r = run_cli("allows", "v2", "--register", write_reg(reg([cond(checks=["/nonexistent/cmd-xyz"])])))
    assert r.returncode == 1


def test_lift_writes_lifted_by(run_cli, write_reg):
    p = write_reg(reg([cond(checks=["false"])]))
    r = run_cli("lift", "KIT-FIRST", "--owner-words", "Go ahead now.", "--date", "2026-12-12", "--register", p)
    assert r.returncode == 0
    c = json.loads(p.read_text())["conditions"][0]
    assert c["lifted_by"] == {"owner_words": "Go ahead now.", "date": "2026-12-12"}


def test_lift_makes_allows_pass(run_cli, write_reg):
    p = write_reg(reg([cond(checks=["false"])]))
    assert run_cli("allows", "v2", "--register", p).returncode == 1
    run_cli("lift", "KIT-FIRST", "--owner-words", "ok", "--date", "2026-12-12", "--register", p)
    assert run_cli("allows", "v2", "--register", p).returncode == 0




def test_lift_refuses_empty_quote(run_cli, write_reg):
    p = write_reg(reg([cond()]))
    before = p.read_text()
    r = run_cli("lift", "KIT-FIRST", "--owner-words", "", "--register", p)
    assert r.returncode == 2
    assert p.read_text() == before




def test_lift_refuses_unknown_id(run_cli, write_reg):
    p = write_reg(reg([cond()]))
    before = p.read_text()
    assert run_cli("lift", "NOPE", "--owner-words", "ok", "--register", p).returncode == 2
    assert p.read_text() == before


def test_lift_leaves_checks_blocks_and_others_untouched(run_cli, write_reg):
    other = cond(id="OTHER", blocks=["q"], checks=["echo a", "echo b"])
    p = write_reg(reg([cond(blocks=["v2", "w"], checks=["x1", "x2"]), other]))
    before = json.loads(p.read_text())
    run_cli("lift", "KIT-FIRST", "--owner-words", "ok", "--date", "2026-12-12", "--register", p)
    after = json.loads(p.read_text())
    assert after["conditions"][1] == before["conditions"][1]
    a, b = after["conditions"][0], before["conditions"][0]
    assert a["checks"] == b["checks"] and a["blocks"] == b["blocks"]
    assert a["owner_words"] == b["owner_words"] and a["id"] == b["id"]
    assert after["schema"] == 1


def test_lift_leaves_no_temp_files(run_cli, write_reg, tmp_path):
    p = write_reg(reg([cond()]))
    run_cli("lift", "KIT-FIRST", "--owner-words", "ok", "--register", p)
    assert sorted(x.name for x in tmp_path.iterdir()) == [p.name]


def test_lift_on_bad_register_exit2_file_unchanged(run_cli, write_reg):
    p = write_reg("{broken")
    assert run_cli("lift", "KIT-FIRST", "--owner-words", "ok", "--register", p).returncode == 2
    assert p.read_text() == "{broken"


def test_real_register_loads_if_present(lib):
    p = ROOT / "wiki" / "status" / "owner-conditions.json"
    if not p.exists():
        import pytest
        pytest.skip("no real register yet")
    assert lib.load(p)
