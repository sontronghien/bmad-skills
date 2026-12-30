#!/usr/bin/env python3
"""Offline self-test for jira_sync.py: a temporary ticket tree and an in-memory fake Jira."""
from __future__ import annotations

import copy
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[2] / "skills/bmad-jira-sync/scripts"
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location("jira_sync", SCRIPTS / "jira_sync.py")
js = importlib.util.module_from_spec(spec)
sys.modules["jira_sync"] = js
spec.loader.exec_module(js)
import jira_common as jc  # noqa: E402

SETTINGS = {"site": "https://example.atlassian.net", "project": "ABC", "initiative": "initiative-x",
            "exclude_titles": [r"Epic \d+ regression gate"], "mask_domains": ["example.co"]}
js.configure(SETTINGS, Path("/nowhere"), "docs", "Sample")

TOP = '''
[[epic]]
id = 7
slug = "epic-seven"
title = "Seven"
description = "Epic seven does a thing for operators."
covers = ["R7"]

[[epic]]
id = 8
slug = "epic-eight"
title = "Eight"
description = "Epic eight."
covers = ["R8"]
after = [{ epic = 7, needs = "seven first" }]
'''
SEVEN = '''
[[entry]]
id = 1
type = "story"
title = "First"
description = "Does the first thing. Ask ops@example.com or ssh build-box."
verify = "It works."
covers = ["R7"]
after = []
hitl = true
risk = "high"

[[entry]]
id = 2
type = "story"
title = "Second"
description = "Does the second thing."
verify = "It also works."
covers = ["R7"]
after = [1]
risk = "low"

[[entry]]
id = 4
type = "story"
title = "Epic 7 regression gate"
description = "Full suite."
verify = "Acceptance criteria in the description."
covers = []
after = []
risk = "low"

[[entry]]
id = 3
type = "bug"
title = "Third"
description = "Not planned yet."
verify = "Fixed."
covers = []
after = []
risk = "low"
'''
EIGHT = '''
[[entry]]
id = 1
type = "story"
title = "Leaky"
description = "Uses key AKIAABCDEFGHIJKLMNOP."
verify = "-"
covers = []
after = ["7.2"]
risk = "low"
'''


def plan_file(ticket, status, ptype="feature", created="2026-01-02", body=""):
    return f"---\ntitle: 'x'\ntype: {ptype}\nticket: '{ticket}'\ncreated: '{created}'\nstatus: {status}\n---\n\n{body}\n"


class FakeJira:
    def __init__(self, statuses=("To Do", "In Progress", "In Review", "Blocked", "Done", "Dropped")):
        self.issues: dict[str, dict] = {}
        self.links: list[tuple[str, str]] = []     # (blocker, blocked)
        self.statuses = set(statuses)
        self.n = 0
        self.calls = 0
        self.log: list[str] = []

    def create_bulk(self, fields_list):
        keys = []
        for f in fields_list:
            self.n += 1
            k = f"ABC-{self.n}"
            self.issues[k] = {"fields": dict(f), "status": "To Do"}
            keys.append(k)
            self.log.append(f"create {k}")
        return keys

    def update(self, key, fields):
        self.issues[key]["fields"].update(fields)
        self.log.append(f"update {key}")

    def transitions(self, key):
        return {s: f"t-{s}" for s in self.statuses}

    def transition(self, key, tid):
        self.issues[key]["status"] = tid[2:]
        self.log.append(f"move {key} {tid[2:]}")

    def delete(self, key):
        del self.issues[key]
        self.log.append(f"delete {key}")

    def link_blocks(self, blocker, blocked):
        self.links.append((blocker, blocked))
        self.log.append(f"link {blocker}>{blocked}")

    def issue_brief(self, key):
        v = self.issues.get(key)
        if v is None:
            return None
        return {"key": key, "status": v["status"], "labels": v["fields"].get("labels", []),
                "issuetype": {"e": "Epic", "s": "Story", "b": "Bug", "t": "Task"}[v["fields"]["issuetype"]["id"]],
                "parent": None, "blocked_by": {a for a, b in self.links if b == key}}

    def add_comment(self, key, md):
        self.issues[key].setdefault("comments", []).append(md)
        self.log.append(f"comment {key}")

    def search_repo_issues(self):
        out = {}
        for k, v in self.issues.items():
            labels = v["fields"].get("labels", [])
            ref = next((x for x in map(js.ref_from_label, labels) if x), None)
            if ref and "bmad" in labels:
                out[ref] = {"key": k, "status": v["status"], "labels": labels,
                            "issuetype": {"e": "Epic", "s": "Story", "b": "Bug", "t": "Task"}[v["fields"]["issuetype"]["id"]],
                            "parent": (v["fields"].get("parent") or {}).get("key"),
                            "blocked_by": {a for a, b in self.links if b == k}}
        return out


