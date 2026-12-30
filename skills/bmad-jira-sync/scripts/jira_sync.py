#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# ///
"""One-way sync of a BMad ticket tree to a Jira Cloud project.

The repository stays the source of truth. Jira is a read-only window for people outside the
project: each epic and ticket of one initiative, and each ticket in the backlog folder, becomes one
Jira issue. A rerun only changes what changed. Fields this script owns (summary, description, its
labels, parent, start/due date, status, "Blocks" links) are overwritten on the next run; comments and
labels it does not own are left alone.

A ticket whose frontmatter names a Jira issue (`jira: ABC-12`, written when a human-reported bug is
triaged by the bmad-jira-bug skill) is adopted instead of created: the sync moves that issue's status
and owns its `bmad*` labels, posts one comment pointing at the repo ticket the first time, and leaves
the reporter's summary, description and links alone. An adopted issue is never deleted by `prune`. A
new issue whose ticket mentions a key that is neither synced nor adopted (a human-filed report) is
held back: it is probably that report and wants `jira:`; pass its ref to `--allow` when the mention is
only incidental ("found while investigating ABC-2").

Commands (run from anywhere inside the project):

    check                                         auth, project, work types, statuses, fields
    plan [--epic 3 ...] [--backlog] [--offline]   preview only; writes .jira-sync/preview.md
    push [--epic 3 ...] [--backlog]               create / update / transition / link
    prune [--yes]                                 delete the tickets exclude_titles leaves out (lists without --yes)

`--allow <ref> ...` (on plan and push) releases held-back items; the preview names each one's source
files and the redacted text that matched. `push --rebuild-map` is for a lost jira-map.json: without
it, a push that finds synced issues but no map stops, because those issues may belong to another
initiative or repository.

Settings: `_bmad/custom/jira.toml`. Credentials: env JIRA_EMAIL + JIRA_API_TOKEN, else the git-ignored
credentials file, one `NAME=value` per line. Refuses to run unattended (BMAD_UNATTENDED=1).

Text is checked before it leaves: internal host names, ssh targets, e-mail addresses and phone-like
numbers are masked; anything shaped like a secret holds the whole issue back until the text is fixed
in the repo or the ref is passed to --allow.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import subprocess
import sys
import tomllib
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

sys.dont_write_bytecode = True
import jira_common  # noqa: E402
from jira_common import REPO_LABEL, JiraClient, JiraError  # noqa: E402

BACKLOG_REF = "backlog/"          # ref of a backlog ticket: "backlog/<file stem>"
JIRA_KEY = re.compile(r"[A-Z][A-Z0-9_]+-\d+")
REPORT_PATH = ".jira-sync/preview.md"

# Set by configure() from the project's settings. TREE, BACKLOG and MAP_PATH are relative to ROOT, the
# git checkout that holds the tickets; PROJECT_ROOT holds _bmad/. They differ when tickets have their own repo.
PROJECT_ROOT = ROOT = Path()
SETTINGS: dict = {}
SITE = PROJECT = REPO_NAME = OUTPUT = TREE = BACKLOG = MAP_PATH = FOOTER = ""
EXCLUDE_TITLES: list[str] = []
MASK_DOMAINS: list[str] = []

# BMad state -> Jira status; the settings file overrides any of them.
DEFAULT_STATUS = {
    "draft": "To Do",
    "backlog": "To Do",
    "ready": "To Do",
    "ready-for-dev": "To Do",
    "in-progress": "In Progress",
    "in-review": "In Review",
    "built": "In Review",
    "review": "In Review",
    "blocked": "Blocked",
    "done": "Done",
    "dropped": "Dropped",
}
DEFAULT_TYPES = {"epic": "Epic", "story": "Story", "bug": "Bug", "spike": "Task"}
STATUS: dict[str, str] = dict(DEFAULT_STATUS)
TYPES: dict[str, str] = dict(DEFAULT_TYPES)
DONE_STATES = {"done", "dropped"}
BULK_COMMIT_FILES = 150        # commits touching more ticket files than this are tree moves, not work
SUMMARY_MAX = 255
SECTION_MAX = 2500
EPIC_DESCRIPTION_MAX = 6000


# --------------------------------------------------------------------------- settings

def configure(settings: dict, root: Path, output: str, project_name: str, project_root: Optional[Path] = None) -> None:
    """Point the module at one project. `root` is the checkout holding the tickets, `output` its BMad output folder."""
    global PROJECT_ROOT, ROOT, SETTINGS, SITE, PROJECT, REPO_NAME, OUTPUT, TREE, BACKLOG, MAP_PATH, FOOTER
    PROJECT_ROOT, ROOT, SETTINGS = project_root or root, root, settings
    SITE, PROJECT = settings["site"], settings["project"]
    REPO_NAME = settings.get("repo_name") or project_name or "project"
    initiative = settings.get("initiative")
    if not initiative or not re.fullmatch(r"\w[\w.\-]*", initiative):
        raise JiraError(f"{jira_common.CONFIG_FILE}: [jira] initiative must name the initiative folder to mirror")
    prefix = "" if output in ("", ".") else output + "/"
    OUTPUT = output or "."
    TREE, BACKLOG = f"{prefix}{initiative}/tickets", f"{prefix}backlog"
    MAP_PATH = f"{prefix}{initiative}/jira-map.json"
    for table, target, defaults in (("status", STATUS, DEFAULT_STATUS), ("types", TYPES, DEFAULT_TYPES)):
        unknown = set(settings.get(table, {})) - set(defaults)
        if unknown:
            raise JiraError(f"{jira_common.CONFIG_FILE}: [jira.{table}] has unknown key(s) {', '.join(sorted(unknown))}")
        target.clear()
        target.update({**defaults, **settings.get(table, {})})
    EXCLUDE_TITLES[:] = settings.get("exclude_titles", [])
    MASK_DOMAINS[:] = settings.get("mask_domains", [])
    FOOTER = (f"_Synced one way from the {REPO_NAME} repository. Edits to this description, "
              "its status or its links are overwritten on the next sync: add a comment instead._")


def configure_from_project(start: Path) -> None:
    project_root = jira_common.project_root(start.resolve())
    settings = jira_common.load_settings(project_root)
    store_file = project_root / "_bmad" / "custom" / "ticketing-store-config.toml"
    if store_file.is_file():
        store = tomllib.loads(store_file.read_text(encoding="utf-8-sig")).get("tickets", {}).get("store", "repo")
        if store != "repo":
            raise JiraError(f"BMad already keeps this project's tickets in {store}; this sync is for tickets kept as files")
    resolver = project_root / "_bmad" / "scripts" / "resolve_config.py"
    try:
        run = subprocess.run(["uv", "run", str(resolver), "--project-root", str(project_root), "--key", "core"],
                             capture_output=True, text=True, encoding="utf-8")
    except OSError as e:
        raise JiraError(f"cannot run uv: {e}") from None
    if run.returncode:
        raise JiraError(f"cannot read the BMad config: {run.stderr.strip() or run.stdout.strip()}")
    core = json.loads(run.stdout).get("core", {})
    folder = Path(str(core.get("output_folder", "")).replace("{project-root}", str(project_root)))
    folder = (folder if folder.is_absolute() else project_root / folder).resolve()
    if not folder.is_dir():
        raise JiraError(f"BMad's output folder does not exist: {folder}")
    top = jira_common.git(folder, "rev-parse", "--show-toplevel")
    root = Path(top.strip()).resolve() if top else folder
    configure(settings, root, folder.relative_to(root).as_posix(), str(core.get("project_name", "")), project_root)


# --------------------------------------------------------------------------- model

@dataclass
class Item:
    ref: str                      # "E90" for an epic, "90.4" for a ticket
    kind: str                     # "epic" | "ticket"
    epic_ref: str                 # "E90"
    title: str
    issuetype: str                # Epic | Story | Bug | Task
    state: str                    # BMad state (draft, built, done, ...)
    labels: list[str]
    body: str                     # markdown, after masking
    start: Optional[str] = None   # YYYY-MM-DD
    due: Optional[str] = None
    after: list[str] = field(default_factory=list)   # refs that block this one
    held: list[str] = field(default_factory=list)    # reasons the issue is held back
    masked: Counter = field(default_factory=Counter)
    jira_key: Optional[str] = None   # adopt this existing issue (frontmatter `jira:`) instead of creating one
    path: Optional[str] = None       # repo path of the ticket file, for the adoption comment
    sources: list[str] = field(default_factory=list)   # repo files the text came from
    mentions: set[str] = field(default_factory=set)    # issue keys the ticket's files mention

    @property
    def excluded(self) -> bool:
        return self.kind == "ticket" and any(re.fullmatch(p, self.title) for p in EXCLUDE_TITLES)

    @property
    def status(self) -> str:
        return STATUS.get(self.state, STATUS["draft"])


def ref_from_label(label: str) -> Optional[str]:
    if label.startswith("bmadref-backlog-"):
        return BACKLOG_REF + label[len("bmadref-backlog-"):]
    m = re.fullmatch(r"bmadref-e(\d+)", label)
    if m:
        return f"E{m.group(1)}"
    m = re.fullmatch(r"bmadref-(\d+)-(\d+[a-z]*)", label)   # ticket ids may carry a letter: 3a, 7c
    return f"{m.group(1)}.{m.group(2)}" if m else None


OWNED_LABEL = re.compile(r"^(bmad(-.*)?|bmadref-.*|risk-.*|hitl)$")


# --------------------------------------------------------------------------- redaction

HOLD_PATTERNS = {
    "IPv4 address": r"\b(?:25[0-5]|2[0-4]\d|1?\d?\d)(?:\.(?:25[0-5]|2[0-4]\d|1?\d?\d)){3}\b",
    "cloud resource id": r"\b(?:i|mi|sg|vpc|subnet|ami|eni|vol|snap)-[0-9a-f]{8,17}\b",
    "12-digit account number": r"(?<![\w.])\d{12}(?![\w.])",
    "cloud ARN": r"\barn:a" + r"ws[\w-]*:",
    "access key id": r"\bA(?:KIA|SIA)[0-9A-Z]{16}\b",
    "Atlassian token": r"\bATATT[0-9A-Za-z_\-=]{10,}",
    "private key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "credential assignment": r"(?i)\b(?:password|passwd|pwd|secret|api[_-]?key|token)\s*[:=]\s*['\"]?(?=[^\s'\"]*\d)[^\s'\"]{8,}",
}
INTERNAL_DOMAINS = ["internal", "local", "amazonaws.com"]
MASK_PATTERNS = [
    ("host", r"\bssh\s+(?!-)[\w@.\-]+", "ssh [host]"),
    ("email", r"\b[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+\b", "[email]"),
    ("number", r"(?<![\w.])0\d{9,10}(?![\w.])", "[number]"),
]


def mask_patterns() -> list[tuple[str, str, str]]:
    domains = "|".join(re.escape(d.strip(".")) for d in [*MASK_DOMAINS, *INTERNAL_DOMAINS])
    ssh, *rest = MASK_PATTERNS
    return [ssh, ("host", rf"\b[\w.\-]+\.(?:{domains})\b", "[host]"), *rest]


def _entropy(s: str) -> float:
    counts = Counter(s)
    return -sum(c / len(s) * math.log2(c / len(s)) for c in counts.values())


def held_matches(text: str) -> list[str]:
    """What each hold pattern matched, redacted to its first characters, for the preview."""
    def redact(m: str) -> str:
        return f"`{m[:6]}…` ({len(m)} chars)"
    out = [f"{name} {redact(m.group(0))}" for name, pat in HOLD_PATTERNS.items() if (m := re.search(pat, text))]
    for tok in re.findall(r"[A-Za-z0-9+/_\-=]{32,}", text):
        if (re.search(r"[a-z]", tok) and re.search(r"[A-Z]", tok) and re.search(r"\d", tok)
                and "/" not in tok and _entropy(tok) >= 4.2):
            out.append(f"high-entropy string {redact(tok)}")
            break
    return out


def mentions(*texts: str) -> set[str]:
    return set(re.findall(rf"\b{PROJECT}-\d+\b", "\n".join(texts)))


def scrub(text: str) -> tuple[str, list[str], Counter]:
    """Return (masked text, hold reasons, mask counts)."""
    held = [name for name, pat in HOLD_PATTERNS.items() if re.search(pat, text)]
    for tok in re.findall(r"[A-Za-z0-9+/_\-=]{32,}", text):
        if (re.search(r"[a-z]", tok) and re.search(r"[A-Z]", tok) and re.search(r"\d", tok)
                and "/" not in tok and _entropy(tok) >= 4.2):
            held.append("high-entropy string")
            break
    masked: Counter = Counter()
    for kind, pat, repl in mask_patterns():
        text, n = re.subn(pat, repl, text)
        if n:
            masked[kind] += n
    return text, held, masked


# --------------------------------------------------------------------------- reading the tree

def frontmatter(text: str) -> dict[str, str]:
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    out: dict[str, str] = {}
    if m:
        for k, v in re.findall(r"^(\w+):[ \t]*(.*)$", m.group(1), re.M):
            out[k] = v.strip().strip("'\"")
    return out


def section(text: str, heading: str) -> str:
    m = re.search(rf"^## {re.escape(heading)}[ \t]*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    return m.group(1).strip() if m else ""


def cap(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + " …"


def git_dates(root: Path, pathspec: str) -> dict[str, tuple[str, str]]:
    """Map each current path under `pathspec` to (first, last) date of real work on it.

    Follows renames across the whole history in one `git log` pass, and ignores bulk commits
    (tree moves such as a BMad migration) so their date is not mistaken for
    when a ticket was opened or finished.
    """
    out = jira_common.git(root, "-c", "diff.renameLimit=0", "-c", "core.quotePath=false", "log", "-M", "--name-status",
                          "--format=C\t%h\t%as", "--", pathspec)
    if out is None:   # not a git repository, or no commit yet
        return {}
    commits: list[tuple[str, list[list[str]]]] = []
    for line in out.splitlines():
        if line.startswith("C\t"):
            commits.append((line.split("\t")[2], []))
        elif line.strip() and commits:
            commits[-1][1].append(line.split("\t"))
    chains: dict[str, int] = {}
    dates: dict[int, list[str]] = defaultdict(list)
    next_id = 0
    for date, entries in reversed(commits):          # oldest first
        bulk = len(entries) > BULK_COMMIT_FILES
        for e in entries:
            st = e[0]
            if st.startswith("R") and len(e) == 3:
                cid = chains.pop(e[1], None)
                if cid is None:
                    cid, next_id = next_id, next_id + 1
                chains[e[2]] = cid
            elif st.startswith("D"):
                chains.pop(e[1], None)
                continue
            else:
                path = e[-1]
                if path not in chains:
                    chains[path], next_id = next_id, next_id + 1
                cid = chains[path]
            if not bulk:
                dates[cid].append(date)
    return {p: (min(dates[c]), max(dates[c])) for p, c in chains.items() if dates.get(c)}


def ticket_type(entry_type: str, plan_type: str) -> str:
    if entry_type == "bug" or plan_type == "bugfix":
        return TYPES["bug"]
    if entry_type == "spike":
        return TYPES["spike"]
    return TYPES["story"]


def epic_state(states: list[str]) -> str:
    s = set(states)
    if not s:
        return "draft"
    if s <= {"dropped"}:
        return "dropped"
    if s <= DONE_STATES:
        return "done"
    if s & {"in-progress", "in-review", "built", "review", "done"}:
        return "in-progress"
    if s <= {"blocked", "dropped"}:
        return "blocked"
    return "draft"


def load_tree(root: Optional[Path] = None, dates: Optional[dict[str, tuple[str, str]]] = None) -> list[Item]:
    root = root or ROOT
    tree = root / TREE
    if not (tree / "tickets.toml").is_file():
        raise JiraError(f"{TREE}/tickets.toml not found: [jira] initiative must name an initiative sliced into epics")
    top = tomllib.loads((tree / "tickets.toml").read_text(encoding="utf-8"))
    if not top.get("epic"):
        raise JiraError(f"{TREE}/tickets.toml lists no [[epic]]: this sync mirrors an initiative sliced into epics")
    if dates is None:
        dates = git_dates(root, OUTPUT)
    items: list[Item] = []
    for ep in top["epic"]:
        if not re.fullmatch(r"\d+", str(ep.get("id", ""))):
            raise JiraError(f"epic {ep.get('slug')!r} has id {ep.get('id')!r}: this sync needs a number")
        eid, slug = ep["id"], ep["slug"]
        eref = f"E{eid}"
        folder = tree / slug
        ttoml = folder / "tickets" / "tickets.toml"
        entries = tomllib.loads(ttoml.read_text(encoding="utf-8")).get("entry", []) if ttoml.exists() else []
        plans: dict[str, Path] = {}
        for p in sorted((folder / "tickets").glob("*-plan.md")):
            t = frontmatter(p.read_text(encoding="utf-8")).get("ticket")
            if t:
                plans[t] = p
        # A ticket may have its own file beside the plan; triage writes `jira:` there.
        tickets: dict[str, Path] = {}
        for p in sorted((folder / "tickets").glob("*.md")):
            t = None if p.name.endswith("-plan.md") else frontmatter(p.read_text(encoding="utf-8")).get("id")
            if t:
                tickets[t] = p
        children: list[Item] = []
        for e in entries:
            ref = f"{eid}.{e['id']}"
            if not re.fullmatch(r"\d+[a-z]*", str(e["id"])):
                raise JiraError(f"ticket {ref} in {slug}: this sync needs ids such as 3 or 3a")
            plan = plans.get(str(e["id"]))
            ptext = plan.read_text(encoding="utf-8") if plan else ""
            fm = frontmatter(ptext) if plan else {}
            tfile = tickets.get(str(e["id"]))
            key = jira_key(frontmatter(tfile.read_text(encoding="utf-8")) if tfile else {}, fm)
            state = fm.get("status", "draft")
            rel = str(plan.relative_to(root)) if plan else None
            first, last = dates.get(rel, (None, None)) if rel else (None, None)
            start = fm.get("created") or first
            due = last if state in DONE_STATES else None
            if start and due and due < start:
                due = start
            parts = [e.get("description", "").strip()]
            if e.get("verify"):
                parts.append("### Done when\n" + e["verify"].strip())
            problem = re.search(r"^\*\*Problem:\*\*\s*(.+)$", ptext, re.M)
            approach = re.search(r"^\*\*Approach:\*\*\s*(.+)$", ptext, re.M)
            if problem:
                parts.append("### Problem\n" + cap(problem.group(1), SECTION_MAX))
            if approach:
                parts.append("### Approach\n" + cap(approach.group(1), SECTION_MAX))
            if not (problem or approach) and section(ptext, "Story"):
                parts.append("### Story\n" + cap(section(ptext, "Story"), SECTION_MAX))
            trace = [f"- BMad ref: `{ref}` (epic {eid}, ticket {e['id']})", f"- Status in the repo: {state}"]
            if e.get("v6_key") or fm.get("v6_key"):
                trace.append(f"- v6 key: {e.get('v6_key') or fm.get('v6_key')}")
            if e.get("covers"):
                trace.append("- Covers: " + ", ".join(e["covers"]))
            if rel:
                trace.append(f"- Plan: `{rel}`")
            if fm.get("final_revision"):
                trace.append(f"- Final revision: `{fm['final_revision'][:10]}`")
            parts.append("### Traceability\n" + "\n".join(trace))
            parts.append(FOOTER)
            body, held, masked = scrub("\n\n".join(p for p in parts if p))
            title, held_t, masked_t = scrub(e["title"])
            after = []
            for a in e.get("after", []) or []:
                if isinstance(a, int):
                    after.append(f"{eid}.{a}")
                elif isinstance(a, str) and re.fullmatch(r"\d+\.\d+[a-z]*", a):
                    after.append(a)
                elif isinstance(a, str) and re.fullmatch(r"\d+[a-z]+", a):
                    after.append(f"{eid}.{a}")
            plan_type = fm.get("type", "")
            labels = [REPO_LABEL, f"bmad-epic-{eid}", f"bmadref-{eid}-{e['id']}"]
            if e.get("risk"):
                labels.append(f"risk-{e['risk']}")
            if e.get("hitl"):
                labels.append("hitl")
            if plan_type:
                labels.append(f"bmad-type-{plan_type}")
            children.append(Item(
                ref=ref, kind="ticket", epic_ref=eref, title=cap(title, SUMMARY_MAX),
                issuetype=ticket_type(e.get("type", "story"), plan_type), state=state,
                labels=sorted(set(labels)), body=body, start=start, due=due, after=after,
                held=sorted(set(held + held_t)), masked=masked + masked_t,
                jira_key=key, path=rel or (str(tfile.relative_to(root)) if tfile else None),
                sources=[str(ttoml.relative_to(root))] + ([rel] if rel else []),
                mentions=mentions(e.get("description", ""), e.get("verify", ""), ptext) - {key}))
        # the epic itself
        emd = folder / f"{slug}.md"
        etext = emd.read_text(encoding="utf-8") if emd.exists() else ""
        efm = frontmatter(etext)
        kept = [c for c in children if not c.excluded]
        estate = epic_state([c.state for c in kept])
        counts = Counter(c.state for c in kept)
        desc = section(etext, "Description")
        if len(desc) < 120:   # v6-ported epics often carry only their title here
            extra = [x for x in (section(etext, "Outcome"), ep.get("description", "")) if x and x not in desc]
            desc = "\n\n".join([d for d in (desc if desc.strip() != ep["title"] else "",) if d] + extra)
        trace = [f"- BMad ref: `{eref}`", f"- Tickets: {len(kept)} ("
                 + ", ".join(f"{n} {s}" for s, n in sorted(counts.items())) + ")"]
        if ep.get("covers"):
            trace.append("- Covers: " + ", ".join(ep["covers"]))
        trace.append(f"- Folder: `{TREE}/{slug}/`")
        retro = folder / f"{slug}-retrospective.md"
        if retro.exists():
            trace.append(f"- Retrospective: `{retro.relative_to(root)}`")
        body, held, masked = scrub("\n\n".join([cap(desc, EPIC_DESCRIPTION_MAX),
                                                "### Traceability\n" + "\n".join(trace), FOOTER]))
        title, held_t, masked_t = scrub(ep["title"])
        starts = [c.start for c in kept if c.start]
        dues = [c.due for c in kept if c.due]
        labels = [REPO_LABEL, "bmad-epic", f"bmad-epic-{eid}", f"bmadref-e{eid}"]
        if efm.get("risk"):
            labels.append(f"risk-{efm['risk']}")
        after = [f"E{a['epic']}" for a in ep.get("after", []) or [] if isinstance(a, dict) and "epic" in a]
        after += [f"E{a}" for a in ep.get("after", []) or [] if isinstance(a, int)]
        items.append(Item(
            ref=eref, kind="epic", epic_ref=eref, title=cap(title, SUMMARY_MAX), issuetype=TYPES["epic"],
            state=estate, labels=sorted(set(labels)), body=body,
            start=min(starts) if starts else None,
            due=max(dues) if dues and estate in DONE_STATES else None,
            after=after, held=sorted(set(held + held_t)), masked=masked + masked_t))
        items.extend(children)
    return items + load_backlog(root, dates)


def jira_key(*fms: dict[str, str]) -> Optional[str]:
    """The `jira:` key a ticket's frontmatter names, if any (first file that has one wins)."""
    for fm in fms:
        v = fm.get("jira", "").strip().upper()
        if v:
            if not JIRA_KEY.fullmatch(v) or not v.startswith(PROJECT + "-"):
                raise JiraError(f"frontmatter `jira: {v}` is not a {PROJECT} issue key")
            return v
    return None


