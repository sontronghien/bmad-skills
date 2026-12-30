#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# ///
"""Print the tickets and backlog items a BMad v7 project still has to build, as Markdown tables.

Reads through the project's own `_bmad/method/scripts/tickets.py`, so folders, ids and statuses are the
ones BMad uses. No network, no writes. Exit 1 with a reason when the tickets cannot be read.
"""
import argparse
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

READER = Path("_bmad") / "method" / "scripts" / "tickets.py"
CLOSED = {"done", "dropped"}
# Closest to finished first; a status not listed (a tracker's own wording) sorts last but is still printed.
ORDER = ["in-progress", "in-review", "review", "built", "blocked", "ready-for-dev", "draft", "backlog", "planned"]


class Unreadable(Exception):
    pass


def project_root(start: Path) -> Path:
    """The nearest folder holding BMad's ticket reader; in a linked git worktree, also the main checkout's."""
    starts = [start]
    try:
        git = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                             cwd=start, capture_output=True, text=True)
        if git.returncode == 0:
            starts.append(Path(git.stdout.strip()).parent)
    except OSError:  # no git: only walk up
        pass
    for s in starts:
        for folder in (s, *s.parents):
            if (folder / READER).is_file():
                return folder
    raise Unreadable(f"no {READER} at or above {start}. This skill needs a BMad v7 project with the method "
                     "module set up; run it inside one, or run BMad setup first.")


def read_status(root: Path, folder: str | None = None) -> dict:
    cmd = ["uv", "run", str(root / READER), "--project-root", str(root), "status", *([folder] if folder else [])]
    try:
        run = subprocess.run(cmd, cwd=root, capture_output=True, text=True, encoding="utf-8")
    except OSError as e:
        raise Unreadable(f"cannot run uv: {e}") from e
    if run.returncode:
        raise Unreadable((run.stderr.strip() or run.stdout.strip() or f"{READER} exited {run.returncode}"))
    try:
        return json.loads(run.stdout)
    except ValueError as e:
        raise Unreadable(f"{READER} did not print JSON: {e}") from e


def shown_status(t: dict) -> str:
    return t.get("status") or t.get("tracker_status") or t.get("state") or "unknown"


def wanted(t: dict, args) -> bool:
    if args.status:
        return shown_status(t).lower() in args.status
    return t.get("state") not in (CLOSED if args.all else CLOSED | {"review"})


def rank(status: str) -> int:
    return ORDER.index(status) if status in ORDER else len(ORDER)


def cell(value) -> str:
    return " ".join(str(value or "").split()).replace("|", "\\|")


def table(heading: str, rows: list[dict]) -> None:
    rows = sorted(rows, key=lambda t: rank(shown_status(t)))  # stable: build order within a status
    counts = Counter(shown_status(t) for t in rows)
    print(f"## {heading}: {len(rows)}" + (f" ({', '.join(f'{n} {s}' for s, n in counts.items())})" if rows else ""))
    print()
    if not rows:
        print("None.\n")
        return
    print("| Ref | Status | Type | Title |\n|---|---|---|---|")
    for t in rows:
        ref = str(t.get("ref") or t.get("file") or t.get("id") or "").removesuffix(".md")
        print(f"| {cell(ref)} | {cell(shown_status(t))} | {cell(t.get('type')).capitalize()} | {cell(t.get('title'))} |")
    print()


def print_problems(view: dict) -> None:
    for problem in view.get("problems", []):
        print(f"Problem in the ticket files: {cell(problem)}\n")


def print_container(root: Path, view: dict, args, name: str = "") -> bool:
    """One table per initiative; a program is a set of initiatives. True when an --epic filter matched."""
    if "initiatives" in view:
        matched = False
        for child in view["initiatives"]:
            title = child.get("title") or child["slug"]
            if child.get("status") in CLOSED:
                continue
            if not child.get("folder"):
                print(f"Not sliced into tickets yet: {cell(title)}\n")
                continue
            matched |= print_container(root, read_status(root, child["folder"]), args, title)
        return matched
    rows, epics = view.get("tickets", []), view.get("epics", [])
    if args.epic and "epics" not in view:  # the active container is itself one epic
        if view.get("folder") not in args.epic:
            return False
        epics = [{"slug": view["folder"], "status": "in-progress"}]
        rows = [{**t, "epic": view["folder"]} for t in rows]
    elif args.epic:
        slugs = {e["slug"] for e in epics if str(e.get("id")) in args.epic or e["slug"] in args.epic}
        rows, epics = [t for t in rows if t.get("epic") in slugs], [e for e in epics if e["slug"] in slugs]
        if not epics:
            return False
    table(f"Remaining tickets{f' in {name}' if name else ''}", [t for t in rows if wanted(t, args)])
    if not args.status:
        have = {t.get("epic") for t in rows}
        empty = [e["slug"] for e in epics if e["slug"] not in have and e.get("status") not in CLOSED]
        if empty:
            print(f"Epics with no tickets yet: {', '.join(empty)}\n")
    print_problems(view)
    return bool(epics)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # titles may hold any script; Windows defaults may not
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--project-root", type=Path, help="default: found by walking up from the working directory")
    ap.add_argument("--epic", nargs="+", help="only these epics, by id or folder name (leaves out the backlog)")
    which = ap.add_mutually_exclusive_group()
    which.add_argument("--status", nargs="+", type=str.lower, help="only these statuses, as the table shows them")
    which.add_argument("--all", action="store_true", help="include built and in-review tickets")
    args = ap.parse_args()
    try:
        root = project_root((args.project_root or Path.cwd()).resolve())
        view = read_status(root)
        if view.get("store", "repo") != "repo":
            print(f"Tickets live in {view['store']}; statuses are as of the last sync to this repo.\n")
        matched = print_container(root, view, args)
        if args.epic:
            if not matched:
                raise Unreadable(f"no epic matches {', '.join(args.epic)}")
            return 0
        backlog = view.get("backlog")
        if backlog and backlog.get("error"):
            raise Unreadable(f"the backlog could not be read: {backlog['error']}")
        if backlog:
            table("Remaining backlog items", [t for t in backlog.get("tickets", []) if wanted(t, args)])
            print_problems(backlog)
    except Unreadable as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
