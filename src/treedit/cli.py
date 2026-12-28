"""
treedit - edit and annotate a directory tree in your browser.

    treedit open PATH         # open the editor (http://127.0.0.1:8765)
    treedit open PATH -r HOST # open PATH on HOST over ssh (e.g. a tailnet machine)
    treedit print PATH        # print the annotated tree (for agents, READMEs)
    treedit fb ls             # open feedback, for the agent to act on

What it does
  * Shows PATH as a tree (line/word counts, symlink targets, empty folders);
    names are coloured by document size: word count ranked among all files (folders among folders).
    The window can instead colour by recency, open feedback or annotation length, and can list
    recent files. `treedit print` on a terminal stays on document size. The header box filters
    that tree; Enter searches inside the files (the same files the tree shows).
  * Edit any text file; Ctrl/Cmd+S saves, Ctrl+W / Ctrl+Q stops the server (closing the window or
    tab). Symlinked files edit their target.
  * Plot files (png, jpg, gif, webp, bmp, tiff, avif, svg, pdf) open in a viewer.
    SVG can still be edited as source. PDF pages are rasterised through Poppler with page controls
    (the browser's viewer is only a fallback). Markdown has a preview with Mermaid and D2 diagrams.
  * The agent pane folds to a thin strip on the right edge, one segment per session, coloured by
    active, idle, ended or disconnected. Right-click a Makefile to pick one of its targets and run
    it from the Makefile's folder, in a shell already at its prompt when there is one.
  * A Roll queue at the bottom starts minimized: your new edits, drafts, annotations and feedback
    since the last roll. Expand it to tick items and roll them to a terminal. Images zoom with the
    scroll wheel and pan when dragged. A `.typ` file gets a Compile PDF button in its file bar.
  * Annotate any file or folder (including the root): your standing comments for the agent,
    which it reads but never writes. Leave feedback
    for an agent on a path, on lines of a file, or on several paths; it is open or
    done and the agent replies via `treedit fb`. Everything lives in
    PATH/.treenotes.json, or PATH/notes/.treenotes.json when a notes folder is
    present: a flat {"relative/path": "annotation"} map, or
    {"notes": {...}, "feedback": [...]} once there is feedback.
  * `treedit sync` (and the Sync button in the window): commit local edits, rebase onto the remote's
    work, and push (.treenotes.json conflicts merge structurally; other conflicts are committed
    with their markers and pushed for the remote to resolve). With an agent on the other side, the
    window is an asynchronous two-way channel: you push your edits and feedback, the bot resolves
    conflicts and pushes its answers; `treedit sync --no-commit` is its half.
  * Watches the disk: when an agent (or anything else) changes the tree, the
    view refreshes. Line ages follow the content (a later edit does not restart
    the fade of lines it left alone) and are kept for an hour, including across
    a restart. An open file reloads silently if you have no unsaved edits;
    otherwise you get a conflict banner with compare / load disk / overwrite.
  * Saves are atomic and check that the file hasn't changed since you opened it.
  * Create one or several files and folders in a go (one name per line), rename/move and delete
    them; notes follow renames. In the tree, drag a row onto a folder to move it.
    Notes whose path disappeared are listed so you can reattach or drop them.

Built on treeparse (Python 3.12+): `treedit --stub` / `-j` describe it. Binds to 127.0.0.1 by default.
"""

from __future__ import annotations

import difflib
import fnmatch
import getpass
from bisect import bisect_left, bisect_right
import hashlib
import json
import os
import re
import secrets
import select
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path, PurePosixPath
from typing import ClassVar, List, Optional
from urllib.error import URLError
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import urlopen

from treeparse import argument, cli, command, group, option

from . import __version__
from .makefile import is_makefile, parse_targets
from .queue import read as read_queue
from .queue import rolled as roll_queue
from .term import Sessions, ws_accept

DEFAULT_IGNORE = [
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    "node_modules",
    ".venv",
    ".DS_Store",
    "*.pyc",
    ".treedit-*",
    ".ruff_cache",
    "target",
]
NOTES_NAME = ".treenotes.json"
LAYOUT_NAME = ".treedit-layout.json"  # Design-mode node positions per file; hidden like other .treedit-* files
LOG_SUFFIX = ".log.jsonl"  # the change log sits next to the notes file: .treenotes.log.jsonl
JSON_OUT = False  # set by main() when a command gets --json: machine-readable output
DEFAULT_SHOW = ["notes"]  # a private notes/ repo is usually git-ignored by the project, but belongs in the tree


def notes_file(root: Path) -> Path:
    """Where ROOT keeps annotations and feedback.

    A notes/ folder is usually its own git repo, ignored by the product. The file lives there when
    that folder is present, so it is not at the product root. A file already at the root moves across
    when notes/ has none yet. When both files exist, the root one stays in use.
    """
    folder = root / "notes"
    home = folder / NOTES_NAME
    legacy = root / NOTES_NAME
    if not folder.is_dir():
        return legacy
    if legacy.is_file() and not home.exists():
        try:
            legacy.rename(home)
        except OSError:
            return legacy
        return home
    if legacy.is_file():
        return legacy
    return home


_MISSING = object()


def notes_doc(notes: dict, feedback: list) -> str:
    """The JSON text for NOTES and FEEDBACK; the one place that decides its shape."""
    clean = {k: v for k, v in sorted(notes.items()) if v.strip()}
    doc = {"notes": clean, "feedback": sorted(feedback, key=lambda f: f["id"])} if feedback else clean
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


def _notes_parts(data) -> Optional[tuple]:
    """(notes, feedback) from a flat annotation map or a wrapped document; None when it is neither."""
    if not isinstance(data, dict):
        return None
    wrapped = isinstance(data.get("notes"), dict) or isinstance(data.get("feedback"), list)
    raw = data.get("notes") if wrapped and isinstance(data.get("notes"), dict) else data
    notes = {str(k).strip("/") or ".": v for k, v in raw.items() if isinstance(v, str)}
    fb = data.get("feedback") if wrapped else []
    feedback = [f for f in fb if isinstance(f, dict) and isinstance(f.get("id"), int)] if isinstance(fb, list) else []
    return notes, feedback


def _merge_field(ours, theirs, base, prefer: str):
    """Pick one field from two sides, given the common ancestor. When both moved, PREFER wins."""
    if ours == theirs:
        return ours
    if base is _MISSING:
        return theirs if prefer == "theirs" else ours
    if ours == base:
        return theirs
    if theirs == base:
        return ours
    return theirs if prefer == "theirs" else ours


def merge_notes_text(ours: str, theirs: str, base: str) -> Optional[str]:
    """Merge two conflicting .treenotes.json texts without dropping either side's annotations or
    feedback. Annotations and feedback entries merge per key and per entry, so a reply and a new
    request made on different machines both survive. None when a text is not a notes document."""
    try:
        o = _notes_parts(json.loads(ours) if ours.strip() else {})
        t = _notes_parts(json.loads(theirs) if theirs.strip() else {})
        b = _notes_parts(json.loads(base) if base.strip() else {})
    except ValueError:
        return None
    if o is None or t is None or b is None:
        return None
    on, of = o
    tn, tf = t
    bn, bf = b
    notes = {}
    for k in set(on) | set(tn):
        if k not in on:
            notes[k] = tn[k]
        elif k not in tn:
            notes[k] = on[k]
        else:
            notes[k] = _merge_field(on[k], tn[k], bn.get(k, _MISSING), "ours")

    def one(a: dict, z: dict, common: dict) -> dict:
        newer = str(z.get("updated", "")) >= str(a.get("updated", ""))
        out = dict(a)
        for k in set(a) | set(z):
            if k == "id":
                continue
            av, zv = a.get(k, _MISSING), z.get(k, _MISSING)
            if av is _MISSING:
                out[k] = z[k]
            elif zv is _MISSING:
                out.pop(k, None)
            else:
                out[k] = _merge_field(av, zv, common.get(k, _MISSING), "theirs" if newer else "ours")
        return out

    oby = {f["id"]: f for f in of}
    tby = {f["id"]: f for f in tf}
    bby = {f["id"]: f for f in bf}
    merged, extra = {}, []
    for fid, f in oby.items():
        if fid not in tby:
            merged[fid] = f
        elif fid in bby:
            merged[fid] = one(f, tby[fid], bby[fid])
        elif f == tby[fid]:
            merged[fid] = f
        else:  # both machines made #fid first; keep both, the remote one under a fresh id
            merged[fid] = f
            extra.append(tby[fid])
    for fid, f in tby.items():
        if fid not in oby:
            merged[fid] = f
    next_id = max([*merged, *bby], default=0) + 1
    for f in extra:
        merged[next_id] = {**f, "id": next_id}
        next_id += 1
    return notes_doc(notes, list(merged.values()))


def _log_events(text: str) -> Optional[list]:
    out = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError:
            return None
        if not isinstance(event, dict) or not isinstance(event.get("seq"), int):
            return None
        out.append(event)
    return out


def merge_notes_log_text(local: str, remote: str) -> Optional[str]:
    """Merge two conflicting change logs without losing either side's events: the local log keeps
    its sequence, the remote events it does not already have are appended under fresh numbers (and
    their `undoes` pointers follow). None when a line is not a log event."""
    local_events, remote_events = _log_events(local), _log_events(remote)
    if local_events is None or remote_events is None:
        return None

    def signature(event: dict) -> str:
        return json.dumps({k: v for k, v in event.items() if k != "seq"}, sort_keys=True, ensure_ascii=False)

    known = {signature(e): e["seq"] for e in local_events}
    next_seq, remap, added = max((e["seq"] for e in local_events), default=0) + 1, {}, []
    for event in remote_events:
        sig = signature(event)
        if sig in known:
            remap[event["seq"]] = known[sig]
            continue
        remap[event["seq"]] = next_seq
        added.append({**event, "seq": next_seq})
        next_seq += 1
    for event in added:
        if event.get("undoes") in remap:
            event["undoes"] = remap[event["undoes"]]
    lines = [json.dumps(e, ensure_ascii=False) for e in (*local_events, *added)]
    return "\n".join(lines) + ("\n" if lines else "")


GIT_TIMEOUT = 120  # seconds a network operation (fetch, pull, push) may take


def git_run(cwd: Path, *args: str, timeout: int = 30) -> tuple:
    """(returncode, stdout, stderr) from git, without raising; a missing git is just a failure.
    No stdin: a credential prompt in the window would leave the button waiting on a terminal."""
    try:
        r = subprocess.run(
            ["git", "-C", str(cwd), *args],
            capture_output=True,
            timeout=timeout,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, "", str(e)
    return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def repo_top(path: Path) -> Optional[Path]:
    """The work-tree root of the repository holding PATH, or None outside git."""
    rc, out, _ = git_run(path, "rev-parse", "--show-toplevel", timeout=10)
    return Path(out.strip()) if rc == 0 and out.strip() else None


def _git_path(top: Path, name: str) -> Optional[Path]:
    rc, out, _ = git_run(top, "rev-parse", "--git-path", name, timeout=10)
    if rc != 0 or not out.strip():
        return None
    p = Path(out.strip())
    return p if p.is_absolute() else top / p


def _git_line(text: str) -> str:
    return (text.strip().splitlines() or [""])[0]


def _count(top: Path, spec: str) -> int:
    rc, out, _ = git_run(top, "rev-list", "--count", spec, timeout=30)
    return int(out.strip()) if rc == 0 and out.strip().isdigit() else 0


def _conflicts(top: Path) -> list:
    rc, out, _ = git_run(top, "diff", "--name-only", "--diff-filter=U", timeout=30)
    return [ln for ln in out.splitlines() if ln.strip()] if rc == 0 else []


def _has_conflict_markers(text: str) -> bool:
    """True when TEXT contains an ordered git conflict block (<<<<<<< ... ======= ... >>>>>>>)."""
    stage = 0
    for ln in text.splitlines():
        if ln == "<<<<<<<" or ln.startswith("<<<<<<< "):
            stage = 1
        elif stage == 1 and ln == "=======":
            stage = 2
        elif stage == 2 and (ln == ">>>>>>>" or ln.startswith(">>>>>>> ")):
            return True
    return False


def _conflict_files(top: Path) -> list:
    """Tracked files in TOP with unmerged git index stages or unresolved conflict markers."""
    found = set(_conflicts(top))
    rc, out, _ = git_run(
        top, "grep", "-I", "-l", "--all-match", "-e", "^<<<<<<<", "-e", "^=======", "-e", "^>>>>>>>", timeout=30
    )
    if rc == 0:
        for rel in out.splitlines():
            rel = rel.strip()
            if not rel or rel in found:
                continue
            try:
                if _has_conflict_markers((top / rel).read_text(encoding="utf-8", errors="replace")):
                    found.add(rel)
            except OSError:
                pass
    return sorted(found)


def _rebasing(top: Path) -> bool:
    return any((p := _git_path(top, name)) is not None and p.exists() for name in ("rebase-merge", "rebase-apply"))


def _note_sidecar(name: str) -> bool:
    """True for the files treedit can merge by itself: the notes store and its change log."""
    return name == NOTES_NAME or name.endswith(LOG_SUFFIX)


def _finish_notes_rebase(top: Path) -> int:
    """Resolve a rebase stopped on .treenotes.json or .treenotes.log.jsonl conflicts and carry it on.
    Returns how many notes/log files merged, or -1 when any other file conflicts (the caller aborts,
    so nothing is lost)."""
    merged = 0
    for _ in range(50):
        files = _conflicts(top)
        if not _rebasing(top):
            return merged if not files else -1
        if not files or any(not _note_sidecar(Path(f).name) for f in files):
            return -1
        for f in files:
            _, base, _ = git_run(top, "show", f":1:{f}", timeout=30)
            _, onto, _ = git_run(top, "show", f":2:{f}", timeout=30)
            _, local, _ = git_run(top, "show", f":3:{f}", timeout=30)
            # in a rebase, stage 3 is the work being applied
            if Path(f).name == NOTES_NAME:
                body = merge_notes_text(local, onto, base)
            else:
                body = merge_notes_log_text(local, onto)
            if body is None:
                return -1
            atomic_write(top / f, body.encode("utf-8"))
            if git_run(top, "add", "--", f, timeout=30)[0] != 0:
                return -1
            merged += 1
        rc, _, _ = git_run(top, "-c", "core.editor=true", "rebase", "--continue", timeout=GIT_TIMEOUT)
        if rc == 0:
            return merged
    return -1


def _pull_rebase(top: Path) -> tuple:
    """Pull with rebase, resolving notes conflicts. (ok, error, notes merged, other conflicts)."""
    rc, _, err = git_run(top, "pull", "--rebase", "--autostash", "--quiet", timeout=GIT_TIMEOUT)
    if rc == 0:
        return True, "", 0, []
    merged = _finish_notes_rebase(top)
    if merged >= 0:
        return True, "", merged, []
    conflicts = _conflicts(top)
    git_run(top, "rebase", "--abort", timeout=60)
    return False, _git_line(err) or "pull failed", 0, conflicts


def _resolve_notes_merge(top: Path) -> int:
    """Resolve notes/log conflicts in a merge that is in progress. Other conflicts stay for the
    caller. Returns how many files merged, or -1 when a notes file could not be parsed."""
    merged = 0
    for f in _conflicts(top):
        if not _note_sidecar(Path(f).name):
            continue
        _, base, _ = git_run(top, "show", f":1:{f}", timeout=30)
        _, ours, _ = git_run(top, "show", f":2:{f}", timeout=30)
        _, theirs, _ = git_run(top, "show", f":3:{f}", timeout=30)
        body = (
            merge_notes_text(ours, theirs, base) if Path(f).name == NOTES_NAME else merge_notes_log_text(ours, theirs)
        )
        if body is None:
            return -1
        atomic_write(top / f, body.encode("utf-8"))
        if git_run(top, "add", "--", f, timeout=30)[0] != 0:
            return -1
        merged += 1
    return merged


def _publish_conflict(top: Path, upstream: str, message: str) -> tuple:
    """Merge UPSTREAM without resolving work-file conflicts, then commit the files with their
    markers and let the remote side resolve them. This is the default when the remote is an agent.
    Returns (ok, error, conflict files, notes merged)."""
    git_run(top, "rebase", "--abort", timeout=60)  # no-ops unless one was left behind
    git_run(top, "merge", "--abort", timeout=60)
    rc, _, err = git_run(top, "merge", "--no-commit", "--no-ff", "--autostash", upstream, timeout=GIT_TIMEOUT)
    if rc not in (0, 1):
        git_run(top, "merge", "--abort", timeout=60)
        return False, _git_line(err) or "could not merge the remote", [], 0
    merged = _resolve_notes_merge(top)
    if merged < 0:
        git_run(top, "merge", "--abort", timeout=60)
        return False, "could not merge the notes file", [], 0
    conflicts = _conflicts(top)
    rc, _, err = git_run(top, "add", "-u", timeout=60)  # stages the markers; untracked files stay out
    if rc != 0:
        git_run(top, "merge", "--abort", timeout=60)
        return False, f"git add failed: {_git_line(err)}", conflicts, merged
    subject = (
        f"user: sync conflict — resolve on the remote ({', '.join(conflicts)})" if conflicts else f"{message} (merge)"
    )
    rc, _, err = git_run(top, "commit", "-q", "--no-verify", "-m", subject, timeout=60)
    if rc != 0 and (p := _git_path(top, "MERGE_HEAD")) and p.exists():
        git_run(top, "merge", "--abort", timeout=60)
        return False, f"could not record the conflict: {_git_line(err)}", conflicts, merged
    return True, "", conflicts, merged


def _integrate(top: Path, upstream: str, publish: bool, message: str) -> tuple:
    """Take the remote in. (ok, error, notes merged, conflicts, published files). With PUBLISH,
    a work-file conflict becomes a commit with markers for the remote (usually a bot) to resolve."""
    ok, err, merged, conflicts = _pull_rebase(top)
    if ok or not publish or not conflicts:
        return ok, err, merged, conflicts, []
    ok, err, published, notes = _publish_conflict(top, upstream, message)
    return ok, err, merged + notes, ([] if ok else conflicts), published


def sync_repo(path: Path, commit: bool = True, message: str = "user: treedit sync", publish: bool = True) -> dict:
    """Commit local edits, pull the remote's commits (merging notes), and push yours back.

    A local change is committed first with MESSAGE, so the work is on the remote and the history
    stays attributable. A rebase conflict that touches only .treenotes.json is merged structurally.
    Any other conflict is published by default: it is committed with its markers and pushed, so
    the remote side (usually an agent) resolves it; PUBLISH=False keeps the old abort-and-report
    behaviour. Never forces: a lost update is worse than an unsynced one. Returns a per-repository
    report for the window or `treedit sync`."""
    top = repo_top(path)
    out = {
        "name": (top or path).name,
        "repo": str(top or path),
        "branch": "",
        "upstream": "",
        "committed": 0,
        "incoming": 0,
        "pushed": 0,
        "notes": 0,
        "conflicts": [],
        "published": [],
        "error": "",
        "ok": False,
    }
    if top is None:
        out["error"] = "not a git repository"
        return out
    rc, branch, _ = git_run(top, "symbolic-ref", "--short", "-q", "HEAD", timeout=10)
    branch = branch.strip()
    if rc != 0 or not branch:
        out["error"] = "detached HEAD"
        return out
    out["branch"] = branch
    rc, raw, _ = git_run(top, "remote", timeout=10)
    remotes = raw.split()
    if not remotes:
        out["error"] = "no remote"
        return out
    busy = next(
        (
            n
            for n in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "rebase-merge", "rebase-apply")
            if (p := _git_path(top, n)) and p.exists()
        ),
        "",
    )
    if busy:
        out["error"] = f"a git {busy.replace('-', ' ').replace('_', ' ').lower()} is in progress"
        return out
    if commit:
        rc, raw, _ = git_run(top, "status", "--porcelain", timeout=30)
        dirty = [ln for ln in raw.splitlines() if ln.strip()]
        if dirty:
            rc, _, err = git_run(top, "add", "-A", timeout=60)
            if rc != 0:
                out["error"] = f"git add failed: {_git_line(err)}"
                return out
            rc, _, err = git_run(top, "commit", "-q", "-m", f"{message} ({plural(len(dirty), 'file')})", timeout=60)
            if rc != 0:
                out["error"] = f"git commit failed: {_git_line(err)}"
                return out
            out["committed"] = len(dirty)

    rc, raw, _ = git_run(top, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}", timeout=10)
    upstream = raw.strip() if rc == 0 else ""
    remote = upstream.split("/", 1)[0] if "/" in upstream else ""
    if not remote:
        remote = "origin" if "origin" in remotes else (remotes[0] if len(remotes) == 1 else "")
    if not remote:
        out["error"] = "no remote to sync with"
        return out
    rc, _, err = git_run(top, "fetch", remote, timeout=GIT_TIMEOUT)
    if rc != 0:
        out["error"] = f"fetch failed: {_git_line(err)}"
        return out
    if not upstream:
        rc, _, _ = git_run(top, "rev-parse", "-q", "--verify", f"refs/remotes/{remote}/{branch}", timeout=10)
        if rc == 0:
            git_run(top, "branch", f"--set-upstream-to={remote}/{branch}", timeout=10)
            upstream = f"{remote}/{branch}"
    out["upstream"] = upstream
    if upstream:
        out["incoming"] = _count(top, f"HEAD..{upstream}")
        if out["incoming"]:
            ok, err, merged, conflicts, published = _integrate(top, upstream, publish, message)
            out["notes"] = merged
            out["published"] = published
            if not ok:
                out["conflicts"] = conflicts
                out["error"] = f"conflict: {', '.join(conflicts)}" if conflicts else err
                return out
    pushed = _count(top, f"{upstream}..HEAD") if upstream else _count(top, "HEAD --not --remotes")
    push = ["push", "-q"] + ([] if upstream else ["-u", remote, branch])
    rc, _, err = git_run(top, *push, timeout=GIT_TIMEOUT)
    if rc != 0 and any(k in err for k in ("rejected", "fetch first", "non-fast-forward")):
        # the remote moved between our pull and our push
        ok, perr, merged, conflicts, published = _integrate(top, upstream, publish, message)
        if not ok:
            out["notes"] += merged
            out["conflicts"] = conflicts
            out["error"] = f"conflict: {', '.join(conflicts)}" if conflicts else perr
            return out
        out["notes"] += merged
        out["published"] += published
        out["incoming"] += _count(top, f"HEAD..{upstream}") if upstream else 0
        rc, _, err = git_run(top, *push, timeout=GIT_TIMEOUT)
    if rc != 0:
        out["error"] = f"push failed: {_git_line(err)}"
        return out
    out["pushed"] = pushed
    if not upstream:
        out["upstream"] = f"{remote}/{branch}"
    out["ok"] = True
    return out


