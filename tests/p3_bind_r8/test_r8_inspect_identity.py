"""P3-BIND r8: a holder inspect proves ownership only as a JSON list of exactly one object whose
id is the inspected name. See SPEC.md.

Each test uses its own slot token (the conflict record is process-wide).
"""

from __future__ import annotations

import copy
import json

import pytest

from subagent.vm import IsolationError

from .conftest import (
    EMPTY,
    HOLDER,
    LABEL_KEY,
    container,
    fresh,
    new_slot,
    other_calls_for,
    seed,
)

NAME = HOLDER.format(1)


def _foreign(row):
    other = copy.deepcopy(row)
    other["configuration"]["id"] = "someone-else"
    other["configuration"]["labels"] = {}
    if "id" in other:
        other["id"] = "someone-else"
    return other


def _set_ids(conf_id=..., top_id=...):
    def shape(rows):
        row = copy.deepcopy(rows[0])
        if conf_id is None:
            row["configuration"].pop("id", None)
        elif conf_id is not ...:
            row["configuration"]["id"] = conf_id
        if top_id is None:
            row.pop("id", None)
        elif top_id is not ...:
            row["id"] = top_id
        return [row]
    return shape


def _null_conf_id(rows):
    row = copy.deepcopy(rows[0])
    row["configuration"]["id"] = None
    return [row]


NOT_PROVEN = [
    # several rows, or trailing non-objects
    pytest.param(lambda rows: rows + rows, id="two-identical-rows"),
    pytest.param(lambda rows: rows + [_foreign(rows[0])], id="ours-then-foreign"),
    pytest.param(lambda rows: rows + [None], id="trailing-null"),
    pytest.param(lambda rows: rows + ["x"], id="trailing-string"),
    pytest.param(lambda rows: rows + [[]], id="trailing-list"),
    pytest.param(lambda rows: rows + [{}], id="trailing-empty-object"),
    # one row, but not for the inspected name
    pytest.param(_set_ids(conf_id="subagent-hold-2", top_id="subagent-hold-2"),
                 id="id-of-another-holder"),
    pytest.param(_set_ids(conf_id="someone-else", top_id="someone-else"), id="id-of-another-name"),
    pytest.param(_set_ids(conf_id=None, top_id=None), id="no-id-at-all"),
    pytest.param(_set_ids(conf_id=None, top_id=NAME), id="no-configuration-id"),
    pytest.param(_set_ids(top_id="someone-else"), id="top-level-id-contradicts"),
    pytest.param(_set_ids(conf_id=1), id="numeric-id"),
    pytest.param(_null_conf_id, id="null-id"),
    pytest.param(_set_ids(conf_id="Subagent-Hold-1"), id="id-wrong-case"),
    pytest.param(_set_ids(conf_id=NAME + " "), id="id-trailing-space"),
]


def _our_holder(backend, fake, worktree, tok):
    """A slot whose real holder (run by ensure_gateway, so labelled ours) is running."""
    vm = new_slot(backend, worktree, token=tok)
    backend.ensure_gateway(vm)
    assert container(fake, NAME)["labels"].get(LABEL_KEY) == "1"
    return vm


# --- 1 and 2 through destroy ---------------------------------------------------------------------


@pytest.mark.parametrize("shape", NOT_PROVEN)
def test_destroy_keeps_a_holder_whose_inspect_is_not_exactly_one_row_for_its_name(
        backend, fake, worktree, tok, rewrite_holder_inspect, shape):
    """Our labelled holder stands on the name (on network `default`, so that keeping it does
    not also block the slot network's removal), but destroy's inspect is reshaped."""
    vm = new_slot(backend, worktree, token=tok)
    seed(fake, 1, state="running", labels={LABEL_KEY: "1"}, image=vm.image_tag,
         network="default")
    snapshot = dict(container(fake, NAME))
    other = fresh(backend)
    rewrite_holder_inspect(other, 1, shape)
    report = other.destroy(vm)  # must not raise
    assert container(fake, NAME) == snapshot, "the holder was removed on an unproven inspect"
    assert other_calls_for(fake, NAME) == []
    assert NAME not in report.removed and NAME not in report.missing
    assert NAME not in report.failed
    assert NAME in report.kept and report.kept[NAME].strip()
    res = fake.resources()
    assert res["networks"] == [] and res["volumes"] == [] and res["containers"] == [NAME]