def load_backlog(root: Path, dates: dict[str, tuple[str, str]]) -> list[Item]:
    """Each ticket file in the backlog folder (its `-plan.md` sibling carries the state)."""
    folder = root / BACKLOG
    if not folder.is_dir():
        return []
    plans: dict[str, Path] = {}
    for p in folder.glob("*-plan.md"):
        plans[frontmatter(p.read_text(encoding="utf-8")).get("ticket") or p.name[:-len("-plan.md")]] = p
    items: list[Item] = []
    for f in sorted(folder.glob("*.md")):
        if f.name.endswith("-plan.md"):
            continue
        stem, text = f.stem, f.read_text(encoding="utf-8")
        fm = frontmatter(text)
        plan = plans.get(stem)
        pfm = frontmatter(plan.read_text(encoding="utf-8")) if plan else {}
        state = pfm.get("status") or "backlog"
        rel = str(f.relative_to(root))
        prel = str(plan.relative_to(root)) if plan else None
        first, last = dates.get(rel, (None, None))
        start = pfm.get("created") or first
        due = (dates.get(prel, (None, None))[1] if prel else None) or last if state in DONE_STATES else None
        if start and due and due < start:
            due = start
        ref = BACKLOG_REF + stem
        parts = [cap(section(text, "Description"), SECTION_MAX)]
        if section(text, "Acceptance Criteria"):
            parts.append("### Acceptance criteria\n" + cap(section(text, "Acceptance Criteria"), SECTION_MAX))
        trace = [f"- BMad ref: `{ref}` (backlog, no epic)", f"- Status in the repo: {state}",
                 f"- Ticket: `{rel}`"]
        if fm.get("severity"):
            trace.append(f"- Severity: {fm['severity']}")
        if prel:
            trace.append(f"- Plan: `{prel}`")
        if pfm.get("final_revision"):
            trace.append(f"- Final revision: `{pfm['final_revision'][:10]}`")
        parts.append("### Traceability\n" + "\n".join(trace))
        parts.append(FOOTER)
        body, held, masked = scrub("\n\n".join(p for p in parts if p))
        title, held_t, masked_t = scrub(fm.get("title") or stem)
        plan_type = pfm.get("type", "")
        labels = [REPO_LABEL, "bmad-backlog", "bmadref-backlog-" + stem]
        if fm.get("risk"):
            labels.append(f"risk-{fm['risk']}")
        if fm.get("hitl") == "true":
            labels.append("hitl")
        if plan_type:
            labels.append(f"bmad-type-{plan_type}")
        items.append(Item(
            ref=ref, kind="ticket", epic_ref="", title=cap(title, SUMMARY_MAX),
            issuetype=ticket_type(fm.get("type", "story"), plan_type), state=state,
            labels=sorted(set(labels)), body=body, start=start, due=due,
            held=sorted(set(held + held_t)), masked=masked + masked_t,
            jira_key=jira_key(fm, pfm), path=rel, sources=[rel] + ([prel] if prel else []),
            mentions=mentions(text, plan.read_text(encoding="utf-8") if plan else "") - {jira_key(fm, pfm)}))
    return items


