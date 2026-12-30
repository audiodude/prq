"""Network requests: deciding them (`prq net`) and running the approved ones."""

import argparse
import json
import os
import shutil
import subprocess

import pytest
from conftest import A, git


def seed(world, commands):
    world.add_pr()
    r = world.add_run(verdict="approve")
    for i, (cmd, why) in enumerate(commands, 1):
        world.con.execute("INSERT INTO net_requests(run, pr, idx, requested, command, why, status)"
                          " VALUES(?, 7, ?, ?, ?, ?, 'pending')", (r["id"], i, cmd, cmd, why))
    return r


def answers(monkeypatch, *lines):
    it = iter(lines)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(it))


def requests(world):
    return [tuple(q) for q in world.con.execute("SELECT idx, status, command, note FROM net_requests ORDER BY idx")]


def test_approve_edit_and_deny(world, monkeypatch, tmp_path):
    seed(world, [("pip index versions requests", "latest requests"), ("curl -s https://pypi.org/x", "pypi"),
                 ("npm view left-pad", "npm")])
    editor = tmp_path / "ed"
    editor.write_text('#!/bin/sh\necho "curl -s https://example.org" > "$1"\n')
    editor.chmod(0o755)
    monkeypatch.setenv("EDITOR", str(editor))
    answers(monkeypatch, "y", "e", "y", "n", "already pinned")
    world.prq.cmd_net(world.cfg, argparse.Namespace(pr=7))
    assert requests(world) == [(1, "approved", "pip index versions requests", None),
                               (2, "approved", "curl -s https://example.org", None),
                               (3, "denied", "npm view left-pad", "already pinned")]
    r = world.prq.latest_run(world.con, 7)
    assert (r["status"], r["kind"]) == ("queued", "net")
    assert "✗ `npm view left-pad` (already pinned)" in r["note"]
    with pytest.raises(world.prq.Fail, match="no network requests waiting"):
        world.prq.cmd_net(world.cfg, argparse.Namespace(pr=7))


def test_denying_all_without_notes_queues_nothing(world, monkeypatch):
    seed(world, [("curl x", "x")])
    answers(monkeypatch, "n", "")
    world.prq.cmd_net(world.cfg, argparse.Namespace(pr=7))
    assert requests(world)[0][1] == "denied"
    assert world.prq.latest_run(world.con, 7)["status"] == "done"


def test_quitting_midway_decides_nothing(world, monkeypatch):
    seed(world, [("curl x", "x"), ("curl y", "y")])

    def eof(prompt=""):
        if "2/2" in prompt or eof.n:
            raise EOFError
        eof.n = 1
        return "y"
    eof.n = 0
    monkeypatch.setattr("builtins.input", eof)
    world.prq.cmd_net(world.cfg, argparse.Namespace(pr=7))
    assert [q[1] for q in requests(world)] == ["pending", "pending"]


def test_refuses_once_the_pr_moved(world, monkeypatch):
    seed(world, [("curl x", "x")])
    world.con.execute("UPDATE prs SET head_sha=?", ("d" * 40,))
    with pytest.raises(world.prq.Fail, match="moved to dddddddd"):
        world.prq.cmd_net(world.cfg, argparse.Namespace(pr=7))


def test_review_result_requests_are_stored_pending(world):
    # review() stores network_requests from the result; the PR then waits on `n`.
    seed(world, [("curl x", "x")])
    assert world.prq.pending_requests(world.con, world.prq.latest_done(world.con, 7))[0]["why"] == "x"


def docker_ok() -> bool:
    return bool(shutil.which("docker")) and subprocess.run(["docker", "info"], capture_output=True).returncode == 0


@pytest.mark.docker
@pytest.mark.skipif(not docker_ok(), reason="no Docker daemon")
def test_run_net_requests_patches_only_what_the_command_changed(world, tmp_path):
    image = "debian:stable-slim"
    if subprocess.run(["docker", "image", "inspect", image], capture_output=True).returncode != 0:
        subprocess.run(["docker", "pull", "-q", image], check=True, capture_output=True)
    rundir = tmp_path / "rd"
    repo = rundir / "repo"
    (rundir / "in/net").mkdir(parents=True)
    git("init", "-q", "-b", "pr", repo)
    (repo / "README.md").write_text("readme\n")
    (repo / "LICENSE").write_text("license\n")
    git("add", ".", cwd=repo)
    git("commit", "-qm", "init", cwd=repo)
    (repo / ".store").mkdir()
    (repo / ".store/blob").write_text("prep left this\n")  # untracked, like dependency prep's pnpm store
    cmds = [
        ("cd /work && echo probe >> README.md && echo hi > NEWFILE && rm LICENSE && echo x >> .store/blob", "edit"),
        ("cd /work && ls NEWFILE LICENSE 2>&1; cat README.md .store/blob", "after undo"),
        ("sleep 60", "too slow"),
    ]
    for i, (cmd, why) in enumerate(cmds, 1):
        world.con.execute("INSERT INTO net_requests(run, pr, idx, requested, command, why, status)"
                          " VALUES(1, 7, ?, ?, ?, ?, 'approved')", (i, cmd, cmd, why))
        (rundir / f"in/net/{i}.json").write_text(json.dumps({"idx": i, "why": why}))
    world.cfg["net_minutes"] = 0.1
    reqs = world.con.execute("SELECT * FROM net_requests ORDER BY idx").fetchall()
    world.prq.run_net_requests(world.cfg, world.con, reqs, rundir, image, f"prq-test-{A[:6]}",
                               ["--user", f"{os.getuid()}:{os.getgid()}", "-v", f"{repo}:/work"], 99)

    def info(i):
        return json.loads((rundir / f"in/net/{i}.json").read_text())
    patch = (rundir / "in/net/1.patch").read_text()
    assert sorted(ln.split(" b/")[1] for ln in patch.splitlines() if ln.startswith("diff --git")) == \
        [".store/blob", "LICENSE", "NEWFILE", "README.md"]
    out2 = (rundir / "in/net/2.out").read_text()
    assert "'NEWFILE': No such file" in out2 and "LICENSE" in out2 and "probe" not in out2 and "prep left this" in out2
    assert info(2)["patch"] is False
    assert info(3)["exit"] is None and "stopped after" in (rundir / "in/net/3.out").read_text()
    assert (repo / ".store/blob").read_text() == "prep left this\n"
    assert not (rundir / "net.index").exists()
    assert {q["status"] for q in world.con.execute("SELECT status FROM net_requests")} == {"ran"}
