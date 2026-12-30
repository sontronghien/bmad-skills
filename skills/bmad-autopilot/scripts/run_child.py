#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# ///
"""run_child: run one headless coding-agent session to its end and report how it ended.

The agent runs this script (it never reads it). Usage:

  run_child.py --cwd <project-root> --log-dir <dir> --label <name>
               (--phase refine|build|review|decide|probe --ref <ref> --initiative <id>
                [--halt-after-planning] [--context-file <file>]  |  --prompt-file <file>)
               [--cli claude] [--cli-args "<extra flags>"] [--timeout-min 300] [--stall-min 30]
               [--max-tokens 4000000] [--usage-wait-max-min 360] [--usage-wait-default-min 60]

With --phase, the prompt is rendered from the skill's assets/prompt-<phase>.md: {ref}, {initiative}, {run_folder}
(the log dir), {halt} ("Halt after planning." with --halt-after-planning), {context} (the context file's text: what
stopped the last attempt and what was decided since, or for decide the open points) and {closing} (the shared
unattended paragraph). The rendered prompt is kept as <log-dir>/<label>.prompt.md.

Launches `<cli> -p --output-format stream-json --verbose <cli-args>` in its own process group with the prompt on
stdin, writes every stream line to <log-dir>/<label>.jsonl, and stops the session when it runs past --timeout-min,
prints nothing for --stall-min, or spends more than --max-tokens weighted tokens (cache reads count 0.1). On macOS it
holds the machine awake with `caffeinate -i -w <pid>` while the child runs. The child's environment carries
BMAD_UNATTENDED=1, so a tool that must not run without a person (the Jira skills, for example) can refuse.

A session that ends on a session-window usage limit ("hit your session limit · resets …", "usage limit reached|<epoch>")
is resumed with `--resume <session-id>` after the reset, until --usage-wait-max-min of waiting is spent. Credit
exhaustion ("out of usage credits") is not waited out.

A dirty working tree is refused before launch (status `dirty_tree`, with its `paths`), since the child's build would
halt on it anyway.

Output: one JSON object on stdout, also written to <log-dir>/<label>.json:
  {"status", "exit_code", "session_id", "result", "is_error", "tokens", "cost_usd", "duration_s",
   "usage_waits", "waited_min", "reset_at", "start_commit", "end_commit", "log"}
status is one of: completed, error, timeout, stalled, over_budget, usage_limit, credits_exhausted, launch_failed,
dirty_tree.
`launch_failed` also covers a CLI that exits without printing one stream-json event: it is not Claude Code's protocol.
`tokens` counts each message once (Claude Code repeats a message's usage on each of its content blocks).
A `decide` report adds "points" (the last fenced json block of the result, parsed) or "points_error" (why not).
`completed` means the CLI reported a successful end, not that the work succeeded: check the work on disk.
`result` is the session's final message, truncated to its last 6000 characters.
Exit 0 whenever a report was written; 2 on a usage error.
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

RESULT_TAIL = 6000
CACHE_READ_WEIGHT = 0.1
KILL_GRACE_S = 20

WAIT_RE = re.compile(r"hit your (?:session |weekly |5-hour )?limit|usage limit reached", re.IGNORECASE)
CREDITS_RE = re.compile(r"out of usage credits", re.IGNORECASE)
EPOCH_RE = re.compile(r"\|(\d{10})\b")
RESETS_RE = re.compile(r"resets\s+(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", re.IGNORECASE)


def weighted_tokens(usage: dict) -> int:
    return int(
        usage.get("input_tokens", 0)
        + usage.get("cache_creation_input_tokens", 0)
        + usage.get("output_tokens", 0)
        + CACHE_READ_WEIGHT * usage.get("cache_read_input_tokens", 0)
    )


def limit_kind(text: str) -> str | None:
    """`wait` for a window limit that resets, `credits` for credit exhaustion, else None."""
    if not text:
        return None
    if CREDITS_RE.search(text):
        return "credits"
    if WAIT_RE.search(text):
        return "wait"
    return None


def reset_time(text: str, now: datetime) -> datetime | None:
    """The reset moment a limit message names, as local time, or None when it names none."""
    m = EPOCH_RE.search(text or "")
    if m:
        return datetime.fromtimestamp(int(m.group(1)))
    m = RESETS_RE.search(text or "")
    if not m:
        return None
    hour, minute, meridiem = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").lower()
    if meridiem == "pm" and hour != 12:
        hour += 12
    if meridiem == "am" and hour == 12:
        hour = 0
    if hour > 23 or minute > 59:
        return None
    candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= now:
        candidate += timedelta(days=1)
    return candidate


def head(cwd: str) -> str | None:
    proc = subprocess.run(["git", "-C", cwd, "rev-parse", "HEAD"], capture_output=True, text=True)
    return proc.stdout.strip() if proc.returncode == 0 else None


def dirty_tree(cwd: str) -> list[str]:
    """Uncommitted paths (ignored files excluded); empty outside a git repository."""
    proc = subprocess.run(["git", "-C", cwd, "status", "--porcelain=v1", "-z", "--untracked-files=all"],
                          capture_output=True, text=True)
    if proc.returncode != 0:
        return []
    fields, paths, i = proc.stdout.split("\0"), [], 0
    while i < len(fields):
        field = fields[i]
        i += 1
        if field:
            if "R" in field[:2] or "C" in field[:2]:
                i += 1
            paths.append(field[3:])
    return paths


JSON_FENCE_RE = re.compile(r"```json\s*\n(.*?)\n```", re.S)


def decide_points(text: str) -> tuple[list | None, str | None]:
    """The decide child's last fenced json block, as (points, error)."""
    blocks = JSON_FENCE_RE.findall(text or "")
    if not blocks:
        return None, "no fenced json block in the result"
    try:
        points = json.loads(blocks[-1])
    except json.JSONDecodeError as exc:
        return None, f"the json block does not parse: {exc}"
    if not isinstance(points, list) or not all(isinstance(p, dict) for p in points):
        return None, "the json block is not a list of objects"
    return points, None


def kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(KILL_GRACE_S)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()


def run_once(cmd: list[str], prompt: str, cwd: str, log, timeout_s: float, stall_s: float, max_tokens: int,
             tokens_so_far: int) -> dict:
    """One CLI process to its end. Returns the raw facts; the caller decides about limits."""
    try:
        proc = subprocess.Popen(
            cmd, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1, start_new_session=True, env={**os.environ, "BMAD_UNATTENDED": "1"},
        )
    except OSError as exc:
        return {"end": "launch_failed", "exit_code": None, "text": str(exc), "tokens": tokens_so_far}

    awake = None
    if sys.platform == "darwin" and shutil.which("caffeinate"):
        awake = subprocess.Popen(["caffeinate", "-i", "-w", str(proc.pid)], stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)

    try:
        proc.stdin.write(prompt)
        proc.stdin.close()
    except BrokenPipeError:
        pass

    lines: queue.Queue = queue.Queue()

    def pump() -> None:
        for line in proc.stdout:
            lines.put(line)
        lines.put(None)

    threading.Thread(target=pump, daemon=True).start()

    start = time.monotonic()
    last_output = start
    session_id = None
    result_event = None
    saw_event = False
    tokens = tokens_so_far
    by_message: dict[str, int] = {}  # Claude Code repeats a message's usage on each of its content blocks
    unkeyed = 0
    plain_tail: list[str] = []
    end = None

    while True:
        now = time.monotonic()
        if now - start > timeout_s:
            end = "timeout"
            break
        if now - last_output > stall_s:
            end = "stalled"
            break
        try:
            line = lines.get(timeout=1)
        except queue.Empty:
            continue
        if line is None:
            break
        last_output = time.monotonic()
        log.write(line)
        log.flush()
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            plain_tail = (plain_tail + [line.rstrip()])[-40:]
            continue
        if not isinstance(event, dict) or "type" not in event:
            continue
        saw_event = True
        session_id = event.get("session_id") or session_id
        if event.get("type") == "assistant":
            message = event.get("message") or {}
            weight = weighted_tokens(message.get("usage") or {})
            if message.get("id"):
                by_message[message["id"]] = weight
            else:
                unkeyed += weight
            tokens = tokens_so_far + unkeyed + sum(by_message.values())
            if max_tokens and tokens > max_tokens:
                end = "over_budget"
                break
        elif event.get("type") == "result":
            result_event = event

    if end:
        kill_group(proc)
    else:
        try:
            proc.wait(KILL_GRACE_S)
        except subprocess.TimeoutExpired:
            kill_group(proc)
    if awake and awake.poll() is None:
        awake.terminate()

    text = ""
    if result_event is not None:
        text = str(result_event.get("result") or "")
        if not text and result_event.get("errors"):
            text = json.dumps(result_event.get("errors"))
    if not text:
        text = "\n".join(plain_tail)
    return {
        "end": end,
        "exit_code": proc.returncode,
        "session_id": session_id,
        "result_event": result_event,
        "saw_event": saw_event,
        "text": text,
        "tokens": tokens,
    }


ASSETS = Path(__file__).resolve().parent.parent / "assets"


