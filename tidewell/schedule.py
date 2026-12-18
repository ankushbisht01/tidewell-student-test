"""Course policy tracker (macOS). Required: activate it once, on day 1.

    make policy-schedule            # activate (python -m tidewell.schedule --install)
    make policy-schedule-status     # is it active? is the tracker receiving your checks?

Once active, macOS runs a check:

- three times a day, once in each window, at a random time drawn fresh every day:
  morning 06:00-12:00, afternoon 12:00-18:00, evening 18:00-24:00 (your Mac's local time);
- AT ONCE whenever a course AI policy file (CLAUDE.md, AGENTS.md, GEMINI.md,
  .github/copilot-instructions.md, .cursor/rules/course-ai-policy.mdc) or this tracker's own code
  (tidewell/schedule.py, tidewell/policy.py) is deleted or changed.

Each check restores anything missing or changed, appends one line to
ai_logs/policy_checks.jsonl, commits only those files to your current branch and pushes it, and
sends the result to the course tracker (the course's web app). Your other files,
staged changes and work in progress are left as they are.

The tracker counts time by when IT receives your checks. If it hears nothing from you for more
than 2 days, work you push after those 2 days does not count until checks arrive again
(docs/TASK.md section 11). So keep it active, keep your Mac online most days, and do not deactivate it before
grades are out.

The tracker runs from its own copy in ~/Library/Application Support/Tidewell/, so deleting or
editing the copy in your repository does not stop it: it puts the repository copy back and
reports that it did. Standard library only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import platform
import plistlib
import secrets
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import policy

WINDOWS = ((6, 12), (12, 18), (18, 24))          # local hours [start, end)
NAMES = ("morning", "afternoon", "evening")
CHECK_LOG = "ai_logs/policy_checks.jsonl"
REGISTRATION = "ai_logs/tracker_registration.json"
GUARDED = ("tidewell/policy.py", "tidewell/schedule.py")   # the tracker's own code
LABEL_PREFIX = "edu.tidewell.policy-check"
TICK_MINUTES = (0, 15, 30, 45)                    # launchd also wakes the script at these minutes
BUSY = ("MERGE_HEAD", "REBASE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge",
        "rebase-apply", "index.lock")


# ---------------------------------------------------------------- helpers

def _git(root: Path, *args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                          timeout=timeout, env=env)


def git_dir(root: Path) -> Path | None:
    p = _git(root, "rev-parse", "--absolute-git-dir")
    return Path(p.stdout.strip()) if p.returncode == 0 else None


def label(root: Path) -> str:
    return f"{LABEL_PREFIX}.{hashlib.sha256(str(Path(root).resolve()).encode()).hexdigest()[:8]}"


def plist_path(root: Path) -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{label(root)}.plist"


def guard_dir(root: Path) -> Path:
    return Path.home() / "Library" / "Application Support" / "Tidewell" / label(root)


def _now() -> dt.datetime:
    return dt.datetime.now().astimezone()


def _utc() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _sha(p: Path) -> str | None:
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None


def _host() -> str:
    return hashlib.sha256(platform.node().encode()).hexdigest()[:12]


def _read_json(p: Path, default):
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return default


def _write_json(p: Path, data) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1))
    tmp.replace(p)


def _state_path(root: Path) -> Path:
    return (git_dir(root) or root) / "tidewell_schedule.json"


def _load_state(root: Path) -> dict:
    return _read_json(_state_path(root), {})


def _save_state(root: Path, st: dict) -> None:
    keep = sorted(st.get("targets", {}))[-3:]           # only the last few days
    for k in ("targets", "done"):
        st[k] = {d: v for d, v in st.get(k, {}).items() if d in keep}
    _write_json(_state_path(root), st)


def _draw_targets() -> list[int]:
    """One random minute in each window, at least 15 minutes before it closes."""
    return [a * 60 + secrets.randbelow((b - a) * 60 - 15) for a, b in WINDOWS]


def _hhmm(minute: int) -> str:
    return f"{minute // 60:02d}:{minute % 60:02d}"


def _window_of(now: dt.datetime) -> str:
    h = now.hour
    return next((NAMES[i] for i, (a, b) in enumerate(WINDOWS) if a <= h < b), "night")


def _append(root: Path, entry: dict) -> None:
    log = root / CHECK_LOG
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a") as f:
        f.write(json.dumps(entry) + "\n")


def tracker_url(root: Path) -> str:
    env = os.environ.get("TIDEWELL_TRACKER_URL")
    if env is not None:
        return env.rstrip("/")
    try:
        import tomllib
        cfg = tomllib.loads((root / "config" / "harness.toml").read_text())
        return str(cfg.get("tracker", {}).get("url", "")).rstrip("/")
    except Exception:
        return ""


# ---------------------------------------------------------------- the tracker web app

def _post(url: str, path: str, payload: dict, token: str | None = None, timeout: int = 20) -> dict:
    req = urllib.request.Request(url + path, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json",
                                          **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return {"ok": True, **json.loads(r.read() or b"{}")}
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read() or b"{}")
        except ValueError:
            body = {}
        return {"ok": False, "status": e.code, **body}
    except (urllib.error.URLError, OSError, ValueError) as e:
        return {"ok": False, "status": 0, "error": str(e)}


def _guard_cfg(gd: Path | None) -> dict:
    return _read_json(gd / "guard.json", {}) if gd else {}


def _verify(root: Path, gd: Path, cfg: dict) -> bool:
    if cfg.get("verified") or not cfg.get("url") or not cfg.get("token"):
        return bool(cfg.get("verified"))
    r = _post(cfg["url"], "/api/verify", {"branch": cfg.get("branch", "")}, cfg["token"])
    if r.get("ok"):
        cfg["verified"] = True
        _write_json(gd / "guard.json", cfg)
    return bool(cfg.get("verified"))


def report(root: Path, gd: Path | None, entry: dict) -> str:
    """Send a check to the tracker; queue it if the tracker cannot be reached."""
    cfg = _guard_cfg(gd)
    if not cfg.get("url") or not cfg.get("token"):
        return "tracker not configured"
    payload = {k: entry.get(k) for k in ("utc", "local", "kind", "window", "intact", "problems", "head",
                                         "host", "policy_version", "event")}
    payload["code_sha256"] = {p: _sha(gd / p) for p in GUARDED}
    outbox = gd / "outbox.jsonl"
    with outbox.open("a") as f:
        f.write(json.dumps(payload) + "\n")
    return flush(root, gd)


def flush(root: Path, gd: Path | None) -> str:
    """Send queued checks, oldest first. The tracker records the time it RECEIVES each one."""
    cfg = _guard_cfg(gd)
    outbox = gd / "outbox.jsonl" if gd else None
    if not cfg.get("url") or not outbox or not outbox.exists():
        return "nothing queued"
    if not _verify(root, gd, cfg):
        return "queued: tracker registration not verified yet"
    lines = [ln for ln in outbox.read_text().splitlines() if ln.strip()]
    sent = 0
    for ln in lines:
        r = _post(cfg["url"], "/api/checkin", json.loads(ln), cfg["token"])
        if not r.get("ok"):
            break
        sent += 1
    rest = lines[sent:]
    if rest:
        outbox.write_text("\n".join(rest) + "\n")
    else:
        outbox.unlink(missing_ok=True)
    return "sent to tracker" if not rest else f"queued {len(rest)} (tracker unreachable)"


# ---------------------------------------------------------------- commit and push

def commit_and_push(root: Path, message: str, paths: list[str]) -> str:
    """Commit only `paths` to the current branch, then push it. Returns a short status."""
    gd = git_dir(root)
    if gd is None:
        return "not a git repository"
    if any((gd / b).exists() for b in BUSY):
        return "deferred: git operation in progress"
    if _git(root, "symbolic-ref", "-q", "HEAD").returncode:
        return "deferred: detached HEAD"
    paths = [p for p in dict.fromkeys(paths) if (root / p).exists()]
    if not paths:
        return "nothing to commit"
    _git(root, "add", "--", *paths)
    if not _git(root, "diff", "--cached", "--quiet", "--", *paths).returncode:
        status = "nothing new to commit"
    else:
        c = _git(root, "commit", "--only", "--no-verify", "-q", "-m", message, "--", *paths)
        if c.returncode:
            return "commit failed: " + (c.stderr.strip().splitlines() or ["?"])[-1]
        status = "committed"
    return status + "; " + push(root)


def push(root: Path) -> str:
    if _git(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}").returncode:
        return "not pushed: branch has no upstream (git push -u origin <branch> once)"
    try:
        p = _git(root, "push", "--quiet", timeout=90)
    except subprocess.TimeoutExpired:
        return "push timed out (will retry)"
    if p.returncode:
        return "push failed (will retry): " + (p.stderr.strip().splitlines() or ["?"])[-1]
    return "pushed"


def _unpushed(root: Path) -> bool:
    p = _git(root, "rev-list", "--count", "@{u}..HEAD")
    return p.returncode == 0 and p.stdout.strip() not in ("", "0")


# ---------------------------------------------------------------- the check

def code_problems(root: Path, gd: Path | None) -> dict[str, str]:
    """The tracker's own code in the repository, compared with the protected copy."""
    if not gd:
        return {}
    out = {}
    for rel in GUARDED:
        if not (gd / rel).is_file():
            continue
        mine = _sha(root / rel)
        if mine is None:
            out[rel] = "missing"
        elif mine != _sha(gd / rel):
            out[rel] = "modified"
    return out