TYPES = {"Epic": "e", "Story": "s", "Bug": "b", "Task": "t"}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        t = self.root / js.TREE
        for slug, toml, plans in (
            ("epic-seven", SEVEN, {"1": ("done", "feature", "**Problem:** p1\n**Approach:** a1"), "2": ("built", "bugfix", "## Story\nAs a user\n\n## Tasks\nx")}),
            ("epic-eight", EIGHT, {"1": ("draft", "feature", "")}),
        ):
            (t / slug / "tickets").mkdir(parents=True)
            (t / slug / f"{slug}.md").write_text(f"---\ntype: epic\nrisk: high\n---\n\n# {slug}\n\n## Description\n\n{slug}\n")
            (t / slug / "tickets" / "tickets.toml").write_text(toml)
            for tid, (st, ptype, body) in plans.items():
                (t / slug / "tickets" / f"story-{tid}-plan.md").write_text(plan_file(tid, st, ptype, body=body))
        (t / "tickets.toml").write_text(TOP)
        (self.root / js.MAP_PATH).parent.mkdir(parents=True, exist_ok=True)
        dates = {f"{js.TREE}/epic-seven/tickets/story-1-plan.md": ("2026-01-01", "2026-01-09")}
        self.items = js.load_tree(self.root, dates)
        self.by = {i.ref: i for i in self.items}

    def tearDown(self):
        self.tmp.cleanup()

    def sync(self, jira, allow=()):
        mapping = js.load_map(self.root)
        remote = jira.search_repo_issues()
        js.adopt_remote(jira, self.items, remote)
        plan = js.make_plan(self.items, remote, mapping, set(allow))
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            done = js.apply_plan(plan, jira, remote, mapping, "10119", TYPES, "customfield_10015", self.root)
        return plan, done


class TreeTests(Base):
    def test_refs_types_states(self):
        self.assertEqual([i.ref for i in self.items], ["E7", "7.1", "7.2", "7.4", "7.3", "E8", "8.1"])
        self.assertTrue(self.by["7.4"].excluded)
        self.assertFalse(self.by["7.1"].excluded)
        self.assertIn("Tickets: 3 (", self.by["E7"].body)          # the gate is not counted
        self.assertEqual(self.by["7.2"].issuetype, "Bug")      # plan type bugfix
        self.assertEqual(self.by["7.3"].issuetype, "Bug")      # entry type bug, no plan
        self.assertEqual(self.by["7.3"].state, "draft")
        self.assertEqual(self.by["E7"].state, "in-progress")
        self.assertEqual(self.by["7.2"].status, "In Review")
        self.assertEqual(self.by["E8"].after, ["E7"])
        self.assertEqual(self.by["8.1"].after, ["7.2"])
        self.assertEqual(self.by["7.2"].after, ["7.1"])

    def test_dates(self):
        self.assertEqual(self.by["7.1"].start, "2026-01-02")   # plan `created` wins
        self.assertEqual(self.by["7.1"].due, "2026-01-09")     # finished = last real commit
        self.assertIsNone(self.by["7.2"].due)                  # not done -> no due date

    def test_labels(self):
        self.assertEqual(self.by["7.1"].labels, sorted(["bmad", "bmad-epic-7", "bmadref-7-1", "risk-high", "hitl", "bmad-type-feature"]))
        self.assertIn("bmadref-e7", self.by["E7"].labels)
        self.assertEqual(js.ref_from_label("bmadref-e7"), "E7")
        self.assertEqual(js.ref_from_label("bmadref-7-12"), "7.12")
        self.assertEqual(js.ref_from_label("bmadref-20-3a"), "20.3a")
        self.assertEqual(sorted(["7.10", "7.3b", "E7", "7.3a", "7.3"], key=js._ref_sort),
                         ["E7", "7.3", "7.3a", "7.3b", "7.10"])

    def test_body_sections(self):
        b = self.by["7.1"].body
        self.assertIn("### Done when", b)
        self.assertIn("### Problem\np1", b)
        self.assertIn("### Story\nAs a user", self.by["7.2"].body)
        self.assertIn("Epic seven does a thing", self.by["E7"].body)   # thin Description falls back

    def test_masking_and_hold(self):
        b = self.by["7.1"].body
        self.assertNotIn("example.com", b)
        self.assertNotIn("build-box", b)
        self.assertEqual(self.by["7.1"].masked["host"], 1)
        self.assertEqual(self.by["8.1"].held, ["access key id"])
        self.assertEqual(self.by["7.1"].held, [])


