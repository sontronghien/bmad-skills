#!/usr/bin/env python3
"""Offline self-test for jira_issue.py."""
from __future__ import annotations

import importlib.util
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[2] / "skills/bmad-jira-bug/scripts"
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location("jira_issue", SCRIPTS / "jira_issue.py")
ji = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ji)

SITE = "https://example.atlassian.net"


class ParseRefTests(unittest.TestCase):
    def test_forms(self):
        for ref in ("ABC-12", "abc-12", " ABC-12 ",
                    "https://example.atlassian.net/browse/ABC-12",
                    "https://example.atlassian.net/browse/ABC-12?focusedCommentId=1",
                    "https://example.atlassian.net/jira/software/projects/ABC/boards/1?selectedIssue=ABC-12",
                    "https://example.atlassian.net/jira/core/projects/ABC/issues/ABC-12"):
            self.assertEqual(ji.parse_ref(ref, SITE), "ABC-12", ref)

    def test_refused(self):
        for ref in ("https://evil.example.com/browse/ABC-12", "https://example.atlassian.net.evil.io/browse/ABC-12",
                    "https://example.atlassian.net/jira/your-work", "twelve", "ABC12"):
            with self.assertRaises(SystemExit, msg=ref):
                ji.parse_ref(ref, SITE)


class AdfTests(unittest.TestCase):
    def test_qa_report_shape(self):
        doc = {"type": "doc", "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": "Steps:", "marks": [{"type": "strong"}]}]},
            {"type": "orderedList", "content": [
                {"type": "listItem", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Log in"}]}]},
                {"type": "listItem", "content": [{"type": "paragraph", "content": [
                    {"type": "text", "text": "Open "}, {"type": "text", "text": "/tenants", "marks": [{"type": "code"}]}]}]}]},
            {"type": "mediaSingle", "content": [{"type": "media", "attrs": {"alt": "shot.png", "id": "x"}}]},
            {"type": "paragraph", "content": [{"type": "mention", "attrs": {"text": "@Sam Lee"}},
                                              {"type": "inlineCard", "attrs": {"url": "https://docs.example/x"}}]},
            {"type": "table", "content": [
                {"type": "tableRow", "content": [{"type": "tableHeader", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "a"}]}]},
                                                 {"type": "tableHeader", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "b"}]}]}]},
                {"type": "tableRow", "content": [{"type": "tableCell", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "1"}]}]},
                                                 {"type": "tableCell", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "2"}]}]}]}]},
            {"type": "someFutureNode", "content": [{"type": "text", "text": "kept"}]},
        ]}
        md = ji.adf_text(doc)
        self.assertIn("**Steps:**", md)
        self.assertIn("1. Log in", md)
        self.assertIn("2. Open `/tenants`", md)
        self.assertIn("[attachment: shot.png]", md)
        self.assertIn("@Sam Lee<https://docs.example/x>", md)
        self.assertIn("| a | b |\n|---|---|\n| 1 | 2 |", md)
        self.assertIn("kept", md)

    def test_value_text(self):
        self.assertEqual(ji.value_text(None), "")
        self.assertEqual(ji.value_text({"value": "Staging"}), "Staging")
        self.assertEqual(ji.value_text([{"name": "Web"}, {"name": "API"}]), "Web, API")


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "_bmad/custom").mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def run_main(self, env=None):
        clean = {k: v for k, v in os.environ.items() if k not in ("JIRA_EMAIL", "JIRA_API_TOKEN", "BMAD_UNATTENDED")}
        err, out = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {**clean, **(env or {})}, clear=True), redirect_stderr(err), redirect_stdout(out):
            code = ji.main(["ABC-1", "--project-root", str(self.root)])
        return code, out.getvalue(), err.getvalue()

    def settings(self):
        (self.root / "_bmad/custom/jira.toml").write_text(f'[jira]\nsite = "{SITE}"\nproject = "ABC"\n')

    def test_refuses_unattended_and_explains_missing_setup(self):
        self.assertIn("jira.toml is missing", self.run_main()[2])
        self.settings()
        self.assertIn("no Jira credentials", self.run_main()[2])
        code, _, err = self.run_main({"BMAD_UNATTENDED": "1"})
        self.assertEqual(code, 1)
        self.assertIn("unattended", err)

    def test_prints_an_issue(self):
        self.settings()
        issue = {"key": "ABC-1", "names": {}, "fields": {"summary": "Total is wrong", "labels": ["bmad"], "attachment": [
            {"id": "9", "filename": "a.png", "content": "https://evil.example.com/a.png"}]}}
        comments = {"comments": [{"author": {"displayName": "Sam"}, "body": None}], "total": 1}
        with mock.patch.object(ji.jira_common.JiraClient, "request", side_effect=[issue, comments]):
            code, out, _ = self.run_main({"JIRA_EMAIL": "a@b.co", "JIRA_API_TOKEN": "sekrit"})
        self.assertEqual(code, 0)
        self.assertIn("# ABC-1 — Total is wrong", out)
        self.assertIn(f"{SITE}/browse/ABC-1", out)
        self.assertIn("## Comments (1)", out)
        self.assertNotIn("sekrit", out)
        # an attachment on another host never gets our credentials
        jira = ji.jira_common.JiraClient(SITE, "a@b.co", "sekrit")
        self.assertEqual(ji.download(jira, issue, self.root / "files"), [])


if __name__ == "__main__":
    unittest.main()