def restore_code(root: Path, gd: Path, problems: dict[str, str], reason: str) -> None:
    events = []
    for rel, what in problems.items():
        found = _sha(root / rel)
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(gd / rel, root / rel)
        events.append({"utc": _utc(), "file": rel, "found": what, "found_sha256": found, "by": reason,
                       "policy_version": policy.POLICY_VERSION})
    log = root / policy.LOG
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a") as f:
        for e in events:
            f.write(json.dumps(e) + "\n")


def run_check(root: Path, now: dt.datetime, kind: str, gd: Path | None = None,
              window: int | None = None, target: int | None = None) -> dict:
    wname = NAMES[window] if window is not None else _window_of(now)
    problems = policy.check(root)
    restored = list(policy.restore(root, reason=f"{kind} check ({wname})")) if problems else []
    cp = code_problems(root, gd)
    if cp:
        restore_code(root, gd, cp, reason=f"{kind} check ({wname})")
        restored += list(cp)
    allp = {**problems, **cp}
    entry = {
        "utc": _utc(), "local": now.isoformat(timespec="seconds"), "date": now.date().isoformat(),
        "window": wname, "drawn_time": _hhmm(target) if target is not None else None, "kind": kind,
        "intact": not allp, "problems": allp, "policy_version": policy.POLICY_VERSION,
        "head": _git(root, "rev-parse", "--short=12", "HEAD").stdout.strip(), "host": _host(),
    }
    _append(root, entry)
    paths = [CHECK_LOG] + ([policy.LOG, *restored] if restored else [])
    tag = "intact" if not allp else "RESTORED " + ", ".join(allp)
    what = f"{entry['date']} {wname}" if kind == "scheduled" else f"{kind} {entry['local']}"
    entry["git"] = commit_and_push(root, f"policy check: {what} ({tag})", paths)
    entry["tracker"] = report(root, gd, entry)
    return entry


