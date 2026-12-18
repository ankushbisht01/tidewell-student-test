"""The policy tracker: scheduled and on-change checks, self-protection, reporting, git handling."""
import datetime as dt
import json
import plistlib
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from tidewell import policy, schedule


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    remote, root = tmp_path / "remote.git", tmp_path / "work"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
    git(root, "config", "user.name", "Student")
    git(root, "config", "user.email", "student@example.com")
    policy.restore(root, reason="setup")
    (root / "ai_logs" / "policy_events.jsonl").unlink()
    for rel in schedule.GUARDED:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(policy.kit_root() / rel, root / rel)
    (root / "strategy.py").write_text("x = 1\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "start")
    git(root, "remote", "add", "origin", str(remote))
    git(root, "push", "-q", "-u", "origin", "main")
    return root, remote


@pytest.fixture
def guard(repo, tmp_path):
    """A protected copy, as install makes it."""
    root, _ = repo
    gd = tmp_path / "guard"
    for rel in schedule.GUARDED:
        (gd / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / rel, gd / rel)
    return gd


@pytest.fixture
def tracker():
    """A stand-in for the tracker web app: records every request."""
    seen, state = [], {"up": True}

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
            seen.append((self.path, self.headers.get("Authorization"), body))
            if not state["up"]:
                self.send_response(503); self.end_headers(); return
            out = {"/api/register": {"token": "tok", "code": "c0de", "repo": "x"},
                   "/api/verify": {"verified": True}, "/api/checkin": {"received_at": "now"}}[self.path]
            data = json.dumps(out).encode()
            self.send_response(200); self.send_header("Content-Length", str(len(data))); self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}", seen, state
    srv.shutdown()


def at(hour, minute=0, day=18):
    return dt.datetime(2026, 12, day, hour, minute).astimezone()


def fix_targets(root, day="2026-12-18", targets=(7 * 60, 13 * 60, 19 * 60)):
    schedule._save_state(root, {"targets": {day: list(targets)}, "done": {day: [False] * 3}})


def remote_log(remote):
    return git(remote, "show", "main:" + schedule.CHECK_LOG).splitlines()


def test_one_check_per_window_and_only_its_files(repo):
    root, remote = repo
    fix_targets(root)
    (root / "strategy.py").write_text("x = 2\n")              # work in progress, not staged
    (root / "notes.md").write_text("draft\n")
    git(root, "add", "notes.md")                             # staged by the student
    assert schedule.tick(root, at(5)) == []                  # before the first window
    assert schedule.tick(root, at(6, 45)) == []              # window open, drawn time not reached
    [e] = schedule.tick(root, at(7, 15))
    assert e["window"] == "morning" and e["kind"] == "scheduled" and e["intact"]
    assert e["git"] == "committed; pushed"
    assert schedule.tick(root, at(9)) == []                  # morning already done
    assert len(remote_log(remote)) == 1
    assert git(root, "show", "--name-only", "--format=", "HEAD").split() == [schedule.CHECK_LOG]
    assert (root / "strategy.py").read_text() == "x = 2\n"
    assert git(root, "diff", "--cached", "--name-only") == "notes.md"


def test_deletion_triggers_an_immediate_check(repo):
    root, remote = repo
    fix_targets(root)
    (root / "AGENTS.md").unlink()
    [e] = schedule.tick(root, at(3))                         # outside any window: on-change only
    assert e["kind"] == "on-change" and not e["intact"] and e["problems"] == {"AGENTS.md": "missing"}
    assert (root / "AGENTS.md").read_text() == policy.TARGETS["AGENTS.md"]
    assert "RESTORED AGENTS.md" in git(remote, "log", "-1", "--format=%s", "main")
    git(root, "rm", "-q", "CLAUDE.md")                       # a committed deletion
    git(root, "commit", "-q", "-m", "remove")
    [e] = schedule.tick(root, at(4))
    assert set(git(root, "show", "--name-only", "--format=", "HEAD").split()) == \
        {schedule.CHECK_LOG, policy.LOG, "CLAUDE.md"}
    assert git(remote, "show", "main:CLAUDE.md") + "\n" == policy.TARGETS["CLAUDE.md"]


