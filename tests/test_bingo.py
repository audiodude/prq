"""bingo: works a reviewed commit through to merged, and stops when it needs you."""

import pytest
from conftest import A, B


@pytest.fixture
def gh(world):
    """A fake PR on GitHub. Tests change `live`, `checks` and `merges`."""
    state = {
        "live": {"headRefOid": A, "state": "OPEN", "mergeable": "MERGEABLE", "labels": [], "baseRefName": "main"},
        "checks": ([], []),
        "merge": ("merged", "Merged."),
        "reruns": 0,
    }

    def gh_json(*args):
        if args[:2] == ("pr", "view") and "statusCheckRollup" in args[-1]:
            return {"statusCheckRollup": [{"conclusion": "FAILURE", "name": "tests",
                                           "detailsUrl": "https://github.com/o/r/actions/runs/42/job/1"}]}
        if args[:2] == ("pr", "view"):
            if isinstance(state["live"], Exception):
                raise state["live"]
            return state["live"]
        raise AssertionError(args)

    def sync_my_review(cfg, con, n):
        if any(c[:3] == ("gh", "pr", "review") for c in world.calls):
            con.execute("UPDATE prs SET my_review='APPROVED', my_review_sha=? WHERE number=?",
                        (state["live"]["headRefOid"], n))

    world.gh(gh_json)
    world.patch("required_checks", lambda cfg, n: state["checks"])
    world.patch("merge", lambda cfg, n: state["merge"])
    world.patch("sync_my_review", sync_my_review)
    world.patch("is_ancestor", lambda cfg, a, b: (a, b) == (A, B))
    return state


def advance(world, n=7):
    world.prq.advance_bingo(world.cfg, world.con, n)
    return world.con.execute("SELECT * FROM bingo WHERE pr=?", (n,)).fetchone()


def finish_latest_run(world, **kw):
    r = world.prq.latest_run(world.con, 7)
    world.con.execute("DELETE FROM runs WHERE id=?", (r["id"],))
    return world.add_run(kind=r["kind"], note=r["note"], **kw)


def test_green_pr_gets_approved_and_merged(world, gh):
    world.add_pr()
    world.add_run(verdict="approve")
    world.add_bingo()
    assert advance(world) is None  # merged: the bingo is gone
    assert ("gh", "pr", "review", "7", "-R", world.cfg["repo"], "--approve") in world.calls
    assert world.notes[-1][0] == "PR #7: merged"


def test_merge_queue_keeps_it_waiting(world, gh):
    world.add_pr()
    world.add_run(verdict="approve")
    world.add_bingo()
    gh["merge"] = ("merge-queued", "Queued.")
    b = advance(world)
    assert b["state"] == "in the merge queue" and not b["stopped"]


def test_pending_ci_waits_without_spending_attempts(world, gh):
    world.add_pr()
    world.add_run(verdict="approve")
    world.add_bingo()
    gh["checks"] = ([], ["python-tests"])
    b = advance(world)
    assert b["state"] == "waiting for CI (python-tests)" and b["attempts"] == 0 and not b["stopped"]


def test_conflicts_get_one_resolve_then_it_stops(world, gh):
    world.add_pr()
    world.add_run(verdict="approve")
    world.add_bingo()
    gh["live"]["mergeable"] = "CONFLICTING"
    b = advance(world)
    queued = world.prq.latest_run(world.con, 7)
    assert (queued["status"], queued["kind"]) == ("queued", "resolve")
    assert b["attempts"] == 1 and b["state"] == "resolving conflicts with main"
    finish_latest_run(world, verdict="approve")  # the resolve came back without a resolution
    b = advance(world)
    assert "couldn't resolve" in b["stopped"]


