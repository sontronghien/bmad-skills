#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# ///
"""Print one Jira issue as plain markdown: fields, description, comments, links, attachments.

    jira_issue.py ABC-12
    jira_issue.py https://your-team.atlassian.net/browse/ABC-12
    jira_issue.py ABC-12 --attachments /path/to/scratch/ABC-12

Read-only. The site and project come from `_bmad/custom/jira.toml`; credentials from env JIRA_EMAIL +
JIRA_API_TOKEN, else the git-ignored credentials file. The token is never printed, and only the configured
site is ever contacted, so a pasted link to another host cannot receive it. Refuses to run unattended.
"""
from __future__ import annotations

import argparse
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path


sys.dont_write_bytecode = True
import jira_common  # noqa: E402

KEY_RE = re.compile(r"\b([A-Z][A-Z0-9]+-\d+)\b")


def parse_ref(ref: str, site_url: str) -> str:
    """Issue key from a key or a link to the project's Jira site; SystemExit on anything else."""
    ref = ref.strip()
    if "://" in ref:
        u = urllib.parse.urlparse(ref)
        site = urllib.parse.urlparse(site_url).hostname
        if u.hostname != site:
            raise SystemExit(f"jira_issue: {u.hostname} is not this project's Jira site ({site}); refusing to send credentials")
        q = urllib.parse.parse_qs(u.query)
        for name in ("selectedIssue", "issueKey"):
            if q.get(name):
                return q[name][0].upper()
        keys = KEY_RE.findall(u.path)
        if keys:
            return keys[-1]
        raise SystemExit(f"jira_issue: no issue key in {ref}")
    m = KEY_RE.fullmatch(ref.upper())
    if not m:
        raise SystemExit(f"jira_issue: {ref!r} is neither an issue key (ABC-12) nor a link to one")
    return m.group(1)


# --------------------------------------------------------------------------- ADF -> markdown

def adf_text(node, depth: int = 0) -> str:
    """Render Atlassian Document Format to readable markdown. Unknown nodes keep their text."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(adf_text(n, depth) for n in node)
    t, kids, attrs = node.get("type"), node.get("content", []), node.get("attrs", {}) or {}
    inner = lambda: "".join(adf_text(k, depth) for k in kids)  # noqa: E731
    if t == "text":
        s = node.get("text", "")
        for mark in node.get("marks", []) or []:
            mt = mark.get("type")
            if mt == "code":
                s = f"`{s}`"
            elif mt == "strong":
                s = f"**{s}**"
            elif mt == "link":
                s = f"[{s}]({(mark.get('attrs') or {}).get('href', '')})"
        return s
    if t == "hardBreak":
        return "\n"
    if t == "paragraph":
        return inner() + "\n\n"
    if t == "heading":
        return "#" * min(int(attrs.get("level", 3)) + 2, 6) + " " + inner() + "\n\n"
    if t in ("bulletList", "orderedList"):
        out = []
        for n, item in enumerate(kids, 1):
            body = "".join(adf_text(k, depth + 1) for k in item.get("content", [])).strip()
            bullet = f"{n}." if t == "orderedList" else "-"
            out.append("  " * depth + f"{bullet} " + body.replace("\n\n", "\n" + "  " * (depth + 1)))
        return "\n".join(out) + "\n\n"
    if t == "codeBlock":
        return f"```{attrs.get('language', '')}\n{inner()}\n```\n\n"
    if t == "blockquote":
        return "".join("> " + line + "\n" for line in inner().strip().splitlines()) + "\n"
    if t == "rule":
        return "---\n\n"
    if t == "mention":
        return "@" + str(attrs.get("text", "")).lstrip("@")
    if t in ("inlineCard", "blockCard", "embedCard"):
        return f"<{attrs.get('url', '')}>"
    if t == "emoji":
        return attrs.get("text") or attrs.get("shortName", "")
    if t in ("media", "mediaInline"):
        return f"[attachment: {attrs.get('alt') or attrs.get('id', '?')}]"
    if t in ("mediaSingle", "mediaGroup"):
        return inner() + "\n\n"
    if t == "table":
        rows = []
        for r in kids:
            cells = [adf_text(c.get("content", []), depth).strip().replace("\n", " ") for c in r.get("content", [])]
            rows.append("| " + " | ".join(cells) + " |")
        if rows:
            rows.insert(1, "|" + "---|" * rows[0].count(" | ") + "---|")
        return "\n".join(rows) + "\n\n"
    if t == "status":
        return f"[{attrs.get('text', '')}]"
    if t == "date":
        return str(attrs.get("timestamp", ""))
    return inner()


def value_text(v) -> str:
    """A custom field's value as text, or '' when it carries nothing worth printing."""
    if v in (None, "", [], {}):
        return ""
    if isinstance(v, dict) and v.get("type") == "doc":
        return adf_text(v).strip()
    if isinstance(v, dict):
        return str(v.get("value") or v.get("name") or v.get("displayName") or "")
    if isinstance(v, list):
        return ", ".join(filter(None, (value_text(x) for x in v)))
    return str(v)


# --------------------------------------------------------------------------- fetch + render

SHOWN = {"summary", "issuetype", "status", "priority", "reporter", "assignee", "created", "updated",
         "labels", "components", "fixVersions", "versions", "environment", "description", "comment",
         "attachment", "issuelinks", "parent", "subtasks", "resolution", "project"}
NOISE = {"Rank", "Development", "Team", "Sprint", "Vulnerability"}


