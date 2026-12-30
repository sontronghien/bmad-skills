"""Tests for skills/bmad-autopilot/scripts/set_aside.py.

Run: uv run --with pytest pytest tests/bmad-autopilot -q
"""

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "skills/bmad-autopilot/scripts/set_aside.py"
spec = importlib.util.spec_from_file_location("set_aside", SCRIPT)
set_aside = importlib.util.module_from_spec(spec)
spec.loader.exec_module(set_aside)


def sh(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path):
    sh(tmp_path, "init", "-q", "-b", "main")
    sh(tmp_path, "config", "user.email", "t@example.com")
    sh(tmp_path, "config", "user.name", "t")
    (tmp_path / ".gitignore").write_text(".env\n")
    (tmp_path / "app.py").write_text("v1\n")
    (tmp_path / "notes.md").write_text("n1\n")
    sh(tmp_path, "add", ".")
    sh(tmp_path, "commit", "-qm", "init")
    return tmp_path


def run(repo, *args, capsys):
    code = set_aside.main([args[0], "--repo", str(repo), *args[1:]])
    return code, json.loads(capsys.readouterr().out)


def test_clean_tree_stashes_nothing(repo, capsys):
    code, out = run(repo, "save", "--run", "r1", capsys=capsys)
    assert code == 0 and out["stashed"] is False and out["clean"] is True


def test_save_sets_aside_tracked_and_untracked_but_not_ignored(repo, capsys):
    (repo / "notes.md").write_text("mine\n")
    (repo / "scratch.txt").write_text("draft\n")
    (repo / ".env").write_text("SECRET=1\n")
    _, out = run(repo, "save", "--run", "r1", capsys=capsys)
    assert out["stashed"] and out["clean"]
    assert out["paths"] == ["notes.md", "scratch.txt"]
    assert (repo / ".env").exists()
    assert not (repo / "scratch.txt").exists()
    assert (repo / "notes.md").read_text() == "n1\n"


def test_restore_after_unrelated_commits_brings_everything_back(repo, capsys):
    (repo / "notes.md").write_text("mine\n")
    (repo / "scratch.txt").write_text("draft\n")
    run(repo, "save", "--run", "r1", capsys=capsys)
    (repo / "app.py").write_text("v2\n")
    sh(repo, "commit", "-qam", "ticket work")
    code, out = run(repo, "restore", "--run", "r1", capsys=capsys)
    assert code == 0 and out["restored"] is True and out["overlap"] == []
    assert (repo / "notes.md").read_text() == "mine\n"
    assert (repo / "scratch.txt").read_text() == "draft\n"
    assert sh(repo, "stash", "list") == ""


def test_restore_leaves_stash_when_the_run_changed_the_same_file(repo, capsys):
    (repo / "notes.md").write_text("mine\n")
    run(repo, "save", "--run", "r1", capsys=capsys)
    (repo / "notes.md").write_text("ticket\n")
    sh(repo, "commit", "-qam", "ticket touched notes")
    _, out = run(repo, "restore", "--run", "r1", capsys=capsys)
    assert out["found"] and out["restored"] is False
    assert out["overlap"] == ["notes.md"]
    assert out["stashes"] == ["stash@{0}"]
    assert out["how"].startswith("git stash pop stash@{0}")
    assert (repo / "notes.md").read_text() == "ticket\n"
    assert "bmad-autopilot r1" in sh(repo, "stash", "list")


def test_restore_leaves_stash_when_the_run_created_a_same_named_untracked_file(repo, capsys):
    (repo / "scratch.txt").write_text("draft\n")
    run(repo, "save", "--run", "r1", capsys=capsys)
    (repo / "scratch.txt").write_text("child made this\n")
    _, out = run(repo, "restore", "--run", "r1", capsys=capsys)
    assert out["restored"] is False and out["overlap"] == ["scratch.txt"]


def test_restore_finds_its_stash_by_run_not_by_index(repo, capsys):
    (repo / "notes.md").write_text("mine\n")
    run(repo, "save", "--run", "r1", capsys=capsys)
    (repo / "other.txt").write_text("someone else's\n")
    sh(repo, "stash", "push", "-u", "-m", "unrelated")
    _, out = run(repo, "restore", "--run", "r1", capsys=capsys)
    assert out["restored"] and out["stashes"] == []
    assert (repo / "notes.md").read_text() == "mine\n"
    assert "unrelated" in sh(repo, "stash", "list")


def test_list_and_missing_run(repo, capsys):
    (repo / "notes.md").write_text("mine\n")
    run(repo, "save", "--run", "r9", capsys=capsys)
    _, out = run(repo, "list", capsys=capsys)
    assert [s["run"] for s in out["stashes"]] == ["r9"]
    _, out = run(repo, "restore", "--run", "nope", capsys=capsys)
    assert out["found"] is False


def test_save_without_run_is_a_usage_error(repo):
    assert set_aside.main(["save", "--repo", str(repo)]) == 2


def test_second_set_aside_in_one_run_is_restored_too(repo, capsys):
    (repo / "notes.md").write_text("evening\n")
    run(repo, "save", "--run", "r1", capsys=capsys)
    (repo / "app.py").write_text("v2\n")
    sh(repo, "commit", "-qam", "ticket 1")
    (repo / "morning.txt").write_text("came back early\n")
    _, second = run(repo, "save", "--run", "r1", capsys=capsys)
    assert second["paths"] == ["morning.txt"]
    _, out = run(repo, "restore", "--run", "r1", capsys=capsys)
    assert out["restored"] and out["paths"] == ["morning.txt", "notes.md"]
    assert (repo / "notes.md").read_text() == "evening\n" and (repo / "morning.txt").exists()
    assert sh(repo, "stash", "list") == ""


def test_one_overlapping_stash_does_not_hold_back_the_other(repo, capsys):
    (repo / "notes.md").write_text("mine\n")
    run(repo, "save", "--run", "r1", capsys=capsys)
    (repo / "notes.md").write_text("ticket\n")
    sh(repo, "commit", "-qam", "ticket touched notes")
    (repo / "later.txt").write_text("later\n")
    run(repo, "save", "--run", "r1", capsys=capsys)
    _, out = run(repo, "restore", "--run", "r1", capsys=capsys)
    assert out["restored"] is False and out["overlap"] == ["notes.md"]
    assert (repo / "later.txt").exists()
    assert len(out["stashes"]) == 1 and "r1 #1" in sh(repo, "stash", "list")


def test_failed_pop_reports_what_was_already_restored(repo, capsys, monkeypatch):
    (repo / "notes.md").write_text("mine\n")
    run(repo, "save", "--run", "r1", capsys=capsys)
    (repo / "later.txt").write_text("later\n")
    run(repo, "save", "--run", "r1", capsys=capsys)
    real = set_aside.git
    calls = {"pops": 0}

    def flaky_git(r, *args, check=True):
        if args[:2] == ("stash", "pop"):
            calls["pops"] += 1
            if calls["pops"] == 2:
                raise set_aside.GitError("git stash pop: conflict")
        return real(r, *args, check=check)

    monkeypatch.setattr(set_aside, "git", flaky_git)
    code = set_aside.main(["restore", "--repo", str(repo), "--run", "r1"])
    out = json.loads(capsys.readouterr().out)
    assert code == 1
    assert [m.split(": ", 1)[1] for m in out["restored_stashes"]] == ["bmad-autopilot r1 #1"]
    assert out["failed"].endswith("bmad-autopilot r1 #2")
    assert "partly applied" in out["error"]