def test_failing_ci_gets_a_fix_then_a_rerun_then_it_stops(world, gh):
    world.add_pr()
    world.add_run(verdict="approve")
    world.add_bingo()
    gh["checks"] = (["frontend-cypress"], [])
    b = advance(world)
    assert world.prq.latest_run(world.con, 7)["kind"] == "ci" and b["attempts"] == 1
    finish_latest_run(world, verdict="approve")  # flaky: the reviewer found nothing to fix
    b = advance(world)
    assert ("gh", "run", "rerun", "42", "--failed", "-R", world.cfg["repo"]) in world.calls
    assert b["rerun_sha"] == A and b["attempts"] == 2 and not b["stopped"]
    b = advance(world)
    assert b["stopped"].startswith("CI still fails (frontend-cypress)")


def test_author_push_stops_it(world, gh):
    world.add_pr()
    world.add_run(verdict="approve")
    world.add_bingo()
    gh["live"]["headRefOid"] = "f" * 40
    assert advance(world)["stopped"].startswith("the author pushed ffffffff")


def test_hold_label_stops_it(world, gh):
    world.add_pr()
    world.add_run(verdict="approve")
    world.add_bingo()
    gh["live"]["labels"] = [{"name": "on-hold"}]
    assert advance(world)["stopped"] == "labelled on-hold"


def test_pending_network_requests_stop_it(world, gh):
    world.add_pr()
    r = world.add_run(verdict="approve")
    world.con.execute("INSERT INTO net_requests(run, pr, idx, requested, command, why, status)"
                      " VALUES(?, 7, 1, 'x', 'x', 'y', 'pending')", (r["id"],))
    world.add_bingo()
    assert "network access" in advance(world)["stopped"]


def test_push_then_waits_for_github_to_see_it(world, gh):
    world.add_pr()
    r = world.add_run(verdict="approve_with_fixes", dir=True)
    world.add_patch(r)
    world.add_bingo()

    def cmd_push(cfg, args):  # what a real push records
        world.con.execute("UPDATE runs SET acted='pushed' WHERE id=?", (r["id"],))
        world.add_run(sha=B, verdict="approve_with_fixes", dir=r["dir"], acted="pushed")
    world.patch("cmd_push", cmd_push)
    b = advance(world)  # GitHub still shows A, an ancestor of our push: lag, not "author pushed"
    assert b["sha"] == B and b["state"] == f"waiting for GitHub to see {B[:8]}" and not b["stopped"]
    gh["live"]["headRefOid"] = B
    assert advance(world) is None  # then approve and merge


def test_errors_back_off_then_give_up(world, gh):
    world.add_pr()
    world.add_run(verdict="approve")
    world.add_bingo()
    gh["live"] = world.prq.Fail("gh: connection reset")
    delays = []
    for _ in range(world.cfg["bingo_max_attempts"]):
        b = advance(world)
        delays.append(round(b["next_at"] - b["updated"]))
    assert delays == [60, 120, 240, 480, 960]
    b = advance(world)
    assert b["stopped"].startswith("gave up: gh: connection reset")
    assert world.notes[-1][2] == "critical"


def test_attempt_cap_stops_corrective_steps(world, gh):
    world.add_pr()
    world.add_run(verdict="approve")
    world.add_bingo(attempts=world.cfg["bingo_max_attempts"])
    gh["live"]["mergeable"] = "CONFLICTING"
    assert advance(world)["stopped"].startswith("gave up after 5 attempts")
    assert world.prq.latest_run(world.con, 7)["kind"] is None  # nothing new queued


def test_failed_reviewer_run_is_retried(world, gh):
    world.add_pr()
    world.add_run(verdict="approve")
    world.add_run(status="failed", kind="ci", error="omp exited 1")
    world.add_bingo()
    b = advance(world)
    r = world.prq.latest_run(world.con, 7)
    assert (r["status"], r["kind"]) == ("queued", "ci") and b["attempts"] == 1


def test_advance_bingos_respects_backoff(world, gh):
    world.add_pr()
    world.add_run(verdict="approve")
    world.add_bingo(next_at=world.prq.time.time() + 600)
    world.prq.advance_bingos(world.cfg, world.con)
    assert world.prq.bingo_of(world.con, 7) is not None and not world.calls