# --------------------------------------------------------------------------- markdown -> ADF

INLINE = re.compile(r"`([^`]+)`|\*\*(.+?)\*\*|\[([^\]]+)\]\(([^)\s]+)\)|(?<![\w*])_([^_]+)_(?![\w*])")


def _inline(text: str) -> list[dict]:
    nodes: list[dict] = []
    pos = 0
    for m in INLINE.finditer(text):
        if m.start() > pos:
            nodes.append({"type": "text", "text": text[pos:m.start()]})
        if m.group(1) is not None:
            nodes.append({"type": "text", "text": m.group(1), "marks": [{"type": "code"}]})
        elif m.group(2) is not None:
            nodes.append({"type": "text", "text": m.group(2), "marks": [{"type": "strong"}]})
        elif m.group(3) is not None:
            url = m.group(4)
            node = {"type": "text", "text": m.group(3)}
            if url.startswith(("http://", "https://")):
                node["marks"] = [{"type": "link", "attrs": {"href": url}}]
            nodes.append(node)
        else:
            nodes.append({"type": "text", "text": m.group(5), "marks": [{"type": "em"}]})
        pos = m.end()
    if pos < len(text):
        nodes.append({"type": "text", "text": text[pos:]})
    return [n for n in nodes if n["text"]]


def to_adf(md: str) -> dict:
    content: list[dict] = []
    for block in re.split(r"\n\s*\n", md.strip()):
        lines = [ln.rstrip() for ln in block.splitlines() if ln.strip()]
        if not lines:
            continue
        para: list[str] = []
        items: list[str] = []

        def flush_para():
            if para:
                inl = _inline(" ".join(para))
                if inl:
                    content.append({"type": "paragraph", "content": inl})
                para.clear()

        def flush_list():
            if items:
                content.append({"type": "bulletList", "content": [
                    {"type": "listItem", "content": [{"type": "paragraph", "content": _inline(i) or [{"type": "text", "text": "-"}]}]}
                    for i in items]})
                items.clear()

        for ln in lines:
            h = re.match(r"^(#{1,6})\s+(.*)$", ln)
            li = re.match(r"^\s*[-*]\s+(.*)$", ln)
            if h:
                flush_para(); flush_list()
                content.append({"type": "heading", "attrs": {"level": min(6, max(3, len(h.group(1))))},
                                "content": _inline(h.group(2)) or [{"type": "text", "text": h.group(2)}]})
            elif li:
                flush_para()
                items.append(li.group(1))
            else:
                flush_list()
                para.append(ln.strip())
        flush_para(); flush_list()
    return {"type": "doc", "version": 1, "content": content}


