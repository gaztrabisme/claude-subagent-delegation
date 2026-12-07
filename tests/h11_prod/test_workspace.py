"""A symlinked workspace is made canonical before any child sees it (RR-22 on the graph path)."""

from __future__ import annotations

import os


def _links(tmp_path):
    real = (tmp_path / "real").resolve()
    (real / "ws").mkdir(parents=True)
    link = tmp_path / "link"
    os.symlink(real, link)
    given = link / "ws"
    assert os.path.realpath(given) == str(real / "ws") and str(given) != str(real / "ws")
    return real / "ws", given, link


def test_a_symlinked_workspace_gives_a_canonical_agent_workspace(make_rig, driver, tmp_path):
    real, given, link = _links(tmp_path)
    rig = make_rig(driver)
    outcome = rig.run(given)
    assert outcome.status == "completed", outcome
    spawns = rig.spawns()
    assert len(spawns) == 1, "no child was spawned: the path checks below would be vacuous"
    assert rig.agents, "the dispatcher created no agent"
    assert str(rig.agents[-1].workspace) == str(real)
    assert os.path.realpath(spawns[0]["cwd"]) == str(real)
    assert str(spawns[0]["cwd"]).rstrip("/") == str(real)


def test_the_symlink_spelling_appears_nowhere_in_the_childs_argv_or_environment(
        make_rig, driver, tmp_path):
    real, given, link = _links(tmp_path)
    rig = make_rig(driver)
    rig.run(given)
    spawns = rig.spawns()
    assert len(spawns) == 1, "no child was spawned"
    spelled = str(link) + "/"
    text = "\n".join([*map(str, spawns[0]["argv"]), *map(str, (spawns[0]["env"] or {}).values()),
                      spawns[0]["stdin"] or ""])
    assert spelled not in text, "a child path still uses the symlink spelling"
    if driver != "dsh":  # the fake dsh sees its argv after the Seatbelt wrapper is removed
        assert str(real) in text, "the canonical workspace is not in the child's sandbox profile"
