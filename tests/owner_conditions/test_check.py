"""check, evaluate and --json."""
import json

from .helpers import cond, reg


def line_for(out, cid):
    for ln in out.splitlines():
        if ln.split() and ln.split()[0] == cid:
            return ln
    raise AssertionError(f"no line for {cid}: {out!r}")


def test_all_checks_pass_is_met_exit0(run_cli, write_reg):
    r = run_cli("check", "--register", write_reg(reg([cond(checks=["true", "true"])])))
    assert r.returncode == 0
    assert line_for(r.stdout, "KIT-FIRST").split()[1] == "MET"


def test_failing_check_is_open_exit1(run_cli, write_reg):
    r = run_cli("check", "--register", write_reg(reg([cond(checks=["false"])])))
    assert r.returncode == 1
    assert line_for(r.stdout, "KIT-FIRST").split()[1] == "OPEN"


def test_one_failing_among_passing_is_open(run_cli, write_reg):
    r = run_cli("check", "--register", write_reg(reg([cond(checks=["true", "exit 3", "true"])])))
    assert r.returncode == 1


def test_lifted_overrides_failing_checks(run_cli, write_reg):
    c = cond(checks=["false"], lifted_by={"owner_words": "go ahead", "date": "2026-12-12"})
    r = run_cli("check", "--register", write_reg(reg([c])))
    assert r.returncode == 0
    assert line_for(r.stdout, "KIT-FIRST").split()[1] == "LIFTED"


def test_lifted_with_empty_quote_does_not_lift(run_cli, write_reg):
    c = cond(checks=["false"], lifted_by={"owner_words": "", "date": "2026-12-12"})
    r = run_cli("check", "--register", write_reg(reg([c])))
    # either rejected as a bad register or still OPEN; never LIFTED/exit 0
    assert r.returncode in (1, 2)




def test_mixed_states_exit1_and_one_line_each(run_cli, write_reg):
    cs = [cond(id="A", checks=["true"]), cond(id="B", checks=["false"]),
          cond(id="C", checks=["false"], lifted_by={"owner_words": "q", "date": "2026-12-12"})]
    r = run_cli("check", "--register", write_reg(reg(cs)))
    assert r.returncode == 1
    assert [line_for(r.stdout, i).split()[1] for i in "ABC"] == ["MET", "OPEN", "LIFTED"]


def test_line_shows_blocks(run_cli, write_reg):
    r = run_cli("check", "--register", write_reg(reg([cond(blocks=["v2", "deploy"])])))
    ln = line_for(r.stdout, "KIT-FIRST")
    assert "blocks=" in ln and "v2" in ln and "deploy" in ln


def test_check_runs_via_shell(run_cli, write_reg):
    # shell syntax (&&, pipes) must work: /bin/sh -c
    r = run_cli("check", "--register", write_reg(reg([cond(checks=["echo hi | grep -q hi && true"])])))
    assert r.returncode == 0




def test_json_shape(run_cli, write_reg):
    cs = [cond(id="A", checks=["true"], blocks=["x"]), cond(id="B", checks=["true", "false"], blocks=["y", "z"])]
    r = run_cli("check", "--json", "--register", write_reg(reg(cs)))
    assert r.returncode == 1
    data = json.loads(r.stdout)
    assert list(data) == ["conditions"]
    a, b = data["conditions"]
    assert set(a) >= {"id", "state", "blocks", "failed_checks"}
    assert (a["id"], a["state"], a["blocks"], a["failed_checks"]) == ("A", "MET", ["x"], [])
    assert (b["id"], b["state"], b["blocks"]) == ("B", "OPEN", ["y", "z"])
    assert b["failed_checks"] == ["false"]






def test_evaluate_library(lib, write_reg, tmp_path):
    conds = lib.load(write_reg(reg([cond(id="A", checks=["true"]), cond(id="B", checks=["false"])])))
    res = lib.evaluate(conds, tmp_path)
    assert {x["id"]: x["state"] for x in res} == {"A": "MET", "B": "OPEN"}


def test_evaluate_uses_given_cwd(lib, write_reg, tmp_path):
    (tmp_path / "marker.txt").write_text("x")
    conds = lib.load(write_reg(reg([cond(checks=["test -f marker.txt"])])))
    assert lib.evaluate(conds, tmp_path)[0]["state"] == "MET"
    other = tmp_path / "other"
    other.mkdir()
    assert lib.evaluate(conds, other)[0]["state"] == "OPEN"


def test_cli_cwd_flag(run_cli, write_reg, tmp_path):
    d = tmp_path / "work"
    d.mkdir()
    (d / "m").write_text("x")
    r = run_cli("check", "--register", write_reg(reg([cond(checks=["test -f m"])])), "--cwd", d)
    assert r.returncode == 0