# --------------------------------------------------------------------------- Jira client

class Jira(JiraClient):
    # -- reads
    def myself(self) -> dict:
        return self.request("GET", "/rest/api/3/myself")

    def project(self) -> dict:
        return self.request("GET", f"/rest/api/3/project/{PROJECT}")

    def statuses(self) -> dict[str, set[str]]:
        return {t["name"]: {s["name"] for s in t["statuses"]}
                for t in self.request("GET", f"/rest/api/3/project/{PROJECT}/statuses")}

    def field_id(self, name: str) -> Optional[str]:
        for f in self.request("GET", "/rest/api/3/field"):
            if f["name"].lower() == name.lower():
                return f["id"]
        return None

    def create_fields(self, issuetype_id: str) -> set[str]:
        r = self.request("GET", f"/rest/api/3/issue/createmeta/{PROJECT}/issuetypes/{issuetype_id}?maxResults=200")
        return {f["fieldId"] for f in r.get("fields", r.get("values", []))}

    def search_repo_issues(self) -> dict[str, dict]:
        """ref -> {key, status, labels, issuetype, parent, blocked_by:set(keys)} for every synced issue."""
        out: dict[str, dict] = {}
        token = None
        while True:
            body = {"jql": f"project = {PROJECT} AND labels = {REPO_LABEL} ORDER BY key",
                    "fields": ["summary", "status", "labels", "issuetype", "parent", "issuelinks"],
                    "maxResults": 100}
            if token:
                body["nextPageToken"] = token
            r = self.request("POST", "/rest/api/3/search/jql", body)
            for iss in r.get("issues", []):
                f = iss["fields"]
                ref = next((x for x in map(ref_from_label, f.get("labels", [])) if x), None)
                if not ref:
                    continue
                blocked_by = set()
                for ln in f.get("issuelinks", []):
                    if ln["type"]["name"] == "Blocks" and "inwardIssue" in ln:
                        blocked_by.add(ln["inwardIssue"]["key"])
                out[ref] = {"key": iss["key"], "status": f["status"]["name"], "labels": f.get("labels", []),
                            "issuetype": f["issuetype"]["name"],
                            "parent": (f.get("parent") or {}).get("key"), "blocked_by": blocked_by}
            token = r.get("nextPageToken")
            if not token:
                return out

    def issue_brief(self, key: str) -> Optional[dict]:
        """The fields the sync compares, for one issue by key; None when it does not exist."""
        try:
            iss = self.request("GET", f"/rest/api/3/issue/{key}?fields=status,labels,issuetype,parent,issuelinks")
        except JiraError as e:
            if "HTTP 404" in str(e):
                return None
            raise
        f = iss["fields"]
        return {"key": iss["key"], "status": f["status"]["name"], "labels": f.get("labels", []),
                "issuetype": f["issuetype"]["name"], "parent": (f.get("parent") or {}).get("key"),
                "blocked_by": {ln["inwardIssue"]["key"] for ln in f.get("issuelinks", [])
                               if ln["type"]["name"] == "Blocks" and "inwardIssue" in ln}}

    # -- writes
    def add_comment(self, key: str, md: str) -> None:
        self.request("POST", f"/rest/api/3/issue/{key}/comment", {"body": to_adf(md)})

    def create_bulk(self, fields_list: list[dict]) -> list[Optional[str]]:
        r = self.request("POST", "/rest/api/3/issue/bulk", {"issueUpdates": [{"fields": f} for f in fields_list]})
        failed = {e["failedElementNumber"]: e for e in r.get("errors", [])}
        keys = iter(i["key"] for i in r.get("issues", []))
        out: list[Optional[str]] = []
        for n in range(len(fields_list)):
            out.append(None if n in failed else next(keys))
        for n, e in failed.items():
            print(f"  ! create failed for element {n}: {json.dumps(e.get('elementErrors', e))[:400]}", file=sys.stderr)
        return out

    def update(self, key: str, fields: dict) -> None:
        self.request("PUT", f"/rest/api/3/issue/{key}?notifyUsers=false", {"fields": fields})

    def transitions(self, key: str) -> dict[str, str]:
        r = self.request("GET", f"/rest/api/3/issue/{key}/transitions")
        return {t["to"]["name"]: t["id"] for t in r.get("transitions", [])}

    def transition(self, key: str, transition_id: str) -> None:
        self.request("POST", f"/rest/api/3/issue/{key}/transitions", {"transition": {"id": transition_id}})

    def delete(self, key: str) -> None:
        self.request("DELETE", f"/rest/api/3/issue/{key}")

    def link_blocks(self, blocker: str, blocked: str) -> None:
        # Read side: on the blocked issue the link shows `inwardIssue` = blocker ("is blocked by").
        # Create side: the same link is posted with inwardIssue = blocker, outwardIssue = blocked.
        self.request("POST", "/rest/api/3/issueLink",
                     {"type": {"name": "Blocks"}, "inwardIssue": {"key": blocker}, "outwardIssue": {"key": blocked}})