def render_prompt(phase: str, ref: str, initiative: str, run_folder: str, halt: bool, context: str) -> str:
    template = (ASSETS / f"prompt-{phase}.md").read_text(encoding="utf-8")
    values = {
        "ref": ref,
        "initiative": initiative,
        "run_folder": run_folder,
        "halt": " Halt after planning." if halt else "",
        "context": context.strip(),
        "closing": (ASSETS / "prompt-closing.md").read_text(encoding="utf-8").strip(),
    }
    text = re.sub(r"\{(\w+)\}", lambda m: values.get(m.group(1), m.group(0)), template)
    return re.sub(r"\n{3,}", "\n\n", text).strip() + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cwd", required=True)
    ap.add_argument("--prompt-file")
    ap.add_argument("--phase", choices=["refine", "build", "review", "decide", "probe"])
    ap.add_argument("--ref", default="")
    ap.add_argument("--initiative", default="")
    ap.add_argument("--halt-after-planning", action="store_true")
    ap.add_argument("--context-file")
    ap.add_argument("--log-dir", required=True)
    ap.add_argument("--label", required=True)
    ap.add_argument("--cli", default="claude")
    ap.add_argument("--cli-args", default="")
    ap.add_argument("--timeout-min", type=float, default=300)
    ap.add_argument("--stall-min", type=float, default=30)
    ap.add_argument("--max-tokens", type=int, default=4_000_000)
    ap.add_argument("--usage-wait-max-min", type=float, default=360)
    ap.add_argument("--usage-wait-default-min", type=float, default=60)
    args = ap.parse_args(argv)

    if bool(args.phase) == bool(args.prompt_file):
        print("give exactly one of --phase or --prompt-file", file=sys.stderr)
        return 2
    log_dir = Path(args.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    if args.phase:
        if args.phase not in ("probe",) and not (args.ref and args.initiative):
            print("--phase needs --ref and --initiative", file=sys.stderr)
            return 2
        context = ""
        if args.context_file:
            if not Path(args.context_file).is_file():
                print(f"context file not found: {args.context_file}", file=sys.stderr)
                return 2
            context = Path(args.context_file).read_text(encoding="utf-8")
        prompt = render_prompt(args.phase, args.ref, args.initiative, str(log_dir), args.halt_after_planning, context)
        (log_dir / f"{args.label}.prompt.md").write_text(prompt, encoding="utf-8")
    else:
        prompt_path = Path(args.prompt_file)
        if not prompt_path.is_file():
            print(f"prompt file not found: {prompt_path}", file=sys.stderr)
            return 2
        prompt = prompt_path.read_text(encoding="utf-8")
    log_path = log_dir / f"{args.label}.jsonl"
    report_path = log_dir / f"{args.label}.json"

    base = [args.cli, "-p", "--output-format", "stream-json", "--verbose", *shlex.split(args.cli_args)]
    start_commit = head(args.cwd)
    dirty = dirty_tree(args.cwd)
    if dirty:
        report = {"status": "dirty_tree", "paths": dirty, "start_commit": start_commit, "log": None}
        report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report))
        return 0
    started = time.monotonic()
    deadline = started + args.timeout_min * 60
    tokens = 0
    waits = 0
    waited_s = 0.0
    session_id = None
    reset_at = None

    with log_path.open("a", encoding="utf-8") as log:
        cmd, this_prompt = base, prompt
        while True:
            remaining = max(deadline - time.monotonic(), 1)
            raw = run_once(cmd, this_prompt, args.cwd, log, remaining, args.stall_min * 60, args.max_tokens, tokens)
            tokens = raw["tokens"]
            session_id = raw.get("session_id") or session_id
            event = raw.get("result_event") or {}
            kind = limit_kind(raw["text"]) if raw["end"] is None and (event.get("is_error") or not event) else None

            if kind == "wait" and session_id:
                now = datetime.now()
                at = reset_time(raw["text"], now) or now + timedelta(minutes=args.usage_wait_default_min)
                pause_s = max((at - now).total_seconds() + 120, 60)
                if waited_s + pause_s > args.usage_wait_max_min * 60:
                    status = "usage_limit"
                    reset_at = at.isoformat(timespec="minutes")
                    break
                log.write(json.dumps({"type": "run_child", "event": "usage_wait", "until": at.isoformat()}) + "\n")
                log.flush()
                time.sleep(pause_s)
                waits += 1
                waited_s += pause_s
                deadline += pause_s
                cmd = base + ["--resume", session_id]
                this_prompt = "You stopped at a usage limit that has now reset. Continue the task where you left off."
                continue

            if raw["end"] == "launch_failed" or (raw["end"] is None and not raw.get("saw_event")):
                status = "launch_failed"
            elif raw["end"]:
                status = raw["end"]
            elif kind == "credits":
                status = "credits_exhausted"
            elif kind == "wait":
                status = "usage_limit"
                at = reset_time(raw["text"], datetime.now())
                reset_at = at.isoformat(timespec="minutes") if at else None
            elif event and not event.get("is_error") and event.get("subtype") == "success":
                status = "completed"
            else:
                status = "error"
            break

    event = raw.get("result_event") or {}
    report = {
        "status": status,
        "exit_code": raw.get("exit_code"),
        "session_id": session_id,
        "result": (raw.get("text") or "")[-RESULT_TAIL:],
        "is_error": bool(event.get("is_error")) if event else None,
        "tokens": tokens,
        "cost_usd": event.get("total_cost_usd"),
        "duration_s": round(time.monotonic() - started),
        "usage_waits": waits,
        "waited_min": round(waited_s / 60),
        "reset_at": reset_at,
        "start_commit": start_commit,
        "end_commit": head(args.cwd),
        "log": str(log_path),
    }
    if args.phase == "decide":
        full = (raw.get("result_event") or {}).get("result") or raw.get("text") or ""
        report["points"], report["points_error"] = decide_points(full)
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
