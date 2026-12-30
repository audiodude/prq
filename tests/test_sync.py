"""Syncing PR state from GitHub: holds, conflicts, closed PRs and the merge queue."""

import json
import time

import pytest
from conftest import A


def gh_pr(n=7, head=A, labels=(), mergeable="MERGEABLE", author="contrib"):
    return {"number": n, "title": f"PR {n}", "author": {"login": author}, "isDraft": False,
            "headRefName": "feature", "headRefOid": head, "headRepositoryOwner": {"login": author},
            "headRepository": {"name": "wp1"}, "baseRefName": "main", "url": f"https://x/{n}",
            "updatedAt": "2026-12-01T00:00:00Z", "latestReviews": [], "labels": [{"name": x} for x in labels],
            "mergeable": mergeable}


@pytest.fixture
def github(world):
    """Fake answers for sync_prs: the PR list, the merge queue, and per-PR queue status."""
    state = {"prs": [], "queue": [], "open_not_queued": set()}

    def gh_json(*args):
        if args[:2] == ("pr", "list"):
            return state["prs"]
        q = next(a for a in args if a.startswith("query="))
        if "mergeQueue(" in q:
            nodes = [{"position": i + 1, "pullRequest": {"number": n}} for i, n in enumerate(state["queue"])]
            return {"data": {"repository": {"mergeQueue": {"entries": {"nodes": nodes}}}}}
        if "isInMergeQueue" in q:
            n = int(next(a for a in args if a.startswith("n="))[2:])
            st = "OPEN" if n in state["open_not_queued"] else "MERGED"
            return {"data": {"repository": {"pullRequest": {"state": st, "isInMergeQueue": False}}}}
        raise AssertionError(args)

    world.gh(gh_json)
    world.con.execute("INSERT INTO meta VALUES('maintainers', ?, ?)", (json.dumps(["maintainer"]), time.time()))
    return state


def sync(world):
    world.prq.sync_prs(world.cfg, world.con)


def test_hold_label_sets_held_and_removing_it_clears_it(world, github):
    github["prs"] = [gh_pr(labels=["on-hold"])]
    sync(world)
    world.add_run(verdict="approve")
    assert world.triage()[0] == "hold"
    github["prs"] = [gh_pr()]
    sync(world)
    assert world.triage()[0] == "merge"


def test_maintainer_prs_are_not_eligible(world, github):
    github["prs"] = [gh_pr(author="maintainer")]
    sync(world)
    assert world.pr()["eligible"] == 0


def test_new_conflict_notifies_once(world, github):
    github["prs"] = [gh_pr()]
    sync(world)
    github["prs"] = [gh_pr(mergeable="CONFLICTING")]
    sync(world)
    sync(world)
    assert [t for t, _, _ in world.notes] == ["PR #7: merge conflict"]
    assert world.pr()["conflicts"] == 1


def test_unknown_mergeability_keeps_the_last_value(world, github):
    github["prs"] = [gh_pr(mergeable="CONFLICTING")]
    sync(world)
    github["prs"] = [gh_pr(mergeable="UNKNOWN")]
    sync(world)
    assert world.pr()["conflicts"] == 1


def test_conflict_on_a_held_pr_doesnt_notify(world, github):
    github["prs"] = [gh_pr(labels=["on-hold"])]
    sync(world)
    github["prs"] = [gh_pr(labels=["on-hold"], mergeable="CONFLICTING")]
    sync(world)
    assert world.notes == []


def test_closed_pr_leaves_the_list_and_its_queued_review(world, github):
    github["prs"] = [gh_pr()]
    sync(world)
    world.add_run(status="queued")
    github["prs"] = []
    sync(world)
    assert world.pr()["open"] == 0
    assert world.prq.latest_run(world.con, 7)["status"] == "cancelled"


def test_queue_position_is_recorded_however_it_got_queued(world, github):
    github["prs"] = [gh_pr(5), gh_pr(7)]
    github["queue"] = [5, 7]
    sync(world)
    assert world.pr(7)["queue_pos"] == 2
    assert world.triage(7) == ("queued", "in merge queue (position 2)")


def test_dropped_from_the_queue_is_flagged(world, github):
    github["prs"] = [gh_pr()]
    sync(world)
    world.add_run(verdict="approve", acted="merge-queued")
    github["open_not_queued"] = {7}
    sync(world)
    assert world.prq.latest_done(world.con, 7)["acted"] == "dequeued"
    assert world.triage()[0] == "dequeued"
    assert world.notes[-1][2] == "critical"


def test_merged_out_of_the_queue_is_not_flagged(world, github):
    github["prs"] = [gh_pr()]
    sync(world)
    world.add_run(verdict="approve", acted="merge-queued")
    sync(world)  # the per-PR check says MERGED
    assert world.prq.latest_done(world.con, 7)["acted"] == "merge-queued" and world.notes == []


def test_dropped_pr_with_a_bingo_doesnt_notify(world, github):
    github["prs"] = [gh_pr()]
    sync(world)
    world.add_run(verdict="approve", acted="merge-queued")
    world.add_bingo()
    github["open_not_queued"] = {7}
    sync(world)
    assert world.prq.latest_done(world.con, 7)["acted"] == "dequeued" and world.notes == []