# --------------------------------------------------------------------------- sync engine

def content_hash(fields: dict) -> str:
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()[:16]


def load_map(root: Optional[Path] = None) -> dict:
    p = (root or ROOT) / MAP_PATH
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"version": 1, "issues": {}}


def save_map(m: dict, root: Optional[Path] = None) -> None:
    m["issues"] = dict(sorted(m["issues"].items(), key=lambda kv: _ref_sort(kv[0])))
    ((root or ROOT) / MAP_PATH).write_text(json.dumps(m, indent=1, sort_keys=False) + "\n", encoding="utf-8")


def _ref_sort(ref: str) -> tuple:
    if ref.startswith(BACKLOG_REF):
        return (10 ** 9, 0, ref)
    if ref.startswith("E"):
        return (int(ref[1:]), -1)
    a, b = ref.split(".")
    m = re.fullmatch(r"(\d+)(.*)", b)
    return (int(a), int(m.group(1)), m.group(2)) if m else (int(a), 10 ** 9, b)


@dataclass
class Plan:
    create: list[Item] = field(default_factory=list)
    update: list[Item] = field(default_factory=list)
    unchanged: list[Item] = field(default_factory=list)
    transition: list[tuple[Item, str, str]] = field(default_factory=list)   # item, from, to
    link: list[tuple[str, str]] = field(default_factory=list)               # blocker ref, blocked ref
    held: list[Item] = field(default_factory=list)
    orphans: list[str] = field(default_factory=list)
    type_mismatch: list[tuple[Item, str]] = field(default_factory=list)
    prune: list[tuple[Item, str]] = field(default_factory=list)              # excluded item, its Jira key
    adopt: list[Item] = field(default_factory=list)                          # first sync of a `jira:` ticket
    reasons: dict[str, list[str]] = field(default_factory=dict)             # hold reasons found while planning


