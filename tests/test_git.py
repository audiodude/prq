"""Follow-up inputs and pushing fixes, against real local git repositories."""

import argparse
import json

import pytest
from conftest import git, make_fix_patch


@pytest.fixture
def view(world):
    world.gh(lambda *args: {"number": 7, "title": "PR 7", "body": "fixes nothing", "closingIssuesReferences": []}
             if args[:2] == ("pr", "view") else (_ for _ in ()).throw(world.prq.Fail("no issue")))


def prepare(world, r, tmp_name="rd"):
    rundir = world.tmp / tmp_name
    ctx = world.prq.prepare_inputs(world.cfg, world.con, r, world.pr(), rundir)
    return ctx, rundir


def test_follow_up_starts_from_unpushed_fixes(world, repos, view):
    _, _, base, head = repos
    world.add_pr(head=head)
    prev = world.add_run(sha=head, verdict="approve_with_fixes", dir=True)
    make_fix_patch(repos, world.tmp / prev["dir"] / "out/patches")
    r = world.add_run(sha=head, status="queued", note="Fix the nit too")
    ctx, rundir = prepare(world, r)
    work = rundir / "repo"
    assert git("rev-parse", "HEAD~1", cwd=work) == head
    assert git("log", "-1", "--format=%s", cwd=work) == "Return 3 instead"
    assert git("rev-parse", "main", cwd=work) == base
    assert "your 1 fix commit from that review are already on top" in ctx["prompt"]
    assert "> Fix the nit too" in ctx["prompt"]


def test_follow_up_after_a_push_doesnt_reapply_the_fixes(world, repos, view):
    # The pushed head (fixes included) is recorded sharing the old run's dir, then approved.
    _, _, _, head = repos
    old = world.add_run(sha="0" * 40, verdict="approve_with_fixes", dir=True, acted="pushed")
    make_fix_patch(repos, world.tmp / old["dir"] / "out/patches")
    world.add_pr(head=head)
    world.add_run(sha=head, verdict="approve_with_fixes", dir=old["dir"], acted="approved")
    r = world.add_run(sha=head, status="queued", kind="resolve")
    ctx, rundir = prepare(world, r)
    assert git("rev-parse", "HEAD", cwd=rundir / "repo") == head
    assert "already on top" not in ctx["prompt"]
    assert "This is a conflict resolution" in ctx["prompt"]


def test_follow_up_carries_the_conversation(world, repos, view):
    _, _, _, head = repos
    world.add_pr(head=head)
    world.add_run(sha=head, verdict="approve", dir=True)
    world.add_run(sha=head, verdict="approve", dir=True, note="Is the lock safe?", reply="Yes: line 12 holds it.")
    r = world.add_run(sha=head, status="queued", note="Then drop the comment")
    ctx, _ = prepare(world, r)
    p = ctx["prompt"]
    assert p.index("> Is the lock safe?") < p.index("> Yes: line 12 holds it.") < p.index("> Then drop the comment")


def test_network_follow_up_gets_the_decisions(world, repos, view):
    _, _, _, head = repos
    world.add_pr(head=head)
    prev = world.add_run(sha=head, verdict="approve", dir=True)
    for idx, status, cmd, note in ((1, "approved", "curl -s https://a", None), (2, "denied", "npm view x", "no npm")):
        world.con.execute("INSERT INTO net_requests(run, pr, idx, requested, command, why, status, note)"
                          " VALUES(?, 7, ?, ?, ?, ?, ?, ?)", (prev["id"], idx, cmd, cmd, f"why {idx}", status, note))
    r = world.add_run(sha=head, status="queued", kind="net", note="summary")
    ctx, rundir = prepare(world, r)
    assert [q["idx"] for q in ctx["net"]] == [1]
    assert (rundir / "in/net/1.sh").read_text() == "curl -s https://a\n"
    assert json.loads((rundir / "in/net/2.json").read_text())["note"] == "no npm"
    assert "Request 1 (why 1): approved" in ctx["prompt"]
    assert "Request 2 (why 2): denied. The maintainer said: no npm." in ctx["prompt"]


@pytest.fixture
def live(world, repos):
    _, _, _, head = repos
    state = {"headRefOid": head, "headRefName": "feature", "headRepositoryOwner": {"login": "contrib"},
             "headRepository": {"name": "wp1"}, "maintainerCanModify": True, "isCrossRepository": False}
    world.gh(lambda *args: state)
    return state


def test_push_applies_the_fixes_to_the_branch_and_records_the_head(world, repos, live):
    origin, co, _, head = repos
    world.add_pr(head=head)
    r = world.add_run(sha=head, verdict="approve_with_fixes", dir=True)
    make_fix_patch(repos, world.tmp / r["dir"] / "out/patches", subject="Return 3 instead")
    world.prq.cmd_push(world.cfg, argparse.Namespace(pr=7, yes=True))
    new = git("rev-parse", "feature", cwd=origin)
    assert git("rev-parse", f"{new}~1", cwd=origin) == head
    assert git("log", "-1", "--format=%s", new, cwd=origin) == "Return 3 instead"
    assert world.run_row(r["id"])["acted"] == "pushed"
    rec = world.prq.latest_done(world.con, 7)
    assert (rec["sha"], rec["acted"]) == (new, "pushed") and world.pr()["head_sha"] == new
    comment = next(c for c in world.calls if c[:3] == ("gh", "pr", "comment"))
    assert "Return 3 instead" in comment[-1]
    assert "prq-push" not in git("worktree", "list", cwd=co)


def test_push_refuses_when_the_pr_moved(world, repos, live):
    origin, _, _, head = repos
    world.add_pr(head=head)
    r = world.add_run(sha=head, verdict="approve_with_fixes", dir=True)
    make_fix_patch(repos, world.tmp / r["dir"] / "out/patches")
    live["headRefOid"] = "e" * 40
    with pytest.raises(world.prq.Fail, match="moved to eeeeeeee"):
        world.prq.cmd_push(world.cfg, argparse.Namespace(pr=7, yes=True))
    assert git("rev-parse", "feature", cwd=origin) == head


def test_push_refuses_when_maintainer_edits_are_off(world, repos, live):
    _, _, _, head = repos
    world.add_pr(head=head)
    r = world.add_run(sha=head, verdict="approve_with_fixes", dir=True)
    make_fix_patch(repos, world.tmp / r["dir"] / "out/patches")
    live.update(isCrossRepository=True, maintainerCanModify=False)
    with pytest.raises(world.prq.Fail, match="disabled maintainer edits"):
        world.prq.cmd_push(world.cfg, argparse.Namespace(pr=7, yes=True))
