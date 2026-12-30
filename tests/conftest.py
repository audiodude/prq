"""Fixtures for prq's tests: the script loaded as a module, state in a temp dir, and no
access to GitHub, systemd or notifications unless a test stubs it."""

import importlib.machinery
import importlib.util
import json
import subprocess
import time
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parent.parent
A, B, C = "a" * 40, "b" * 40, "c" * 40

_loader = importlib.machinery.SourceFileLoader("prq", str(SRC / "prq"))
_spec = importlib.util.spec_from_loader("prq", _loader)
PRQ = importlib.util.module_from_spec(_spec)
_loader.exec_module(PRQ)


class World:
    """The patched module plus helpers for seeding its database."""

    def __init__(self, prq, cfg, con, tmp, monkeypatch):
        self.prq, self.cfg, self.con, self.tmp, self.mp = prq, cfg, con, tmp, monkeypatch
        self.calls: list[tuple] = []  # gh/systemctl commands passed to run()
        self.notes: list[tuple] = []  # notifications

    def add_pr(self, n=7, head=A, **cols):
        row = {"number": n, "author": "contrib", "title": f"PR {n}", "head_sha": head, "base_ref": "main",
               "head_ref": "feature", "head_owner": "contrib", "eligible": 1, "open": 1, "held": 0,
               "conflicts": 0, "draft": 0, **cols}
        self.con.execute(f"INSERT INTO prs({','.join(row)}) VALUES({','.join('?' * len(row))})", list(row.values()))
        return self.pr(n)

    def pr(self, n=7):
        return self.con.execute("SELECT * FROM prs WHERE number=?", (n,)).fetchone()

    def add_run(self, n=7, sha=A, status="done", verdict="approve", findings=(), fixes=0, acted=None,
                kind=None, note=None, reply=None, dir=None, error=None, base_sha=None, net=()):
        result = {"verdict": verdict, "summary": "summary", "findings": list(findings), "fix_commits": fixes,
                  "author_comment": "", "checks": [], "reply": reply or "", "network_requests": list(net)}
        t = time.time()
        cur = self.con.execute(
            "INSERT INTO runs(pr, sha, base_sha, status, created, started, finished, verdict, summary, result,"
            " acted, kind, note, dir, error) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (n, sha, base_sha, status, t, t, t if status in ("done", "failed") else None, verdict, "summary",
             json.dumps(result) if status == "done" else None, acted, kind, note, None, error))
        rid = cur.lastrowid
        if dir is True:  # the run's own output dir, as review() names it
            d = self.tmp / "runs" / str(n) / f"{sha[:12]}-{rid}"
            (d / "out/patches").mkdir(parents=True)
            self.con.execute("UPDATE runs SET dir=? WHERE id=?", (str(d), rid))
        elif dir:
            self.con.execute("UPDATE runs SET dir=? WHERE id=?", (str(dir), rid))
        return self.run_row(rid)

    def run_row(self, rid):
        return self.con.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()

    def add_patch(self, r, name="0001-Fix.patch", subject="Fix it"):
        p = Path(r["dir"]) / "out/patches" / name
        p.write_text(f"From 0 Mon Sep 17 00:00:00 2001\nSubject: [PATCH] {subject}\n\n---\n")
        return p

    def add_bingo(self, n=7, sha=A, attempts=0, **cols):
        t = time.time()
        row = {"pr": n, "sha": sha, "started": t, "attempts": attempts, "next_at": 0, "state": "starting",
               "updated": t, **cols}
        self.con.execute(f"INSERT INTO bingo({','.join(row)}) VALUES({','.join('?' * len(row))})", list(row.values()))
        return self.prq.bingo_of(self.con, n)

    def triage(self, n=7):
        return self.prq.triage(self.con, self.pr(n))

    def patch(self, name, value):
        """Replace a prq function for this test only."""
        self.mp.setattr(self.prq, name, value)

    def gh(self, handler):
        """Stub gh_json with handler(*args)."""
        self.patch("gh_json", handler)


@pytest.fixture
def world(tmp_path, monkeypatch):
    prq = PRQ
    monkeypatch.setattr(prq, "STATE", tmp_path / "state")
    monkeypatch.setattr(prq, "CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(prq, "log", lambda msg: None)
    monkeypatch.setattr(prq.time, "sleep", lambda s: None)
    w = None

    def notify(cfg, title, body, urgency="normal"):
        w.notes.append((title, body, urgency))
    monkeypatch.setattr(prq, "notify", notify)

    real_run = prq.run

    def run(*args, **kw):
        if args and str(args[0]) in ("gh", "systemctl"):
            w.calls.append(tuple(str(a) for a in args))
            return ""
        return real_run(*args, **kw)
    monkeypatch.setattr(prq, "run", run)

    def no_github(*args):
        raise AssertionError(f"unexpected gh_json call: {args}")
    monkeypatch.setattr(prq, "gh_json", no_github)
    for env in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(env, "Tester")
    for env in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(env, "tester@example.org")

    cfg = prq.load_config()
    cfg["checkout"] = tmp_path / "checkout"
    con = prq.db()
    con.execute("INSERT INTO meta VALUES('me', 'maintainer', ?)", (time.time(),))
    w = World(prq, cfg, con, tmp_path, monkeypatch)
    return w


def git(*args, cwd=None) -> str:
    return subprocess.run(["git", *map(str, args)], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repos(world):
    """A bare origin with main and a PR branch (also at refs/pull/7/head), and the checkout
    prq works in (a clone of it). Returns (origin, checkout, base_sha, head_sha)."""
    tmp = world.tmp
    origin, work, co = tmp / "origin.git", tmp / "work", world.cfg["checkout"]
    git("init", "-q", "--bare", "-b", "main", origin)
    git("init", "-q", "-b", "main", work)
    (work / "app.py").write_text("def f():\n    return 1\n")
    git("add", ".", cwd=work)
    git("commit", "-qm", "Initial", cwd=work)
    base = git("rev-parse", "HEAD", cwd=work)
    git("checkout", "-qb", "feature", cwd=work)
    (work / "app.py").write_text("def f():\n    return 2\n")
    git("commit", "-qam", "Return 2", cwd=work)
    head = git("rev-parse", "HEAD", cwd=work)
    git("push", "-q", origin, "main", "feature", "feature:refs/pull/7/head", cwd=work)
    git("clone", "-q", origin, co)
    git("config", "user.name", "Tester", cwd=co)
    git("config", "user.email", "tester@example.org", cwd=co)
    return origin, co, base, head


def make_fix_patch(repos, dest: Path, subject="Return 3 instead") -> Path:
    """Commit a fix on top of the PR head in a scratch clone; format-patch it into dest."""
    origin, _, _, head = repos
    scratch = dest.parent / "scratch-fix"
    git("clone", "-q", origin, scratch)
    git("checkout", "-q", head, cwd=scratch)
    (scratch / "app.py").write_text("def f():\n    return 3\n")
    git("commit", "-qam", subject, cwd=scratch)
    git("format-patch", "-q", f"{head}..HEAD", "-o", dest, cwd=scratch)
    return next(dest.glob("*.patch"))
