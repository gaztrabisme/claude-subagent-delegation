"""Fail-closed loading: every bad register is exit 2, never 'no conditions'."""
import json
import pytest
from .helpers import GOOD, cond, reg


def test_valid_register_loads(lib, write_reg):
    p = write_reg(reg([cond(), cond(id="B2", blocks=["x", "y"])]))
    got = lib.load(p)
    assert [c["id"] for c in got] == ["KIT-FIRST", "B2"]


def test_load_accepts_lifted_by_object(lib, write_reg):
    c = cond(lifted_by={"owner_words": "go", "date": "2026-12-12"})
    assert lib.load(write_reg(reg([c])))[0]["lifted_by"]["owner_words"] == "go"


def test_load_unreadable_raises(lib, tmp_path):
    with pytest.raises(lib.ConditionsError):
        lib.load(tmp_path / "missing.json")


def test_load_bad_json_raises(lib, write_reg):
    with pytest.raises(lib.ConditionsError):
        lib.load(write_reg("{not json"))


def test_load_unknown_schema_raises(lib, write_reg):
    with pytest.raises(lib.ConditionsError):
        lib.load(write_reg(reg([cond()], schema=2)))


def test_load_empty_condition_list_is_error_not_none(lib, write_reg):
    # an empty register must not silently mean "no conditions"
    with pytest.raises(lib.ConditionsError):
        lib.load(write_reg(reg([])))




@pytest.mark.parametrize("field", ["id", "owner_words", "blocks", "checks", "lifted_by"])
def test_cli_missing_field_exit2(run_cli, write_reg, field):
    c = cond()
    del c[field]
    r = run_cli("check", "--register", write_reg(reg([c])))
    assert r.returncode == 2
    assert field in (r.stdout + r.stderr)


@pytest.mark.parametrize("field,bad", [
    ("id", "lower-case"), ("recorded", "yesterday"),
    ("blocks", []), ("checks", []),
])
def test_cli_wrong_type_or_empty_exit2(run_cli, write_reg, field, bad):
    r = run_cli("check", "--register", write_reg(reg([cond(**{field: bad})])))
    assert r.returncode == 2


def test_cli_duplicate_id_exit2(run_cli, write_reg):
    r = run_cli("check", "--register", write_reg(reg([cond(), cond()])))
    assert r.returncode == 2


def test_cli_unknown_condition_field_exit2(run_cli, write_reg):
    r = run_cli("check", "--register", write_reg(reg([cond(extra="x")])))
    assert r.returncode == 2




def test_cli_unreadable_exit2(run_cli, tmp_path):
    assert run_cli("check", "--register", tmp_path / "nope.json").returncode == 2


def test_cli_bad_json_exit2(run_cli, write_reg):
    assert run_cli("check", "--register", write_reg("{")).returncode == 2


def test_cli_unknown_schema_exit2(run_cli, write_reg):
    assert run_cli("check", "--register", write_reg(reg([cond()], schema=9))).returncode == 2




def test_allows_bad_register_exit2_not_allowed_zero(run_cli, write_reg):
    r = run_cli("allows", "v2", "--register", write_reg("{"))
    assert r.returncode == 2