def desired_fields(item: Item, keys: dict[str, str], start_field: Optional[str], other_labels: Iterable[str] = ()) -> dict:
    f = {
        "summary": item.title,
        "description": to_adf(item.body),
        "labels": sorted(set(item.labels) | set(other_labels)),
        "duedate": item.due,
    }
    if start_field:
        f[start_field] = item.start
    if item.kind == "ticket" and keys.get(item.epic_ref):
        f["parent"] = {"key": keys[item.epic_ref]}
    return f


def hash_fields(item: Item, keys: dict[str, str]) -> str:
    if item.jira_key:   # adopted: only our labels are ours to write
        return content_hash({"adopt": item.jira_key, "l": item.labels})
    return content_hash({"t": item.title, "b": item.body, "l": item.labels, "s": item.start, "d": item.due,
                         "p": keys.get(item.epic_ref) if item.kind == "ticket" else None})


def adopt_remote(jira, items: list[Item], remote: dict[str, dict]) -> None:
    """Put each `jira:` ticket's issue into `remote` under the ticket's ref, read by key.

    A ticket whose issue is missing, or already synced under another ref, is held back with
    the reason, so the sync never writes to the wrong issue and never creates a duplicate.
    """
    owner = {r["key"]: ref for ref, r in remote.items()}
    for it in items:
        if not it.jira_key:
            continue
        r = remote.get(it.ref)
        if r and r["key"] != it.jira_key:
            it.held.append(f"frontmatter names {it.jira_key} but {r['key']} carries this ticket's label")
            continue
        if owner.get(it.jira_key, it.ref) != it.ref:
            it.held.append(f"{it.jira_key} is already synced as {owner[it.jira_key]}")
            continue
        if r is None:
            r = jira.issue_brief(it.jira_key)
            if r is None:
                it.held.append(f"{it.jira_key} does not exist in Jira")
                continue
            remote[it.ref] = r


def adoption_comment(item: Item) -> str:
    return (f"This report is tracked in the {REPO_NAME} repository as `{item.path}` "
            f"(BMad ref `{item.ref}`). From now on the repository sync moves this issue's status and "
            f"owns its `bmad` labels; the summary, description and comments stay as they are.")


def make_plan(items: list[Item], remote: dict[str, dict], mapping: dict, allow: set[str]) -> Plan:
    plan = Plan()
    keys = {ref: r["key"] for ref, r in remote.items()}
    for ref, v in mapping.get("issues", {}).items():
        keys.setdefault(ref, v["key"])
    known = {i.ref for i in items if not i.excluded}
    synced = set(keys.values())
    for item in items:
        if item.excluded and not item.jira_key:
            if item.ref in keys:
                plan.prune.append((item, keys[item.ref]))
            continue
        if item.jira_key:
            # adopted: none of our text is sent, so only adoption problems hold it back
            problems = [h for h in item.held if item.jira_key in h]
            if problems:
                plan.held.append(item)
                continue
            r = remote.get(item.ref)
            ours = r is not None and item.ref in map(ref_from_label, r["labels"])
            if item.ref not in mapping.get("issues", {}) and not ours:
                plan.adopt.append(item)
        elif item.held and item.ref not in allow:
            plan.held.append(item)
            continue
        r = remote.get(item.ref)
        if r is None and item.jira_key:
            plan.update.append(item)      # offline preview: the issue is read only when connected
            continue
        if r is None:
            stray = sorted(item.mentions - synced, key=lambda k: int(k.split("-")[1]))
            if stray and item.ref not in allow:
                plan.reasons[item.ref] = [f"mentions {', '.join(stray)}, a Jira issue we did not create, "
                                          f"but has no `jira:` frontmatter"]
                plan.held.append(item)
                continue
            plan.create.append(item)
        else:
            if r["issuetype"] != item.issuetype and not item.jira_key:
                plan.type_mismatch.append((item, r["issuetype"]))
            stored = mapping.get("issues", {}).get(item.ref, {}).get("hash")
            if stored == hash_fields(item, keys) and not _labels_drifted(item, r):
                plan.unchanged.append(item)
            else:
                plan.update.append(item)
            if r["status"] != item.status:
                plan.transition.append((item, r["status"], item.status))
        if r is None and item.status != STATUS["draft"]:   # a new issue starts in the first column
            plan.transition.append((item, STATUS["draft"], item.status))
        existing = r["blocked_by"] if r else set()
        for b in ([] if item.jira_key else item.after):
            if b in known and keys.get(b) not in existing:
                plan.link.append((b, item.ref))
    excluded = {i.ref for i in items if i.excluded}
    plan.orphans = sorted((ref for ref in remote if ref not in known and ref not in excluded), key=_ref_sort)
    return plan