class ScrubTests(unittest.TestCase):
    def test_hold_patterns(self):
        for text in ("password: hunter2abc9", "at 10.0.12.7 now", "-----BEGIN RSA PRIVATE KEY-----",
                     "acct 123456789012 here", "ATATT3xFfGF0abcdefghijk", "zQ8vR2mN7pL4kX9wT1yB6cD3fG5hJ0sA"):
            self.assertTrue(js.scrub(text)[1], text)

    def test_not_held(self):
        for text in ("version 1.2.3", "see docs/initiative-x/tickets/epic-x/story-plan.md",
                     "token: a", "create_financial_artifacts_for_refuel_order", "E90-REQ-09"):
            self.assertEqual(js.scrub(text)[1], [], text)

    def test_mask(self):
        text, held, masked = js.scrub("open app.example.co, call 0900000000, mail a@b.co")
        self.assertEqual(text, "open [host], call [number], mail [email]")
        self.assertEqual(held, [])


class AdfTests(unittest.TestCase):
    def test_shapes(self):
        doc = js.to_adf("Para `code` and **bold** [x](https://e.co) [y](rel/path).\n\n### Head\n- a\n- b")
        kinds = [c["type"] for c in doc["content"]]
        self.assertEqual(kinds, ["paragraph", "heading", "bulletList"])
        marks = [n.get("marks", [{}])[0].get("type") for n in doc["content"][0]["content"]]
        self.assertIn("code", marks)
        self.assertIn("strong", marks)
        self.assertIn("link", marks)
        self.assertNotIn("rel/path", str(doc))

    def test_no_empty_text_nodes(self):
        doc = js.to_adf("**** ``\n\n- \n")
        self.assertNotIn('"text": ""', str(doc).replace("'", '"'))


