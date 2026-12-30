"""Tests for skills/bmad-autopilot/scripts/check_phase.py.

Run: uv run --with pytest --with pyyaml pytest tests/bmad-autopilot -q
"""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parents[1] / "skills/bmad-autopilot/scripts/check_phase.py"
spec = importlib.util.spec_from_file_location("check_phase", SCRIPT)
check_phase = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_phase)

FAKE = f"{sys.executable} {HERE / 'fake_tickets.py'}"

PLAN = """---
status: built
followup_review_recommended: true
deferred:
  - title: tidy later
---
# Plan

## Tasks & Acceptance

- [x] change `app/core.py`

## Auto Run Result

Status: built
Open question: does the preview show the seller?
"""


def sh(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    sh(tmp_path, "init", "-q", "-b", "main")
    sh(tmp_path, "config", "user.email", "t@example.com")
    sh(tmp_path, "config", "user.name", "t")
    (tmp_path / "app").mkdir()
    (tmp_path / "app/core.py").write_text("v1\n")
    sh(tmp_path, "add", ".")
    sh(tmp_path, "commit", "-qm", "init")
    plan = tmp_path / "plan.md"
    story = tmp_path / "story.md"
    story.write_text("# Story\n\nSource conflict: PRD says A, UX says B\n")
    (tmp_path / "epic.md").write_text("# Epic\n\n## Notes\n\nSource conflict: epic-level clash\n"
                                      "Decision: 2026-12-18 take the PRD (provisional, AP-1)\n")
    board = tmp_path / "board.json"
    board.write_text(json.dumps({
        "next": {"ready_to_start": [{"ref": "3.8"}]},
        "find": {"3.7": {"status": "built", "plan": str(plan), "story_file": str(story),
                         "epic_file": str(tmp_path / "epic.md")},
                 "3.8": {"status": "", "plan": str(tmp_path / "missing-plan.md"), "story_file": str(story)}},
    }))
    monkeypatch.setenv("FAKE_BOARD", str(board))
    (tmp_path / ".gitignore").write_text("board.json\nplan.md\nstory.md\nepic.md\n")
    sh(tmp_path, "add", ".gitignore")
    sh(tmp_path, "commit", "-qm", "ignore fixtures")
    return tmp_path, plan


def call(repo, ref, since, capsys):
    code = check_phase.main(["--repo", str(repo), "--initiative", "i", "--ref", ref, "--since", since,
                             "--tickets", FAKE])
    return code, json.loads(capsys.readouterr().out)


def test_built_phase_facts(repo, capsys):
    root, plan = repo
    start = sh(root, "rev-parse", "HEAD")
    plan.write_text(PLAN)
    (root / "app/core.py").write_text("v2\n")
    sh(root, "commit", "-qam", "feat: 3.7")
    (root / "app/core.py").write_text("v3\n")
    (root / "stray.txt").write_text("x\n")
    code, out = call(root, "3.7", start, capsys)
    assert code == 0
    assert out["plan_status"] == "built" and out["auto_run_status"] == "built" and out["statuses_agree"]
    assert out["followup_review_recommended"] is True
    assert out["deferred"] == [{"title": "tidy later"}]
    assert out["diff_files"] == ["app/core.py"] and out["diff_files_in_plan"] == ["app/core.py"]
    assert [c.split(" ", 1)[1] for c in out["commits"]] == ["feat: 3.7"]
    assert out["tree_clean"] is False
    assert sorted(out["uncommitted"]) == ["app/core.py", "stray.txt"]
    assert out["uncommitted_in_plan"] == ["app/core.py"]
    assert out["open_questions"] == ["Open question: does the preview show the seller?",
                                     "Source conflict: PRD says A, UX says B",
                                     "Source conflict: epic-level clash"]
    assert out["decisions"] == ["Decision: 2026-12-18 take the PRD (provisional, AP-1)"]
    assert out["ready_to_start"] is False


def test_refined_ticket_without_plan(repo, capsys):
    root, _ = repo
    head = sh(root, "rev-parse", "HEAD")
    code, out = call(root, "3.8", head, capsys)
    assert code == 0
    assert out["plan"] is None and out["plan_status"] is None and out["statuses_agree"] is False
    assert out["diff_files"] == [] and out["tree_clean"] is True
    assert out["ready_to_start"] is True


def test_status_mismatch_is_reported(repo, capsys):
    root, plan = repo
    plan.write_text(PLAN.replace("Status: built", "Status: blocked"))
    _, out = call(root, "3.7", sh(root, "rev-parse", "HEAD"), capsys)
    assert out["auto_run_status"] == "blocked" and out["statuses_agree"] is False


def test_bad_start_commit_is_an_error(repo, capsys):
    root, _ = repo
    code, out = call(root, "3.7", "deadbeef", capsys)
    assert code == 1 and "error" in out


def test_open_questions_follow_the_board_rule(repo, capsys):
    root, plan = repo
    plan.write_text("---\nstatus: draft\n---\n<!-- Notes: `Open question:` lines go here -->\n"
                    "We discussed an Open question: in passing.\n- **Unknown:** which bank?\n"
                    "- Decision: take bank A (provisional)\n")
    _, out = call(root, "3.7", sh(root, "rev-parse", "HEAD"), capsys)
    assert "- **Unknown:** which bank?" in out["open_questions"]
    assert not any("in passing" in q or "go here" in q for q in out["open_questions"])
    assert "- Decision: take bank A (provisional)" in out["decisions"]


def test_unreadable_plan_frontmatter_is_reported(repo, capsys):
    root, plan = repo
    plan.write_text("---\nstatus: [unclosed\n---\n# plan\n")
    _, out = call(root, "3.7", sh(root, "rev-parse", "HEAD"), capsys)
    assert out["plan_error"].startswith("plan frontmatter is not valid YAML") and out["plan_status"] is None


def test_paths_with_spaces_match_the_plan(repo, capsys):
    root, plan = repo
    (root / "app/my file.py").write_text("x\n")
    plan.write_text("---\nstatus: built\n---\nchange `app/my file.py`\n")
    _, out = call(root, "3.7", sh(root, "rev-parse", "HEAD"), capsys)
    assert out["uncommitted_in_plan"] == ["app/my file.py"]