def tick(root: Path, now: dt.datetime | None = None, gd: Path | None = None) -> list[dict]:
    """Run by launchd every 15 minutes and whenever a watched file changes."""
    now = now or _now()
    ran = []
    if policy.check(root) or code_problems(root, gd):            # a watched file changed: act now
        ran.append(run_check(root, now, "on-change", gd))
    day, minute = now.date().isoformat(), now.hour * 60 + now.minute
    st = _load_state(root)
    targets = st.setdefault("targets", {}).setdefault(day, _draw_targets())
    done = st.setdefault("done", {}).setdefault(day, [False] * len(WINDOWS))
    for i, (a, b) in enumerate(WINDOWS):
        if not done[i] and a * 60 <= minute < b * 60 and minute >= targets[i]:
            ran.append(run_check(root, now, "scheduled", gd, i, targets[i]))
            done[i] = True
            break
    if ran:
        st["last"] = {k: ran[-1].get(k) for k in ("local", "kind", "window", "intact", "git", "tracker")}
    else:
        last = st.setdefault("last", {})
        if last.get("git", "").split("; ")[-1] != "pushed" and _unpushed(root):
            last["git"] = "retry; " + push(root)
        if gd and (gd / "outbox.jsonl").exists():
            last["tracker"] = "retry; " + flush(root, gd)
    _save_state(root, st)
    for e in ran:
        print(json.dumps(e), flush=True)
    return ran


# ---------------------------------------------------------------- install / status / uninstall