class SyncTests(Base):
    def test_first_push_then_idempotent(self):
        jira = FakeJira()
        plan, done = self.sync(jira)
        self.assertEqual(done["created"], 5)                     # 8.1 held back
        self.assertEqual([i.ref for i in plan.held], ["8.1"])
        keys = {r: v["key"] for r, v in js.load_map(self.root)["issues"].items()}
        self.assertEqual(set(keys), {"E7", "7.1", "7.2", "7.3", "E8"})
        # epics created before tickets; tickets carry their epic as parent
        self.assertEqual(jira.issues[keys["7.1"]]["fields"]["parent"], {"key": keys["E7"]})
        self.assertEqual(jira.issues[keys["7.1"]]["status"], "Done")
        self.assertEqual(jira.issues[keys["7.2"]]["status"], "In Review")
        self.assertEqual(jira.issues[keys["7.1"]]["fields"]["duedate"], "2026-01-09")
        self.assertIn((keys["7.1"], keys["7.2"]), jira.links)
        self.assertIn((keys["E7"], keys["E8"]), jira.links)
        # second run: nothing to do
        jira.log.clear()
        plan, done = self.sync(jira)
        self.assertEqual(jira.log, [])
        self.assertEqual(len(plan.unchanged), 5)

    def test_change_status_and_text(self):
        jira = FakeJira()
        self.sync(jira)
        jira.log.clear()
        self.by["7.2"].state = "done"
        self.by["7.2"].body += "\n\nmore"
        plan, done = self.sync(jira)
        key = js.load_map(self.root)["issues"]["7.2"]["key"]
        self.assertEqual(jira.log, [f"update {key}", f"move {key} Done"])

    def test_status_moved_in_jira_is_put_back(self):
        jira = FakeJira()
        self.sync(jira)
        key = js.load_map(self.root)["issues"]["7.1"]["key"]
        jira.issues[key]["status"] = "In Progress"
        jira.log.clear()
        self.sync(jira)
        self.assertEqual(jira.log, [f"move {key} Done"])

    def test_human_labels_kept(self):
        jira = FakeJira()
        self.sync(jira)
        key = js.load_map(self.root)["issues"]["7.1"]["key"]
        jira.issues[key]["fields"]["labels"].append("customer-facing")
        self.by["7.1"].title = "First, renamed"
        self.sync(jira)
        self.assertIn("customer-facing", jira.issues[key]["fields"]["labels"])
        self.assertEqual(jira.issues[key]["fields"]["summary"], "First, renamed")

    def test_lost_map_adopts_existing_issues(self):
        jira = FakeJira()
        self.sync(jira)
        (self.root / js.MAP_PATH).unlink()
        jira.log.clear()
        plan, done = self.sync(jira)
        self.assertEqual(done["created"], 0)
        self.assertEqual(len(plan.update), 5)                    # hashes unknown -> rewrite once
        self.assertEqual(len(plan.link), 0)                      # links found in Jira, not re-made

    def test_letter_ids_round_trip(self):
        it = self.by["7.3"]
        it.ref, it.labels = "7.3a", sorted(set(it.labels) - {"bmadref-7-3"} | {"bmadref-7-3a"})
        jira = FakeJira()
        self.sync(jira)
        self.assertIn("7.3a", js.load_map(self.root)["issues"])
        jira.log.clear()
        plan, done = self.sync(jira)
        self.assertEqual(done["created"], 0)                     # found again by its label, no duplicate

    def test_excluded_never_created_and_pruned_if_present(self):
        jira = FakeJira()
        plan, _ = self.sync(jira)
        self.assertNotIn("7.4", js.load_map(self.root)["issues"])
        self.assertEqual(plan.prune, [])
        # an older sync created it before the rule existed
        jira.create_bulk([{"labels": ["bmad", "bmadref-7-4"], "issuetype": {"id": "s"}}])
        key = f"ABC-{jira.n}"
        plan = js.make_plan(self.items, jira.search_repo_issues(), js.load_map(self.root), set())
        self.assertEqual([(i.ref, k) for i, k in plan.prune], [("7.4", key)])
        self.assertEqual(plan.orphans, [])
        self.assertNotIn("7.4", [i.ref for i in plan.create + plan.update])

    def test_allow_releases_a_held_item(self):
        jira = FakeJira()
        self.sync(jira, allow={"8.1"})
        self.assertIn("8.1", js.load_map(self.root)["issues"])

    def test_non_repo_issues_ignored(self):
        jira = FakeJira()
        jira.issues["ABC-99"] = {"fields": {"labels": ["qa"], "issuetype": {"id": "b"}}, "status": "To Do"}
        jira.n = 99
        self.sync(jira)
        self.assertEqual(jira.issues["ABC-99"]["fields"], {"labels": ["qa"], "issuetype": {"id": "b"}})


BUG = """---
type: bug
title: "Operator has no Add button on tenants"
parent: none
refined: true
risk: medium
severity: P2
{jira}---

# Operator has no Add button on tenants

## Description

The Platform Operator cannot add a tenant.

## Acceptance Criteria

- **BUG-01 — Add shown:** WHEN an operator opens tenants, the portal shall show Add.

## References

- jira — ABC-90
"""


