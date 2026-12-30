#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml>=6.0.2,<7"]
# ///
"""next_step: the run's scope and bookkeeping, and the one next thing the loop should do.

The agent runs this script (it never reads it). Usage:

  next_step.py init   --repo <root> --initiative <id> --run-folder <dir> [--refs 3.7,3.8] [--epic <slug>]
  next_step.py pick   --repo <root> --run-folder <dir> --max-attempts N --max-reviews N
  next_step.py record --run-folder <dir> --ref <ref> --event halt|plan_reviewed|done_reviewed|parked|done
                      [--reason <text>] [--max-attempts N]
  common: [--tickets "<command prefix>"]  (default: uv run <root>/_bmad/method/scripts/tickets.py --project-root <root>)

init: reads the board (`tickets.py status`) once and writes <run-folder>/state.json. The scope is every ticket not yet
`built`, `done`, `dropped` or in review, narrowed by --refs or --epic; tickets outside it are never picked.
  {"initiative", "scope": [...], "halts": {}, "plan_reviewed": [], "done_reviewed": [], "parked": {}, "done": []}
The answer adds "excluded": named refs left out, and tickets of a non-leaf type, each with its reason.
An existing state.json is kept (a resumed run): init then only reports it.

pick: reads `tickets.py next` and the in-scope plans, and returns the first of, in order:
  a ticket this run built: {"action": "review", ...} when its plan recommends a follow-up review and fewer than
    --max-reviews ran, else {"action": "verify", ...} (it was built but never marked done);
  a plan the board shows as started (`in-progress`, or `in-review` left by a halted review), then `ready_to_start`
    (which holds `draft` and `ready-for-dev` plans): {"action": "build", ...};
  `ready_to_refine`: {"action": "refine", ...}.
  Each carries ref, title, phase, label (<ref>-<phase>-<n>, n from the launched reports already in the run folder),
  plan (null while no plan file exists), plan_error (an unreadable plan frontmatter: treat it as a halt), since (the
  start commit of the ticket's first build in this run, for check_phase.py), story_file, epic, hitl, plan_checkpoint, done_checkpoint, halt_after_planning (a plan_checkpoint ticket whose
  plan was not reviewed yet) and done_review_owed (a done_checkpoint ticket not reviewed yet). A ticket with more than
  --max-attempts recorded halts, wherever it sits on the board, comes back as {"action": "park", "ref", "reason":
  "max_attempts"} instead. With
  nothing left: {"action": "finished", "done", "parked", "waiting": [{"ref", "waiting_on"}], "untouched"}.

record: adds one event to state.json and prints the new state; a halt recorded with --max-attempts also says
"exhausted": true once the ticket is past it, so it is parked rather than re-driven.

Output is one JSON object on stdout. Exit 0 on success, 1 when the board cannot be read, 2 on a usage error.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import yaml

OUT_OF_SCOPE = {"built", "done", "dropped", "in-review"}
STARTED = {"draft", "ready-for-dev", "in-progress", "in-review"}
LEAF_TYPES = (None, "story", "spike", "bug")


class BoardError(RuntimeError):
    pass


def tickets_cmd(args) -> list[str]:
    if args.tickets:
        return shlex.split(args.tickets)
    root = str(Path(args.repo).resolve())
    return ["uv", "run", f"{root}/_bmad/method/scripts/tickets.py", "--project-root", root]


def board(args, *cmd: str) -> dict:
    proc = subprocess.run([*tickets_cmd(args), *cmd], capture_output=True, text=True)
    if proc.returncode != 0:
        raise BoardError(f"tickets.py {' '.join(cmd)}: {proc.stderr.strip() or proc.stdout.strip()}")
    try:
        obj, _ = json.JSONDecoder().raw_decode(proc.stdout.lstrip())
    except json.JSONDecodeError as exc:
        raise BoardError(f"tickets.py {' '.join(cmd)} printed no JSON: {exc}") from exc
    return obj


def frontmatter(path: str | None) -> tuple[dict, str | None]:
    """(frontmatter, error): error names a frontmatter that is there but cannot be read."""
    if not path or not Path(path).is_file():
        return {}, None
    text = Path(path).read_text(encoding="utf-8")
    m = re.match(r"^---\s*\n(.*?)\n---\s*(\n|$)", text, re.S)
    if not m:
        return {}, None
    try:
        data = yaml.safe_load(m.group(1))
    except yaml.YAMLError as exc:
        return {}, f"plan frontmatter is not valid YAML: {exc}".splitlines()[0]
    if data is not None and not isinstance(data, dict):
        return {}, "plan frontmatter is not a mapping"
    return data or {}, None


def state_path(run_folder: str) -> Path:
    return Path(run_folder) / "state.json"


def load_state(run_folder: str) -> dict:
    path = state_path(run_folder)
    if not path.is_file():
        raise BoardError(f"no state.json in {run_folder}: run init first")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise BoardError(f"{path} is not valid JSON: {exc}") from exc


def save_state(run_folder: str, state: dict) -> None:
    """Write beside, then rename: a restart mid-write leaves the old state, never a torn one."""
    path = state_path(run_folder)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def init(args) -> dict:
    path = state_path(args.run_folder)
    if path.is_file():
        return {**load_state(args.run_folder), "resumed": True}
    status = board(args, "status", args.initiative)
    refs = {r.strip() for r in (args.refs or "").split(",") if r.strip()}
    scope, excluded, seen = [], [], set()
    for t in status.get("tickets", []):
        ref = t.get("ref")
        seen.add(ref)
        named = not refs or ref in refs
        if not named or (args.epic and args.epic not in (t.get("epic"), t.get("folder"))):
            continue
        if t.get("type") not in LEAF_TYPES:
            excluded.append({"ref": ref, "reason": f"type {t.get('type')}"})
        elif (t.get("status") or "") in OUT_OF_SCOPE:
            if refs:
                excluded.append({"ref": ref, "reason": f"already {t.get('status')}"})
        else:
            scope.append(ref)
    excluded += [{"ref": r, "reason": "not on the board"} for r in sorted(refs - seen)]
    state = {"initiative": args.initiative, "scope": scope, "halts": {}, "plan_reviewed": [], "done_reviewed": [],
             "parked": {}, "done": []}
    Path(args.run_folder).mkdir(parents=True, exist_ok=True)
    save_state(args.run_folder, state)
    return {**state, "excluded": excluded}


def launched(run_folder: str, ref: str, phase: str) -> list[int]:
    """Numbers of the children that ran, from their logs: a launch refused for a dirty tree writes no log, and a
    child killed with the run leaves its log, so neither is miscounted."""
    numbers = []
    for path in Path(run_folder).glob(f"{ref}-{phase}-*.jsonl"):
        tail = path.name[len(f"{ref}-{phase}-"):-len(".jsonl")]
        if tail.isdigit():
            numbers.append(int(tail))
    return sorted(numbers)


def launches(run_folder: str, ref: str, phase: str) -> int:
    return len(launched(run_folder, ref, phase))


def first_build_commit(run_folder: str, ref: str) -> str | None:
    for n in launched(run_folder, ref, "build"):
        report = Path(run_folder) / f"{ref}-build-{n}.json"
        try:
            commit = json.loads(report.read_text(encoding="utf-8")).get("start_commit")
        except (OSError, json.JSONDecodeError):
            continue
        if commit:
            return commit
    return None


def step(action: str, row: dict, found: dict, state: dict, run_folder: str) -> dict:
    ref = row["ref"]
    plan = found.get("plan") if found.get("plan") and Path(found["plan"]).is_file() else None
    numbers = launched(run_folder, ref, action)
    phase = {"verify": "verify", "review": "review", "build": "build", "refine": "refine"}[action]
    plan_cp = bool(row.get("plan_checkpoint") or found.get("plan_checkpoint"))
    done_cp = bool(row.get("done_checkpoint") or found.get("done_checkpoint"))
    return {
        "action": action,
        "ref": ref,
        "title": row.get("title", ""),
        "phase": phase,
        "label": f"{ref}-{phase}-{(numbers[-1] if numbers else 0) + 1}",
        "plan": plan,
        "plan_error": frontmatter(plan)[1],
        "since": first_build_commit(run_folder, ref),
        "story_file": found.get("story_file"),
        "epic": row.get("epic") or found.get("epic"),
        "hitl": bool(row.get("hitl")),
        "plan_checkpoint": plan_cp,
        "done_checkpoint": done_cp,
        "halt_after_planning": action == "build" and plan_cp and ref not in state["plan_reviewed"],
        "done_review_owed": done_cp and ref not in state.get("done_reviewed", []),
    }


def pick(args) -> dict:
    state = load_state(args.run_folder)
    nxt = board(args, "next", state["initiative"])
    closed = set(state["done"]) | set(state["parked"])
    live = [r for r in state["scope"] if r not in closed]

    def rows(key):
        return [t for t in nxt.get(key, []) if t.get("ref") in live]

    def find(ref):
        return board(args, "find", state["initiative"], ref)

    candidates = []
    for t in rows("in_progress"):
        if (t.get("status") or "") in ("built", "done"):
            found = find(t["ref"])
            owed = frontmatter(found.get("plan"))[0].get("followup_review_recommended") is True
            if owed and launches(args.run_folder, t["ref"], "review") < args.max_reviews:
                candidates.append(("review", t, found))
            else:
                candidates.append(("verify", t, found))
    for t in rows("in_progress"):
        if (t.get("status") or "") in STARTED:
            candidates.append(("build", t, None))
    for t in rows("ready_to_start"):
        candidates.append(("build", t, None))
    for t in rows("ready_to_refine"):
        candidates.append(("refine", t, None))

    for t in rows("blocked"):
        if (t.get("status") or "") == "blocked" and state["halts"].get(t["ref"], 0) > args.max_attempts:
            candidates.insert(0, ("park", t, None))

    for action, t, found in candidates:
        ref = t["ref"]
        if state["halts"].get(ref, 0) > args.max_attempts:
            return {"action": "park", "ref": ref, "title": t.get("title", ""), "reason": "max_attempts",
                    "halts": state["halts"][ref]}
        return step(action, t, found or find(ref), state, args.run_folder)

    waiting = [{"ref": t["ref"], "waiting_on": t.get("waiting_on", [])}
               for t in nxt.get("blocked", []) if t.get("ref") in live]
    waiting_refs = {w["ref"] for w in waiting}
    return {"action": "finished", "done": state["done"], "parked": state["parked"], "waiting": waiting,
            "untouched": [r for r in live if r not in waiting_refs]}


def record(args) -> dict:
    state = load_state(args.run_folder)
    ref = args.ref
    if args.event == "halt":
        state["halts"][ref] = state["halts"].get(ref, 0) + 1
        if args.max_attempts is not None:
            save_state(args.run_folder, state)
            return {**state, "exhausted": state["halts"][ref] > args.max_attempts}
    elif args.event in ("plan_reviewed", "done_reviewed"):
        state.setdefault(args.event, [])
        if ref not in state[args.event]:
            state[args.event].append(ref)
    elif args.event == "parked":
        state["parked"][ref] = args.reason or ""
    elif args.event == "done":
        if ref not in state["done"]:
            state["done"].append(ref)
    save_state(args.run_folder, state)
    return state


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=["init", "pick", "record"])
    ap.add_argument("--repo", default=".")
    ap.add_argument("--initiative")
    ap.add_argument("--run-folder", required=True)
    ap.add_argument("--refs")
    ap.add_argument("--epic")
    ap.add_argument("--max-attempts", type=int)
    ap.add_argument("--max-reviews", type=int, default=1)
    ap.add_argument("--ref")
    ap.add_argument("--event", choices=["halt", "plan_reviewed", "done_reviewed", "parked", "done"])
    ap.add_argument("--reason")
    ap.add_argument("--tickets", help="command prefix that runs tickets.py, for tests")
    args = ap.parse_args(argv)
    if args.action == "init" and not args.initiative:
        print("--initiative is required for init", file=sys.stderr)
        return 2
    if args.action == "pick" and (args.max_attempts is None):
        args.max_attempts = 2
    if args.action == "record" and not (args.ref and args.event):
        print("--ref and --event are required for record", file=sys.stderr)
        return 2
    try:
        result = {"init": init, "pick": pick, "record": record}[args.action](args)
    except BoardError as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