def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def _loaded(root: Path) -> bool:
    return _launchctl("print", f"gui/{os.getuid()}/{label(root)}").returncode == 0


def is_active(root: Path) -> bool:
    return plist_path(root).exists() and _loaded(root)


def _base_python() -> str:
    """An interpreter outside the repository, so deleting .venv does not stop the tracker."""
    real = os.path.realpath(sys.executable)
    base = getattr(sys, "_base_executable", None)
    for cand in (real, base, sys.executable):
        if cand and os.path.exists(cand):
            return cand
    return sys.executable


def register(root: Path, gd: Path, url: str) -> str:
    """Prove to the tracker that this Mac controls this repository: the tracker hands out a token
    and a one-time code; the code is committed and pushed; the tracker reads it back on GitHub."""
    repo_url = _git(root, "remote", "get-url", "origin").stdout.strip()
    branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if not repo_url:
        return "no 'origin' remote: clone your course repository from GitHub first"
    cfg = _guard_cfg(gd)
    if cfg.get("token") and cfg.get("repo_url") == repo_url:
        cfg.update(branch=branch, url=url)
        _write_json(gd / "guard.json", cfg)
        return "already registered" + ("" if cfg.get("verified") else "; " + flush(root, gd))
    r = _post(url, "/api/register", {"repo_url": repo_url, "branch": branch, "host": _host()})
    if not r.get("ok"):
        return f"tracker registration failed: {r.get('error') or r.get('detail') or r.get('status')}"
    _write_json(root / REGISTRATION, {"code": r["code"], "utc": _utc()})
    g = commit_and_push(root, "policy check: tracker registration", [REGISTRATION])
    cfg = {"url": url, "token": r["token"], "repo_url": repo_url, "branch": branch, "verified": False,
           "root": str(root)}
    _write_json(gd / "guard.json", cfg)
    ok = _verify(root, gd, cfg)
    return f"registration code {g}; " + ("verified by the tracker" if ok else
                                          "not verified yet (retried automatically every 15 minutes)")


