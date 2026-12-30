"""Run remaining.py on throwaway projects whose ticket reader is a stub that prints prepared JSON."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "skills/bmad-remaining/scripts/remaining.py"
STUB = """import json, pathlib, sys
views = json.loads(pathlib.Path(__file__).with_name("views.json").read_text())
args = sys.argv[sys.argv.index("status") + 1:]
view = views.get(args[0] if args else "")
if view is None:
    sys.exit("error: malformed tree")
print(json.dumps(view))
"""


def ticket(ref, state, status="", epic="epic-a", **extra):
    return {"ref": ref, "state": state, "status": status, "epic": epic, "type": "story", "title": "T", **extra}


MAIN = {
    "store": "repo",
    "epics": [{"slug": "epic-a", "id": 1, "status": ""}, {"slug": "epic-b", "id": 2, "status": ""}],
    "tickets": [ticket("1.2", "planned"), ticket("1.10", "backlog", "draft", title="a | b"),
                ticket("1.3", "done", "done"), ticket("1.4", "dropped", "dropped"),
                ticket("1.5", "review", "built"), ticket("1.6", "in-progress", "blocked")],
    "backlog": {"tickets": [ticket("bug-x.md", "backlog", epic="backlog", type="bug")]},
}


class RemainingTest(unittest.TestCase):
    def run_on(self, views, *args):
        with tempfile.TemporaryDirectory() as tmp:
            scripts = Path(tmp) / "_bmad/method/scripts"
            if views is not None:
                scripts.mkdir(parents=True)
                (scripts / "tickets.py").write_text(STUB)
                (scripts / "views.json").write_text(json.dumps(views))
            inner = Path(tmp) / "src/deep"
            inner.mkdir(parents=True)
            return subprocess.run([sys.executable, str(SCRIPT), *args], cwd=inner, capture_output=True, text=True,
                                  encoding="utf-8")

    def refs(self, run):
        self.assertEqual(run.returncode, 0, run.stderr)
        return [line.split("|")[1].strip() for line in run.stdout.splitlines()
                if line.startswith("| ") and not line.startswith("| Ref")]

    def test_default_leaves_out_built_and_closed(self):
        run = self.run_on({"": MAIN})
        self.assertEqual(self.refs(run), ["1.6", "1.10", "1.2", "bug-x"])
        self.assertIn("a \\| b", run.stdout)
        self.assertIn("Epics with no tickets yet: epic-b", run.stdout)

    def test_filters(self):
        self.assertEqual(self.refs(self.run_on({"": MAIN}, "--status", "Built")), ["1.5"])
        self.assertIn("1.5", self.refs(self.run_on({"": MAIN}, "--all")))
        self.assertEqual(self.refs(self.run_on({"": MAIN}, "--epic", "1")), ["1.6", "1.10", "1.2"])
        self.assertEqual(self.run_on({"": MAIN}, "--epic", "9").returncode, 1)

    def test_program_lists_each_open_initiative(self):
        program = {"store": "repo", "initiatives": [
            {"slug": "initiative-one", "title": "One", "folder": "initiative-one"},
            {"slug": "initiative-two", "title": "Two", "folder": None},
            {"slug": "initiative-old", "title": "Old", "folder": "initiative-old", "status": "done"}]}
        run = self.run_on({"": program, "initiative-one": MAIN})
        self.assertEqual(self.refs(run), ["1.6", "1.10", "1.2"])
        self.assertIn("Remaining tickets in One", run.stdout)
        self.assertIn("Not sliced into tickets yet: Two", run.stdout)

    def test_single_epic_project(self):
        epic = {"store": "repo", "folder": "epic-login", "tickets": [ticket(1, "planned", epic=None)]}
        self.assertEqual(self.refs(self.run_on({"": epic}, "--epic", "epic-login")), ["1"])
        missed = self.run_on({"": epic}, "--epic", "epic-x")
        self.assertEqual((missed.returncode, missed.stdout), (1, ""))

    def test_tracker_store_says_statuses_may_be_old(self):
        view = {"store": "linear", "epics": [], "tickets": [ticket("1.1", "backlog", tracker_status="Todo")]}
        run = self.run_on({"": view})
        self.assertIn("Tickets live in linear", run.stdout)
        self.assertIn("| 1.1 | Todo |", run.stdout)

    def test_errors_are_shown(self):
        outside = self.run_on(None)
        self.assertEqual(outside.returncode, 1)
        self.assertIn("needs a BMad v7 project", outside.stderr)
        self.assertIn("malformed tree", self.run_on({}).stderr)
        broken = {**MAIN, "backlog": {"folder": "backlog", "error": "bad file"}}
        self.assertIn("bad file", self.run_on({"": broken}).stderr)


if __name__ == "__main__":
    unittest.main()
