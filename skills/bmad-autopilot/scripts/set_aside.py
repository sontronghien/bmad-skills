#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# ///
"""set_aside: keep a run's children on a clean tree without touching anyone's uncommitted work for good.

The agent runs this script (it never reads it). Usage:

  set_aside.py save    --repo <dir> --run <run-id>
  set_aside.py restore --repo <dir> --run <run-id>
  set_aside.py list    --repo <dir>

save: when the working tree has uncommitted changes (tracked or untracked; ignored files are never touched), stashes
them all as `bmad-autopilot <run-id> #<n>` and confirms the tree is clean afterwards. Saving again in the same run adds
the next stash; a clean tree is a no-op.
  {"stashed": bool, "paths": [...], "base": "<HEAD sha>", "clean": bool}

restore: finds the run's stashes by their message (indexes shift, so never by number) and takes them oldest first.
A stash none of whose paths changed since it was made (in a commit since its base, or in the working tree now) is
popped; any other is left in place, so nothing of either side is lost, and reported for a person to resolve.
`restored` is true only when no stash of the run is left; `stashes` lists those left, `how` the commands to apply them.
  {"found": bool, "restored": bool, "stashes": [...], "paths": [...], "overlap": [...], "how": "<command>"}

list: every stash this skill made.  {"stashes": [{"stash", "run", "message"}]}

Output is one JSON object on stdout. Exit 0 on success; 2 on a usage error; 1 when git fails or `save` leaves the tree
dirty, with "error" in the JSON (plus "remaining" for a dirty save, and for a failed restore "failed",
"restored_stashes", "stashes", "paths" and "overlap", since the tree may then hold a partly applied stash).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys

PREFIX = "bmad-autopilot "


class GitError(RuntimeError):
    def __init__(self, message: str, **details):
        super().__init__(message)
        self.details = details


def git(repo: str, *args: str, check: bool = True) -> str:
    proc = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise GitError(f"git {' '.join(args)}: {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout


def dirty_paths(repo: str) -> list[str]:
    out = git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    paths, entries, i = [], out.split("\0"), 0
    while i < len(entries):
        entry = entries[i]
        if not entry:
            i += 1
            continue
        status, path = entry[:2], entry[3:]
        paths.append(path)
        if "R" in status or "C" in status:
            i += 1  # the rename's source path follows
        i += 1
    return sorted(set(paths))


def autopilot_stashes(repo: str) -> list[dict]:
    out = git(repo, "stash", "list", "--format=%gd%x00%s")
    found = []
    for line in out.splitlines():
        ref, _, subject = line.partition("\0")
        marker = subject.find(PREFIX)
        if marker != -1:
            run = subject[marker + len(PREFIX):].split()[0] if subject[marker + len(PREFIX):].split() else ""
            found.append({"stash": ref, "run": run, "message": subject})
    return found


def stash_paths(repo: str, ref: str) -> list[str]:
    paths = set(git(repo, "diff", "--name-only", f"{ref}^1", ref).split("\n"))
    untracked = git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^3", check=False).strip()
    if untracked:
        paths |= set(git(repo, "ls-tree", "-r", "--name-only", untracked).split("\n"))
    return sorted(p for p in paths if p)


def save(repo: str, run: str) -> dict:
    paths = dirty_paths(repo)
    base = git(repo, "rev-parse", "HEAD").strip()
    if not paths:
        return {"stashed": False, "paths": [], "base": base, "clean": True}
    seq = len([s for s in autopilot_stashes(repo) if s["run"] == run]) + 1
    git(repo, "stash", "push", "--include-untracked", "-m", f"{PREFIX}{run} #{seq}")
    remaining = dirty_paths(repo)
    if remaining:
        raise GitError("tree not clean after stash", remaining=remaining)
    return {"stashed": True, "paths": paths, "base": base, "clean": True}


def restore_one(repo: str, ref: str) -> dict:
    paths = stash_paths(repo, ref)
    base = git(repo, "rev-parse", f"{ref}^1").strip()
    changed = set(git(repo, "diff", "--name-only", base, "HEAD").split("\n")) | set(dirty_paths(repo))
    overlap = sorted(p for p in paths if p in changed)
    if overlap:
        return {"restored": False, "paths": paths, "overlap": overlap}
    git(repo, "stash", "pop", ref)
    return {"restored": True, "paths": paths, "overlap": []}


def restore(repo: str, run: str) -> dict:
    """Restore every stash of the run, oldest first; a stash left in place keeps its message, so `list` finds it."""
    count = len([s for s in autopilot_stashes(repo) if s["run"] == run])
    if not count:
        return {"found": False, "restored": False, "stashes": [], "paths": [], "overlap": [], "how": ""}
    paths, overlap, kept, restored = [], [], [], []
    for _ in range(count):
        mine = [s for s in autopilot_stashes(repo) if s["run"] == run and s["message"] not in kept]
        if not mine:
            break
        oldest = mine[-1]
        try:
            one = restore_one(repo, oldest["stash"])
        except GitError as exc:
            left = [s["stash"] for s in autopilot_stashes(repo) if s["run"] == run]
            raise GitError(
                f"{exc}; the tree may hold a partly applied {oldest['message']}",
                failed=oldest["message"], restored_stashes=restored, stashes=left,
                paths=sorted(set(paths)), overlap=sorted(set(overlap)),
            ) from exc
        paths += one["paths"]
        overlap += one["overlap"]
        if one["restored"]:
            restored.append(oldest["message"])
        else:
            kept.append(oldest["message"])
    left = [s["stash"] for s in autopilot_stashes(repo) if s["run"] == run]
    return {
        "found": True,
        "restored": not left,
        "restored_stashes": restored,
        "stashes": left,
        "paths": sorted(set(paths)),
        "overlap": sorted(set(overlap)),
        "how": "; ".join(f"git stash pop {ref}" for ref in left) + ("  # then resolve the overlapping files"
                                                                       if left else ""),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=["save", "restore", "list"])
    ap.add_argument("--repo", required=True)
    ap.add_argument("--run")
    args = ap.parse_args(argv)
    if args.action != "list" and not args.run:
        print("--run is required for save and restore", file=sys.stderr)
        return 2
    try:
        if args.action == "save":
            result = save(args.repo, args.run)
        elif args.action == "restore":
            result = restore(args.repo, args.run)
        else:
            result = {"stashes": autopilot_stashes(args.repo)}
    except GitError as exc:
        print(json.dumps({"error": str(exc), **getattr(exc, "details", {})}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