def _labels_drifted(item: Item, r: dict) -> bool:
    return {x for x in r["labels"] if OWNED_LABEL.match(x)} != set(item.labels)


def apply_plan(plan: Plan, jira, remote: dict[str, dict], mapping: dict, project_id: str,
               type_ids: dict[str, str], start_field: Optional[str], root: Optional[Path] = None) -> Counter:
    done: Counter = Counter()
    keys = {ref: r["key"] for ref, r in remote.items()}
    for ref, v in mapping["issues"].items():
        keys.setdefault(ref, v["key"])

    def record(item: Item, key: str):
        keys[item.ref] = key
        mapping["issues"][item.ref] = {"key": key, "hash": hash_fields(item, keys)}

    # 1. creates, epics first so tickets can name their parent
    for kind in ("epic", "ticket"):
        batch = [i for i in plan.create if i.kind == kind]
        for n in range(0, len(batch), 50):
            chunk = batch[n:n + 50]
            fields = []
            for it in chunk:
                f = {k: v for k, v in desired_fields(it, keys, start_field).items() if v is not None}
                f["project"] = {"id": project_id}
                f["issuetype"] = {"id": type_ids[it.issuetype]}
                fields.append(f)
            for it, key in zip(chunk, jira.create_bulk(fields)):
                if key:
                    record(it, key)
                    done["created"] += 1
                else:
                    done["create failed"] += 1
            save_map(mapping, root)
            print(f"  created {done['created']} so far")
    # 2. updates
    adopted = {i.ref for i in plan.adopt}
    for n, it in enumerate(plan.update, 1):
        r = remote[it.ref]
        others = [x for x in r["labels"] if not OWNED_LABEL.match(x)]
        if it.jira_key:
            jira.update(r["key"], {"labels": sorted(set(it.labels) | set(others))})
            if it.ref in adopted:
                jira.add_comment(r["key"], adoption_comment(it))
                done["adopted"] += 1
        else:
            jira.update(r["key"], desired_fields(it, keys, start_field, others))
        record(it, r["key"])
        done["updated"] += 1
        if n % 50 == 0:
            save_map(mapping, root)
            print(f"  updated {n}")
    save_map(mapping, root)
    # 3. status moves
    cache: dict[tuple[str, str], str] = {}
    for it, _frm, to in plan.transition:
        key = keys.get(it.ref)
        if not key:
            continue
        tid = cache.get((it.issuetype, to))
        if tid is None:
            avail = jira.transitions(key)
            if to not in avail:
                print(f"  ! {key} ({it.ref}): no transition to '{to}'", file=sys.stderr)
                done["transition failed"] += 1
                continue
            tid = cache[(it.issuetype, to)] = avail[to]
        try:
            jira.transition(key, tid)
        except JiraError:
            avail = jira.transitions(key)
            if to not in avail:
                raise
            cache[(it.issuetype, to)] = avail[to]
            jira.transition(key, avail[to])
        done["moved"] += 1
    # 4. blocks links
    for blocker, blocked in plan.link:
        if keys.get(blocker) and keys.get(blocked):
            jira.link_blocks(keys[blocker], keys[blocked])
            done["linked"] += 1
    save_map(mapping, root)
    return done


# --------------------------------------------------------------------------- report + CLI