class BacklogTests(Base):
    """Backlog tickets are synced; a `jira:` ticket adopts the human-reported issue it came from."""

    def setUp(self):
        super().setUp()
        b = self.root / js.BACKLOG
        b.mkdir(parents=True)
        (b / "bug-operator-add-tenant.md").write_text(BUG.format(jira="jira: ABC-90\n"))
        (b / "bug-operator-add-tenant-plan.md").write_text(
            plan_file("bug-operator-add-tenant", "ready-for-dev", "bugfix"))
        (b / "story-plain.md").write_text(BUG.format(jira="").replace("type: bug", "type: story"))
        (b / "story-plain-plan.md").write_text(plan_file("story-plain", "done", "feature"))
        self.items = js.load_tree(self.root, {})
        self.by = {i.ref: i for i in self.items}
        self.jira = FakeJira()
        self.jira.n = 100
        self.jira.issues["ABC-90"] = {"fields": {"summary": "Reporter's words", "labels": ["Highest"],
                                                 "description": "reporter text", "issuetype": {"id": "b"}},
                                      "status": "To Do"}

    def test_backlog_items(self):
        bug, story = self.by["backlog/bug-operator-add-tenant"], self.by["backlog/story-plain"]
        self.assertEqual((bug.issuetype, bug.state, bug.status, bug.jira_key), ("Bug", "ready-for-dev", "To Do", "ABC-90"))
        self.assertEqual((story.issuetype, story.state, story.jira_key), ("Story", "done", None))
        self.assertIn("bmadref-backlog-story-plain", story.labels)
        self.assertEqual(js.ref_from_label("bmadref-backlog-story-plain"), "backlog/story-plain")
        self.assertIn("### Acceptance criteria", story.body)
        self.assertEqual(bug.held, [])
        self.assertEqual(js.select(self.items, None, backlog=True), [bug, story])
        self.assertEqual(js.select(self.items, [8]), [self.by["E8"], self.by["8.1"]])

    def test_adopts_without_touching_reporter_text(self):
        plan, done = self.sync(self.jira)
        iss = self.jira.issues["ABC-90"]
        self.assertEqual(iss["fields"]["summary"], "Reporter's words")
        self.assertEqual(iss["fields"]["description"], "reporter text")
        self.assertIn("Highest", iss["fields"]["labels"])
        self.assertIn("bmadref-backlog-bug-operator-add-tenant", iss["fields"]["labels"])
        self.assertEqual(len(iss["comments"]), 1)
        self.assertIn("docs/backlog/bug-operator-add-tenant.md", iss["comments"][0])
        self.assertEqual(done["adopted"], 1)
        mapping = js.load_map(self.root)["issues"]
        self.assertEqual(mapping["backlog/bug-operator-add-tenant"]["key"], "ABC-90")
        self.assertNotIn("ABC-90", [k for r, v in mapping.items() if r != "backlog/bug-operator-add-tenant" for k in [v["key"]]])
        self.assertEqual(self.jira.issues[mapping["backlog/story-plain"]["key"]]["status"], "Done")
        # second run: nothing; a lost map does not comment again
        self.jira.log.clear()
        self.sync(self.jira)
        self.assertEqual(self.jira.log, [])
        (self.root / js.MAP_PATH).unlink()
        self.sync(self.jira)
        self.assertEqual(len(self.jira.issues["ABC-90"]["comments"]), 1)

    def test_status_follows_repo(self):
        self.sync(self.jira)
        self.by["backlog/bug-operator-add-tenant"].state = "done"
        self.jira.log.clear()
        self.sync(self.jira)
        self.assertEqual(self.jira.log, ["move ABC-90 Done"])

    def test_epic_ticket_file_names_the_issue(self):
        # 7.2 has a plan and a ticket file, 7.3 only a ticket file: `jira:` in the ticket file adopts both
        t = self.root / js.TREE / "epic-seven" / "tickets"
        (t / "bug-2.md").write_text("---\nid: 2\ntype: bug\njira: ABC-90\n---\n\nx\n")
        (t / "bug-3.md").write_text("---\nid: 3\ntype: bug\njira: ABC-91\n---\n\nx\n")
        (self.root / js.BACKLOG / "bug-operator-add-tenant.md").write_text(BUG.format(jira=""))
        self.jira.issues["ABC-91"] = copy.deepcopy(self.jira.issues["ABC-90"])
        self.items = js.load_tree(self.root, {})
        self.by = {i.ref: i for i in self.items}
        self.assertEqual((self.by["7.2"].jira_key, self.by["7.3"].jira_key), ("ABC-90", "ABC-91"))
        self.assertTrue(self.by["7.2"].path.endswith("story-2-plan.md"))
        self.assertTrue(self.by["7.3"].path.endswith("bug-3.md"))
        plan, done = self.sync(self.jira)
        self.assertEqual(done["adopted"], 2)
        self.assertEqual(self.jira.issues["ABC-90"]["status"], "In Review")
        self.assertEqual(self.jira.issues["ABC-91"]["fields"]["summary"], "Reporter's words")
        self.assertIn("bug-3.md", self.jira.issues["ABC-91"]["comments"][0])
        self.jira.log.clear()
        self.sync(self.jira)
        self.assertEqual(self.jira.log, [])

    def test_missing_issue_held_not_created(self):
        del self.jira.issues["ABC-90"]
        plan, done = self.sync(self.jira)
        self.assertIn("backlog/bug-operator-add-tenant", [i.ref for i in plan.held])
        self.assertNotIn("backlog/bug-operator-add-tenant", js.load_map(self.root)["issues"])

    def test_key_already_synced_elsewhere_is_held(self):
        self.jira.issues["ABC-90"]["fields"]["labels"] = ["bmad", "bmadref-7-3"]
        plan, _ = self.sync(self.jira)
        held = {i.ref: i.held for i in plan.held}
        self.assertIn("ABC-90 is already synced as 7.3", held["backlog/bug-operator-add-tenant"])

    def test_adopted_never_pruned(self):
        it = self.by["backlog/bug-operator-add-tenant"]
        it.title = "Epic 9 regression gate"
        self.assertTrue(it.excluded)
        plan, _ = self.sync(self.jira)
        self.assertEqual(plan.prune, [])
        self.assertIn("ABC-90", self.jira.issues)

    def test_new_issue_mentioning_a_human_report_is_held(self):
        b = self.root / js.BACKLOG
        (b / "bug-found-via-abc-91.md").write_text(BUG.format(jira="").replace("ABC-90", "ABC-91"))
        (b / "bug-see-also-abc-90.md").write_text(BUG.format(jira="").replace("Operator has no Add", "Related"))
        self.items = js.load_tree(self.root, {})
        it = next(i for i in self.items if i.ref == "backlog/bug-found-via-abc-91")
        self.assertEqual(it.mentions, {"ABC-91"})
        self.assertEqual(next(i for i in self.items if i.ref == "backlog/bug-operator-add-tenant").mentions, set())
        plan, _ = self.sync(self.jira)
        self.assertEqual([i.ref for i in plan.held], ["8.1", it.ref])   # ABC-90 is adopted, so its see-also is not held
        self.assertIn("ABC-91", plan.reasons[it.ref][0])
        self.assertEqual(it.held, [])                       # planning does not mutate the item
        plan, _ = self.sync(self.jira, allow={it.ref})
        self.assertIn(it.ref, js.load_map(self.root)["issues"])

    def test_mention_of_our_own_issue_not_held(self):
        plan, _ = self.sync(self.jira)
        own = js.load_map(self.root)["issues"]["7.1"]["key"]
        it = self.by["backlog/story-plain"]
        it.mentions = {own}
        mapping = js.load_map(self.root)
        del mapping["issues"][it.ref]
        plan = js.make_plan([it], {}, mapping, set())
        self.assertEqual([i.ref for i in plan.create], [it.ref])

    def test_report_names_source_and_match(self):
        plan = js.make_plan(self.items, {}, js.load_map(self.root), set())
        out = self.root / "preview.md"
        js.write_report(plan, self.items, out, offline=True)
        text = out.read_text()
        self.assertIn("access key id `AKIAAB…` (20 chars)", text)
        self.assertIn("epic-eight/tickets/tickets.toml", text)
        self.assertIn("(0 on new issues)", js.summary(js.Plan()))

    def test_bad_key_refused(self):
        b = self.root / js.BACKLOG
        (b / "bug-operator-add-tenant.md").write_text(BUG.format(jira="jira: XYZ-1\n"))
        with self.assertRaises(js.JiraError):
            js.load_tree(self.root, {})


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.env = {k: os.environ.pop(k) for k in ("JIRA_EMAIL", "JIRA_API_TOKEN", jc.UNATTENDED_ENV) if k in os.environ}
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        (self.root / "_bmad/custom").mkdir(parents=True)

    def tearDown(self):
        os.environ.pop(jc.UNATTENDED_ENV, None)
        os.environ.pop("MY_CI", None)
        os.environ.update(self.env)
        self.tmp.cleanup()

    def settings(self, text):
        (self.root / jc.CONFIG_FILE).write_text(text)
        return jc.load_settings(self.root)

    def test_refuses_unattended(self):
        self.settings('[jira]\nsite = "https://e.atlassian.net"\nproject = "ABC"\nunattended_env = ["MY_CI"]\n')
        jc.refuse_unattended(self.root)
        for name in (jc.UNATTENDED_ENV, "MY_CI"):
            os.environ[name] = "1"
            with self.assertRaises(jc.JiraError):
                jc.refuse_unattended(self.root)
            del os.environ[name]

    def test_credentials_file_forms(self):
        (self.root / "jira.txt").write_text("API_KEY:ATATTabc=DEF123\nJIRA_EMAIL=me@x.co\n")
        self.assertEqual(jc.load_credentials(self.root, {}), ("me@x.co", "ATATTabc=DEF123"))

    def test_credentials_file_git_would_commit_is_refused(self):
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        (self.root / "jira.txt").write_text("JIRA_API_TOKEN=t\nJIRA_EMAIL=me@x.co\n")
        with self.assertRaisesRegex(jc.JiraError, "gitignore"):
            jc.load_credentials(self.root, {})
        (self.root / ".gitignore").write_text("jira.txt\n")
        self.assertEqual(jc.load_credentials(self.root, {}), ("me@x.co", "t"))

    def test_bad_settings_are_named(self):
        for text, said in (("", "site"), ('[jira]\nsite = "http://e.net"\nproject = "ABC"\n', "site"),
                           ('[jira]\nsite = "https://e.net"\nproject = "abc 1"\n', "project"), ("[jira", "TOML")):
            with self.assertRaisesRegex(jc.JiraError, said):
                self.settings(text)
        with self.assertRaisesRegex(jc.JiraError, "initiative"):
            js.configure({**SETTINGS, "initiative": None}, self.root, "docs", "Sample")
        with self.assertRaisesRegex(jc.JiraError, "unknown key"):
            js.configure({**SETTINGS, "status": {"bulit": "Done"}}, self.root, "docs", "Sample")


