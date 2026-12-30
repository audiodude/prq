"""Which group a PR lands in, and the next step shown for it."""

from conftest import A, B


def test_held_outranks_conflicts_but_notes_them(world):
    world.add_pr(held=1, conflicts=1)
    world.add_run(verdict="approve")
    assert world.triage() == ("hold", "approve · conflicts with main")


def test_conflicts_group_keeps_the_review_step(world):
    world.add_pr(conflicts=1)
    world.add_run(verdict="approve")
    assert world.triage() == ("conflicts", "conflicts with main; was: approve")


def test_unheld_pr_is_not_listed_as_held(world):
    world.add_pr(held=0)
    world.add_run(verdict="approve")
    assert world.triage()[0] == "merge"


def test_queued_pr_shows_its_position_whatever_else(world):
    world.add_pr(queue_pos=2, conflicts=1)
    world.add_run(verdict="request_changes")
    assert world.triage() == ("queued", "in merge queue (position 2)")


def test_pending_network_requests_need_a_decision(world):
    world.add_pr()
    r = world.add_run(verdict="approve")
    for i in (1, 2):
        world.con.execute("INSERT INTO net_requests(run, pr, idx, requested, command, why, status)"
                          " VALUES(?, 7, ?, 'x', 'x', 'y', 'pending')", (r["id"], i))
    assert world.triage() == ("net", "decide 2 network requests")


def test_failed_follow_up_at_head_is_shown_as_failed(world):
    world.add_pr()
    world.add_run(verdict="approve")
    world.add_run(status="failed", kind="resolve", error="git am failed\nmore")
    assert world.triage() == ("failed", "resolve failed: git am failed")


def test_running_follow_up_is_reviewing(world):
    world.add_pr()
    world.add_run(verdict="approve")
    world.add_run(status="queued", note="why?")
    group, step = world.triage()
    assert group == "reviewing" and step.startswith("follow-up queued")


def test_unpushed_fixes_are_pushable(world):
    world.add_pr()
    r = world.add_run(verdict="approve_with_fixes", dir=True)
    world.add_patch(r)
    world.add_patch(r, "0002-More.patch")
    assert world.triage() == ("push", "push 2 fixes")


def test_pushed_head_doesnt_count_the_old_runs_fixes(world):
    # After a push, the pushed head is recorded as a run sharing the old run's dir; approving
    # it changes acted, which must not make the old patches look unpushed again.
    world.add_pr(head=B)
    old = world.add_run(sha=A, verdict="approve_with_fixes", dir=True, acted="pushed")
    world.add_patch(old)
    pushed = world.add_run(sha=B, verdict="approve_with_fixes", dir=old["dir"], acted="approved")
    assert world.prq.pending_fixes(pushed) == 0
    assert world.triage() == ("merge", "approved; merge")


def test_request_changes_lists_what_to_send(world):
    world.add_pr()
    world.add_run(verdict="request_changes", findings=[
        {"severity": "major", "owner": "author", "fixed": False, "title": "t", "where": "x"},
        {"severity": "minor", "owner": "author", "fixed": False, "title": "u", "where": "y"},
        {"severity": "nit", "owner": "me", "fixed": True, "title": "v", "where": "z"},
    ])
    assert world.triage() == ("send", "send 2 findings")


def test_my_approval_at_head_means_merge(world):
    world.add_pr(my_review="APPROVED", my_review_sha=A)
    world.add_run(verdict="request_changes")
    assert world.triage() == ("merge", "approved; merge")


def test_author_push_after_my_review_is_news(world):
    world.add_pr(head=B, my_review="CHANGES_REQUESTED", my_review_sha=A)
    world.add_run(sha=B, verdict="approve")
    assert world.triage()[0] == "updated"


def test_changes_requested_at_head_waits_on_author(world):
    world.add_pr(my_review="CHANGES_REQUESTED", my_review_sha=A)
    world.add_run(verdict="request_changes")
    assert world.triage() == ("waiting", "changes requested")


def test_active_bingo_takes_over_the_row(world):
    world.add_pr()
    world.add_run(verdict="approve")
    world.add_bingo(attempts=2, state="waiting for CI (tests)")
    assert world.triage() == ("bingo", "waiting for CI (tests) · attempt 2")


def test_stopped_bingo_is_listed_until_something_happens(world):
    world.add_pr()
    world.add_run(verdict="approve")
    world.add_bingo(stopped="CI still fails")
    assert world.triage() == ("bingostop", "bingo stopped: CI still fails")
    world.con.execute("UPDATE bingo SET updated=0")  # a run finished after it stopped
    assert world.triage()[0] == "merge"