def test_tracker_code_is_restored_from_the_protected_copy(repo, guard):
    root, remote = repo
    fix_targets(root)
    (root / "tidewell" / "schedule.py").unlink()
    (root / "tidewell" / "policy.py").write_text("# neutered\n")
    [e] = schedule.tick(root, at(3), gd=guard)
    assert e["problems"] == {"tidewell/schedule.py": "missing", "tidewell/policy.py": "modified"}
    for rel in schedule.GUARDED:
        assert (root / rel).read_bytes() == (guard / rel).read_bytes()
    events = [json.loads(x) for x in (root / policy.LOG).read_text().splitlines()]
    assert {x["file"] for x in events} == set(schedule.GUARDED)


def test_checks_reach_the_tracker_and_queue_while_it_is_down(repo, guard, tracker, monkeypatch):
    root, remote = repo
    url, seen, state = tracker
    monkeypatch.setattr(schedule, "_host", lambda: "h1")
    reg = schedule.register(root, guard, url)
    assert "verified by the tracker" in reg
    assert json.loads(git(remote, "show", "main:" + schedule.REGISTRATION))["code"] == "c0de"
    fix_targets(root)
    state["up"] = False
    [e] = schedule.tick(root, at(7, 30), gd=guard)
    assert e["tracker"] == "queued 1 (tracker unreachable)"
    state["up"] = True
    assert schedule.tick(root, at(8), gd=guard) == []        # nothing due: retries the queue
    assert not (guard / "outbox.jsonl").exists()
    checkins = [b for p, a, b in seen if p == "/api/checkin"]
    assert len(checkins) == 2 and checkins[-1]["window"] == "morning"
    assert all(a == "Bearer tok" for p, a, b in seen if p != "/api/register")
    assert set(checkins[-1]["code_sha256"]) == set(schedule.GUARDED)


def test_busy_repository_defers_then_catches_up(repo):
    root, remote = repo
    fix_targets(root)
    gd = schedule.git_dir(root)
    (gd / "MERGE_HEAD").write_text(git(root, "rev-parse", "HEAD") + "\n")
    [e] = schedule.tick(root, at(7, 30))
    assert e["git"].startswith("deferred")
    (gd / "MERGE_HEAD").unlink()
    [e] = schedule.tick(root, at(19, 15))
    assert e["window"] == "evening" and e["git"] == "committed; pushed"
    assert [json.loads(x)["window"] for x in remote_log(remote)] == ["morning", "evening"]


def test_failed_push_is_retried_on_a_later_tick(repo, tmp_path):
    root, remote = repo
    fix_targets(root)
    git(root, "remote", "set-url", "origin", str(tmp_path / "missing.git"))
    [e] = schedule.tick(root, at(7, 30))
    assert e["git"].startswith("committed; push failed")
    git(root, "remote", "set-url", "origin", str(remote))
    assert schedule.tick(root, at(8)) == []
    assert schedule._load_state(root)["last"]["git"] == "retry; pushed"
    assert len(remote_log(remote)) == 1


def test_drawn_times_fall_inside_their_windows():
    for _ in range(200):
        for (a, b), m in zip(schedule.WINDOWS, schedule._draw_targets()):
            assert a * 60 <= m < b * 60 - 15


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS LaunchAgent")
def test_install_watches_files_and_runs_from_the_protected_copy(repo, tmp_path, monkeypatch):
    root, remote = repo
    monkeypatch.setenv("TIDEWELL_NO_LAUNCHCTL", "1")
    monkeypatch.setenv("TIDEWELL_TRACKER_URL", "")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(schedule.policy, "kit_root", lambda: root)
    assert schedule.install(root) == 0
    pl = plistlib.loads(schedule.plist_path(root).read_bytes())
    gd = schedule.guard_dir(root)
    assert pl["WorkingDirectory"] == str(gd) and pl["ProgramArguments"][-2:] == ["--root", str(root)]
    assert str(root / "CLAUDE.md") in pl["WatchPaths"] and str(root / "tidewell/schedule.py") in pl["WatchPaths"]
    assert [d["Minute"] for d in pl["StartCalendarInterval"]] == [0, 15, 30, 45]
    assert (gd / "tidewell" / "schedule.py").read_bytes() == (root / "tidewell" / "schedule.py").read_bytes()
    assert json.loads(remote_log(remote)[-1])["event"] == "activated"