class SettingsTests(Base):
    def tearDown(self):
        js.configure(SETTINGS, Path("/nowhere"), "docs", "Sample")
        super().tearDown()

    def test_status_and_type_names_come_from_settings(self):
        js.configure({**SETTINGS, "status": {"built": "In Progress", "draft": "Backlog"}, "types": {"bug": "Defect"}},
                     self.root, "docs", "Sample")
        items = {i.ref: i for i in js.load_tree(self.root, {})}
        self.assertEqual((items["7.2"].status, items["7.2"].issuetype), ("In Progress", "Defect"))
        self.assertEqual(items["7.3"].status, "Backlog")
        plan = js.make_plan([items["7.3"]], {}, {"issues": {}}, set())
        self.assertEqual(plan.transition, [])                    # already where a new issue starts

    def test_push_without_a_map_does_not_take_over_issues(self):
        js.configure(SETTINGS, self.root, "docs", "Sample")
        jira = FakeJira()
        jira.create_bulk([{"labels": ["bmad", "bmadref-7-1"], "issuetype": {"id": "s"}, "summary": "someone else's"}])
        jira.log.clear()
        args = SimpleNamespace(epic=None, backlog=False, allow=None, offline=False, rebuild_map=False)
        err = io.StringIO()
        with mock.patch.object(js, "connect", return_value=jira), redirect_stderr(err), redirect_stdout(io.StringIO()):
            self.assertEqual(js.cmd_plan_or_push(args, push=True), 1)
        self.assertIn("another initiative or repository", err.getvalue())
        self.assertEqual(jira.log, [])

    def test_unsupported_tree_is_explained(self):
        (self.root / js.TREE / "tickets.toml").write_text('[[entry]]\nid = 1\ntitle = "x"\n')
        with self.assertRaisesRegex(js.JiraError, "sliced into epics"):
            js.load_tree(self.root, {})


class SharedFileTests(unittest.TestCase):
    def test_both_skills_ship_the_same_client(self):
        other = SCRIPTS.parents[1] / "bmad-jira-bug/scripts/jira_common.py"
        self.assertEqual((SCRIPTS / "jira_common.py").read_bytes(), other.read_bytes())


if __name__ == "__main__":
    unittest.main(verbosity=1)