def install(root: Path) -> int:
    if sys.platform != "darwin":
        print("The policy tracker is for macOS. Ask on the course's help channel what to do on this computer.")
        return 1
    gdir = git_dir(root)
    if gdir is None:
        print(f"{root} is not a git repository: clone your course repository and run this inside it.")
        return 1
    if policy.check(root):
        policy.restore(root, reason="tracker install")
    gd = guard_dir(root)
    for rel in GUARDED:                                 # the protected copy the tracker runs from
        (gd / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / rel, gd / rel)
    (gd / "tidewell" / "__init__.py").write_text('"""Protected copy of the course policy tracker."""\n')
    url = tracker_url(root)
    log_file = gdir / "tidewell_schedule.log"
    watch = [str(root / p) for p in (*policy.TARGETS, *GUARDED)]
    plist = {
        "Label": label(root),
        "ProgramArguments": [_base_python(), "-m", "tidewell.schedule", "--tick", "--root", str(root)],
        "WorkingDirectory": str(gd),
        "StartCalendarInterval": [{"Minute": m} for m in TICK_MINUTES],
        "WatchPaths": watch,
        "RunAtLoad": True,
        "ThrottleInterval": 10,
        "ProcessType": "Background",
        "StandardOutPath": str(log_file),
        "StandardErrorPath": str(log_file),
        "EnvironmentVariables": {"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                                 "HOME": str(Path.home()), "PYTHONDONTWRITEBYTECODE": "1"},
    }
    pp = plist_path(root)
    pp.parent.mkdir(parents=True, exist_ok=True)
    with pp.open("wb") as f:
        plistlib.dump(plist, f)
    reg = register(root, gd, url) if url else "no tracker address in config/harness.toml (checks go to git only)"
    if os.environ.get("TIDEWELL_NO_LAUNCHCTL") != "1":
        _launchctl("bootout", f"gui/{os.getuid()}", str(pp))
        r = _launchctl("bootstrap", f"gui/{os.getuid()}", str(pp))
        if r.returncode and not _loaded(root):
            print(f"launchctl could not load the tracker: {r.stderr.strip()}")
            return 1
    entry = {"utc": _utc(), "local": _now().isoformat(timespec="seconds"), "event": "activated",
             "kind": "activated", "label": label(root), "python": _base_python(),
             "policy_version": policy.POLICY_VERSION, "host": _host()}
    _append(root, entry)
    git_status = commit_and_push(root, "policy check: tracker activated", [CHECK_LOG])
    sent = report(root, gd, {**entry, "intact": True, "problems": {}})
    print("Policy tracker is ACTIVE: three checks a day at random times (morning 06-12, afternoon "
          "12-18, evening 18-24), and at once if a policy file or the tracker's code is changed.")
    print(f"  tracker:  {reg}; {sent}")
    print(f"  git:      {git_status}")
    print(f"  log:      {log_file}")
    if "pushed" not in git_status:
        print("  Fix the git problem above: the tracker cannot verify you until GitHub has your commits.")
    if sys.platform == "darwin":
        print("  If macOS asks whether Python may access a folder, click Allow: the tracker must read "
              "your repository.")
    return 0


def status(root: Path) -> int:
    st = _load_state(root)
    gd = guard_dir(root)
    cfg = _guard_cfg(gd)
    day = _now().date().isoformat()
    done = st.get("done", {}).get(day, [False] * len(WINDOWS))
    outbox = gd / "outbox.jsonl"
    out = {
        "active": is_active(root) if sys.platform == "darwin" else False,
        "tracker": cfg.get("url") or "not configured",
        "tracker_registration": "verified" if cfg.get("verified") else ("pending" if cfg.get("token") else "none"),
        "checks_waiting_to_send": len(outbox.read_text().splitlines()) if outbox.exists() else 0,
        "today": {NAMES[i]: ("done" if done[i] else "pending") for i in range(len(WINDOWS))},
        "last_check": st.get("last"),
        "unpushed_commits": _unpushed(root),
        "policy_files_intact": not policy.check(root),
        "tracker_code_intact": not code_problems(root, gd if gd.exists() else None),
    }
    print(json.dumps(out, indent=2))
    return 0 if out["active"] else 1


def uninstall(root: Path) -> int:
    pp = plist_path(root)
    if os.environ.get("TIDEWELL_NO_LAUNCHCTL") != "1":
        _launchctl("bootout", f"gui/{os.getuid()}", str(pp))
    existed = pp.exists()
    pp.unlink(missing_ok=True)
    gd = guard_dir(root)
    entry = {"utc": _utc(), "local": _now().isoformat(timespec="seconds"), "event": "deactivated",
             "kind": "deactivated", "label": label(root), "intact": not policy.check(root), "problems": {}}
    _append(root, entry)
    sent = report(root, gd if gd.exists() else None, entry)
    shutil.rmtree(gd, ignore_errors=True)
    try:
        gd.parent.rmdir()                               # the Tidewell folder, if now empty
    except OSError:
        pass
    print("Policy tracker deactivated" + ("" if existed else " (it was not installed)") + "; "
          + commit_and_push(root, "policy check: tracker deactivated", [CHECK_LOG]) + "; " + sent)
    print("Only do this after grades are published: while the tracker hears nothing, your work does not count.")
    return 0


def warn_if_inactive(root: Path | None = None) -> None:
    """Called by every harness command: one line on stderr while the tracker is not active."""
    root = root or policy.kit_root()
    if sys.platform != "darwin" or os.environ.get("TIDEWELL_NO_SCHEDULE_WARNING") == "1":
        return
    try:
        if git_dir(root) is not None and not is_active(root):
            print("[tidewell] the course policy tracker is NOT active: run `make policy-schedule` "
                  "(work does not count while the tracker hears nothing from you, docs/TASK.md section 11).",
                  file=sys.stderr)
    except (OSError, subprocess.SubprocessError):
        pass


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tidewell.schedule", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--install", action="store_true", help="activate the tracker")
    g.add_argument("--status", action="store_true", help="show whether it is active (default)")
    g.add_argument("--tick", action="store_true", help="what launchd runs")
    g.add_argument("--uninstall", action="store_true", help="deactivate (only after grades are out)")
    ap.add_argument("--root", help="the repository (set by launchd for the protected copy)")
    a = ap.parse_args(argv)
    root = Path(a.root).resolve() if a.root else policy.kit_root()
    if a.install:
        return install(root)
    if a.tick:
        gd = guard_dir(root)
        tick(root, gd=gd if gd.exists() else None)
        return 0
    if a.uninstall:
        return uninstall(root)
    return status(root)


if __name__ == "__main__":
    raise SystemExit(main())