def write_report(plan: Plan, items: list[Item], path: Path, offline: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.parent.name == ".jira-sync":
        (path.parent / ".gitignore").write_text("*\n", encoding="utf-8")
    by_state = Counter(i.state for i in items if i.kind == "ticket")
    masked = sum((i.masked for i in items), Counter())
    lines = [f"# Jira sync preview ({'offline' if offline else 'against ' + SITE + ' / ' + PROJECT})", "",
             f"- Items: {len(items)} ({sum(i.kind == 'epic' for i in items)} epics, {sum(i.kind == 'ticket' for i in items)} tickets)",
             "- Ticket states: " + ", ".join(f"{n} {s}" for s, n in sorted(by_state.items())),
             "- " + summary(plan),
             "- Masked: " + (", ".join(f"{n} {k}" for k, n in sorted(masked.items())) or "nothing"), ""]
    if plan.held:
        lines += ["## Held back (release with --allow <ref> once checked)", ""]
        for i in plan.held:
            why = i.held + plan.reasons.get(i.ref, [])
            found = held_matches(i.title + "\n" + i.body) if i.held else []
            lines.append(f"- `{i.ref}` {i.title}: {'; '.join(why)}"
                         + (f" — matched {', '.join(found)}" if found else "")
                         + (f" — in {', '.join(f'`{s}`' for s in i.sources)}" if i.sources else ""))
        lines.append("")
    if plan.orphans:
        lines += ["## In Jira but no longer in the repo (left alone)", "", ", ".join(plan.orphans), ""]
    if plan.prune:
        lines += ["## Excluded tickets still in Jira (`prune --yes` deletes them)", ""]
        lines += [f"- {key} `{i.ref}` {i.title}" for i, key in plan.prune] + [""]
    if plan.type_mismatch:
        lines += ["## Work type differs (not changed by the sync)", ""]
        lines += [f"- `{i.ref}`: Jira {t}, repo {i.issuetype}" for i, t in plan.type_mismatch] + [""]
    action = {i.ref: "create" for i in plan.create} | {i.ref: "update" for i in plan.update} | \
             {i.ref: "unchanged" for i in plan.unchanged} | {i.ref: f"adopt {i.jira_key}" for i in plan.adopt}
    lines += ["## Issues", ""]
    for it in items:
        if it.ref not in action:
            continue
        lines += [f"### {it.ref} · {it.issuetype} · {action[it.ref]} · {it.status}",
                  f"**{it.title}**  ", f"labels: {' '.join(it.labels)} · start {it.start or '-'} · due {it.due or '-'}"
                  + (f" · blocked by {', '.join(it.after)}" if it.after else ""), "",
                  (f"_Adopted {it.jira_key}: only its status and `bmad*` labels are synced; the reporter's "
                   f"summary and description stay._" if it.jira_key else it.body), "", "---", ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def summary(plan: Plan) -> str:
    """One line of counts; status moves on issues this run creates are split out."""
    created = {i.ref for i in plan.create}
    new_moves = sum(it.ref in created for it, _f, _t in plan.transition)
    return (f"create {len(plan.create)} · update {len(plan.update)} (adoptions {len(plan.adopt)}) · "
            f"unchanged {len(plan.unchanged)} · status moves {len(plan.transition)} ({new_moves} on new issues) · "
            f"links {len(plan.link)} · held back {len(plan.held)} · orphans {len(plan.orphans)} · "
            f"to prune {len(plan.prune)}")


def select(items: list[Item], epics: Optional[list[int]], backlog: bool = False) -> list[Item]:
    if not epics and not backlog:
        return items
    want = {f"E{e}" for e in epics or []}
    return [i for i in items if i.epic_ref in want or (backlog and i.ref.startswith(BACKLOG_REF))]


def connect() -> Jira:
    jira_common.refuse_unattended(PROJECT_ROOT)
    return Jira(SITE, *jira_common.load_credentials(PROJECT_ROOT, SETTINGS))


def cmd_prune(args) -> int:
    """Delete from Jira the issues of tickets that exclude_titles now leaves out. Permanent."""
    items = select(load_tree(), args.epic)
    mapping = load_map()
    jira = connect()
    remote = jira.search_repo_issues()
    adopt_remote(jira, items, remote)
    plan = make_plan(items, remote, mapping, set())
    if not plan.prune:
        print("nothing to prune")
        return 0
    for it, key in plan.prune:
        print(f"  {key}  {it.ref:7} {it.state:8} {it.title}")
    if not args.yes:
        print(f"{len(plan.prune)} issue(s) would be deleted permanently; rerun with --yes to delete them")
        return 0
    for it, key in plan.prune:
        jira.delete(key)
        mapping["issues"].pop(it.ref, None)
    save_map(mapping)
    print(f"deleted {len(plan.prune)} issue(s); map: {MAP_PATH} (commit it)")
    return 0


def cmd_check(_args) -> int:
    jira = connect()
    me = jira.myself()
    print(f"signed in as: {me.get('displayName')}")
    p = jira.project()
    print(f"project: {p['key']} '{p['name']}' ({'team-managed' if p.get('simplified') else 'company-managed'})")
    types = {t["name"]: t["id"] for t in p["issueTypes"]}
    ok = True
    for t in dict.fromkeys(TYPES.values()):
        if t not in types:
            print(f"  ✗ work type missing: {t}"); ok = False
    sts = set().union(*jira.statuses().values())
    for s in sorted(set(STATUS.values())):
        mark = "✓" if s in sts else "✗"
        ok &= s in sts
        print(f"  {mark} status '{s}'")
    start = jira.field_id("Start date")
    print(f"  {'✓' if start else '✗'} field 'Start date' {start or ''}")
    for t in dict.fromkeys(TYPES.values()):
        if t in types:
            have = jira.create_fields(types[t])
            for fid, name in ((start, "Start date"), ("duedate", "Due date"), ("parent", "Parent")):
                if t == TYPES["epic"] and fid == "parent":
                    continue
                if fid and fid not in have:
                    print(f"  ✗ '{name}' is not on the {t} layout"); ok = False
    print("ready to push" if ok else "fix the ✗ items above (Project settings in Jira), then rerun check")
    return 0 if ok else 1


def cmd_plan_or_push(args, push: bool) -> int:
    items = select(load_tree(), args.epic, args.backlog)
    allow = set(args.allow or [])
    mapping = load_map()
    if args.offline:
        remote: dict[str, dict] = {}
    else:
        jira = connect()
        remote = jira.search_repo_issues()
        adopt_remote(jira, items, remote)
    plan = make_plan(items, remote, mapping, allow)
    if args.epic or args.backlog:   # issues outside the selection are not orphans
        plan.orphans = []
    if push and remote and not mapping["issues"] and not args.rebuild_map:
        print(f"refusing to push: {PROJECT} already holds {len(remote)} synced issue(s), but {MAP_PATH} does not exist. "
              "They may belong to another initiative or repository, and this push would overwrite them. "
              "If they are this initiative's and the map was lost, rerun with --rebuild-map.", file=sys.stderr)
        return 1
    report = PROJECT_ROOT / REPORT_PATH
    write_report(plan, items, report, args.offline)
    print(f"items {len(items)} · " + summary(plan))
    print(f"preview: {report.relative_to(PROJECT_ROOT)}")
    if not push:
        return 0
    p = jira.project()
    types = {t["name"]: t["id"] for t in p["issueTypes"]}
    sts = set().union(*jira.statuses().values())
    missing = {it.status for it in items if not it.held or it.ref in allow} - sts
    if missing:
        print(f"refusing to push: status(es) {sorted(missing)} do not exist in {PROJECT}; run `check`", file=sys.stderr)
        return 1
    done = apply_plan(plan, jira, remote, mapping, p["id"], types, jira.field_id("Start date"))
    print("done: " + ", ".join(f"{n} {k}" for k, n in done.items()) + f" ({jira.calls} API calls)")
    print(f"map: {MAP_PATH} (commit it)")
    return 0 if not (done["create failed"] or done["transition failed"]) else 1


def main(argv: Optional[list[str]] = None) -> int:
    jira_common.utf8_output()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--project-root", type=Path, help="default: found by walking up from the working directory")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    for name in ("plan", "push"):
        sp = sub.add_parser(name)
        sp.add_argument("--epic", type=int, nargs="+", help="only these epic ids (default: all)")
        sp.add_argument("--backlog", action="store_true", help="only the backlog tickets (with --epic: those too)")
        sp.add_argument("--allow", nargs="+", help="refs to push although held back (secret-like text, or a mention of an unknown issue)")
        sp.add_argument("--offline", action="store_true", help=argparse.SUPPRESS if name == "push" else
                        "do not read Jira; everything shows as a create")
        if name == "push":
            sp.add_argument("--rebuild-map", action="store_true",
                            help="jira-map.json was lost: take the synced issues found in Jira as this initiative's")
    sp = sub.add_parser("prune", help="delete excluded tickets (exclude_titles) from Jira; lists only without --yes")
    sp.add_argument("--epic", type=int, nargs="+", help="only these epic ids (default: all)")
    sp.add_argument("--yes", action="store_true", help="really delete (permanent)")
    args = ap.parse_args(argv)
    if args.cmd == "push" and args.offline:
        ap.error("push cannot run offline")
    try:
        configure_from_project(args.project_root or Path.cwd())
        jira_common.refuse_unattended(PROJECT_ROOT)
        if args.cmd == "check":
            return cmd_check(args)
        if args.cmd == "prune":
            return cmd_prune(args)
        return cmd_plan_or_push(args, push=args.cmd == "push")
    except JiraError as e:
        print(f"jira_sync: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