def sync_info(root: Path) -> dict:
    """Branch, remotes, upstream and drift of the repository holding ROOT: what the Sync button
    can push to and pull from, and whether the tree is in sync right now. Counts use the last
    fetch, so state is what the local remote-tracking ref knows; syncing fetches first."""
    out = {
        "branch": "",
        "remotes": [],
        "upstream": "",
        "ahead": 0,
        "behind": 0,
        "dirty": 0,
        "conflicts": [],
        "state": "not-git",
    }
    top = repo_top(root)
    if top is None:
        return out
    out["state"] = "no-remote"
    rc, branch, _ = git_run(top, "symbolic-ref", "--short", "-q", "HEAD", timeout=10)
    if rc == 0:
        out["branch"] = branch.strip()
    rc, raw, _ = git_run(top, "remote", timeout=10)
    if rc == 0:
        out["remotes"] = raw.split()
    rc, raw, _ = git_run(top, "status", "--porcelain", timeout=30)
    out["dirty"] = len([ln for ln in raw.splitlines() if ln.strip()]) if rc == 0 else 0
    out["conflicts"] = _conflict_files(top)
    rc, raw, _ = git_run(top, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}", timeout=10)
    if rc == 0:
        out["upstream"] = raw.strip()
        out["ahead"] = _count(top, f"{out['upstream']}..HEAD")
        out["behind"] = _count(top, f"HEAD..{out['upstream']}")
    ahead, behind, dirty = out["ahead"], out["behind"], out["dirty"]
    if out["conflicts"]:
        out["state"] = "conflict"
    elif (ahead or dirty) and behind:
        out["state"] = "diverged"
    elif behind:
        out["state"] = "behind"
    elif ahead:
        out["state"] = "ahead"
    elif dirty:
        out["state"] = "dirty"
    elif out["upstream"]:
        out["state"] = "in-sync"
    return out


def sync_status(ws) -> dict:
    """Per repository (mount name -> status, "" for a single tree): branch, remotes, upstream and
    how far it is ahead, behind or dirty. The window's Sync indicator reads this."""
    if isinstance(ws, Mounts):
        out = {name: sync_info(w.root) for name, w in ws.mounts.items()}
        if ws.own_top:
            out["*"] = sync_info(ws.top.root)
        return out
    return {ws.root.name: sync_info(ws.root)}


MAX_TEXT = 2 * 1024 * 1024  # files above this are shown but not edited
RAW_MAX = 64 * 1024 * 1024  # a plot larger than this is listed, but not sent to the viewer
GREP_LIMIT = 200  # content-search hits returned in one go
TEXT_BATCH = 400  # files one clipboard copy may ask for
PLOT_MIME = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
    "bmp": "image/bmp",
    "tif": "image/tiff",
    "tiff": "image/tiff",
    "avif": "image/avif",
    "svg": "image/svg+xml",
    "pdf": "application/pdf",
}


class HTTPError(Exception):
    def __init__(self, status: int, msg: str, extra: dict | None = None):
        super().__init__(msg)
        self.status, self.msg, self.extra = status, msg, extra or {}


