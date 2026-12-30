#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml>=6.0.2,<7"]
# ///
"""check_phase: the facts on disk after a child, so the orchestrator judges only what needs judgment.

The agent runs this script (it never reads it). Usage:

  check_phase.py --repo <root> --initiative <id> --ref <ref> --since <start commit>
                 [--tickets "<command prefix>"]  (default: uv run <root>/_bmad/method/scripts/tickets.py ...)

Output, one JSON object on stdout:
  ref, status (the ticket's board status), story_file, epic_file,
  plan                the plan's path, or null while no plan file exists
  plan_error          why the plan's frontmatter could not be read, or null: treat it as a halt
  plan_status         the plan's frontmatter `status`, or null
  auto_run_status     the `Status:` line under the plan's `## Auto Run Result`, or null
  statuses_agree      plan_status == auto_run_status (false when either is missing)
  followup_review_recommended, deferred (the plan's `deferred` list)
  commits             one line per commit since --since, oldest first
  diff_files          files changed between --since and HEAD
  diff_files_in_plan  those of diff_files the plan's text names
  tree_clean, uncommitted (ignored files excluded), uncommitted_in_plan (those the plan's text names)
  open_questions      `Open question:`, `Unknown:` and `Source conflict:` lines in the story, plan and epic files,
                      matched as the board matches them (line start, outside HTML comments)
  decisions           `Decision:` lines in the same files
  ready_to_start      whether `tickets.py next` lists the ticket as ready to start
Exit 0 on success, 1 when git or the board cannot be read (the JSON carries "error"), 2 on a usage error.
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

import yaml

COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*(\n|$)", re.S)
MARKER = r"^[ \t]*(?:[-*+][ \t]+)?(?:\*\*[ \t]*)?(?:{})(?:[ \t]*\*\*)?:(?:[ \t]*\*\*)?[ \t]*\S.*$"
OPEN_RE = re.compile(MARKER.format(r"Open[ \t]+question|Unknown|Source[ \t]+conflict"), re.M | re.I)
DECISION_RE = re.compile(MARKER.format(r"Decision"), re.M | re.I)
AUTO_RUN_RE = re.compile(r"^##\s+Auto Run Result\s*$(.*?)(?=^##\s|\Z)", re.M | re.S)
STATUS_RE = re.compile(r"^\s*[-*]?\s*\**Status\**\s*:\s*\**\s*`?([A-Za-z-]+)", re.M)


class CheckError(RuntimeError):
    pass


def run(cmd: list[str]) -> str:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise CheckError(f"{' '.join(cmd[:4])}: {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout


def board(args, *cmd: str) -> dict:
    prefix = shlex.split(args.tickets) if args.tickets else [
        "uv", "run", f"{args.repo}/_bmad/method/scripts/tickets.py", "--project-root", args.repo]
    out = run([*prefix, *cmd])
    try:
        obj, _ = json.JSONDecoder().raw_decode(out.lstrip())
    except json.JSONDecodeError as exc:
        raise CheckError(f"tickets.py {' '.join(cmd)} printed no JSON") from exc
    return obj


def read(path: str | None) -> str:
    return Path(path).read_text(encoding="utf-8").replace("\r\n", "\n") if path and Path(path).is_file() else ""


def split_frontmatter(text: str) -> tuple[dict, str, str | None]:
    """(frontmatter, body, error): error names a frontmatter that is there but cannot be read."""
    m = FRONTMATTER_RE.match(text)
    if not m:
        return {}, text, None
    try:
        data = yaml.safe_load(m.group(1))
    except yaml.YAMLError as exc:
        return {}, text[m.end():], f"plan frontmatter is not valid YAML: {exc}".splitlines()[0]
    if data is not None and not isinstance(data, dict):
        return {}, text[m.end():], "plan frontmatter is not a mapping"
    return data or {}, text[m.end():], None


def notes_body(text: str) -> str:
    return COMMENT_RE.sub("", split_frontmatter(text)[1])


def paths_z(out: str, status: bool) -> list[str]:
    """Paths from `-z` output; a status line's rename or copy carries its source path in the next field."""
    fields, paths, i = out.split("\0"), [], 0
    while i < len(fields):
        field = fields[i]
        i += 1
        if not field:
            continue
        if status:
            code, path = field[:2], field[3:]
            if "R" in code or "C" in code:
                i += 1
            paths.append(path)
        else:
            paths.append(field)
    return paths


def check(args) -> dict:
    repo = str(Path(args.repo).resolve())
    args.repo = repo
    found = board(args, "find", args.initiative, args.ref)
    plan_path = found.get("plan") if found.get("plan") and Path(found["plan"]).is_file() else None
    plan_text = read(plan_path)
    front, body, plan_error = split_frontmatter(plan_text)

    auto = AUTO_RUN_RE.search(body)
    status_match = STATUS_RE.search(auto.group(1)) if auto else None
    auto_status = status_match.group(1).lower() if status_match else None
    plan_status = front.get("status")

    diff_files = paths_z(run(["git", "-C", repo, "diff", "--name-only", "-z", f"{args.since}..HEAD"]), status=False)
    uncommitted = paths_z(
        run(["git", "-C", repo, "status", "--porcelain=v1", "-z", "--untracked-files=all"]), status=True)
    commits = [line for line in run(["git", "-C", repo, "log", "--reverse", "--format=%h %s",
                                     f"{args.since}..HEAD"]).splitlines() if line]
    notes = "\n".join(notes_body(read(p)) for p in (found.get("story_file"), plan_path, found.get("epic_file")))
    nxt = board(args, "next", args.initiative)

    return {
        "ref": args.ref,
        "status": found.get("status"),
        "story_file": found.get("story_file"),
        "epic_file": found.get("epic_file"),
        "plan": plan_path,
        "plan_error": plan_error,
        "plan_status": plan_status,
        "auto_run_status": auto_status,
        "statuses_agree": bool(plan_status) and plan_status == auto_status,
        "followup_review_recommended": front.get("followup_review_recommended") is True,
        "deferred": front.get("deferred") or [],
        "commits": commits,
        "diff_files": diff_files,
        "diff_files_in_plan": [p for p in diff_files if p in plan_text],
        "tree_clean": not uncommitted,
        "uncommitted": uncommitted,
        "uncommitted_in_plan": [p for p in uncommitted if p in plan_text],
        "open_questions": sorted({m.group(0).strip() for m in OPEN_RE.finditer(notes)}),
        "decisions": sorted({m.group(0).strip() for m in DECISION_RE.finditer(notes)}),
        "ready_to_start": any(t.get("ref") == args.ref for t in nxt.get("ready_to_start", [])),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--initiative", required=True)
    ap.add_argument("--ref", required=True)
    ap.add_argument("--since", required=True)
    ap.add_argument("--tickets", help="command prefix that runs tickets.py, for tests")
    args = ap.parse_args(argv)
    try:
        result = check(args)
    except CheckError as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
