"""The review queue and reading the reviewer's output."""

import json

import pytest
from conftest import A, B


def test_enqueue_skips_reviewed_heads_unless_forced(world):
    world.add_pr()
    world.add_run(verdict="approve")
    assert not world.prq.enqueue(world.cfg, world.con, 7, A)
    assert world.prq.enqueue(world.cfg, world.con, 7, A, force=True, note="why?")


def test_enqueue_never_doubles_up(world):
    world.add_pr()
    world.add_run(status="running")
    assert not world.prq.enqueue(world.cfg, world.con, 7, A, force=True)


def test_new_head_supersedes_a_queued_review(world):
    world.add_pr()
    old = world.add_run(status="queued")
    assert world.prq.enqueue(world.cfg, world.con, 7, B)
    assert world.run_row(old["id"])["status"] == "superseded"


def test_failed_reviews_stop_retrying_at_max_attempts(world):
    world.add_pr()
    for _ in range(world.cfg["max_attempts"]):
        world.add_run(status="failed", error="boom")
    assert not world.prq.enqueue(world.cfg, world.con, 7, A)


def test_parse_result_takes_the_last_result_line():
    from conftest import PRQ
    out = 'noise\n{"other": 1}\n{"verdict": "approve", "n": 1}\n{"verdict": "close", "n": 2}\ntrailing\n'
    assert PRQ.parse_result(out)["n"] == 2
    with pytest.raises(PRQ.Fail):
        PRQ.parse_result("no json here\n")


def test_conversation_lists_asks_and_replies_in_order(world):
    world.add_pr()
    world.add_run(verdict="approve")
    world.add_run(note="Why the lock?", reply="It guards the cache.")
    r = world.add_run(kind="resolve", reply="Merged main; one conflict.")
    lines = world.prq.conversation(world.con, 7, r)
    assert lines == ["> **You:** Why the lock?", "", "**Reviewer:** It guards the cache.", "",
                     "> **You:** resolve the conflicts with main", "", "**Reviewer:** Merged main; one conflict.", ""]


def test_bundle_fix_count_comes_from_the_result(world):
    world.add_pr()
    r = world.add_run(verdict="approve_with_fixes", fixes=2, dir=True)
    (world.tmp / r["dir"] / "out/fixes.bundle").write_bytes(b"bundle")
    assert world.prq.pending_fixes(r) == 2
    assert world.triage() == ("push", "push resolution (2 commits)")
    assert json.loads(r["result"])["fix_commits"] == 2