# --- the same probe in ensure_gateway: never adopt on such a result ------------------------------


@pytest.mark.parametrize("shape", NOT_PROVEN)
def test_ensure_gateway_does_not_adopt_on_an_unproven_inspect(
        backend, fake, worktree, tok, rewrite_holder_inspect, shape):
    """Our labelled running holder stands on the name, but every holder inspect returns a
    shape that is not exactly one row for that name. Nothing is proven, so the call does not
    adopt it; `run -d` fails on the taken name and the call ends in holder_conflict without
    touching the container."""
    vm = new_slot(backend, worktree, token=tok)
    seed(fake, 1, state="running", labels={LABEL_KEY: "1"}, image=vm.image_tag)
    snapshot = dict(container(fake, NAME))
    other = fresh(backend)
    rewrite_holder_inspect(other, 1, shape)
    with pytest.raises(IsolationError) as err:
        other.ensure_gateway(vm)
    assert err.value.reason == "holder_conflict"
    assert other_calls_for(fake, NAME) == []
    assert container(fake, NAME) == snapshot


# --- guards: a correct row still counts as ours --------------------------------------------------


def test_r3_fake_row_is_exactly_one_row_with_the_name_as_id(backend, fake, worktree, tok):
    vm = _our_holder(backend, fake, worktree, tok)
    code, out, _ = backend._run_cli(["inspect", NAME])
    rows = json.loads(out)
    assert code == 0 and isinstance(rows, list) and len(rows) == 1
    assert rows[0]["configuration"]["id"] == NAME
    assert rows[0].get("id", NAME) == NAME
    report = fresh(backend).destroy(vm)
    assert NAME in report.removed and NAME not in report.kept
    assert fake.resources() == EMPTY


def test_real_cli_shape_row_counts_as_ours(backend, fake, worktree, tok, rewrite_holder_inspect):
    """The live 1.7.1 shape (wiki/status/p2-canary/P3-BIND-LIVE.md): top-level `id` and
    `configuration.id` both name the container, `status` is an object."""
    vm = _our_holder(backend, fake, worktree, tok)

    def live(rows):
        return [{
            "configuration": {
                "id": NAME, "labels": {LABEL_KEY: "1"}, "readOnly": True,
                "capDrop": ["ALL"], "capAdd": [],
                "networks": [{"network": vm.network, "options": {"hostname": NAME}}],
                "initProcess": {"arguments": ["sleep", "86400"]},
            },
            "id": NAME,
            "status": {"networks": [], "startedDate": "2000-01-01T00:00:00Z",
                       "state": "running"},
        }]

    other = fresh(backend)
    rewrite_holder_inspect(other, 1, live)
    report = other.destroy(vm)
    assert NAME in report.removed
    assert fake.resources() == EMPTY


def test_shared_fake_row_is_one_row_with_the_name_as_id_and_counts_as_ours(
        backend, shared_cli, worktree, tok):
    fake = shared_cli
    vm = new_slot(backend, worktree, token=tok)
    backend.ensure_gateway(vm)
    code, out, _ = backend._run_cli(["inspect", NAME])
    rows = json.loads(out)
    assert code == 0 and isinstance(rows, list) and len(rows) == 1
    assert rows[0]["configuration"]["id"] == NAME
    assert rows[0]["configuration"]["labels"].get(LABEL_KEY) == "1"
    report = fresh(backend).destroy(vm)
    assert NAME in report.removed
    assert fake.resources() == EMPTY


def test_fresh_backend_still_adopts_a_correct_row(backend, fake, worktree, tok):
    vm = _our_holder(backend, fake, worktree, tok)
    runs_before = len([c for c in fake.runs() if NAME in c["argv"]])
    fresh(backend).ensure_gateway(vm)
    assert len([c for c in fake.runs() if NAME in c["argv"]]) == runs_before
    assert other_calls_for(fake, NAME) == []