def fetch(jira, key: str) -> tuple[dict, dict, list[dict]]:
    issue = jira.request("GET", f"/rest/api/3/issue/{key}?fields=*all&expand=names")
    comments: list[dict] = []
    start = 0
    while True:
        r = jira.request("GET", f"/rest/api/3/issue/{key}/comment?startAt={start}&maxResults=100&orderBy=created")
        comments += r.get("comments", [])
        start += len(r.get("comments", []))
        if not r.get("comments") or start >= r.get("total", 0):
            break
    return issue, issue.get("names", {}), comments


def render(issue: dict, names: dict, comments: list[dict], site_url: str) -> str:
    f = issue["fields"]
    key = issue["key"]
    who = lambda u: (u or {}).get("displayName", "-")  # noqa: E731
    lines = [f"# {key} — {f.get('summary', '')}", "",
             f"- Link: {site_url}/browse/{key}",
             f"- Type: {(f.get('issuetype') or {}).get('name', '-')} · Status: {(f.get('status') or {}).get('name', '-')}"
             f" · Priority: {(f.get('priority') or {}).get('name', '-')}"
             + (f" · Resolution: {f['resolution']['name']}" if f.get("resolution") else ""),
             f"- Reporter: {who(f.get('reporter'))} · Assignee: {who(f.get('assignee'))}",
             f"- Created: {f.get('created', '-')[:10]} · Updated: {f.get('updated', '-')[:10]}"]
    if f.get("labels"):
        lines.append("- Labels: " + ", ".join(f["labels"]))
    for name in ("components", "versions", "fixVersions"):
        if f.get(name):
            lines.append(f"- {name}: " + value_text(f[name]))
    if f.get("parent"):
        lines.append(f"- Parent: {f['parent']['key']} {f['parent']['fields'].get('summary', '')}")
    if jira_common.REPO_LABEL in (f.get("labels") or []):
        lines.append("- Note: this issue carries the `bmad` label: it was synced from a repo, or a repo ticket already tracks it")
    for fid, v in sorted(f.items()):
        if fid in SHOWN or not fid.startswith("customfield_"):
            continue
        text = value_text(v)
        if names.get(fid) in NOISE:
            continue
        if text and len(text) < 4000 and not text.startswith("{"):
            lines.append(f"- {names.get(fid, fid)}: {text}" if "\n" not in text
                         else f"\n### {names.get(fid, fid)}\n\n{text}\n")
    lines += ["", "## Description", "", adf_text(f.get("description")).strip() or "_(empty)_", ""]
    if f.get("environment"):
        lines += ["## Environment", "", value_text(f["environment"]), ""]
    links = f.get("issuelinks") or []
    if links or f.get("subtasks"):
        lines += ["## Links", ""]
        for ln in links:
            other = ln.get("outwardIssue") or ln.get("inwardIssue") or {}
            verb = ln["type"]["outward"] if "outwardIssue" in ln else ln["type"]["inward"]
            lines.append(f"- {verb} {other.get('key')} — {(other.get('fields') or {}).get('summary', '')}"
                         f" [{((other.get('fields') or {}).get('status') or {}).get('name', '')}]")
        for st in f.get("subtasks") or []:
            lines.append(f"- subtask {st['key']} — {st['fields'].get('summary', '')}")
        lines.append("")
    atts = f.get("attachment") or []
    lines += [f"## Attachments ({len(atts)})", ""]
    lines += [f"- {a['filename']} · {a.get('mimeType', '?')} · {a.get('size', 0) // 1024} KB · "
              f"{who(a.get('author'))} · {a.get('created', '')[:10]}" for a in atts] or ["_(none)_"]
    lines += ["", f"## Comments ({len(comments)})", ""]
    for c in comments:
        lines += [f"### {who(c.get('author'))} · {c.get('created', '')[:16].replace('T', ' ')}", "",
                  adf_text(c.get("body")).strip(), ""]
    if not comments:
        lines.append("_(none)_")
    return "\n".join(lines).rstrip() + "\n"


def download(jira, issue: dict, folder: Path) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    out = []
    for a in issue["fields"].get("attachment") or []:
        url = a["content"]
        if urllib.parse.urlparse(url).hostname != urllib.parse.urlparse(jira.site).hostname:
            continue
        name = re.sub(r"[^\w.\-]+", "_", a["filename"]) or a["id"]
        dest = folder / f"{a['id']}-{name}"
        req = urllib.request.Request(url, headers={"Authorization": jira._auth})
        with urllib.request.urlopen(req, timeout=120) as r:
            dest.write_bytes(r.read())
        out.append(dest)
    return out


def main(argv=None) -> int:
    jira_common.utf8_output()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ref", help="issue key (ABC-12) or a link to it on the project's Jira site")
    ap.add_argument("--attachments", type=Path, metavar="DIR", help="also download the attachments into DIR")
    ap.add_argument("--project-root", type=Path, help="default: found by walking up from the working directory")
    args = ap.parse_args(argv)
    try:
        root = jira_common.project_root((args.project_root or Path.cwd()).resolve())
        jira_common.refuse_unattended(root)
        settings = jira_common.load_settings(root)
        key = parse_ref(args.ref, settings["site"])
        jira = jira_common.JiraClient(settings["site"], *jira_common.load_credentials(root, settings))
        issue, names, comments = fetch(jira, key)
        print(render(issue, names, comments, settings["site"]))
        if args.attachments:
            for p in download(jira, issue, args.attachments):
                print(f"downloaded: {p}")
    except jira_common.JiraError as e:
        print(f"jira_issue: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