def sha1(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


def decode(data: bytes):
    if b"\0" in data[:8192]:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def plot_mime(name: str) -> str | None:
    """Content type when NAME is a plot the window can show, else None."""
    return PLOT_MIME.get(Path(name).suffix.lower().lstrip("."))


def count_lines(text: str) -> int:
    if not text:
        return 0
    return text.count("\n") + (0 if text.endswith("\n") else 1)


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".treedit-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        try:
            shutil.copymode(str(path), tmp)
        except OSError:
            pass
        os.replace(tmp, str(path))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def emit(text: str, data) -> None:
    """Print TEXT for people, or DATA as one JSON document with --json."""
    if JSON_OUT:
        print(json.dumps(data, ensure_ascii=False))
    elif text:
        print(text)


def _whoami() -> str:
    try:
        return getpass.getuser()
    except (KeyError, OSError):  # pragma: no cover - no passwd entry
        return "unknown"


def stamp() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


QUOTE_LINES = 12  # a line comment remembers (at most) this many of its lines to re-find them after edits


def locate(span: list, quote: str, text: str) -> tuple:
    """(first, last, stale): the comment's span if its quote is still there, else the nearest
    place the quote moved to, else the old span marked stale."""
    a, b = span
    have, q = text.split("\n"), quote.split("\n")
    if have[a - 1 : a - 1 + len(q)] == q:
        return a, b, False
    hits = [i + 1 for i in range(len(have) - len(q) + 1) if have[i : i + len(q)] == q]
    if not hits:
        return a, b, True
    na = min(hits, key=lambda i: abs(i - a))
    return na, na + (b - a), False


def first_line(text: str) -> str:
    return (text.strip().splitlines() or [""])[0]


def _rel_join(prefix: str, rel: str) -> str:
    rel = (rel or "").replace("\\", "/").removeprefix("./")
    if rel in ("", "."):
        return prefix
    return f"{prefix}/{rel}" if prefix else rel


def _snippet(text: str, query: str, case: bool, width: int = 200) -> str:
    """The matching line, shortened so the match stays in view."""
    text = text.replace("\t", "    ").strip()
    if len(text) <= width:
        return text
    hay = text if case else text.casefold()
    i = hay.find(query if case else query.casefold())
    if i < 0:
        return text[:width] + "…"
    start = max(0, i - 40)
    end = min(len(text), start + width)
    return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")


def fb_label(f: dict) -> str:
    """'! #3 L10-14' - how open feedback is flagged in text listings."""
    where = ""
    if f.get("lines"):
        a, b = f["lines"]
        where = f" L{a}" + (f"-{b}" if b != a else "") + (" (moved?)" if f.get("stale") else "")
    return f"! #{f['id']}{where}"


def plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


CHARS_PER_TOKEN = 4  # a rough estimate for English text and code


def skill_tokens(tree: dict) -> None:
    """In a skill tree (one holding a SKILL.md), estimate what loading costs. Files get "tok". Folders
    get "tmin" - their SKILL.md alone, no leaf loaded (a folder without one: the entry SKILL.md of each
    skill inside) - and "tmax", every text file underneath. The root gets "skills": True."""

    def has_skill(n: dict) -> bool:
        return any(
            (c["type"] == "file" and c["name"] == "SKILL.md") or (c["type"] == "dir" and has_skill(c))
            for c in n.get("children") or []
        )

    if not has_skill(tree):
        return

    def walk(n: dict, inside: bool) -> tuple:  # inside: within a skill folder
        if n["type"] != "dir":
            n["tok"] = -(-n.get("chars", 0) // CHARS_PER_TOKEN) if n.get("kind") == "text" else 0
            return 0, n["tok"]
        kids = n.get("children") or []
        entry = next((c for c in kids if c["type"] == "file" and c["name"] == "SKILL.md"), None)
        sums = [walk(c, inside or entry is not None) for c in kids]
        lo = entry["tok"] if entry else sum(a for c, (a, _) in zip(kids, sums, strict=True) if c["type"] == "dir")
        hi = sum(b for _, b in sums)
        if inside or has_skill(n):  # folders unrelated to skills keep their word count
            n["tmin"], n["tmax"] = lo, hi
        return lo, hi

    walk(tree, False)
    tree["skills"] = True


def fmt_tokens(n: int) -> str:
    return f"{n}" if n < 1000 else f"{n / 1000:.1f}k" if n < 10000 else f"{round(n / 1000)}k"


def text_batch(ws, paths) -> list:
    """Text of each path, in order, for a clipboard copy. Binary and plots come back without content.
    A missing or forbidden path is an error item, so one bad path does not drop the rest."""
    if not isinstance(paths, list) or any(not isinstance(p, str) for p in paths):
        raise HTTPError(400, "paths must be a list of strings")
    if len(paths) > TEXT_BATCH:
        raise HTTPError(400, f"at most {TEXT_BATCH} paths")
    out = []
    for rel in paths:
        try:
            f = ws.read_file(rel)
        except HTTPError as e:
            out.append({"path": rel, "error": e.msg})
            continue
        item = {"path": f["path"], "kind": f.get("kind")}
        if f.get("kind") == "text":
            item["content"] = f.get("content", "")
        out.append(item)
    return out


def word_totals(tree: dict) -> dict:
    """{path: words}, folders summing their children (as the web view's heat does)."""
    out: dict = {}

    def walk(n: dict) -> int:
        w = sum(walk(c) for c in n.get("children") or []) if n["type"] == "dir" else n.get("words") or 0
        out[n["path"]] = w
        return w

    walk(tree)
    return out


def dir_paths(tree: dict) -> set:
    out: set = set()

    def walk(n: dict) -> None:
        if n["type"] == "dir":
            out.add(n["path"])
            for c in n.get("children") or []:
                walk(c)

    walk(tree)
    return out


def rank_by_size(words: dict, dirs: set) -> dict:
    """{path: 0..1}: how big each document is in this tree - its word count ranked among all files
    (folders among all folders), ties sharing a rank; small sets stay near neutral (0.5)."""
    groups: dict = {}
    for path, w in words.items():
        if path and w:
            groups.setdefault(path in dirs, []).append(w)
    sizes = {k: sorted(v) for k, v in groups.items()}
    out = {"": 0.5}  # the root: default colour
    for path, w in words.items():
        ws = sizes.get(path in dirs)
        if not path or not w or not ws:
            continue
        rank = 1.0 if len(ws) == 1 else (bisect_left(ws, w) + bisect_right(ws, w) - 1) / 2 / (len(ws) - 1)
        out[path] = 0.5 + (rank - 0.5) * min(1.0, (len(ws) - 1) / 8)
    return out


HEAT_RAMP = ((0.3, 245), (0.7, None), (0.88, 214), (1.01, 196))  # size rank -> 256-colour (None = default)


def heat_ansi(rank, bold: bool) -> str:
    """ANSI start code: dim for the lower ranks of a level, default colour in the middle, amber then red
    at the top; dark grey for items without words (rank None)."""
    code = 240 if rank is None else next(c for lim, c in HEAT_RAMP if rank < lim)
    parts = (["1"] if bold else []) + ([f"38;5;{code}"] if code else [])
    return f"\033[{';'.join(parts)}m" if parts else "\033[0m"


DIAGRAM_MAX = 200_000  # source bytes; a diagram bigger than this is not a Markdown illustration
_diagrams: dict = {}  # sha1(source) -> svg, so re-rendering the same preview is cheap
PDF_CACHE: dict = {}  # sha1(file|mtime|size|page|dpi) -> png, so paging back is instant
PDF_CACHE_MAX = 24


def render_d2(source: str) -> dict:
    """Render D2 source to SVG with the d2 CLI. The window shows it as an <img>, so the SVG cannot
    script the treedit origin. Results are cached; a missing CLI is a readable 404, not a crash."""
    source = str(source or "")
    if not source.strip():
        raise HTTPError(400, "a diagram source is required")
    if len(source) > DIAGRAM_MAX:
        raise HTTPError(400, "the diagram source is too large")
    key = sha1(source.encode("utf-8"))
    if key in _diagrams:
        return {"svg": _diagrams[key]}
    exe = shutil.which("d2")
    if not exe:
        raise HTTPError(404, "the d2 renderer is not installed")
    with tempfile.TemporaryDirectory(prefix="treedit-d2-") as tmp:
        src, out = Path(tmp) / "diagram.d2", Path(tmp) / "diagram.svg"
        src.write_text(source, "utf-8")
        try:
            r = subprocess.run(
                [exe, "--theme", "0", "--dark-theme", "200", "--pad", "8", "--omit-version", str(src), str(out)],
                capture_output=True,
                timeout=30,
                check=False,
            )
        except subprocess.TimeoutExpired as e:
            raise HTTPError(504, "d2 took too long to render") from e
        except OSError as e:
            raise HTTPError(500, f"cannot run d2: {e}") from e
        if r.returncode != 0 or not out.is_file():
            lines = (r.stderr or r.stdout).decode("utf-8", "replace").strip().splitlines()
            raise HTTPError(422, "d2: " + (lines[-1] if lines else "could not render this diagram"))
        svg = out.read_text("utf-8", "replace")
    if len(svg) > 8_000_000:
        raise HTTPError(422, "the rendered diagram is too large")
    if len(_diagrams) >= 32:
        _diagrams.pop(next(iter(_diagrams)))
    _diagrams[key] = svg
    return {"svg": svg}


def new_report(plan: list, ev: Optional[dict], dry_run: bool) -> dict:
    """What `treedit new` and the window's New... show: entries, the printed lines and the log entry."""
    verb = "would create" if dry_run else "created"
    rows = [{"action": "exists" if a == "exists" else verb, "kind": k, "path": r} for a, k, r in plan]
    lines = [f"{x['action']:<12} {x['kind']:<4} {x['path'] + ('/' if x['kind'] == 'dir' else '')}" for x in rows]
    if ev:
        lines.append(f"logged as #{ev['seq']} (undo: treedit undo {ev['seq']})")
    return {"op": "new", "dry_run": dry_run, "entries": rows, "lines": lines, "log": ev}


def store_diff(old_notes: dict, old_fb: list, new_notes: dict, new_fb: list) -> list:
    """What changed between two states of the store, as change-log entries."""
    on = {k: v for k, v in old_notes.items() if v.strip()}
    nn = {k: v for k, v in new_notes.items() if v.strip()}
    out = [
        {"kind": "note", "key": k, "before": on.get(k), "after": nn.get(k)}
        for k in sorted(set(on) | set(nn))
        if on.get(k) != nn.get(k)
    ]
    ob, nb = {f["id"]: f for f in old_fb}, {f["id"]: f for f in new_fb}
    out += [
        {"kind": "fb", "id": i, "before": ob.get(i), "after": nb.get(i)}
        for i in sorted(set(ob) | set(nb))
        if ob.get(i) != nb.get(i)
    ]
    return out


class Workspace:
    def __init__(
        self,
        root: Path,
        notes_path: Path,
        ignore: List[str],
        follow_outside: bool,
        gitignore: bool = True,
        show: Optional[List[str]] = None,
    ):
        self.root = root.resolve()
        self.notes_path = notes_path.resolve()
        self.ignore = ignore
        self.follow_outside = follow_outside
        self.lock = threading.RLock()
        self._info_cache: dict = {}
        self.gitignore = gitignore
        self.show = [k for k in ("/".join(self.parts(x)) for x in (show or [])) if k]
        self._git = (-1.0, frozenset())
        self.changes: dict = {}  # path -> {"at": epoch, "by": "agent" | "you"}: files that changed recently
        self._seen = None  # path -> (mtime, size) at the last scan; None until the first (baseline) scan
        self._ui = {}  # path -> when the editor itself wrote it, so that change is not the agent's
        self._texts: dict = {}  # path -> last text seen (bounded), to tell which lines a change touched
        self._text_bytes = 0
        self.line_changes: dict = {}  # path -> [{"at", "by", "ranges": [[first, last, add|chg|del], ...]}]
        state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "treedit"
        digest = hashlib.sha1(str(self.root).encode()).hexdigest()[:16]
        self.drafts_path = state / f"{digest}-drafts.json"
        self.history_path = state / f"{digest}-history.jsonl"  # one JSON event per line, kept for CHANGE_TTL
        self.actor = ""  # who writes the change log; empty: $TREEDIT_WHO, else the login name
        self.last_log: Optional[dict] = None  # the change-log event of the last logged write
        self._load_history()

    # ---------- paths ----------
    def ignored(self, name: str) -> bool:
        return any(fnmatch.fnmatch(name, p) for p in self.ignore)

    def kept(self, rel: str) -> bool:
        return any(rel == k or rel.startswith(k + "/") for k in self.show)

    def git_ignored(self) -> frozenset:
        """Paths (relative to the root) that .gitignore hides, as git itself reports them, minus
        --show paths (where a nested repo's own .gitignore still applies). Cached for a second."""
        if not self.gitignore:
            return frozenset()
        at, hit = self._git
        if time.monotonic() - at < 1.0:
            return hit
        out: set = set()
        self._git_collect(self.root, "", out)
        for k in self.show:
            if (self.root / k / ".git").exists():
                self._git_collect(self.root / k, k + "/", out)
        hit = frozenset(out)
        self._git = (time.monotonic(), hit)
        return hit

    def _git_collect(self, d: Path, prefix: str, out: set) -> None:
        try:
            r = subprocess.run(
                ["git", "-C", str(d), "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory"],
                capture_output=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return
        if r.returncode != 0:  # not a git work tree, or no git
            return
        for raw in r.stdout.split(b"\0"):
            rel = prefix + os.fsdecode(raw).rstrip("/")
            if raw and not (prefix == "" and self.kept(rel)):
                out.add(rel)

    def inside(self, p: Path) -> bool:
        try:
            p.relative_to(self.root)
            return True
        except ValueError:
            return False

    @staticmethod
    def parts(rel: str) -> list[str]:
        parts = [p for p in (rel or "").replace("\\", "/").split("/") if p not in ("", ".")]
        if any(p == ".." for p in parts):
            raise HTTPError(400, "paths may not contain '..'")
        return parts

    def norm(self, rel: str) -> str:
        return "/".join(self.parts(rel))

    def node_path(self, rel: str) -> Path:
        """The directory entry itself (a symlink is not followed)."""
        parts = self.parts(rel)
        p = self.root.joinpath(*parts)
        if parts and not self.inside(p.parent.resolve()):
            raise HTTPError(403, "path is outside the root")
        return p

    def target_path(self, rel: str) -> Path:
        """Where content is read/written (symlinks followed)."""
        t = self.node_path(rel).resolve()
        if not self.follow_outside and not self.inside(t):
            raise HTTPError(403, "symlink points outside the root (start with --follow-outside to allow)")
        return t

    # ---------- scanning ----------
    TEXT_KEEP, TEXT_BUDGET = 512 * 1024, 64 * 1024 * 1024  # per file / in total, for line-change tracking

    def _by(self, rel: str) -> str:
        now = time.time()
        return (
            "you"
            if any((rel == k or rel.startswith(k + "/")) and now - t < 15 for k, t in self._ui.items())
            else "agent"
        )

    def _remember_text(self, rel: str, text: str, at: float) -> None:
        old = self._texts.get(rel)
        if old is not None and old != text:
            self._line_change(rel, old, text, at)
        self._text_bytes -= len(old) if old is not None else 0
        if len(text) <= self.TEXT_KEEP and self._text_bytes + len(text) <= self.TEXT_BUDGET:
            self._texts[rel] = text
            self._text_bytes += len(text)
        else:
            self._texts.pop(rel, None)

    def _line_change(self, rel: str, old: str, new: str, at: float) -> None:
        """Record the lines (numbered in the new text) that a change added, changed or deleted, and
        carry earlier records through this change so they keep pointing at the same lines."""
        ops = difflib.SequenceMatcher(None, old.split("\n"), new.split("\n"), autojunk=False).get_opcodes()
        n_new = new.count("\n") + 1
        ranges = []
        for tag, _i1, _i2, j1, j2 in ops:
            if tag in ("replace", "insert"):
                ranges.append([j1 + 1, j2, "chg" if tag == "replace" else "add"])
            elif tag == "delete":
                k = min(j1 + 1, n_new)
                ranges.append([k, k, "del"])
        if not ranges:
            return

        def remap(line: int):  # old 1-based line -> new 1-based line, or None when it is gone
            i = line - 1
            for tag, i1, i2, j1, _j2 in ops:
                if i1 <= i < i2:
                    return j1 + (i - i1) + 1 if tag == "equal" else None
            return None

        events = []
        for ev in self.line_changes.get(rel, []):
            kept = []
            for a, b, kind in ev["ranges"]:
                moved = [m for m in (remap(x) for x in range(a, b + 1)) if m]
                if moved:
                    kept.append([min(moved), max(moved), kind])
            if kept:
                events.append({**ev, "ranges": kept})
        by = self._by(rel)
        events.append({"at": at, "by": by, "ranges": ranges})
        self.line_changes[rel] = [e for e in events if time.time() - e["at"] < self.CHANGE_TTL][-20:]
        self._append_history(rel, at, by, ranges)

    def text_info(self, path: Path, st, rel: str = "") -> dict:
        key = (str(path), st.st_mtime_ns, st.st_size)
        hit = self._info_cache.get(key)
        if hit is not None:
            return hit
        mime = plot_mime(rel or path.name)
        if mime:
            info = {"kind": "plot", "mime": mime}  # shown in the viewer; the bytes stay on disk
        elif st.st_size > MAX_TEXT:
            info = {"kind": "large"}
        else:
            try:
                text = decode(path.read_bytes())
            except OSError:
                text = None
            if text is None:
                info = {"kind": "binary"}
            else:
                info = {"kind": "text", "lines": count_lines(text), "words": len(text.split()), "chars": len(text)}
                if rel:
                    with self.lock:
                        self._remember_text(rel, text.replace("\r\n", "\n"), min(time.time(), st.st_mtime))
        if len(self._info_cache) > 20000:
            self._info_cache.clear()
        self._info_cache[key] = info
        return info

    def scan(self) -> dict:
        hidden = self.git_ignored()

        def walk(d: Path, rel: str) -> list:
            out = []
            try:
                entries = list(os.scandir(d))
            except OSError:
                return out
            for e in entries:
                if self.ignored(e.name):
                    continue
                r = f"{rel}/{e.name}" if rel else e.name
                if r in hidden:
                    continue
                p = Path(e.path)
                if p == self.notes_path:
                    continue
                node: dict = {"name": e.name, "path": r}
                is_link = e.is_symlink()
                if is_link:
                    try:
                        node["link"] = os.readlink(e.path)
                    except OSError:
                        node["link"] = "?"
                try:
                    st = os.stat(e.path)
                except OSError:
                    node["type"] = "broken"
                    out.append(node)
                    continue
                if stat.S_ISDIR(st.st_mode):
                    node["type"] = "dir"
                    if is_link:
                        node["linked"] = True
                        node["children"] = []
                    else:
                        node["children"] = walk(p, r)
                else:
                    node["type"] = "file"
                    node["size"] = st.st_size
                    node["mtime"] = st.st_mtime
                    target = p.resolve()
                    if is_link and not self.follow_outside and not self.inside(target):
                        node["kind"] = "outside"
                    else:
                        node.update(self.text_info(target, st, r))
                out.append(node)
            out.sort(key=lambda n: (n["type"] != "dir", n["name"].lower()))
            return out

        tree = {"name": self.root.name, "path": "", "type": "dir", "children": walk(self.root, "")}
        skill_tokens(tree)
        self._track(tree)
        return tree

    CHANGE_TTL = 3600.0  # seconds a change is remembered (the page fades it out sooner)
    HISTORY_CAP = 256 * 1024  # rewrite the log once it passes this many bytes
    HISTORY_KEEP = 2000

    def _parse_history(self, line: str):
        try:
            rec = json.loads(line)
        except ValueError:
            return None
        if not isinstance(rec, dict):
            return None
        path, at = rec.get("path"), rec.get("at")
        if not isinstance(path, str) or not path or ".." in path.split("/") or isinstance(at, bool):
            return None
        if not isinstance(at, (int, float)):
            return None
        by = rec.get("by") if rec.get("by") in ("you", "agent") else "agent"
        ranges = []
        for item in rec.get("ranges") or []:
            if (
                isinstance(item, (list, tuple))
                and len(item) == 3
                and isinstance(item[0], int)
                and not isinstance(item[0], bool)
                and isinstance(item[1], int)
                and not isinstance(item[1], bool)
                and item[2] in ("add", "chg", "del")
            ):
                ranges.append([item[0], item[1], item[2]])
        return {"path": path, "at": float(at), "by": by, "ranges": ranges}

    def _load_history(self) -> None:
        """Bring the last hour of edits back after a restart. Line numbers are as of each edit."""
        now = time.time()
        try:
            lines = self.history_path.read_text("utf-8").splitlines()
        except OSError:
            return
        kept = [rec for line in lines if (rec := self._parse_history(line)) and now - rec["at"] < self.CHANGE_TTL]
        for rec in kept[-self.HISTORY_KEEP :]:
            if rec["ranges"]:
                self.line_changes.setdefault(rec["path"], []).append(
                    {"at": rec["at"], "by": rec["by"], "ranges": rec["ranges"]}
                )
            prev = self.changes.get(rec["path"])
            if prev is None or rec["at"] >= prev["at"]:
                self.changes[rec["path"]] = {"at": rec["at"], "by": rec["by"]}
        for path, evs in list(self.line_changes.items()):
            fresh = [e for e in evs if now - e["at"] < self.CHANGE_TTL]
            self.line_changes[path] = fresh[-20:] if fresh else []
            if not fresh:
                del self.line_changes[path]
            else:
                newest = max(fresh, key=lambda e: e["at"])
                self.changes[path] = {"at": newest["at"], "by": newest["by"]}

    def _append_history(self, rel: str, at: float, by: str, ranges: list) -> None:
        rec = {"path": rel, "at": at, "by": by, "ranges": ranges}
        try:
            self.history_path.parent.mkdir(parents=True, exist_ok=True)
            with self.history_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            if self.history_path.stat().st_size > self.HISTORY_CAP:
                self._compact_history()
        except OSError:
            return

    def _compact_history(self) -> None:
        now = time.time()
        try:
            lines = self.history_path.read_text("utf-8").splitlines()
        except OSError:
            return
        kept = [rec for line in lines if (rec := self._parse_history(line)) and now - rec["at"] < self.CHANGE_TTL]
        data = "".join(json.dumps(rec, ensure_ascii=False) + "\n" for rec in kept[-self.HISTORY_KEEP :]).encode()
        try:
            atomic_write(self.history_path, data)
        except OSError:
            return

    def history(self) -> list:
        """Edits still in memory: line events, plus file-level marks for plots and other non-text."""
        out = []
        for path, evs in self.line_changes.items():
            for ev in evs:
                out.append({"path": path, "at": ev["at"], "by": ev["by"], "ranges": ev["ranges"]})
        for path, c in self.changes.items():
            if path not in self.line_changes:
                out.append({"path": path, "at": c["at"], "by": c["by"], "ranges": []})
        out.sort(key=lambda e: e["at"])
        return out

    def _track(self, tree: dict) -> None:
        """Compare file mtimes/sizes with the previous scan and remember what changed, and who did it:
        writes made through the editor are "you", anything else (the agent, another editor) "agent".
        A text file's age is its newest surviving line event, so a later edit does not restart the
        fade of lines it left alone. Plots and other files with no line text keep the mtime."""
        now, cur = time.time(), {}

        def walk(n: dict) -> None:
            for c in n.get("children") or []:
                if c["type"] == "file":
                    cur[c["path"]] = (c.get("mtime"), c.get("size"))
                walk(c)

        walk(tree)
        with self.lock:
            if self._seen is not None:
                self._ui = {k: t for k, t in self._ui.items() if now - t < 15}
                for path, sig in cur.items():
                    if self._seen.get(path) == sig:
                        continue
                    events = self.line_changes.get(path)
                    if events:
                        newest = max(events, key=lambda e: e["at"])
                        self.changes[path] = {"at": newest["at"], "by": newest["by"]}
                    else:
                        by = "you" if self._by(path) == "you" else "agent"
                        at = min(now, sig[0] or now)  # when it happened, even if nobody was looking
                        self.changes[path] = {"at": at, "by": by}
                        self._append_history(path, at, by, [])
            self._seen = cur
            self.changes = {k: v for k, v in self.changes.items() if k in cur and now - v["at"] < self.CHANGE_TTL}
            self.line_changes = {
                k: fresh
                for k, v in self.line_changes.items()
                if k in cur and (fresh := [e for e in v if now - e["at"] < self.CHANGE_TTL])
            }
            for k in [k for k in self._texts if k not in cur]:  # gone (or renamed): forget its text
                self._text_bytes -= len(self._texts.pop(k))

    def mark_ui(self, rel: str) -> None:
        with self.lock:
            self._ui[self.norm(rel)] = time.time()

    # ---------- Design-mode node positions: view state, kept out of the Markdown ----------
    @property
    def layout_path(self) -> Path:
        return self.root / LAYOUT_NAME

    def read_layout(self, rel: str) -> dict:
        try:
            data = json.loads(self.layout_path.read_text("utf-8"))
        except (OSError, ValueError):
            return {}
        nodes = data.get("files", {}).get(self.norm(rel), {}) if isinstance(data, dict) else {}
        return nodes if isinstance(nodes, dict) else {}

    def read_folded(self, rel: str) -> list:
        """The folded mind maps and branches of one design file: node ids and "id › item › item" keys."""
        try:
            data = json.loads(self.layout_path.read_text("utf-8"))
        except (OSError, ValueError):
            return []
        keys = (
            data.get("folded", {}).get(self.norm(rel), [])
            if isinstance(data, dict) and isinstance(data.get("folded"), dict)
            else []
        )
        return [k for k in keys if isinstance(k, str)] if isinstance(keys, list) else []

    def write_layout(self, rel: str, nodes, folded=None) -> None:
        rel = self.norm(rel)
        if not rel:
            raise HTTPError(400, "a path is required")
        if not isinstance(nodes, dict):
            raise HTTPError(400, "nodes must be an object")
        clean = {}
        for k, v in nodes.items():
            if not (isinstance(k, str) and isinstance(v, list) and len(v) == 2):
                raise HTTPError(400, "a position is [x, y]")
            try:
                clean[k] = [round(float(v[0])), round(float(v[1]))]
            except (TypeError, ValueError) as e:
                raise HTTPError(400, "a position is [x, y]") from e
        if folded is not None and not (isinstance(folded, list) and all(isinstance(k, str) for k in folded)):
            raise HTTPError(400, "folded is a list of strings")
        with self.lock:
            try:
                data = json.loads(self.layout_path.read_text("utf-8"))
            except (OSError, ValueError):
                data = {}
            files = data.get("files") if isinstance(data, dict) and isinstance(data.get("files"), dict) else {}
            folds = data.get("folded") if isinstance(data, dict) and isinstance(data.get("folded"), dict) else {}
            if clean:
                files[rel] = clean
            else:
                files.pop(rel, None)
            if folded is not None:
                if folded:
                    folds[rel] = sorted(set(folded))
                else:
                    folds.pop(rel, None)
            if files or folds:
                # one line per file, so moving nodes in one design file is a one-line diff of this sidecar
                def rows(m):
                    return ",\n".join(
                        f"  {json.dumps(k, ensure_ascii=False)}: {json.dumps(m[k], sort_keys=True, ensure_ascii=False, separators=(',', ':'))}"
                        for k in sorted(m)
                    )

                text = f'{{"version": 1, "files": {{\n{rows(files)}\n}}'
                if folds:
                    text += f', "folded": {{\n{rows(folds)}\n}}'
                atomic_write(self.layout_path, (text + "}\n").encode())
            else:
                try:
                    self.layout_path.unlink()
                except OSError:
                    pass

    # ---------- drafts: unsaved edits, kept as diffs outside the project ----------
    def read_drafts(self) -> dict:
        try:
            data = json.loads(self.drafts_path.read_text("utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def set_draft(self, rel: str, draft) -> None:
        rel = self.norm(rel)
        if not rel:
            raise HTTPError(400, "a path is required")
        with self.lock:
            drafts = self.read_drafts()
            if draft:
                drafts[rel] = {**draft, "at": time.time()}
            elif rel in drafts:
                del drafts[rel]
            else:
                return
            if drafts:
                atomic_write(
                    self.drafts_path, (json.dumps(drafts, indent=1, ensure_ascii=False) + "\n").encode("utf-8")
                )
            else:
                try:
                    self.drafts_path.unlink()
                except OSError:
                    pass

    def version(self) -> str:
        """Cheap fingerprint of the tree (names, sizes, mtimes) plus the notes file."""
        h = hashlib.sha1()
        hidden = self.git_ignored()

        def walk(d: str, rel: str):
            try:
                entries = sorted(os.scandir(d), key=lambda e: e.name)
            except OSError:
                return
            for e in entries:
                if self.ignored(e.name) or f"{rel}/{e.name}"[1:] in hidden:
                    continue
                try:
                    st = e.stat(follow_symlinks=True)
                    sig = f"{st.st_mtime_ns}|{st.st_size}"
                except OSError:
                    sig = "broken"
                h.update(f"{rel}/{e.name}|{sig}|{e.is_symlink()}\n".encode("utf-8", "surrogateescape"))
                if e.is_dir(follow_symlinks=False):
                    walk(e.path, f"{rel}/{e.name}")

        walk(str(self.root), "")
        try:
            st = self.notes_path.stat()
            h.update(f"notes|{st.st_mtime_ns}|{st.st_size}".encode())
        except OSError:
            pass
        return h.hexdigest()[:16]

    # ---------- notes & feedback ----------
    # The store is a flat {"path": "annotation"} map, or {"notes": {...}, "feedback": [...]} once
    # feedback exists. Feedback entries: {"id", "paths", "text", "status": open|done, "reply",
    # "created", "updated"} plus "lines": [first, last] and "quote" for line comments on one file.
    def _load(self) -> dict:
        try:
            data = json.loads(self.notes_path.read_text("utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            raise HTTPError(500, f"cannot read {self.notes_path.name}: {e}") from e
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _wrapped(data: dict) -> bool:
        return isinstance(data.get("notes"), dict) or isinstance(data.get("feedback"), list)

    def read_notes(self) -> dict:
        data = self._load()
        if self._wrapped(data):
            data = data.get("notes") or {}
        return {str(k).strip("/") or ".": v for k, v in data.items() if isinstance(v, str)}

    def read_feedback(self) -> list:
        data = self._load()
        fb = data.get("feedback") if self._wrapped(data) else None
        return [f for f in fb if isinstance(f, dict) and isinstance(f.get("id"), int)] if isinstance(fb, list) else []

    def _save(self, notes: dict, feedback: list, op: str = "", **extra) -> Optional[dict]:
        """Write the store; with OP, append what changed (before and after) to the change log."""
        clean = {k: v for k, v in sorted(notes.items()) if v.strip()}
        if not clean and not feedback and not self.notes_path.exists():
            return None
        before = (self.read_notes(), self.read_feedback()) if op else None
        atomic_write(self.notes_path, notes_doc(clean, feedback).encode("utf-8"))
        if not op:
            return None
        changes = store_diff(*before, clean, feedback)
        return self.log(op, changes, **extra) if changes else None

    # ---------- change log: append-only, one JSON event per line next to the notes file ----------
    # {"seq", "at", "who", "op", "changes": [...]} with changes {"kind": "note", "key", "before", "after"},
    # {"kind": "fb", "id", "before", "after"} (whole items, None when absent) or {"kind": "path", "path",
    # "type": file|dir, "before", "after"} for `treedit new`. An undo is an event with "undoes": seq.
    @property
    def log_path(self) -> Path:
        return self.notes_path.with_name(self.notes_path.stem + LOG_SUFFIX)

    def who(self) -> str:
        return self.actor or os.environ.get("TREEDIT_WHO") or _whoami()

    def read_log(self) -> list:
        try:
            lines = self.log_path.read_text("utf-8").splitlines()
        except OSError:
            return []
        out = []
        for ln in lines:
            try:
                e = json.loads(ln)
            except ValueError:
                continue
            if isinstance(e, dict) and isinstance(e.get("seq"), int):
                out.append(e)
        return out

    def log(self, op: str, changes: list, **extra) -> dict:
        with self.lock:
            seq = max((e["seq"] for e in self.read_log()), default=0) + 1
            e = {"seq": seq, "at": stamp(), "who": self.who(), "op": op, **extra, "changes": changes}
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
            self.last_log = e
            return e

    def undo(self, seq: Optional[int] = None) -> dict:
        """Revert one logged event (the latest one not yet undone, or SEQ), if what it wrote is still
        there unchanged; otherwise a 409 and nothing is touched. Logged as an 'undo' event."""
        with self.lock:
            events = self.read_log()
            undone = {e.get("undoes") for e in events}
            todo = [e for e in events if e.get("op") != "undo" and e["seq"] not in undone]
            if seq is None:
                if not todo:
                    raise HTTPError(404, "nothing to undo")
                ev = todo[-1]
            else:
                ev = next((e for e in events if e["seq"] == seq), None)
                if ev is None:
                    raise HTTPError(404, f"no log entry #{seq}")
                if ev.get("op") == "undo":
                    raise HTTPError(400, f"#{seq} is an undo itself")
                if seq in undone:
                    raise HTTPError(409, f"#{seq} is already undone")
            paths = [c for c in ev["changes"] if c.get("kind") == "path"]
            if paths:
                return self._undo_paths(ev, paths)
            notes, feedback = self.read_notes(), self.read_feedback()
            byid = {f["id"]: f for f in feedback}
            for c in ev["changes"]:
                now = notes.get(c["key"]) if c["kind"] == "note" else byid.get(c["id"])
                if now != c["after"]:
                    what = f"annotation on {c['key']}" if c["kind"] == "note" else f"feedback #{c['id']}"
                    raise HTTPError(409, f"cannot undo #{ev['seq']}: {what} changed since")
            for c in ev["changes"]:
                if c["kind"] == "note":
                    if c["before"] is None:
                        notes.pop(c["key"], None)
                    else:
                        notes[c["key"]] = c["before"]
                elif c["before"] is None:
                    byid.pop(c["id"], None)
                else:
                    byid[c["id"]] = c["before"]
            e = self._save(notes, list(byid.values()), "undo", undoes=ev["seq"])
            return e or self.log("undo", [], undoes=ev["seq"])

    def _undo_paths(self, ev: dict, paths: list) -> dict:
        """Remove what `treedit new` created: files only while still empty, folders only while they
        hold nothing but what this undo removes. All or nothing."""
        gone: set = set()
        for c in reversed(paths):
            rel, p = c["path"], self.node_path(c["path"])
            if not os.path.lexists(p):
                gone.add(rel)
                continue
            if c["type"] == "file":
                if p.is_symlink() or not p.is_file() or p.stat().st_size:
                    raise HTTPError(409, f"cannot undo #{ev['seq']}: {rel} changed since it was created")
            elif p.is_symlink() or not p.is_dir() or any(f"{rel}/{n}" not in gone for n in os.listdir(p)):
                raise HTTPError(409, f"cannot undo #{ev['seq']}: {rel}/ is no longer empty")
            gone.add(rel)
        done = []
        for c in reversed(paths):
            p = self.node_path(c["path"])
            if not os.path.lexists(p):
                continue
            self.mark_ui(c["path"])
            p.rmdir() if c["type"] == "dir" else p.unlink()
            done.append({**c, "before": c["type"], "after": None})
        return self.log("undo", done, undoes=ev["seq"])

    def restore_feedback(self, fid: int) -> dict:
        """Bring back feedback FID as it was when it was deleted (the log keeps it)."""
        with self.lock:
            feedback = self.read_feedback()
            if any(f["id"] == fid for f in feedback):
                raise HTTPError(409, f"feedback #{fid} exists")
            for e in reversed(self.read_log()):
                c = next((c for c in e["changes"] if c.get("kind") == "fb" and c.get("id") == fid), None)
                if c and c["before"] is not None and c["after"] is None:
                    feedback.append(c["before"])
                    self._save(self.read_notes(), feedback, "fb restore")
                    return c["before"]
            raise HTTPError(404, f"no deleted feedback #{fid} in the log")

    # ---------- creating paths at depth (the CLI `new` and the window's New... share this) ----------
    @staticmethod
    def new_kind(raw: str) -> str:
        """Whether PATH asks for a file or a folder: a last name with a dot (`.md`, `.xx`, `.gitignore`)
        is a file, a last name without one (`pkg`, `a/b`) is a folder. A trailing slash always asks
        for a folder, which is how a dotted folder (`v1.0/`) is created."""
        if str(raw).strip().endswith(("/", os.sep)):
            return "dir"
        name = str(raw).strip().replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
        return "file" if name not in ("", ".", "..") and "." in name else "dir"

    def plan_new(self, paths: list, exist_ok: bool = False) -> list:
        """[(action, kind, rel)] for creating PATHS and every missing parent, in order; action is
        'create' or 'exists'. A path with an extension creates a file, one without a folder (see
        `new_kind`). Checks everything first; raises HTTPError on any conflict."""
        plan: list = []
        seen: set = set()
        if not paths:
            raise HTTPError(400, "a path is required")
        for raw in paths:
            rel = self.norm(raw)
            if not rel:
                raise HTTPError(400, "a path is required")
            want = self.new_kind(raw)
            parts = rel.split("/")
            for i in range(1, len(parts) + 1):
                sub = "/".join(parts[:i])
                last = i == len(parts)
                kind = want if last else "dir"
                if (kind, sub) in seen:
                    continue
                p = self.node_path(sub)
                if os.path.lexists(p):
                    isd = p.is_dir()
                    if not last and not isd:
                        raise HTTPError(409, f"{sub} is a file, not a folder")
                    if last:
                        if isd != (kind == "dir"):
                            raise HTTPError(409, f"{sub} exists as a {'folder' if isd else 'file'}")
                        if not exist_ok:
                            raise HTTPError(409, f"{sub} already exists (--exist-ok to accept)")
                        plan.append(("exists", kind, sub))
                        seen.add((kind, sub))
                    continue
                if (("file" if kind == "dir" else "dir"), sub) in seen:
                    raise HTTPError(400, f"{sub} is asked for as both a file and a folder")
                plan.append(("create", kind, sub))
                seen.add((kind, sub))
        return plan

    def create_paths(self, paths: list, exist_ok: bool = False, dry_run: bool = False):
        """Plan, then (unless DRY_RUN) create and log. Returns (plan, log event or None)."""
        with self.lock:
            plan = self.plan_new(paths, exist_ok)
            if dry_run:
                return plan, None
            made = []
            for action, kind, rel in plan:
                if action != "create":
                    continue
                p = self.node_path(rel)
                self.mark_ui(rel)
                if kind == "dir":
                    p.mkdir()
                else:
                    with open(p, "x", encoding="utf-8"):
                        pass
                made.append({"kind": "path", "path": rel, "type": kind, "before": None, "after": kind})
            return plan, (self.log("new", made) if made else None)

    def write_notes(self, notes: dict) -> None:
        with self.lock:
            self._save(notes, self.read_feedback())

    def set_note(self, rel: str, text: str) -> None:
        key = self.norm(rel) or "."
        with self.lock:
            notes = self.read_notes()
            if text.strip():
                notes[key] = text.rstrip()
            else:
                notes.pop(key, None)
            self._save(notes, self.read_feedback(), "annotation set" if text.strip() else "annotation rm")

    def move_notes(self, src: str, dst: str, strict: bool = False) -> None:
        src, dst = self.norm(src) or ".", self.norm(dst) or "."

        def under(k: str) -> bool:
            return k == src or (src != "." and k.startswith(src + "/"))

        with self.lock:
            notes, feedback, moved, changed = self.read_notes(), self.read_feedback(), {}, False
            for k, v in notes.items():
                if under(k):
                    nk = dst + k[len(src) :]
                    moved[nk] = (moved[nk] + "\n\n" + v) if nk in moved else v
                    changed = True
            for k in list(notes):
                if under(k):
                    del notes[k]
            for k, v in moved.items():
                notes[k] = (notes[k] + "\n\n" + v) if k in notes else v
            for f in feedback:
                new = sorted({dst + k[len(src) :] if under(k) else k for k in f.get("paths", [])})
                if new != f.get("paths"):
                    f["paths"], changed = new, True
            if changed:
                self._save(notes, feedback, "annotation mv")
            elif strict:
                raise HTTPError(404, f"no annotations or feedback on {src}")

    def drop_notes(self, rel: str) -> None:
        """Remove annotations under REL. Feedback is kept: it may have asked for the deletion."""
        key = self.norm(rel)
        with self.lock:
            notes = self.read_notes()
            keep = {k: v for k, v in notes.items() if not (k == key or k.startswith(key + "/"))}
            if len(keep) != len(notes):
                self._save(keep, self.read_feedback(), "annotation drop")

    def add_feedback(self, paths: list, text: str, lines=None, quote: str = "") -> dict:
        keys = sorted({self.norm(p) or "." for p in paths})
        if not keys:
            raise HTTPError(400, "feedback needs at least one path")
        if not text.strip():
            raise HTTPError(400, "feedback text is empty")
        now = stamp()
        with self.lock:
            feedback = self.read_feedback()
            e = {
                "id": max([f["id"] for f in feedback] + self._logged_ids(), default=0) + 1,
                "paths": keys,
                "text": text.rstrip(),
                "status": "open",
                "reply": "",
                "created": now,
                "updated": now,
            }
            if lines:
                if len(keys) != 1:
                    raise HTTPError(400, "line comments attach to exactly one file")
                a, b = sorted(int(x) for x in lines)
                e.update(lines=[max(1, a), max(1, b)], quote=quote)
            feedback.append(e)
            self._save(self.read_notes(), feedback, "fb add")
            return e

    def _logged_ids(self) -> list:
        """Feedback ids the log has seen, so a deleted id is not handed out again (it can be restored)."""
        return [c["id"] for e in self.read_log() for c in e["changes"] if c.get("kind") == "fb"]

    def update_feedback(self, fid: int, op: str = "fb update", **changes) -> dict:
        with self.lock:
            feedback = self.read_feedback()
            e = next((f for f in feedback if f["id"] == fid), None)
            if e is None:
                raise HTTPError(404, f"no feedback #{fid}")
            for k, v in changes.items():
                if v is None:
                    continue
                if k == "status" and v not in ("open", "done"):
                    raise HTTPError(400, "status must be open or done")
                if k in ("text", "reply", "status"):
                    e[k] = str(v).rstrip()
            e["updated"] = stamp()
            self._save(self.read_notes(), feedback, op)
            return e

    def delete_feedback(self, fid: int) -> None:
        with self.lock:
            feedback = self.read_feedback()
            keep = [f for f in feedback if f["id"] != fid]
            if len(keep) == len(feedback):
                raise HTTPError(404, f"no feedback #{fid}")
            self._save(self.read_notes(), keep, "fb rm")

    def refresh_anchors(self) -> list:
        """Follow line comments to where their quoted lines moved; persist only real changes."""
        with self.lock:
            feedback, changed = self.read_feedback(), False
            for f in feedback:
                if not f.get("lines") or not f.get("quote"):
                    continue
                try:
                    text = decode(self.target_path(f["paths"][0]).read_bytes())
                except (OSError, HTTPError):
                    text = None
                a, b, stale = locate(f["lines"], f["quote"], text) if text is not None else (*f["lines"], True)
                if [a, b] != f["lines"] or stale != bool(f.get("stale")):
                    f["lines"] = [a, b]
                    if stale:
                        f["stale"] = True
                    else:
                        f.pop("stale", None)
                    changed = True
            if changed:
                self._save(self.read_notes(), feedback)
            return feedback

    @staticmethod
    def _row_note(key: str, notes: dict, single: dict):
        parts = [notes[key]] if key in notes else []
        parts += [f"{fb_label(f)} {first_line(f['text'])}" for f in single.get(key, [])]
        return "\n".join(parts) or None

    # ---------- files ----------
    def read_file(self, rel: str) -> dict:
        rel = self.norm(rel)
        t = self.target_path(rel)
        if not t.exists():
            raise HTTPError(404, "file not found")
        if not t.is_file():
            raise HTTPError(400, "not a file")
        mime = plot_mime(rel)
        if mime:
            h, size = hashlib.sha1(), 0
            with t.open("rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    size += len(chunk)
                    h.update(chunk)
            out = {"path": rel, "hash": h.hexdigest(), "size": size, "kind": "plot", "mime": mime}
            if mime == "image/svg+xml" and size <= MAX_TEXT:  # source stays editable
                data = t.read_bytes()
                text = decode(data)
                if text is not None:
                    out["content"] = text.replace("\r\n", "\n")
                    out["crlf"] = b"\r\n" in data
            return out
        data = t.read_bytes()
        out = {"path": rel, "hash": sha1(data), "size": len(data)}
        if len(data) > MAX_TEXT:
            out["kind"] = "large"
            return out
        text = decode(data)
        if text is None:
            out["kind"] = "binary"
            return out
        out.update(kind="text", content=text.replace("\r\n", "\n"), crlf="\r\n" in text)
        return out

    def raw_file(self, rel: str) -> tuple[bytes, str]:
        """Bytes and content type of a plot, for the viewer. Anything else is refused."""
        rel = self.norm(rel)
        mime = plot_mime(rel)
        if not mime:
            raise HTTPError(415, "not a plot")
        t = self.target_path(rel)
        if not t.exists():
            raise HTTPError(404, "file not found")
        if not t.is_file():
            raise HTTPError(400, "not a file")
        data = t.read_bytes()
        if len(data) > RAW_MAX:
            raise HTTPError(413, "plot is too large to show")
        return data, mime

    def compile_typst(self, rel: str) -> dict:
        """Compile a .typ file to a PDF beside it, then keep that PDF visible even when ignored."""
        rel = self.norm(rel)
        if not rel.lower().endswith(".typ"):
            raise HTTPError(400, "not a Typst file")
        src = self.node_path(rel)
        if not src.is_file():
            raise HTTPError(404, "file not found")
        exe = shutil.which("typst")
        if not exe:
            raise HTTPError(404, "typst is not installed on the treedit server")
        out = src.with_suffix(".pdf")
        try:
            r = subprocess.run(
                [exe, "compile", "--root", str(self.root), str(src), str(out)],
                cwd=str(src.parent),
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
        except subprocess.TimeoutExpired as e:
            raise HTTPError(504, "typst compile timed out") from e
        if r.returncode != 0:
            raise HTTPError(400, (r.stderr or r.stdout or "typst compile failed").strip()[-4000:])
        out_rel = self.norm(str(out.relative_to(self.root)))
        if out_rel not in self.show:  # the output may be gitignored; the viewer must still find it
            self.show.append(out_rel)
            self._git = (-1.0, frozenset())
        return {"path": out_rel, "output": (r.stderr or "").strip()[-4000:]}

    def make_targets(self, rel: str) -> dict:
        """The targets of a Makefile in the tree, for the Run menu. Reads the file only."""
        rel = self.norm(rel)
        if not is_makefile(rel):
            raise HTTPError(400, "not a Makefile")
        t = self.target_path(rel)
        if not t.is_file():
            raise HTTPError(404, "file not found")
        try:
            text = t.read_text("utf-8", errors="replace")
        except OSError as e:
            raise HTTPError(400, f"cannot read the Makefile: {e}") from e
        if len(text) > 1024 * 1024:
            raise HTTPError(413, "the Makefile is too large")
        return {"path": rel, "name": t.name, "dir": str(t.parent), "targets": parse_targets(text)}

    def open_with(self, rel: str, app: str = "inkscape") -> str:
        """Open an SVG in a desktop app (Inkscape) on the machine serving the tree. Only the fixed
        editor is allowed: this endpoint must not become a way to run arbitrary programs."""
        if app != "inkscape":
            raise HTTPError(400, "the only external editor is inkscape")
        rel = self.norm(rel)
        if not rel.lower().endswith(".svg"):
            raise HTTPError(400, "only SVG files open in Inkscape")
        t = self.target_path(rel)
        if not t.is_file():
            raise HTTPError(404, "file not found")
        exe = shutil.which("inkscape")
        if not exe:
            raise HTTPError(404, "Inkscape is not installed on the treedit server")
        try:
            subprocess.Popen(
                [exe, str(t)],
                cwd=str(self.root),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as e:
            raise HTTPError(500, f"could not start Inkscape: {e}") from e
        return f"{Path(exe).name} {t.name}"

    def _pdf_file(self, rel: str) -> Path:
        """The checked PDF behind REL, for the page rasteriser."""
        rel = self.norm(rel)
        if plot_mime(rel) != "application/pdf":
            raise HTTPError(415, "not a PDF")
        t = self.target_path(rel)
        if not t.is_file():
            raise HTTPError(404, "file not found")
        if t.stat().st_size > RAW_MAX:
            raise HTTPError(413, "PDF is too large to show")
        return t

    def pdf_info(self, rel: str) -> dict:
        """How many pages the PDF has. Browser PDF viewers are unreliable in Tauri/WebKit, so the
        window rasterises pages; pdfinfo only supplies the count."""
        t = self._pdf_file(rel)
        exe = shutil.which("pdfinfo")
        if not exe:
            raise HTTPError(404, "PDF pages need pdfinfo (install poppler-utils)")
        try:
            r = subprocess.run([exe, str(t)], capture_output=True, timeout=20, check=False)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise HTTPError(500, f"could not read the PDF: {e}") from e
        m = re.search(rb"^Pages:\s+(\d+)", r.stdout, re.MULTILINE)
        if r.returncode != 0 or not m:
            msg = (r.stderr or r.stdout).decode("utf-8", "replace").strip().splitlines()
            raise HTTPError(422, "pdfinfo: " + (msg[-1] if msg else "could not read the PDF"))
        return {"pages": int(m.group(1))}

    def pdf_page(self, rel: str, page: int = 1, dpi: int = 110) -> tuple[bytes, str]:
        """One PDF page as a PNG, through pdftoppm. Cached by file signature, page and dpi."""
        t = self._pdf_file(rel)
        page, dpi = max(1, int(page)), max(72, min(int(dpi), 200))
        st = t.stat()
        key = sha1(f"{t}|{st.st_mtime_ns}|{st.st_size}|{page}|{dpi}".encode())
        if key in PDF_CACHE:
            return PDF_CACHE[key], "image/png"
        exe = shutil.which("pdftoppm")
        if not exe:
            raise HTTPError(404, "PDF pages need pdftoppm (install poppler-utils)")
        with tempfile.TemporaryDirectory(prefix="treedit-pdf-") as tmp:
            prefix = Path(tmp) / "page"
            try:
                r = subprocess.run(
                    [exe, "-png", "-r", str(dpi), "-f", str(page), "-l", str(page), "-singlefile", str(t), str(prefix)],
                    capture_output=True,
                    timeout=45,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired) as e:
                raise HTTPError(504, f"could not render the PDF page: {e}") from e
            out = prefix.with_suffix(".png")
            if r.returncode != 0 or not out.is_file():
                msg = (r.stderr or r.stdout).decode("utf-8", "replace").strip().splitlines()
                raise HTTPError(422, "pdftoppm: " + (msg[-1] if msg else "could not render this page"))
            data = out.read_bytes()
        if len(PDF_CACHE) >= PDF_CACHE_MAX:
            PDF_CACHE.pop(next(iter(PDF_CACHE)))
        PDF_CACHE[key] = data
        return data, "image/png"

    def write_file(self, rel: str, content: str, base_hash, force: bool) -> dict:
        rel = self.norm(rel)
        if not rel:
            raise HTTPError(400, "cannot write the root")
        with self.lock:
            t = self.target_path(rel)
            old = t.read_bytes() if t.is_file() else None
            cur = sha1(old) if old is not None else None
            if not force and cur != base_hash:
                disk = self.read_file(rel) if old is not None else None
                raise HTTPError(409, "file changed on disk", {"disk": disk})
            text = content.replace("\r\n", "\n")
            if old is not None and b"\r\n" in old:
                text = text.replace("\n", "\r\n")
            data = text.encode("utf-8")
            self.mark_ui(rel)
            atomic_write(t, data)
            staged = old is None and self.git_add(rel)  # a file brought back (Restore) goes to git too
            return {"hash": sha1(data), "git": staged}

    def _git_where(self, rel: str):
        """(folder to run git in, pathspec) for REL: a file's own folder, so nested repos answer for it."""
        rel = self.norm(rel)
        p = self.node_path(rel)
        if rel and not p.is_dir():
            return p.parent, p.name
        return p, "."

    def _run_git(self, cwd: Path, *args: str, limit: int = 400_000) -> str:
        try:
            r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, timeout=15, check=False)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise HTTPError(500, f"git failed: {e}") from e
        if r.returncode != 0:
            msg = r.stderr.decode("utf-8", "replace").strip().splitlines()
            raise HTTPError(404 if "not a git repository" in " ".join(msg) else 500, msg[0] if msg else "git failed")
        out = r.stdout[:limit].decode("utf-8", "replace")
        return out + ("\n... (cut: output too long)\n" if len(r.stdout) > limit else "")

    def git_log(self, rel: str, whole: bool, n: int) -> dict:
        """Commits touching REL (or the whole repository), newest first, plus its uncommitted changes."""
        cwd, spec = self._git_where(rel)
        top = self._run_git(cwd, "rev-parse", "--show-toplevel").strip()
        specs = [] if whole else ["--", spec]
        raw = self._run_git(
            cwd, "log", f"-n{max(1, min(n, 1000))}", "--format=%H%x1f%h%x1f%an%x1f%at%x1f%s%x1e", *specs
        )
        commits = []
        for rec in raw.split("\x1e"):
            parts = rec.strip("\n").split("\x1f")
            if len(parts) == 5:
                commits.append(
                    {"hash": parts[0], "short": parts[1], "author": parts[2], "at": int(parts[3]), "subject": parts[4]}
                )
        status = self._run_git(cwd, "status", "--short", *([] if whole else ["--", spec])).splitlines()
        return {"repo": top, "commits": commits, "status": status, "scope": "repository" if whole else (rel or ".")}

    def git_show(self, rel: str, whole: bool, commit: str) -> str:
        if not re.fullmatch(r"[0-9a-f]{4,40}", commit or ""):
            raise HTTPError(400, "bad commit id")
        cwd, spec = self._git_where(rel)
        return self._run_git(
            cwd, "show", "--stat", "--patch", "--format=fuller", commit, *([] if whole else ["--", spec])
        )

    def sync_repos(self) -> list[Path]:
        """The repositories to sync for this folder: the one holding the tree, and the one holding
        its notes file (a nested notes/ repo is its own, and notes travel to the other side). A
        notes repo with no remote is local-only: there is nothing to exchange, and it must not turn
        an otherwise clean sync into a failure."""
        out: list[Path] = []
        root_top = repo_top(self.root)
        for i, p in enumerate((self.root, self.notes_path.parent)):
            top = repo_top(p)
            if top is None or top in out:
                continue
            if i and top != root_top and not git_run(top, "remote", timeout=10)[1].split():
                continue
            out.append(top)
        return out

    def sync(self, commit: bool = True, message: str = "user: treedit sync", publish: bool = True) -> list[dict]:
        """Push and pull every repository this folder keeps annotations, feedback or work in.
        No lock: a slow remote must not block saves or the tree refresh in the window."""
        repos = self.sync_repos()
        if not repos:  # outside git, say so for the folder itself
            return [sync_repo(self.root, commit, message, publish)]
        return [sync_repo(p, commit, message, publish) for p in repos]

    # ---------- content search ----------
    def grep(self, query: str, case: bool = False, limit: int = GREP_LIMIT) -> dict:
        """Lines matching QUERY in the files the tree shows. case: match case. At most `limit` hits
        (never more than GREP_LIMIT); truncated when some were left out."""
        query = str(query or "")
        if not query.strip():
            raise HTTPError(400, "a search query is required")
        if len(query) > 400 or "\n" in query or "\0" in query:
            raise HTTPError(400, "query is too long")
        limit = max(1, min(int(limit), GREP_LIMIT))
        hits: list = []
        if self._inside_git(self.root):
            truncated = self._git_grep(self.root, "", query, case, hits, limit, no_exclude=not self.gitignore)
            if self.gitignore:
                for k in self.show:
                    if len(hits) >= limit:
                        truncated = True
                        break
                    if not self._ignored_by_git(k):
                        continue  # the root search already covered it
                    p = self.root.joinpath(*self.parts(k))
                    if not p.exists():
                        continue
                    if p.is_dir() and not p.is_symlink():
                        truncated = self._grep_dir(p, k, query, case, hits, limit) or truncated
                    else:
                        truncated = self._grep_one(k, query, case, hits, limit) or truncated
        else:
            truncated = self._grep_walk(self.root, "", query, case, hits, limit)
        hits.sort(key=lambda h: (h["path"], h["line"]))
        return {"hits": hits, "truncated": bool(truncated)}

    def _inside_git(self, d: Path) -> bool:
        try:
            r = subprocess.run(
                ["git", "-C", str(d), "rev-parse", "--is-inside-work-tree"], capture_output=True, timeout=5, check=False
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return r.returncode == 0 and r.stdout.strip() == b"true"

    def _ignored_by_git(self, rel: str) -> bool:
        try:
            r = subprocess.run(
                ["git", "-C", str(self.root), "check-ignore", "-q", "--", rel],
                capture_output=True,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return r.returncode == 0

    def _searchable(self, rel: str) -> bool:
        """A file the tree would show and the editor could open."""
        try:
            parts = self.parts(rel)
        except HTTPError:
            return False
        if not parts or any(self.ignored(p) for p in parts):
            return False
        if self.gitignore:
            hidden, cur = self.git_ignored(), ""
            for p in parts:
                cur = f"{cur}/{p}" if cur else p
                if cur in hidden:
                    return False
        try:
            node = self.node_path(rel)
            target = node.resolve()
        except (HTTPError, OSError):
            return False
        if not node.is_file() or target == self.notes_path:
            return False
        if not self.follow_outside and not self.inside(target):
            return False
        try:
            return target.stat().st_size <= MAX_TEXT
        except OSError:
            return False

    def _grep_one(self, rel: str, query: str, case: bool, hits: list, limit: int) -> bool:
        """Search one file. True when a further match in it would not fit."""
        if not self._searchable(rel):
            return False
        try:
            data = self.target_path(rel).read_bytes()
        except (OSError, HTTPError):
            return False
        text = decode(data)
        if text is None:
            return False
        needle = query if case else query.casefold()
        for i, line in enumerate(text.splitlines(), 1):
            if needle not in (line if case else line.casefold()):
                continue
            if len(hits) >= limit:
                return True
            hits.append({"path": rel, "line": i, "text": _snippet(line, query, case)})
        return False

    def _grep_walk(self, d: Path, prefix: str, query: str, case: bool, hits: list, limit: int) -> bool:
        """Search files under D the way the tree walks them. True when a file was left unsearched
        because the hit list was already full."""
        try:
            entries = sorted(os.scandir(d), key=lambda e: e.name.lower())
        except OSError:
            return False
        for e in entries:
            if len(hits) >= limit:
                return True
            if self.ignored(e.name):
                continue
            rel = f"{prefix}/{e.name}" if prefix else e.name
            if self.gitignore and rel in self.git_ignored():
                continue
            try:
                is_dir = e.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if is_dir:
                if not e.is_symlink() and self._grep_walk(Path(e.path), rel, query, case, hits, limit):
                    return True
                continue
            if e.is_file(follow_symlinks=True) and self._grep_one(rel, query, case, hits, limit):
                return True
        return False

    def _grep_dir(self, d: Path, prefix: str, query: str, case: bool, hits: list, limit: int) -> bool:
        """Search a --show folder git would have skipped. A nested repo keeps its own ignore rules."""
        if (d / ".git").exists() and self._inside_git(d):
            return self._git_grep(d, prefix, query, case, hits, limit, no_exclude=False)
        if self._inside_git(d):  # still the parent repo: its ignore rules are exactly what hid this folder
            return self._git_grep(d, prefix, query, case, hits, limit, no_exclude=True)
        return self._grep_walk(d, prefix, query, case, hits, limit)

    def _consume_grep(self, raw: bytes, prefix: str, query: str, case: bool, hits: list, limit: int) -> bool:
        """Parse `git grep -z -n` records (path, line, text, split by NUL). True if a record was left
        over because the list was already full."""
        for rec in raw.split(b"\n"):
            if not rec:
                continue
            if len(hits) >= limit:
                return True
            path_b, sep, rest = rec.partition(b"\0")
            line_b, sep2, text_b = rest.partition(b"\0")
            if not sep or not sep2:
                continue
            try:
                line_no = int(line_b)
            except ValueError:
                continue
            rel = _rel_join(prefix, os.fsdecode(path_b))
            if not self._searchable(rel) or any(h["path"] == rel and h["line"] == line_no for h in hits):
                continue
            text = text_b.decode("utf-8", "replace").rstrip("\r")
            hits.append({"path": rel, "line": line_no, "text": _snippet(text, query, case)})
        return False

    def _git_grep(
        self, cwd: Path, prefix: str, query: str, case: bool, hits: list, limit: int, no_exclude: bool
    ) -> bool:
        """Run git grep in CWD. Paths in the output are relative to CWD; prefix them. True when the
        hit list filled up with more matches still unread."""
        cmd = ["git", "-C", str(cwd), "grep", "-n", "-I", "-F", "-z", "--untracked"]
        if no_exclude:
            cmd.append("--no-exclude-standard")
        if not case:
            cmd.append("-i")
        cmd += ["-e", query]
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError:
            return self._grep_walk(cwd, prefix, query, case, hits, limit)
        pending, truncated, deadline = b"", False, time.monotonic() + 15
        assert proc.stdout is not None
        fd = proc.stdout.fileno()
        try:
            while True:
                if time.monotonic() > deadline:
                    proc.kill()
                    raise HTTPError(500, "search took too long")
                ready, _, _ = select.select([fd], [], [], 0.2)
                if not ready:
                    if proc.poll() is not None:
                        break
                    continue
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                pending += chunk
                if b"\n" not in pending:
                    continue
                done, pending = pending.rsplit(b"\n", 1)
                if self._consume_grep(done, prefix, query, case, hits, limit):
                    truncated = True
                    proc.kill()
                    break
            if not truncated and pending.strip(b"\0"):
                truncated = self._consume_grep(pending, prefix, query, case, hits, limit)
        finally:
            if proc.poll() is None:
                proc.kill()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
            proc.stdout.close()
        if proc.returncode == 128 and not hits:
            return self._grep_walk(cwd, prefix, query, case, hits, limit)
        return truncated

    def git_add(self, rel: str) -> bool:
        """Stage a file the editor created, in the repository that holds it (a nested notes/ repo is its
        own); ignored paths are not forced in, and outside git nothing happens. True when staged."""
        p = self.node_path(self.norm(rel))
        try:
            r = subprocess.run(
                ["git", "-C", str(p.parent), "add", "--", p.name], capture_output=True, timeout=10, check=False
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return r.returncode == 0

    def git_rm(self, rel: str) -> bool:
        """Take REL out of the index too, in the repository that holds it (a nested notes/ repo answers
        for itself). Untracked paths are left for the caller to unlink. True when git ran in a work tree,
        whether or not the path was tracked."""
        p = self.node_path(self.norm(rel))
        cwd = p.parent
        if not self._inside_git(cwd):
            return False
        try:
            subprocess.run(
                ["git", "-C", str(cwd), "rm", "-q", "-r", "-f", "--ignore-unmatch", "--", p.name],
                capture_output=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return True

    def git_tracked(self, rel: str) -> bool:
        """True when git tracks REL (a folder counts when it holds tracked files), in the repository
        that holds it. False outside git, so deleting there always asks first."""
        rel = self.norm(rel)
        if not rel:
            return False
        p = self.node_path(rel)
        if not self._inside_git(p.parent):
            return False
        try:
            r = subprocess.run(
                ["git", "-C", str(p.parent), "ls-files", "-z", "--", p.name],
                capture_output=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return r.returncode == 0 and bool(r.stdout.strip(b"\0"))

    def delete_info(self, rel: str) -> dict:
        """What deleting REL would cost beyond the file: whether git can bring it back, and whether an
        annotation under it is dropped (feedback is kept either way). Drives the confirmation."""
        key = self.norm(rel)
        annotated = any(k == key or (key != "" and k.startswith(key + "/")) for k in self.read_notes())
        return {"tracked": self.git_tracked(rel), "annotated": annotated}

    def create(self, rel: str, kind: str) -> bool:
        rel = self.norm(rel.strip())
        if not rel:
            raise HTTPError(400, "a name is required")
        p = self.node_path(rel)
        if os.path.lexists(p):
            raise HTTPError(409, f"{rel} already exists")
        self.mark_ui(rel)
        if kind == "dir":
            p.mkdir(parents=True)
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            with open(p, "x", encoding="utf-8"):
                pass
            return self.git_add(rel)
        return False

    def create_many(self, paths, kind: str = "file") -> dict:
        """Create several files or folders in one request.

        A path that already exists is skipped rather than failing the whole batch; empty names are
        dropped. Returns {"created": [...], "skipped": [...]} in the order they were asked for.
        """
        created, skipped = [], []
        for rel in paths:
            rel = self.norm(str(rel).strip())
            if not rel:
                continue
            if os.path.lexists(self.node_path(rel)):
                skipped.append(rel)
                continue
            self.create(rel, kind)
            created.append(rel)
        return {"created": created, "skipped": skipped}

    def rename(self, src: str, dst: str) -> None:
        src, dst = self.norm(src), self.norm(dst)
        if not src or not dst:
            raise HTTPError(400, "cannot move the root")
        if dst == src or dst.startswith(src + "/"):
            raise HTTPError(400, "cannot move a folder into itself")
        ps, pd = self.node_path(src), self.node_path(dst)
        if not os.path.lexists(ps):
            raise HTTPError(404, f"{src} not found")
        if os.path.lexists(pd):
            raise HTTPError(409, f"{dst} already exists")
        with self.lock:
            pd.parent.mkdir(parents=True, exist_ok=True)
            self.mark_ui(dst)
            os.rename(ps, pd)
            self.move_notes(src, dst)
            drafts = self.read_drafts()
            for k in [k for k in drafts if k == src or k.startswith(src + "/")]:
                self.set_draft(dst + k[len(src) :], {x: y for x, y in drafts[k].items() if x != "at"})
                self.set_draft(k, None)

    def delete(self, rel: str) -> bool:
        """Remove REL from disk. A path git tracks also leaves the index (`git rm`), so the deletion
        shows up as staged rather than as a file that vanished; True when it was staged."""
        rel = self.norm(rel)
        if not rel:
            raise HTTPError(400, "cannot delete the root")
        p = self.node_path(rel)
        with self.lock:
            staged = self.git_rm(rel)
            if os.path.lexists(p):
                if p.is_symlink() or p.is_file():
                    p.unlink()
                elif p.is_dir():
                    shutil.rmtree(p)
                else:
                    raise HTTPError(404, f"{rel} not found")
            elif not staged:
                raise HTTPError(404, f"{rel} not found")
            self.drop_notes(rel)
            for k in [k for k in self.read_drafts() if k == rel or k.startswith(rel + "/")]:
                self.set_draft(k, None)  # deleting in the editor was confirmed, drafts included
        return staged

    # ---------- export ----------
    def export(self, counts: bool = True, color: bool = False) -> str:
        tree, notes = self.scan(), self.read_notes()
        feedback = [f for f in self.refresh_anchors() if f.get("status") != "done"]
        single = {}
        for f in feedback:
            if len(f["paths"]) == 1:
                single.setdefault(f["paths"][0], []).append(f)
        rows, paths = [], {""}
        ranks = rank_by_size(word_totals(tree), dir_paths(tree))

        def label(n: dict) -> str:
            s = n["name"] + ("/" if n["type"] == "dir" else "")
            if n.get("link"):
                s += f" -> {n['link']}"
            if counts and n.get("kind") == "text":
                s += f"  {plural(n['lines'], 'line')}, {plural(n['words'], 'word')}"
                if "tok" in n:
                    s += f", ~{fmt_tokens(n['tok'])} tokens"
            elif counts and n["type"] == "dir" and n.get("tmax"):
                lo, hi = fmt_tokens(n["tmin"]), fmt_tokens(n["tmax"])
                s += f"  ~{lo} tokens" if lo == hi else f"  ~{lo}-{hi} tokens"
            elif counts and n.get("kind") == "plot":
                s += f"  (plot, {n['size']} bytes)"
            elif counts and n.get("kind") in ("binary", "large"):
                s += f"  ({n['kind']}, {n['size']} bytes)"
            return s

        def paint(n: dict, text: str) -> str:
            if not color:
                return text
            return heat_ansi(ranks.get(n["path"]), n["type"] == "dir") + text + "\033[0m"

        def walk(children: list, prefix: str):
            for i, n in enumerate(children):
                paths.add(n["path"])
                last = i == len(children) - 1
                cont = prefix + ("    " if last else "│   ")
                kids = n.get("children") or []
                branch, text = prefix + ("└── " if last else "├── "), label(n)
                rows.append(
                    (
                        branch + text,
                        branch + paint(n, text),
                        self._row_note(n["path"], notes, single),
                        cont + ("│" if kids else ""),
                    )
                )
                walk(kids, cont)

        root = tree["name"] + "/"
        rows.append((root, paint(tree, root), self._row_note(".", notes, single), "│" if tree["children"] else ""))
        walk(tree["children"], "")
        noted = [len(r[0]) for r in rows if r[2]]
        col = min(max(noted) + 2, 72) if noted else 0
        out = []
        for head, shown, note, cont in rows:
            if not note:
                out.append(shown)
                continue
            lines = note.strip().splitlines() or [""]
            pad = max(col, len(head) + 2)
            out.append(shown + " " * (pad - len(head)) + "# " + lines[0])
            out.extend(cont.ljust(pad) + "# " + ln for ln in lines[1:])
        if counts and tree.get("skills"):
            out += [
                "",
                f"# tokens (~{CHARS_PER_TOKEN} chars each): folder min-max = its SKILL.md alone, no leaf loaded "
                "(a folder without one: the SKILL.md of each skill inside) - every file underneath loaded",
            ]
        multi = [f for f in feedback if len(f["paths"]) > 1]
        if multi:
            out += ["", "# open feedback on several paths:"]
            out += [f"#   {fb_label(f)} {', '.join(f['paths'])}: {first_line(f['text'])}" for f in multi]
        orphans = sorted(k for k in notes if (k if k != "." else "") not in paths)
        if orphans:
            out += ["", "# notes on paths that no longer exist:"]
            out += [f"#   {k}: {notes[k].strip().splitlines()[0] if notes[k].strip() else ''}" for k in orphans]
        return "\n".join(out) + "\n"


def mount_names(roots: list) -> list:
    """A unique top-level name per root: its folder name, then parent/name, then a -2, -3 suffix."""
    out: list = []
    for r in roots:
        out.append(fresh_mount_name(out, r))
    return out


def fresh_mount_name(used, root: Path) -> str:
    """A name for ROOT that is not already in USED. Same rule as mount_names, for one new folder."""
    name = root.name or "root"
    if name in used:
        name = f"{root.parent.name}/{name}".replace("/", "-")
    base, i = name, 2
    while name in used:
        name, i = f"{base}-{i}", i + 1
    return name


class Mounts:
    """Several roots shown as one tree, each as a top-level folder named by mount_names(). Paths are
    "name/path/in/root"; every call goes to that root's Workspace, so each keeps its own notes file,
    gitignore, drafts and change tracking. Feedback ids become "name:N".
    The top level, and feedback on paths in several folders, go to the notes file of the folders'
    common parent, with paths relative to it and ids "*:N". Each agent session starts in one folder."""

    TOP = "*"

    def __init__(self, workspaces: list):
        self.mounts = dict(zip(mount_names([w.root for w in workspaces]), workspaces, strict=True))
        self.top = None
        self.own_top = False
        self._rebind()

    def _rebind(self) -> None:
        """Label, common parent, and the top notes file, after the set of folders changes.
        A wider common parent gets a new notes file. The previous parent's file stays on disk."""
        self.label = " + ".join(self.mounts)
        self.root = Path(os.path.commonpath([str(w.root) for w in self.mounts.values()]))
        w0 = next(iter(self.mounts.values()))
        same = [w for w in self.mounts.values() if w.root == self.root]  # a folder holding the others
        if same:
            self.top, self.own_top = same[0], False
        elif self.top is not None and self.own_top and self.top.root == self.root:
            pass
        else:
            self.top = Workspace(self.root, notes_file(self.root), w0.ignore, w0.follow_outside, w0.gitignore, w0.show)
            self.own_top = True
        tops = [self.top] if self.own_top else []
        self.notes_path = os.pathsep.join(str(w.notes_path) for w in (*self.mounts.values(), *tops))

    def add(self, ws: Workspace) -> str:
        """Open WS beside the folders already here. Existing names stay. Returns the new name."""
        if any(w.root == ws.root for w in self.mounts.values()):
            raise HTTPError(400, "that folder is already open")
        name = fresh_mount_name(set(self.mounts), ws.root)
        self.mounts[name] = ws
        self._rebind()
        return name

    @staticmethod
    def _pre(name: str, rel: str) -> str:
        return name if rel in ("", ".") else f"{name}/{rel}"

    def split(self, rel: str):
        """(name, workspace, path inside it) for REL; a 400 for the shared top level."""
        parts = Workspace.parts(rel)
        if not parts or parts[0] not in self.mounts:
            raise HTTPError(400, "pick a path inside one of the opened folders")
        return parts[0], self.mounts[parts[0]], "/".join(parts[1:])

    def _one(self, rels: list):
        hits = {self.split(r)[0] for r in rels}
        if len(hits) != 1:
            raise HTTPError(400, "paths must be inside one opened folder")
        name = hits.pop()
        return name, self.mounts[name], [self.split(r)[2] for r in rels]

    def _to_top(self, rel: str) -> str:
        """REL in the tree as a path in the common parent's notes file ('.' = the parent itself)."""
        if not Workspace.parts(rel):
            return "."
        _, w, sub = self.split(rel)
        return w.root.joinpath(*Workspace.parts(sub)).relative_to(self.root).as_posix()

    def _from_top(self, key: str) -> str:
        if key in ("", "."):
            return ""
        p = self.root / key
        for name, w in self.mounts.items():
            if p == w.root or w.root in p.parents:
                return self._pre(name, p.relative_to(w.root).as_posix())
        return key

    def _top_out(self, f: dict) -> dict:
        if not self.own_top:
            return self._fb_out(next(n for n, w in self.mounts.items() if w is self.top), f)
        return {
            **f,
            "id": f"{self.TOP}:{f['id']}",
            "num": f["id"],
            "root": str(self.root),
            "paths": [self._from_top(p) for p in f["paths"]],
        }

    def _prefix_map(self, get) -> dict:
        return {self._pre(name, k): v for name, w in self.mounts.items() for k, v in get(w).items()}

    def _fid(self, fid):
        name, _, num = str(fid).rpartition(":")
        if name == self.TOP and self.own_top and num.isdigit():
            return self.top, int(num)
        if name not in self.mounts or not num.isdigit():
            raise HTTPError(404, f"no feedback #{fid}")
        return self.mounts[name], int(num)

    def _fb_out(self, name: str, f: dict) -> dict:
        return {
            **f,
            "id": f"{name}:{f['id']}",
            "num": f["id"],
            "root": str(self.mounts[name].root),
            "paths": [self._pre(name, p) for p in f["paths"]],
        }

    # ---------- the tree ----------
    def scan(self) -> dict:
        kids = []
        for name, w in self.mounts.items():
            t = w.scan()

            def walk(n: dict, name=name) -> None:
                n["path"] = self._pre(name, n["path"])
                for c in n.get("children") or []:
                    walk(c)

            walk(t)
            t["name"], t["mount"] = name, str(w.root)
            kids.append(t)
        return {"name": self.label, "path": "", "type": "dir", "multi": True, "children": kids}

    def version(self) -> str:
        sig = [w.version() for w in self.mounts.values()]
        if self.own_top:  # only the notes file: the parent may hold far more than the opened folders
            try:
                st = self.top.notes_path.stat()
                sig.append(f"{st.st_mtime_ns}|{st.st_size}")
            except OSError:
                pass
        return sha1("|".join(sig).encode())[:16]

    @property
    def changes(self) -> dict:
        return self._prefix_map(lambda w: w.changes)

    @property
    def line_changes(self) -> dict:
        return self._prefix_map(lambda w: w.line_changes)

    def history(self) -> list:
        out = []
        for name, w in self.mounts.items():
            for ev in w.history():
                out.append({**ev, "path": self._pre(name, ev["path"])})
        out.sort(key=lambda e: e["at"])
        return out

    def changes_for(self, root: str):
        """(root, changes) of the opened folder at ROOT, for `treedit edits` in that folder."""
        w = next((w for w in self.mounts.values() if str(w.root) == root), None)
        return (str(w.root), w.changes) if w else (self.label, {})

    def mark_ui(self, rel: str) -> None:
        _, w, sub = self.split(rel)
        w.mark_ui(sub)

    def export(self, counts: bool = True, color: bool = False) -> str:
        out = "\n".join(w.export(counts, color) for w in self.mounts.values())
        if not self.own_top:
            return out
        note = self.top.read_notes().get(".")
        fb = [f for f in self.top.refresh_anchors() if f.get("status") != "done"]
        if note or fb:
            out += f"\n# on the opened folders together ({self.top.notes_path}):\n"
            out += "".join(f"#   {ln}\n" for ln in (note or "").strip().splitlines())
            out += "".join(f"#   {fb_label(f)} {', '.join(f['paths'])}: {first_line(f['text'])}\n" for f in fb)
        return out

    # ---------- notes & feedback ----------
    def read_notes(self) -> dict:
        top = {self._from_top(k) or ".": v for k, v in self.top.read_notes().items()} if self.own_top else {}
        return {**top, **self._prefix_map(lambda w: w.read_notes())}

    def set_note(self, rel: str, text: str) -> None:
        if not Workspace.parts(rel):
            return self.top.set_note(".", text)
        _, w, sub = self.split(rel)
        w.set_note(sub, text)

    def move_notes(self, src: str, dst: str) -> None:
        _, w, (s, d) = self._one([src, dst])
        w.move_notes(s, d)

    def refresh_anchors(self) -> list:
        out = [self._fb_out(name, f) for name, w in self.mounts.items() for f in w.refresh_anchors()]
        return out + ([self._top_out(f) for f in self.top.refresh_anchors()] if self.own_top else [])

    def add_feedback(self, paths: list, text: str, lines=None, quote: str = "") -> dict:
        if not paths:
            raise HTTPError(400, "feedback needs at least one path")
        if any(not Workspace.parts(p) for p in paths) or len({self.split(p)[0] for p in paths}) > 1:
            return self._top_out(self.top.add_feedback([self._to_top(p) for p in paths], text, lines, quote))
        name, w, subs = self._one(paths)
        return self._fb_out(name, w.add_feedback(subs, text, lines, quote))

    def update_feedback(self, fid, **changes) -> dict:
        w, num = self._fid(fid)
        if w is self.top and str(fid).startswith(self.TOP + ":"):
            return self._top_out(w.update_feedback(num, **changes))
        name = next(n for n, x in self.mounts.items() if x is w)
        return self._fb_out(name, w.update_feedback(num, **changes))

    def delete_feedback(self, fid) -> None:
        w, num = self._fid(fid)
        w.delete_feedback(num)

    # ---------- drafts ----------
    def read_drafts(self) -> dict:
        return self._prefix_map(lambda w: w.read_drafts())

    def set_draft(self, rel: str, draft) -> None:
        _, w, sub = self.split(rel)
        w.set_draft(sub, draft)

    def read_layout(self, rel: str) -> dict:
        _, w, sub = self.split(rel)
        return w.read_layout(sub)

    def read_folded(self, rel: str) -> list:
        _, w, sub = self.split(rel)
        return w.read_folded(sub)

    def write_layout(self, rel: str, nodes, folded=None) -> None:
        _, w, sub = self.split(rel)
        w.write_layout(sub, nodes, folded)

    # ---------- files ----------
    def read_file(self, rel: str) -> dict:
        name, w, sub = self.split(rel)
        return {**w.read_file(sub), "path": self._pre(name, w.norm(sub))}

    def raw_file(self, rel: str) -> tuple[bytes, str]:
        _, w, sub = self.split(rel)
        return w.raw_file(sub)

    def make_targets(self, rel: str) -> dict:
        _, w, sub = self.split(rel)
        return {**w.make_targets(sub), "path": rel}

    def compile_typst(self, rel: str) -> dict:
        name, w, sub = self.split(rel)
        out = w.compile_typst(sub)
        return {**out, "path": self._pre(name, out["path"])}

    def open_with(self, rel: str, app: str = "inkscape") -> str:
        _, w, sub = self.split(rel)
        return w.open_with(sub, app)

    def pdf_info(self, rel: str) -> dict:
        _, w, sub = self.split(rel)
        return w.pdf_info(sub)

    def pdf_page(self, rel: str, page: int = 1, dpi: int = 110) -> tuple[bytes, str]:
        _, w, sub = self.split(rel)
        return w.pdf_page(sub, page, dpi)

    def write_file(self, rel: str, content: str, base_hash, force: bool) -> dict:
        name, w, sub = self.split(rel)
        try:
            return w.write_file(sub, content, base_hash, force)
        except HTTPError as e:
            if e.extra.get("disk"):
                e.extra["disk"]["path"] = self._pre(name, e.extra["disk"]["path"])
            raise

    def git_log(self, rel: str, whole: bool, n: int) -> dict:
        name, w, sub = self.split(rel)
        out = w.git_log(sub, whole, n)
        return {**out, "scope": out["scope"] if whole else self._pre(name, sub)}

    def git_show(self, rel: str, whole: bool, commit: str) -> str:
        _, w, sub = self.split(rel)
        return w.git_show(sub, whole, commit)

    def sync(self, commit: bool = True, message: str = "user: treedit sync", publish: bool = True) -> list[dict]:
        """Every repository behind the opened folders, each once (notes files included)."""
        tops: list[Path] = []
        for w in [*self.mounts.values(), *([self.top] if self.own_top else [])]:
            for p in w.sync_repos():
                if p not in tops:
                    tops.append(p)
        return [sync_repo(p, commit, message, publish) for p in tops]

    def grep(self, query: str, case: bool = False, limit: int = GREP_LIMIT) -> dict:
        hits, truncated = [], False
        for name, w in self.mounts.items():
            if len(hits) >= limit:
                truncated = True
                break
            part = w.grep(query, case, limit - len(hits))
            hits.extend({**h, "path": self._pre(name, h["path"])} for h in part["hits"])
            truncated = truncated or part["truncated"]
        hits.sort(key=lambda h: (h["path"], h["line"]))
        return {"hits": hits, "truncated": truncated}

    def create(self, rel: str, kind: str) -> bool:
        _, w, sub = self.split(rel)
        return w.create(sub, kind)

    def create_many(self, paths, kind: str = "file") -> dict:
        """Create paths across the opened folders; each path names the folder it belongs to."""
        created, skipped = [], []
        for rel in paths:
            name, w, sub = self.split(str(rel))
            out = w.create_many([sub], kind)
            created.extend(self._pre(name, p) for p in out["created"])
            skipped.extend(self._pre(name, p) for p in out["skipped"])
        return {"created": created, "skipped": skipped}

    def create_paths(self, paths: list, exist_ok: bool = False, dry_run: bool = False):
        name, w, subs = self._one(paths)
        plan, ev = w.create_paths(subs, exist_ok, dry_run)
        return [(x, k, self._pre(name, r)) for x, k, r in plan], ev

    def undo(self, seq=None, rel: str = ""):
        _, w, _ = self.split(rel)
        return w.undo(seq)

    def rename(self, src: str, dst: str) -> None:
        _, w, (s, d) = self._one([src, dst])
        if not s:
            raise HTTPError(400, "an opened folder cannot be moved from treedit")
        w.rename(s, d)

    def delete(self, rel: str) -> bool:
        _, w, sub = self.split(rel)
        if not sub:
            raise HTTPError(400, "an opened folder cannot be deleted from treedit")
        return w.delete(sub)

    def delete_info(self, rel: str) -> dict:
        _, w, sub = self.split(rel)
        return w.delete_info(sub)


class Handler(BaseHTTPRequestHandler):
    ws: Workspace
    loopback = True
    server_version = "treedit"
    token = secrets.token_urlsafe(18)  # proves a terminal connection comes from the page we served
    terms = None  # Sessions: the agent pane's terminals, when it is available (loopback only)
    agent = ""
    context: ClassVar[dict] = {}  # what the user has selected in the window, for `treedit context`
    window = None  # the treedit-app process we launched; Ctrl+W / Ctrl+Q in the page close it
    app = False  # the page is shown in the app window (so it should handle Ctrl+W / Ctrl+Q itself)

    def log_message(self, *args):
        pass

    def send(self, status: int, body: bytes, ctype: str, headers: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, status: int, obj):
        self.send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except ValueError as e:
            raise HTTPError(400, "invalid JSON") from e

    def do_GET(self):
        self.dispatch("GET")

    def do_PUT(self):
        self.dispatch("PUT")

    def do_POST(self):
        self.dispatch("POST")

    def dispatch(self, method: str):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if self.loopback:  # guard against DNS rebinding
                host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
                if host not in ("127.0.0.1", "localhost", "::1"):
                    raise HTTPError(403, "bad Host header")
            if u.path.startswith("/api/") and method != "GET" and self.headers.get("X-Treedit") != "1":
                raise HTTPError(403, "missing X-Treedit header")
            self.route(method, u.path, q)
        except HTTPError as e:
            self.send_json(e.status, {"error": e.msg, **e.extra})
        except FileNotFoundError as e:
            self.send_json(404, {"error": str(e)})
        except PermissionError as e:
            self.send_json(403, {"error": str(e)})
        except ConnectionError:
            pass  # the client went away; nobody to answer
        except Exception as e:
            try:
                self.send_json(500, {"error": f"{type(e).__name__}: {e}"})
            except ConnectionError:
                pass

    def route(self, method: str, path: str, q: dict):
        ws = self.ws
        if method == "GET" and path in ("/", "/index.html"):
            cfg = json.dumps(
                {
                    "token": self.token,
                    "agent": self.agent,
                    "term": self.terms is not None,
                    "app": self.app,
                    "ptyxis": bool(shutil.which("ptyxis") or shutil.which("gnome-terminal")),
                }
            )
            page = PAGE.replace("/*TREEDIT_CONFIG*/{}", cfg.replace("</", "<\\/"))
            return self.send(200, page.encode("utf-8"), "text/html; charset=utf-8")
        if method == "GET" and path == "/logo.svg":
            return self.send(200, (resources.files(__package__) / "logo.svg").read_bytes(), "image/svg+xml")
        if method == "GET" and path.startswith("/vendor/"):
            name = path[len("/vendor/") :]
            kind = VENDOR.get(name) or VENDOR_TYPES.get(PurePosixPath(name).suffix)
            f = resources.files(__package__) / "vendor" / name
            if not kind or ".." in PurePosixPath(name).parts or not f.is_file():
                raise HTTPError(404, "no such file")
            return self.send(200, f.read_bytes(), kind)
        if method == "GET" and path == "/api/term":
            return self.terminal(q)
        if method == "GET" and path == "/api/terms":
            return self.send_json(200, {"terms": self.term_list()})
        if method == "GET" and path == "/api/make":
            return self.send_json(200, ws.make_targets(q.get("path", "")))
        if method == "GET" and path == "/api/queue":
            return self.send_json(200, read_queue(ws.root))
        if method == "GET" and path == "/api/git/log":
            return self.send_json(200, ws.git_log(q.get("path", ""), q.get("whole") == "1", int(q.get("n", "150"))))
        if method == "GET" and path == "/api/git/show":
            return self.send(
                200,
                ws.git_show(q.get("path", ""), q.get("whole") == "1", q.get("commit", "")).encode("utf-8"),
                "text/plain; charset=utf-8",
            )
        if method == "GET" and path == "/api/grep":
            return self.send_json(200, ws.grep(q.get("q", ""), q.get("case") == "1"))
        if method == "GET" and path == "/api/changes":
            root, changes = ws.changes_for(q.get("root", "")) if isinstance(ws, Mounts) else (str(ws.root), ws.changes)
            return self.send_json(200, {"root": root, "changes": changes, "now": time.time()})
        if method == "GET" and path == "/api/history":
            return self.send_json(200, {"events": ws.history(), "now": time.time()})
        if method == "GET" and path == "/api/context":
            return self.send_json(200, Handler.context)
        if method == "GET" and path == "/api/version":
            return self.send_json(200, {"version": ws.version()})
        if method == "GET" and path == "/api/sync":
            return self.send_json(200, sync_status(ws))
        if method == "GET" and path == "/api/tree":
            v = ws.version()
            multi = isinstance(ws, Mounts)
            return self.send_json(
                200,
                {
                    "root": ws.label if multi else ws.root.name,
                    "rootPath": str(ws.root),
                    "notesFile": str(ws.notes_path),
                    "version": v,
                    "tree": ws.scan(),
                    "notes": ws.read_notes(),
                    "feedback": ws.refresh_anchors(),
                    "changes": ws.changes,
                    "drafts": ws.read_drafts(),
                    "lines": ws.line_changes,
                    "now": time.time(),
                },
            )
        if method == "GET" and path == "/api/file":
            return self.send_json(200, ws.read_file(q.get("path", "")))
        if method == "GET" and path == "/api/layout":
            folded = ws.read_folded(q.get("path", ""))
            return self.send_json(
                200, {"nodes": ws.read_layout(q.get("path", ""))} | ({"folded": folded} if folded else {})
            )
        if method == "GET" and path == "/api/pdf/info":
            return self.send_json(200, ws.pdf_info(q.get("path", "")))
        if method == "GET" and path == "/api/pdf":
            try:
                page = int(q.get("page", "1"))
                dpi = int(q.get("dpi", "110"))
            except ValueError as e:
                raise HTTPError(400, "page and dpi must be numbers") from e
            data, mime = ws.pdf_page(q.get("path", ""), page, dpi)
            return self.send(
                200,
                data,
                mime,
                {"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox"},
            )
        if method == "GET" and path == "/api/raw":
            data, mime = ws.raw_file(q.get("path", ""))
            headers = {"X-Content-Type-Options": "nosniff"}
            if mime != "application/pdf":  # the browser's own PDF viewer is the fallback when poppler is absent
                # a plot opened on its own must not run as a page on this origin
                headers["Content-Security-Policy"] = (
                    "default-src 'none'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; sandbox"
                )
            return self.send(200, data, mime, headers)
        b = self.body()
        if method == "POST" and path == "/api/texts":
            return self.send_json(200, {"files": text_batch(ws, b.get("paths"))})
        if method == "PUT" and path == "/api/draft":
            draft = {k: b[k] for k in ("base_hash", "diff", "full", "base") if b.get(k) is not None}
            ws.set_draft(b.get("path", ""), draft if ("diff" in draft or "full" in draft) else None)
            return self.send_json(200, {"ok": True})
        if method == "POST" and path == "/api/draft-drop":
            ws.set_draft(b.get("path", ""), None)
            return self.send_json(200, {"ok": True})
        if method == "PUT" and path == "/api/file":
            return self.send_json(
                200,
                ws.write_file(b.get("path", ""), str(b.get("content", "")), b.get("base_hash"), bool(b.get("force"))),
            )
        if method == "PUT" and path == "/api/layout":
            ws.write_layout(b.get("path", ""), b.get("nodes"), b.get("folded"))
            return self.send_json(200, {"ok": True})
        if method == "PUT" and path == "/api/note":
            ws.set_note(b.get("path", ""), str(b.get("note", "")))
            return self.send_json(200, {"ok": True})
        if method == "POST" and path == "/api/log":  # page errors, shown with TREEDIT_DEBUG=1
            if os.environ.get("TREEDIT_DEBUG"):
                print(f"page: {str(b.get('msg', ''))[:2000]}", file=sys.stderr, flush=True)
            return self.send_json(200, {"ok": True})
        if method == "POST" and path == "/api/quit":
            self.send_json(200, {"ok": True})
            if Handler.window is not None:
                Handler.window.terminate()  # open_editor() then stops the server
            else:  # headless, or the app started us: stop serving, the app follows
                threading.Thread(target=self.server.shutdown, daemon=True).start()
            return None
        if method == "POST" and path == "/api/context":
            Handler.context = {k: b[k] for k in ("paths", "lines", "quote", "focus") if b.get(k)}
            return self.send_json(200, {"ok": True})
        if method == "POST" and path == "/api/mount":
            return self.send_json(200, self.add_mount(str(b.get("path") or "")))
        if method == "POST" and path == "/api/term/new":
            _, w = self.resolve_root(str(b.get("root") or ""))
            sid = self.sessions().add(str(b.get("agent") or ""), str(w.root), self.term_env(w))
            return self.send_json(200, {"id": sid, "terms": self.term_list()})
        if method == "POST" and path == "/api/make/run":
            return self.send_json(
                200,
                self.run_make(ws, str(b.get("path") or ""), str(b.get("target") or ""), str(b.get("id") or "")),
            )
        if method == "POST" and path == "/api/queue/rolled":
            notes = b.get("notes") if isinstance(b.get("notes"), dict) else {}
            raw_fb, raw_items, raw_held = b.get("feedback"), b.get("items"), b.get("held")
            feedback = [str(x) for x in raw_fb if isinstance(x, (int, str))] if isinstance(raw_fb, list) else []
            items = [x for x in raw_items if isinstance(x, dict)] if isinstance(raw_items, list) else []
            held = [x for x in raw_held if isinstance(x, dict)] if isinstance(raw_held, list) else []
            target = str(b.get("target") or "")
            return self.send_json(200, roll_queue(ws.root, target, notes, feedback, items, held))
        if method == "POST" and path == "/api/typst":
            return self.send_json(200, ws.compile_typst(str(b.get("path") or "")))
        if method == "POST" and path == "/api/term/close":
            if not self.sessions().close(str(b.get("id", ""))):
                raise HTTPError(404, "no such terminal")
            return self.send_json(200, {"terms": self.term_list()})
        if method == "POST" and path == "/api/term/external":
            _, w = self.resolve_root(str(b.get("root") or ""))
            base = self.terms.env if self.terms else dict(os.environ)
            return self.send_json(
                200, {"ok": True, "cmd": external_terminal(w.root, {**base, **self.term_env(w)}, self.agent)}
            )
        if method == "POST" and path == "/api/open":
            if not self.loopback:  # a desktop app belongs to the machine in front of the user
                raise HTTPError(403, "opening an app needs a loopback window")
            return self.send_json(
                200, {"ok": True, "cmd": ws.open_with(str(b.get("path") or ""), str(b.get("app") or "inkscape"))}
            )
        if method == "POST" and path == "/api/sync":
            commit = b.get("commit", True)
            if not isinstance(commit, bool):
                raise HTTPError(400, "commit must be true or false")
            message = b.get("message") or "user: treedit sync"
            if not isinstance(message, str):
                raise HTTPError(400, "message must be text")
            publish = b.get("publish", True)
            if not isinstance(publish, bool):
                raise HTTPError(400, "publish must be true or false")
            return self.send_json(200, {"repos": ws.sync(commit, message, publish)})
        if method == "POST" and path == "/api/feedback":
            return self.send_json(
                200,
                ws.add_feedback(
                    list(b.get("paths") or []), str(b.get("text", "")), b.get("lines"), str(b.get("quote") or "")
                ),
            )
        if method == "PUT" and path == "/api/feedback":
            return self.send_json(
                200, ws.update_feedback(self.fid(b), text=b.get("text"), status=b.get("status"), reply=b.get("reply"))
            )
        if method == "POST" and path == "/api/feedback-delete":
            ws.delete_feedback(self.fid(b))
            return self.send_json(200, {"ok": True})
        if method == "POST" and path == "/api/note-move":
            ws.move_notes(b.get("from", ""), b.get("to", ""))
            return self.send_json(200, {"ok": True})
        if method == "POST" and path == "/api/create":  # the window's New...: same core as `treedit new`
            dry = bool(b.get("dry_run"))
            out = ws.create_paths([str(x) for x in (b.get("paths") or [])], bool(b.get("exist_ok")), dry)
            return self.send_json(200, new_report(*out, dry))
        if method == "POST" and path == "/api/diagram":
            if str(b.get("kind") or "d2") != "d2":
                raise HTTPError(400, "only d2 renders on the server; mermaid renders in the window")
            return self.send_json(200, render_d2(str(b.get("source") or "")))
        if method == "POST" and path == "/api/undo":
            seq = int(b["seq"]) if b.get("seq") else None
            e = ws.undo(seq, str(b.get("path", ""))) if isinstance(ws, Mounts) else ws.undo(seq)
            return self.send_json(200, {"log": e, "lines": [change_label(c) for c in e["changes"]]})
        if method == "POST" and path == "/api/new":
            paths = b.get("paths")
            if isinstance(paths, list):
                return self.send_json(200, {"ok": True, **ws.create_many(paths, b.get("kind", "file"))})
            return self.send_json(200, {"ok": True, "git": ws.create(b.get("path", ""), b.get("kind", "file"))})
        if method == "POST" and path == "/api/rename":
            ws.rename(b.get("from", ""), b.get("to", ""))
            return self.send_json(200, {"ok": True})
        if method == "POST" and path == "/api/delete-check":
            return self.send_json(200, {"info": [ws.delete_info(p) for p in (b.get("paths") or [])]})
        if method == "POST" and path == "/api/delete":
            return self.send_json(200, {"ok": True, "git": bool(ws.delete(b.get("path", "")))})
        raise HTTPError(404, "no such endpoint")

    def fid(self, b: dict):
        """A feedback id from a request: N, or "name:N" when several folders are open."""
        return str(b.get("id", "")) if isinstance(self.ws, Mounts) else int(b.get("id", 0))

    def open_folders(self) -> list:
        """(mount name, workspace) for every folder this window has open."""
        ws = self.ws
        if isinstance(ws, Mounts):
            return list(ws.mounts.items())
        return [(ws.root.name, ws)]

    def resolve_root(self, root: str):
        """The open folder named ROOT, or whose path is ROOT. Empty means the first one."""
        opened = self.open_folders()
        if not root:
            return opened[0]
        try:
            want = Path(root).expanduser().resolve()
        except OSError:
            want = None
        for name, w in opened:
            if root == name or (want is not None and want == w.root):
                return name, w
        raise HTTPError(400, "that folder is not open")

    def term_env(self, w) -> dict:
        """TREEDIT_* for a session that belongs to W. ROOTS lists every folder open right now."""
        return {
            "TREEDIT_ROOT": str(w.root),
            "TREEDIT_NOTES": str(w.notes_path),
            "TREEDIT_ROOTS": os.pathsep.join(str(x.root) for _, x in self.open_folders()),
        }

    def term_list(self) -> list:
        """Sessions, with `mount` filled from the folder that path belongs to now."""
        names = {str(w.root): n for n, w in self.open_folders()}
        out = self.sessions().list()
        for t in out:
            t["mount"] = names.get(t["root"], "")
        return out

    def run_make(self, ws, rel: str, target: str, prefer: str = "") -> dict:
        """Run one target: in the preferred shell if it is at a prompt, else in the latest free
        shell, else in a new session. Either way the command changes into the Makefile's folder."""
        if isinstance(ws, Mounts):
            _, w, sub = ws.split(rel)
        else:
            w, sub = ws, ws.norm(rel)
        info = w.make_targets(sub)
        if target not in {t["name"] for t in info["targets"]}:
            raise HTTPError(400, "that target is not in the Makefile")
        exe = shutil.which("make")
        if not exe:
            raise HTTPError(404, "make is not installed on the treedit server")
        cmd = (
            f"(cd {shlex.quote(info['dir'])} && "
            f"{shlex.quote(exe)} -f {shlex.quote(info['name'])} {shlex.quote(target)})"
        )
        sessions = self.sessions()
        picked = sessions.shell(prefer)
        if picked is not None:  # a shell is already open: type there, do not add another terminal
            sid, t = picked
            if t.name:  # a make session, not the user's plain shell: name it for this target
                t.name = f"make {target}"
                t.agent = cmd
            t.write(((b"\x15" if t.alive else b"") + (cmd + "\r").encode()))
            return {"id": sid, "terms": self.term_list(), "reused": True, "label": t.label()}
        sid = sessions.add(cmd, info["dir"], self.term_env(w), str(w.root), f"make {target}", reuse=True)
        return {"id": sid, "terms": self.term_list(), "reused": False, "label": f"make {target}"}

    def add_mount(self, path: str) -> dict:
        """Open PATH as another top-level folder. One folder becomes a Mounts; names already shown stay."""
        if not path.strip():
            raise HTTPError(400, "path is required")
        try:
            root = Path(path).expanduser().resolve()
        except OSError as e:
            raise HTTPError(400, str(e)) from e
        if not root.is_dir():
            raise HTTPError(400, f"{root} is not a folder")
        current = self.ws
        opened = list(current.mounts.values()) if isinstance(current, Mounts) else [current]
        if any(w.root == root for w in opened):
            raise HTTPError(400, "that folder is already open")
        src = opened[0]
        new = Workspace(root, notes_file(root), src.ignore, src.follow_outside, src.gitignore, src.show)
        new.scan()  # baseline, so the first refresh does not mark every file as a change
        if isinstance(current, Mounts):
            name, mounts, promoted = current.add(new), current, None
        else:
            mounts = Mounts([current, new])
            promoted = next(n for n, w in mounts.mounts.items() if w is current)
            name = next(n for n, w in mounts.mounts.items() if w is new)
            Handler.ws = mounts
        return {
            "ok": True,
            "name": name,
            "root": str(new.root),
            "promoted": promoted,
            "mounts": [{"name": n, "root": str(w.root)} for n, w in mounts.mounts.items()],
        }

    def sessions(self) -> Sessions:
        if self.terms is None:
            raise HTTPError(404, "the agent terminal is off (it needs a loopback --host)")
        return self.terms

    def terminal(self, q: dict):
        """Upgrade to a WebSocket onto one of the agent pane's terminals (?id=, default the first)."""
        terms = self.sessions()
        term = terms.get(q.get("id") or next(iter(terms.terms), ""))
        if term is None:
            raise HTTPError(404, "no such terminal")
        if not secrets.compare_digest(q.get("token", ""), self.token):
            raise HTTPError(403, "bad terminal token")
        if self.headers.get("Origin") != f"http://{self.headers.get('Host')}":
            raise HTTPError(403, "terminal connections must come from the treedit page")
        key = self.headers.get("Sec-WebSocket-Key")
        if not key or "websocket" not in (self.headers.get("Upgrade") or "").lower():
            raise HTTPError(400, "expected a WebSocket upgrade")
        self.protocol_version = "HTTP/1.1"  # WebKit (the app window) rejects a 101 sent as HTTP/1.0
        self.send_response(101, "Switching Protocols")
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", ws_accept(key))
        self.end_headers()
        self.wfile.flush()
        self.close_connection = True
        try:
            term.serve(self.connection, self.rfile)
        except OSError:
            pass  # the page went away; never answer an upgraded socket with HTTP


def external_terminal(root: Path, env: dict, agent: str) -> str:
    """Open the agent (or a shell) in Ptyxis / GNOME Terminal. The env goes on the command line,
    because these terminals hand new windows to an already running instance."""
    shell = env.get("SHELL") or "/bin/sh"
    keep = [f"{k}={v}" for k, v in env.items() if k.startswith("TREEDIT_")]
    inner = [shell, "-ic", f"{agent}; exec {shell}"] if agent else [shell, "-i"]
    run = ["env", *keep, *inner]
    if shutil.which("ptyxis"):
        cmd = ["ptyxis", "--new-window", "--working-directory", str(root), "--", *run]
    elif shutil.which("gnome-terminal"):
        cmd = ["gnome-terminal", f"--working-directory={root}", "--", *run]
    else:
        raise HTTPError(404, "neither ptyxis nor gnome-terminal is installed")
    subprocess.Popen(
        cmd,
        cwd=str(root),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    return " ".join(cmd[:4])


VENDOR = {
    "xterm.js": "text/javascript; charset=utf-8",
    "xterm.css": "text/css; charset=utf-8",
    "addon-fit.js": "text/javascript; charset=utf-8",
    "marked.js": "text/javascript; charset=utf-8",
    "purify.js": "text/javascript; charset=utf-8",
    "mermaid.js": "text/javascript; charset=utf-8",
}
VENDOR_TYPES = {  # vendored libraries may keep their files in a subfolder (KaTeX's fonts)
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ttf": "font/ttf",
}
PAGE = (resources.files(__package__) / "page.html").read_text("utf-8")


def _ws(
    root: str,
    notes: str,
    ignore: List[str],
    follow_outside: bool,
    no_gitignore: bool = False,
    show: Optional[List[str]] = None,
) -> Workspace:
    r = Path(root).expanduser()
    if not r.is_dir():
        sys.exit(f"treedit: {r} is not a folder")
    n = Path(notes).expanduser() if notes else notes_file(r)
    return Workspace(
        r,
        n,
        DEFAULT_IGNORE + list(ignore or []),
        follow_outside,
        not no_gitignore,
        DEFAULT_SHOW if show is None else show,
    )


def roots_of(root) -> list:
    """The folders to open, once each (a single path is fine too)."""
    return list(dict.fromkeys([root] if isinstance(root, str) else root or ["."]))


class Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], ConnectionError):  # a closed tab is not an error
            super().handle_error(request, client_address)


def find_app():
    """The treedit-app window: $TREEDIT_APP, else treedit-app on PATH, else the newest build in app/target."""
    env = os.environ.get("TREEDIT_APP")
    if env:
        return env if os.access(env, os.X_OK) else None
    hit = shutil.which("treedit-app")
    if hit:
        return hit
    target = Path(__file__).resolve().parents[2] / "app" / "target"
    builds = [
        b
        for b in (target / "release" / "treedit-app", target / "debug" / "treedit-app")
        if b.is_file() and os.access(b, os.X_OK)
    ]
    return str(max(builds, key=lambda b: b.stat().st_mtime)) if builds else None


def free_port(port: int, host: str = "127.0.0.1") -> int:
    """The first port in PORT..PORT+19 that HOST can bind."""
    import socket

    for p in range(port, port + 20):
        with socket.socket() as s:
            try:
                s.bind((host, p))
                return p
            except OSError:
                continue
    sys.exit(f"treedit: no free port in {port}-{port + 19}")


def remote_argv(
    target: str,
    roots: List[str],
    port: int,
    agent: str,
    notes: str,
    ignore: List[str],
    follow_outside: bool,
    no_gitignore: bool,
    show: Optional[List[str]],
    app: bool,
) -> List[str]:
    """ssh argv that runs a headless `treedit open` on TARGET. A forced tty makes the remote server
    get SIGHUP (and stop) when the connection closes; $TREEDIT_REMOTE_CMD overrides `treedit` there."""
    import shlex

    def q(p: str) -> str:  # keep a leading ~ unquoted so the remote shell expands it
        return "~/" + shlex.quote(p[2:]) if p.startswith("~/") and len(p) > 2 else shlex.quote(p)

    cmd = shlex.split(os.environ.get("TREEDIT_REMOTE_CMD") or "treedit")
    words = [shlex.quote(w) for w in cmd] + ["open", *map(q, roots), "--headless", "--port", str(port)]
    if agent:
        words += ["--agent", shlex.quote(agent)]
    if notes:
        words += ["--notes", q(notes)]
    if ignore:
        words += ["--ignore", *map(shlex.quote, ignore)]
    if follow_outside:
        words.append("--follow-outside")
    if no_gitignore:
        words.append("--no-gitignore")
    if show is not None and show != DEFAULT_SHOW:
        words += ["--show", *map(shlex.quote, show)]
    if app:  # the page then handles Ctrl+W / Ctrl+Q (which stop the remote server, and so the window)
        words = ["env", "TREEDIT_IN_APP=1", *words]
    return ["ssh", "-tt", "-o", "ServerAliveInterval=15", target, " ".join(words)]


def open_remote(
    target: str,
    root: List[str],
    port: int,
    browser: bool,
    headless: bool,
    agent: str,
    notes: str,
    ignore: List[str],
    follow_outside: bool,
    no_gitignore: bool,
    show: List[str],
) -> None:
    """Run treedit on TARGET ([user@]host) over ssh, bound to its loopback, and tunnel it to a local port.
    The agent pane runs there; closing the window (or Ctrl+C) closes ssh, which stops the remote server."""
    exe = None if headless or browser else find_app()
    server = subprocess.Popen(
        remote_argv(target, roots_of(root), port, agent, notes, ignore, follow_outside, no_gitignore, show, bool(exe)),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        text=True,
        errors="replace",
    )
    procs, win = [server], None
    try:
        rport = None
        for line in server.stdout:
            line = line.rstrip("\r\n")
            m = re.match(r"\s*open\s+http://[^/]*:(\d+)/", line)
            if m:
                rport = int(m.group(1))
                break
            print(f"{target}: {line}" if line.startswith("treedit ") else line)
        if rport is None:
            sys.exit(f"treedit: the remote treedit on {target} did not start (exit {server.wait()})")
        threading.Thread(target=lambda: [None for _ in server.stdout], daemon=True).start()  # keep draining
        lport = free_port(port)
        procs.append(
            subprocess.Popen(
                ["ssh", "-N", "-o", "ExitOnForwardFailure=yes", "-L", f"127.0.0.1:{lport}:127.0.0.1:{rport}", target],
                stdin=subprocess.DEVNULL,
            )
        )
        url = f"http://127.0.0.1:{lport}/"
        deadline = time.time() + 15
        while True:
            try:
                with urlopen(url + "api/version", timeout=2):
                    break
            except (URLError, OSError):
                if time.time() > deadline or any(p.poll() is not None for p in procs):
                    sys.exit(f"treedit: could not tunnel {url} to {target}:{rport}")
                time.sleep(0.2)
        print(f"  open   {url}  (tunnel to {target}:{rport})")
        if exe:
            win = subprocess.Popen([exe, "--url", url])
            # the remote server stopping (Ctrl+Q in the page) closes the window too
            threading.Thread(
                target=lambda: (server.wait(), win.poll() is None and win.terminate()), daemon=True
            ).start()
            win.wait()
            return
        if not headless and not browser:
            print("  (treedit-app not built - `make app-build` or set TREEDIT_APP; using the browser)")
        print("  (Ctrl+C to stop)")
        if not headless:
            threading.Timer(0.4, webbrowser.open, [url]).start()
        server.wait()
    except KeyboardInterrupt:
        print()
    finally:
        for p in ([win] if win else []) + procs[::-1]:
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(5)
                except subprocess.TimeoutExpired:
                    p.kill()


def open_editor(
    root: List[str],
    port: int,
    host: str,
    browser: bool,
    headless: bool,
    agent: str,
    notes: str,
    ignore: List[str],
    follow_outside: bool,
    no_gitignore: bool,
    show: List[str],
    remote: str = "",
) -> None:
    """Serve the editor on HOST:PORT (next free port if taken) and show it in the treedit-app window.
    Closing the window stops the server. Falls back to the browser when the app is not built.
    Several ROOTs open side by side, each a top-level folder of the tree with its own notes file.
    With --remote [user@]host the ROOTs are paths on that machine, served there and tunnelled over ssh."""
    if remote:
        return open_remote(
            remote, root, port, browser, headless, agent, notes, ignore, follow_outside, no_gitignore, show
        )
    roots = [_ws(r, notes, ignore, follow_outside, no_gitignore, show) for r in roots_of(root)]
    if notes and len(roots) > 1:
        sys.exit("treedit: --notes works with one folder; each opened folder keeps its own notes file")
    ws = roots[0] if len(roots) == 1 else Mounts(roots)
    for w in roots + ([ws.top] if isinstance(ws, Mounts) else []):
        w.actor = os.environ.get("TREEDIT_WHO") or f"{_whoami()} (window)"
    Handler.ws = ws
    Handler.loopback = host in ("127.0.0.1", "localhost", "::1")
    srv = None
    for p in range(port, port + 20):
        try:
            srv = Server((host, p), Handler)
            break
        except OSError:
            continue
    if srv is None:
        sys.exit(f"treedit: no free port in {port}-{port + 19}")
    shown = "127.0.0.1" if host in ("0.0.0.0", "", "::") else host
    url = f"http://{shown}:{srv.server_port}/"
    for w in roots:
        print(f"treedit  {w.root}\n  notes  {w.notes_path}")
    print(f"  open   {url}", flush=True)  # `--remote` reads it through a pipe
    ws.scan()  # baseline for change tracking
    agent = agent or os.environ.get("TREEDIT_AGENT", "")
    Handler.agent = agent
    if Handler.loopback:
        env = {
            **{k: v for k, v in os.environ.items() if k != "TREEDIT_IN_APP"},
            "TERM": "xterm-256color",
            "COLORTERM": "truecolor",
            "TREEDIT_ROOT": str(roots[0].root),
            "TREEDIT_ROOTS": os.pathsep.join(str(w.root) for w in roots),
            "TREEDIT_NOTES": str(roots[0].notes_path),
            "TREEDIT_URL": url,
        }
        Handler.terms = Sessions(str(roots[0].root), env, agent)
        print(f"  agent  {agent or 'shell'} (right pane)")
    exe = None if headless or browser else find_app()
    Handler.app = bool(exe) or os.environ.get("TREEDIT_IN_APP") == "1"
    if exe:
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        win = Handler.window = subprocess.Popen([exe, "--url", url])
        try:
            win.wait()
        except KeyboardInterrupt:
            win.terminate()
            win.wait()
        finally:
            if Handler.terms:
                Handler.terms.stop()
            srv.shutdown()
            srv.server_close()
        return
    if not headless and not browser:
        print("  (treedit-app not built - `make app-build` or set TREEDIT_APP; using the browser)")
    print("  (Ctrl+C to stop)")
    if not headless:
        threading.Timer(0.4, webbrowser.open, [url]).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        if Handler.terms:
            Handler.terms.stop()
        srv.server_close()


def print_tree(
    root: List[str],
    no_counts: bool,
    no_color: bool,
    color: bool,
    notes: str,
    ignore: List[str],
    follow_outside: bool,
    no_gitignore: bool,
    show: List[str],
) -> None:
    """Print the tree with annotations and open feedback as '# ...' comments. On a terminal rows are
    coloured by document size in the tree (dim, default, amber, red; dark grey = no words)."""
    use = not no_color and (color or (sys.stdout.isatty() and not os.environ.get("NO_COLOR")))
    for i, r in enumerate(roots_of(root)):
        sys.stdout.write(
            ("\n" if i else "")
            + _ws(r, notes, ignore, follow_outside, no_gitignore, show).export(counts=not no_counts, color=use)
        )


def _logref(ws) -> str:
    e = ws.last_log
    return f"  (log #{e['seq']})" if e else ""


def _fbref(f: dict) -> dict:
    return {"id": f["id"], "status": f.get("status", "open"), "paths": f["paths"]}


def note_get(
    path: str, root: str, notes: str, ignore: List[str], follow_outside: bool, no_gitignore: bool, show: List[str]
) -> None:
    """Print the user's annotation on PATH ('.' is the root); exit 1 if there is none."""
    key = "/".join(Workspace.parts(path)) or "."
    text = _ws(root, notes, ignore, follow_outside, no_gitignore, show).read_notes().get(key)
    if text is None:
        sys.exit(1)
    emit(text, {"path": key, "annotation": text})


def note_set(
    path: str,
    text: str,
    root: str,
    notes: str,
    ignore: List[str],
    follow_outside: bool,
    no_gitignore: bool,
    show: List[str],
) -> None:
    """Set the annotation on PATH; an empty TEXT removes it. For the user: agents never write annotations."""
    ws = _ws(root, notes, ignore, follow_outside, no_gitignore, show)
    key = ws.norm(path) or "."
    if not text.strip():
        return note_rm(path, root, notes, ignore, follow_outside, no_gitignore, show)
    ws.set_note(key, text)
    emit(f"set annotation on {key}{_logref(ws)}", {"op": "annotation set", "path": key, "log": ws.last_log})


def note_rm(
    path: str, root: str, notes: str, ignore: List[str], follow_outside: bool, no_gitignore: bool, show: List[str]
) -> None:
    """Remove the annotation on PATH; exit 1 if there is none."""
    ws = _ws(root, notes, ignore, follow_outside, no_gitignore, show)
    key = ws.norm(path) or "."
    if key not in ws.read_notes():
        raise HTTPError(404, f"no annotation on {key}")
    ws.set_note(key, "")
    emit(f"removed annotation on {key}{_logref(ws)}", {"op": "annotation rm", "path": key, "log": ws.last_log})


def note_mv(
    src: str,
    dst: str,
    root: str,
    notes: str,
    ignore: List[str],
    follow_outside: bool,
    no_gitignore: bool,
    show: List[str],
) -> None:
    """Re-key the annotations and feedback of SRC (and everything under it) to DST, without touching
    files; exit 1 when nothing is on SRC."""
    ws = _ws(root, notes, ignore, follow_outside, no_gitignore, show)
    ws.move_notes(src, dst, strict=True)
    n = len(ws.last_log["changes"]) if ws.last_log else 0
    s, d = ws.norm(src) or ".", ws.norm(dst) or "."
    emit(
        f"moved annotations and feedback {s} -> {d} ({plural(n, 'change')}){_logref(ws)}",
        {"op": "annotation mv", "src": s, "dst": d, "log": ws.last_log},
    )


def note_ls(
    root: str, notes: str, ignore: List[str], follow_outside: bool, no_gitignore: bool, show: List[str]
) -> None:
    """List every annotation as 'path<TAB>first line'; paths that no longer exist are marked '(gone)'."""
    ws = _ws(root, notes, ignore, follow_outside, no_gitignore, show)
    items = sorted(ws.read_notes().items())
    gone = {k: not (k == "." or os.path.lexists(ws.root / k)) for k, _ in items}
    if JSON_OUT:
        return emit("", [{"path": k, "annotation": v, "gone": gone[k]} for k, v in items])
    for k, v in items:
        print(f"{k}\t{(v.strip().splitlines() or [''])[0]}{'  (gone)' if gone[k] else ''}")


def new_paths(
    paths: List[str],
    exist_ok: bool,
    dry_run: bool,
    root: str,
    notes: str,
    ignore: List[str],
    follow_outside: bool,
    no_gitignore: bool,
    show: List[str],
) -> None:
    """Create each PATH and every missing parent folder in one go. The last name decides the kind:
    with an extension (`note.md`, `pkg/a.xx`) it is a file, without one (`pkg`, `a/b`) a folder;
    a trailing slash always asks for a folder (`v1.0/`). Prints one line per entry,
    'created dir  a/' or 'created file a/b.txt' ('would create' with --dry-run), then the log entry
    that `treedit undo` reverts. An existing PATH is an error unless --exist-ok (then 'exists ...');
    a parent that is a file is always an error. Everything is checked before anything is written."""
    ws = _ws(root, notes, ignore, follow_outside, no_gitignore, show)
    rep = new_report(*ws.create_paths(paths, exist_ok, dry_run), dry_run)
    emit("\n".join(rep["lines"]), {k: v for k, v in rep.items() if k != "lines"})


def log_ls(
    limit: int, root: str, notes: str, ignore: List[str], follow_outside: bool, no_gitignore: bool, show: List[str]
) -> None:
    """The change log of annotations, feedback and `treedit new`: who changed what, when, newest last."""
    ws = _ws(root, notes, ignore, follow_outside, no_gitignore, show)
    events = ws.read_log()[-limit:] if limit else ws.read_log()
    if JSON_OUT:
        return emit("", events)
    undone = {e.get("undoes") for e in ws.read_log()}
    for e in events:
        what = ", ".join(change_label(c) for c in e["changes"]) or "-"
        extra = f" #{e['undoes']}" if e.get("undoes") else ""
        mark = "  (undone)" if e["seq"] in undone else ""
        print(f"#{e['seq']}  {e['at']}  {e['who']}  {e['op']}{extra}: {what}{mark}")


def change_label(c: dict) -> str:
    verb = "added" if c["before"] is None else "removed" if c["after"] is None else "changed"
    if c["kind"] == "note":
        return f"annotation {c['key']} {verb}"
    if c["kind"] == "fb":
        return f"feedback #{c['id']} {verb}"
    return f"{c['type']} {c['path']} {'created' if verb == 'added' else verb}"


def undo_cmd(
    seq: int, root: str, notes: str, ignore: List[str], follow_outside: bool, no_gitignore: bool, show: List[str]
) -> None:
    """Revert the latest change-log entry not yet undone (or SEQ), only if what it wrote is unchanged.
    For `treedit new`: removes the files it created while still empty, and folders while empty."""
    ws = _ws(root, notes, ignore, follow_outside, no_gitignore, show)
    e = ws.undo(seq or None)
    what = ", ".join(change_label(c) for c in e["changes"]) or "nothing left to change"
    emit(f"undid #{e['undoes']}: {what}  (log #{e['seq']})", {"op": "undo", "log": e})


def fb_ls(
    all: bool, root: str, notes: str, ignore: List[str], follow_outside: bool, no_gitignore: bool, show: List[str]
) -> None:
    """List feedback for the agent to act on: id, status, path(s), lines, the quoted code, the
    request and any reply. Open items only unless --all. Line numbers follow the quoted code."""
    items = _ws(root, notes, ignore, follow_outside, no_gitignore, show).refresh_anchors()
    if JSON_OUT:
        return emit("", [f for f in items if all or f.get("status") != "done"])
    for f in items:
        if f.get("status") == "done" and not all:
            continue
        print(f"{fb_label(f)[2:]}  {f.get('status', 'open')}  {', '.join(f['paths'])}")
        for ln in (f.get("quote") or "").split("\n") if f.get("quote") else []:
            print(f"    | {ln}")
        for ln in f["text"].splitlines():
            print(f"    {ln}")
        if f.get("reply"):
            print("    reply: " + "\n           ".join(f["reply"].splitlines()))
        print()


def fb_add(
    text: str,
    paths: List[str],
    lines: str,
    root: str,
    notes: str,
    ignore: List[str],
    follow_outside: bool,
    no_gitignore: bool,
    show: List[str],
) -> None:
    """Add feedback on one or more existing paths; --lines A-B anchors it to lines of a single file
    (within the file). Prints '#ID added on PATHS'."""
    ws = _ws(root, notes, ignore, follow_outside, no_gitignore, show)
    for p in paths:
        if not os.path.lexists(ws.node_path(p)):
            raise HTTPError(404, f"{ws.norm(p) or '.'} not found")
    span, quote = None, ""
    if lines:
        a, _, b = lines.partition("-")
        try:
            span = [int(a), int(b or a)]
        except ValueError:
            raise HTTPError(400, f"--lines must be A-B, not {lines!r}") from None
        if len(paths) != 1:
            raise HTTPError(400, "line comments attach to exactly one file")
        t = ws.target_path(paths[0])
        if not t.is_file():
            raise HTTPError(400, f"{ws.norm(paths[0])} is not a file")
        body = decode(t.read_bytes()) or ""
        n = len(body.split("\n")) - (1 if body.endswith("\n") else 0)
        if not 1 <= span[0] <= span[1] <= n:
            raise HTTPError(400, f"lines {lines} out of range: {ws.norm(paths[0])} has {plural(n, 'line')}")
        quote = "\n".join(body.split("\n")[span[0] - 1 : span[0] - 1 + min(QUOTE_LINES, span[1] - span[0] + 1)])
    f = ws.add_feedback(paths, text, span, quote)
    emit(f"#{f['id']} added on {', '.join(f['paths'])}{_logref(ws)}", {"op": "fb add", **_fbref(f), "log": ws.last_log})


def fb_reply(
    id: int,
    text: str,
    done: bool,
    root: str,
    notes: str,
    ignore: List[str],
    follow_outside: bool,
    no_gitignore: bool,
    show: List[str],
) -> None:
    """Answer feedback ID (what was changed, or why not); --done also resolves it."""
    ws = _ws(root, notes, ignore, follow_outside, no_gitignore, show)
    f = ws.update_feedback(id, "fb reply", reply=text, status="done" if done else None)
    emit(f"#{id} replied{', done' if done else ''}{_logref(ws)}", {"op": "fb reply", **_fbref(f), "log": ws.last_log})


def fb_done(
    id: int, root: str, notes: str, ignore: List[str], follow_outside: bool, no_gitignore: bool, show: List[str]
) -> None:
    """Mark feedback ID done."""
    ws = _ws(root, notes, ignore, follow_outside, no_gitignore, show)
    f = ws.update_feedback(id, "fb done", status="done")
    emit(f"#{id} done{_logref(ws)}", {"op": "fb done", **_fbref(f), "log": ws.last_log})


def fb_reopen(
    id: int, root: str, notes: str, ignore: List[str], follow_outside: bool, no_gitignore: bool, show: List[str]
) -> None:
    """Mark feedback ID open again."""
    ws = _ws(root, notes, ignore, follow_outside, no_gitignore, show)
    f = ws.update_feedback(id, "fb reopen", status="open")
    emit(f"#{id} reopened{_logref(ws)}", {"op": "fb reopen", **_fbref(f), "log": ws.last_log})


def fb_rm(
    id: int, root: str, notes: str, ignore: List[str], follow_outside: bool, no_gitignore: bool, show: List[str]
) -> None:
    """Delete feedback ID; the change log keeps it, so `treedit fb restore ID` brings it back."""
    ws = _ws(root, notes, ignore, follow_outside, no_gitignore, show)
    ws.delete_feedback(id)
    emit(
        f"#{id} removed{_logref(ws)} (restore: treedit fb restore {id})", {"op": "fb rm", "id": id, "log": ws.last_log}
    )


def fb_restore(
    id: int, root: str, notes: str, ignore: List[str], follow_outside: bool, no_gitignore: bool, show: List[str]
) -> None:
    """Bring back deleted feedback ID from the change log."""
    ws = _ws(root, notes, ignore, follow_outside, no_gitignore, show)
    f = ws.restore_feedback(id)
    emit(f"#{id} restored{_logref(ws)}", {"op": "fb restore", **_fbref(f), "log": ws.last_log})


def sync_tree(
    root: str,
    notes: str,
    ignore: List[str],
    follow_outside: bool,
    no_gitignore: bool,
    show: List[str],
    message: str,
    no_commit: bool,
    no_push_conflict: bool,
) -> None:
    """Sync ROOT's repositories with their remotes: commit local edits (unless --no-commit), pull
    with rebase (merging .treenotes.json conflicts), and push. A conflict in any other file is
    committed with its markers and pushed for the remote (usually a bot) to resolve, unless
    --no-push-conflict asks to abort and report it instead."""
    results = _ws(root, notes, ignore, follow_outside, no_gitignore, show).sync(
        not no_commit, message, not no_push_conflict
    )
    failed = 0
    for r in results:
        print(f"{r['name']}  {r['repo']}" + (f"  [{r['upstream']}]" if r["upstream"] else ""))
        if not r["ok"]:
            failed += 1
            detail = f" ({', '.join(r['conflicts'])})" if r["conflicts"] else ""
            print(f"  {r['error']}{detail}")
            continue
        bits = []
        if r["committed"]:
            bits.append(f"committed {plural(r['committed'], 'file')}")
        bits.append(f"pulled {plural(r['incoming'], 'commit')}" if r["incoming"] else "nothing to pull")
        if r["notes"]:
            bits.append(f"merged {plural(r['notes'], 'notes file')}")
        if r["published"]:
            bits.append("pushed conflict: " + ", ".join(r["published"]))
        unresolved = [f for f in _conflict_files(Path(r["repo"])) if f not in r["published"]]
        if unresolved:
            bits.append("conflict: " + ", ".join(unresolved))
        bits.append(f"pushed {plural(r['pushed'], 'commit')}" if r["pushed"] else "nothing to push")
        print("  " + ", ".join(bits))
    if failed:
        sys.exit(1)


def show_context(url: str) -> None:
    """Print what the user has selected in the treedit window: paths, and the line span with its
    quoted text when lines are selected. Inside the agent pane the window's URL is in $TREEDIT_URL."""
    base = (url or os.environ.get("TREEDIT_URL") or "http://127.0.0.1:8765/").rstrip("/")
    try:
        with urlopen(base + "/api/context", timeout=3) as r:
            ctx = json.loads(r.read())
    except (URLError, OSError, ValueError) as e:
        sys.exit(f"treedit: no treedit window at {base} ({e})")
    paths = ctx.get("paths") or []
    if not paths:
        print("nothing selected")
        return
    where = ""
    if ctx.get("lines"):
        a, b = ctx["lines"]
        where = f" L{a}" + (f"-{b}" if b != a else "")
    for p in paths:
        print(p + (where if p == (ctx.get("focus") or paths[0]) else ""))
    for ln in (ctx.get("quote") or "").split("\n") if ctx.get("quote") else []:
        print(f"    | {ln}")


def show_edits(
    url: str, root: str, notes: str, ignore: List[str], follow_outside: bool, no_gitignore: bool, show: List[str]
) -> None:
    """The user's own edits, for an agent to keep apart from its work: unsaved drafts from the editor
    (shown as diffs against the file they started from) and, when the window is running, the files
    the user saved in the editor recently. Commit saved ones as the user's before your own work."""
    ws = _ws(root, notes, ignore, follow_outside, no_gitignore, show)
    now = time.time()

    def age(at) -> str:
        m = int((now - (at or now)) // 60)
        return "just now" if m < 1 else f"{m} min ago" if m < 60 else f"{m // 60} h ago"

    drafts = ws.read_drafts()
    print(f"unsaved in the editor ({len(drafts)}):" if drafts else "unsaved in the editor: none")
    for path, d in sorted(drafts.items()):
        print(f"  {path}  (draft, {age(d.get('at'))})")
        body = d.get("diff") if d.get("diff") is not None else "(file too large to diff; whole new text kept)"
        for ln in body.rstrip("\n").splitlines():
            print(f"    {ln}")
    base = (url or os.environ.get("TREEDIT_URL") or "").rstrip("/")
    if not base:
        print("saved in the editor: unknown (no treedit window; set $TREEDIT_URL or --url)")
        return
    try:
        with urlopen(f"{base}/api/changes?{urlencode({'root': str(ws.root)})}", timeout=3) as r:
            data = json.loads(r.read())
    except (URLError, OSError, ValueError):
        print(f"saved in the editor: unknown (no treedit window at {base})")
        return
    if data.get("root") != str(ws.root):
        print(f"saved in the editor: unknown (the window at {base} shows {data.get('root')})")
        return
    mine = sorted((k, v) for k, v in data.get("changes", {}).items() if v.get("by") == "you")
    print(f"saved in the editor ({len(mine)}):" if mine else "saved in the editor: none recently")
    for path, v in mine:
        print(f"  {path}  ({age(v.get('at'))})")


SKILL_HEAD = """---
name: treedit
description: Use when working in a project the user reviews with treedit (a .treenotes.json exists or $TREEDIT_ROOT is set) - read the user's annotations (`treedit annotation ls`) and open feedback (`treedit fb ls`) on files, lines and the tree structure, act on it, commit the user's edits and your own work separately with git, and on an "agent roll" or a Roll queue message pick up the user's manual edits and do light housekeeping (frontmatter, names, spelling/grammar, doubled text) (`treedit edits` shows the user's saved and unsaved edits), give independent queue items to sub-agents when the harness has them, answer each item with `treedit fb reply ID "what changed (hash)" --done`; `treedit context` shows what the user has selected. Never write annotations.
---
"""
SKILL_WORKFLOW = """
Reviewing with the user (they see the tree, your replies and every file change live in the treedit window):
1. `treedit fb ls` - open feedback: id, path(s), line span with the quoted code, and the request.
   Run it in the tree root, or add `-C "$TREEDIT_ROOT"`. Several folders open in one window:
   `$TREEDIT_ROOTS` lists them (separated by `:`); each keeps its own annotations and feedback, so run
   `fb ls`, `edits` and `annotation ls` in each (`-C <folder>`). In the window and in `treedit context`
   their paths start with the folder's name, and feedback ids read `name:N` (`N` for the CLI).
   Feedback on the top level or on paths in several folders, and the annotation on the top level,
   live in the folders' common parent (where the pane starts): plain `treedit fb ls` there, with
   paths relative to it (ids `*:N` in the window).
2. `treedit context` - what the user has selected in the window right now (paths, lines).
3. Git keeps every diff attributable - the user's or yours - whether the user saved it or not:
   a. Before you start, and again before each commit: `git status` and `treedit edits`.
      `treedit edits` lists the user's own edits: files they saved in the editor, and unsaved drafts
      (as diffs) still open in the window.
   b. The user's saved edits that are not committed yet: commit them first, on their own, as theirs:
      `git add <their paths>` then `git commit -m "user: <what they changed>"`. Never mix them into
      your commits and never revert them.
   c. Unsaved drafts are input, not untouchable work in progress: they may be finished points the
      user never saved. When you edit a file that has a draft, read its diff (`treedit edits`) and
      merge every new point from it into your edit - keep the user's wording where you can, and
      carry over no doubled blocks. Write the result to disk yourself; don't leave a draft out
      because it is unsaved. Say in your commit and reply that the draft is included
      (`agent: <what changed>, with the user's unsaved draft (treedit #ID)`), so the user can load
      the disk version in the window and let the draft go.
   d. Your own work: one commit per feedback item, staging only the files you changed
      (`git add <path>...`, never `git add -A`):
      `git commit -m "agent: <what changed> (treedit #ID)"`.
   e. Commit in the repository that holds the file (a nested `notes/` repo is its own repository).
      Never amend, rebase or reset, and never `git push` by hand. Not a git repository? Ask the
      user before `git init`. On a remote checkout, `treedit sync --no-commit` sends your commits
      and brings the user's in (see Remote bot below).
   f. After anything that merges (`git merge`, `pull`, `stash pop`, `cherry-pick`, resolving a
      conflict), read each merged file back in full, not just the diff. Merges sometimes keep both
      sides of a block that differ only slightly, leaving near-duplicate text: a paragraph, function,
      list item or heading twice with a small change. Keep the right version (usually the newer or
      fuller one), remove the other, and say in your reply what you dropped.
4. Then answer: `treedit fb reply ID "<what changed> (abc1234)" --done` with your commit's short hash.
   Not doing it, or unsure? Reply without --done and say why, or ask.
5. Annotations are the user's standing comments on files and folders (`treedit annotation ls`,
   also the `# ...` comments in `treedit print`). Read them as context and instructions. Never add,
   edit or move them: they are the user's channel to you, not a place to describe the tree.
   Answer through `treedit fb reply` instead.
Annotations and feedback live in .treenotes.json (under notes/ when that folder is present); use the CLI rather than editing that file.
Every change to them, and every `treedit new`, is appended to .treenotes.log.jsonl: `treedit log` shows who
changed what (set $TREEDIT_WHO, e.g. agent:claude, to name yourself), `treedit undo [SEQ]` reverts an entry,
`treedit fb restore ID` brings back removed feedback. Add `--json` to a command for machine output.

Agent roll - when the user asks you to "roll" (pick up their manual edits and act on them):
1. `git status` and `treedit edits`; commit the user's saved edits as theirs first (3b).
2. Housekeeping on the files they touched, then a separate commit `agent: housekeeping (<files>)`,
   so their own diff and your tidy-up stay apart. Files with unsaved drafts: merge the draft in
   first (3c), then tidy the result.
   - Frontmatter: add or repair it where the file type expects it (a SKILL.md needs `name` and
     `description`); follow the convention of neighbouring files and invent no fields.
   - Names: when a new file or folder has a placeholder or unclear name, propose a better one in
     your reply; rename (`git mv`) only once the user agrees.
   - Language: fix spelling, grammar and punctuation in their prose with a light touch - keep their
     voice, terms and meaning. Never change code, verbatim quotes, citations or code blocks.
   - Doubled text: remove accidental duplicates - a word typed twice ("the the"), a sentence or
     paragraph pasted twice, a repeated heading, list item or frontmatter key. When two near-copies
     differ, keep the fuller one and say in your summary what you dropped.
3. Then work through the queue items (see Roll queue below) and `treedit fb ls` as above, and end
   with a short summary of what you did.

Roll queue - the window's Roll queue sends one message listing the user's new work since the last
roll: saved edits, unsaved drafts, changed annotations and open feedback, minus the items the user
held back. Treat that list as the work queue, and use sub-agents for breadth when your harness has
them (Claude Code: the Task tool):
1. Split the list into independent items; group only items that touch the same file or depend on
   each other. One sub-agent per independent item or group is enough.
2. Brief each sub-agent with the path, the user's edit or draft text or the feedback id and request,
   the conventions in this skill, and the boundary: it may read and edit, but must not commit, push
   or write annotations; it returns the files it changed and a short summary. For a question-only
   feedback item, a read-only sub-agent that drafts the answer is fine.
3. Keep git and treedit in the parent: run the sub-agents, then stage and commit each item on its
   own (`agent: <what changed> (treedit #ID)`), merge any draft into the file, and only then
   `treedit fb reply ID "<what changed> (hash)" --done`. Never let parallel sub-agents commit,
   rebase, pull or push at the same time.
4. A small queue (one item, or everything in one file) is faster done directly; sub-agents are for
   independent breadth, not ceremony. Leave a held item alone: it is not in this roll and will be
   in the next queue.
5. If a sub-agent cannot finish an item, the parent replies without --done and says why.

Loop roll - the same roll repeated every few minutes (in Claude Code: `/loop 3m ...`), while the user
keeps editing. Each tick handles the queue items and feedback new since the last tick; a quiet tick
(no new edits, no open feedback) makes no commits and answers in one line. The user ends the loop
when they are done.

Remote bot - when the user runs treedit on another machine and you work in a clone:
1. At the start and after your commits, run `treedit sync --no-commit`. It commits nothing, pulls
   their latest commits and feedback, rebases your commits on top, and pushes them. A conflicting
   .treenotes.json is merged entry by entry, so their new feedback and your replies both survive.
2. The user's Sync pushes a work-file conflict for you to resolve: `treedit sync` reports
   `conflict: <files>` (and `/api/sync` sets `state: "conflict"` with `conflicts: [<files>]`)
   whenever any tracked file still contains unresolved conflict markers. Read every listed file in
   full, keep both sides where they belong, remove all `<<<<<<<`, `=======` and `>>>>>>>` markers,
   run the checks, then commit `agent: resolve sync conflict (<files>)` and sync again.
3. Run it from the repository root (or `-C <folder>`). Never force, reset or push by hand.
"""


def skill_text() -> str:
    return SKILL_HEAD + "\n" + app.stub_text().rstrip() + "\n" + SKILL_WORKFLOW


def skill_show() -> None:
    """Print the treedit agent skill (SKILL.md)."""
    sys.stdout.write(skill_text())


def skill_install(claude: bool, hermes: bool, dir: str) -> None:
    """Write SKILL.md to ~/.claude/skills/treedit and/or ~/.hermes/skills/treedit. With no flag,
    install for each agent whose home folder exists; --dir writes to DIR/treedit instead."""
    home = Path.home()
    if dir:
        targets = [Path(dir).expanduser()]
    else:
        pick = [(claude, home / ".claude"), (hermes, home / ".hermes")]
        targets = [h / "skills" for want, h in pick if want] or [h / "skills" for _, h in pick if h.is_dir()]
    if not targets:
        sys.exit("treedit: neither ~/.claude nor ~/.hermes exists; use --dir")
    for t in targets:
        atomic_write(t / "treedit" / "SKILL.md", skill_text().encode("utf-8"))
        print(t / "treedit" / "SKILL.md")


ROOT = argument(name="root", arg_type=str, nargs="*", default=["."], help="folder(s) to open")
NOTE_ROOT = option(flags=["--root", "-C"], arg_type=str, default=".", help="tree root")
SHARED = [
    option(
        flags=["--show"],
        arg_type=str,
        nargs="*",
        default=DEFAULT_SHOW,
        help="paths kept visible though .gitignore hides them",
    ),
    option(flags=["--no-gitignore"], flag=True, help="show what .gitignore hides"),
    option(
        flags=["--notes"],
        arg_type=str,
        default="",
        help=f"notes file (empty: notes/{NOTES_NAME} when a notes folder is present, else ROOT/{NOTES_NAME})",
    ),
    option(flags=["--ignore"], arg_type=str, nargs="*", default=[], help="extra name globs to hide"),
    option(flags=["--follow-outside"], flag=True, help="allow symlink targets outside the root"),
]
FB_ID = argument(name="id", arg_type=int, help="feedback number (#N)")
NOTE_PATH = argument(name="path", arg_type=str, help="path relative to the root ('.' = root)")

app = cli(
    name="treedit",
    help="Review a directory tree with an agent: annotate files and folders, leave feedback (also on lines), "
    "see it coloured by word count; agents read both and answer feedback from the CLI.",
    version=__version__,
    subgroups=[
        cli(
            name="open",
            help="Open the editor window (edit files, notes, feedback, live refresh).",
            callback=open_editor,
            arguments=[ROOT],
            options=[
                *SHARED,
                option(flags=["--port", "-p"], arg_type=int, default=8765, help="port (next free one if taken)"),
                option(flags=["--host"], arg_type=str, default="127.0.0.1", help="interface to bind"),
                option(flags=["--browser"], flag=True, help="use the web browser instead of the app window"),
                option(flags=["--headless"], flag=True, help="only serve; open no window"),
                option(
                    flags=["--remote", "-r"],
                    arg_type=str,
                    default="",
                    help="[user@]host: open ROOT on that machine (it needs treedit), tunnelled over ssh",
                ),
                option(
                    flags=["--agent", "-a"],
                    arg_type=str,
                    default="",
                    help="command for the right-hand pane, e.g. claude or 'hermes --skills treedit' "
                    "(default $TREEDIT_AGENT, else a shell)",
                ),
            ],
        ),
        cli(
            name="print",
            help="Print the annotated tree, coloured by word count per level.",
            callback=print_tree,
            arguments=[ROOT],
            options=[
                *SHARED,
                option(flags=["--no-counts"], flag=True, help="omit line/word counts"),
                option(flags=["--no-color"], flag=True, help="never colour"),
                option(flags=["--color"], flag=True, help="colour even when not a terminal"),
            ],
        ),
        group(
            name="annotation",
            help="The user's comments on files and folders, for the agent to read.",
            options=[NOTE_ROOT, *SHARED],
            commands=[
                command(name="get", help="Print one annotation.", callback=note_get, arguments=[NOTE_PATH]),
                command(
                    name="set",
                    help="Set or clear one (user only).",
                    callback=note_set,
                    arguments=[NOTE_PATH, argument(name="text", arg_type=str, help="annotation ('' clears)")],
                ),
                command(
                    name="mv",
                    help="Move annotations to a new path.",
                    callback=note_mv,
                    arguments=[argument(name="src", arg_type=str), argument(name="dst", arg_type=str)],
                ),
                command(name="rm", help="Remove one (user only).", callback=note_rm, arguments=[NOTE_PATH]),
                command(name="ls", help="List all annotations.", callback=note_ls),
            ],
        ),
        cli(
            name="new",
            help="Create files and folders at any depth, with every missing parent.",
            callback=new_paths,
            arguments=[
                argument(
                    name="paths",
                    arg_type=str,
                    nargs="+",
                    help="paths relative to the root; an extension makes a file, no extension a folder",
                )
            ],
            options=[
                NOTE_ROOT,
                *SHARED,
                option(flags=["--exist-ok", "-e"], flag=True, help="an existing path is fine, not an error"),
                option(flags=["--dry-run", "-n"], flag=True, help="only print what would be created"),
            ],
        ),
        cli(
            name="log",
            help="The change log: who changed which annotation, feedback or created path, and when.",
            callback=log_ls,
            options=[
                NOTE_ROOT,
                *SHARED,
                option(flags=["--limit", "-n"], arg_type=int, default=0, help="only the last N entries (0: all)"),
            ],
        ),
        cli(
            name="undo",
            help="Revert the latest change-log entry, or SEQ, if it is unchanged since.",
            callback=undo_cmd,
            arguments=[argument(name="seq", arg_type=int, nargs="?", default=0, help="log entry (default: latest)")],
            options=[NOTE_ROOT, *SHARED],
        ),
        cli(
            name="edits",
            help="The user's own edits: unsaved drafts (diffs) and files saved in the editor.",
            callback=show_edits,
            options=[
                NOTE_ROOT,
                *SHARED,
                option(flags=["--url"], arg_type=str, default="", help="window URL (default $TREEDIT_URL)"),
            ],
        ),
        cli(
            name="sync",
            help="Sync with the remote: commit local edits, pull the other side's work, push yours.",
            callback=sync_tree,
            options=[
                NOTE_ROOT,
                *SHARED,
                option(
                    flags=["--message", "-m"],
                    arg_type=str,
                    default="user: treedit sync",
                    help="commit message for local edits (when they are committed)",
                ),
                option(flags=["--no-commit"], flag=True, help="push only commits already made"),
                option(
                    flags=["--no-push-conflict"],
                    flag=True,
                    help="on a work-file conflict, abort and report instead of pushing the markers",
                ),
            ],
        ),
        cli(
            name="context",
            help="What the user has selected in the treedit window.",
            callback=show_context,
            options=[option(flags=["--url"], arg_type=str, default="", help="window URL (default $TREEDIT_URL)")],
        ),
        group(
            name="skill",
            help="The agent skill that teaches Claude Code / Hermes to use treedit.",
            commands=[
                command(name="show", help="Print SKILL.md.", callback=skill_show),
                command(
                    name="install",
                    help="Install SKILL.md for Claude Code / Hermes.",
                    callback=skill_install,
                    options=[
                        option(flags=["--claude"], flag=True, help="~/.claude/skills"),
                        option(flags=["--hermes"], flag=True, help="~/.hermes/skills"),
                        option(flags=["--dir"], arg_type=str, default="", help="another skills folder"),
                    ],
                ),
            ],
        ),
        group(
            name="fb",
            help="Feedback for the agent: list it, answer it, resolve it.",
            options=[NOTE_ROOT, *SHARED],
            commands=[
                command(
                    name="ls",
                    help="List open feedback.",
                    callback=fb_ls,
                    options=[option(flags=["--all", "-a"], flag=True, help="include done items")],
                ),
                command(
                    name="add",
                    help="Add feedback on paths.",
                    callback=fb_add,
                    arguments=[argument(name="text", arg_type=str), argument(name="paths", arg_type=str, nargs="+")],
                    options=[option(flags=["--lines", "-l"], arg_type=str, default="", help="A-B (one file)")],
                ),
                command(
                    name="reply",
                    help="Reply to feedback.",
                    callback=fb_reply,
                    arguments=[FB_ID, argument(name="text", arg_type=str)],
                    options=[option(flags=["--done", "-d"], flag=True, help="also mark it done")],
                ),
                command(name="done", help="Mark feedback done.", callback=fb_done, arguments=[FB_ID]),
                command(name="reopen", help="Reopen feedback.", callback=fb_reopen, arguments=[FB_ID]),
                command(name="rm", help="Delete feedback (recoverable).", callback=fb_rm, arguments=[FB_ID]),
                command(name="restore", help="Restore deleted feedback.", callback=fb_restore, arguments=[FB_ID]),
            ],
        ),
    ],
)


def main(argv=None):
    global JSON_OUT
    if argv is not None:
        sys.argv = ["treedit", *argv]
    # --json after a command means machine output; alone (or -j) it stays treeparse's schema dump.
    args = sys.argv[1:]
    JSON_OUT = "--json" in args and any(not a.startswith("-") for a in args)
    if JSON_OUT:
        sys.argv = [sys.argv[0], *(a for a in args if a != "--json")]
    try:
        app.run()
    except HTTPError as e:
        sys.exit(f"treedit: {e.msg}")
    except BrokenPipeError:  # e.g. `treedit print | head`
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        sys.exit(1)


if __name__ == "__main__":
    main()
