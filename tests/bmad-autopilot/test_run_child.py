"""Tests for skills/bmad-autopilot/scripts/run_child.py.

Run: uv run --with pytest pytest tests/bmad-autopilot -q
"""

import importlib.util
import json
import stat
from datetime import datetime
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parents[1] / "skills/bmad-autopilot/scripts/run_child.py"
FAKE = HERE / "fake_cli.py"

spec = importlib.util.spec_from_file_location("run_child", SCRIPT)
run_child = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_child)


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    FAKE.chmod(FAKE.stat().st_mode | stat.S_IXUSR)
    prompt = tmp_path / "prompt.md"
    prompt.write_text("refine 3.7", encoding="utf-8")

    def _run(scenario, *extra, cwd=None):
        monkeypatch.setenv("FAKE_SCENARIO", scenario)
        code = run_child.main([
            "--cwd", str(cwd or tmp_path), "--prompt-file", str(prompt), "--log-dir", str(tmp_path / "logs"),
            "--label", "t", "--cli", str(FAKE), *extra,
        ])
        assert code == 0
        report = json.loads(capsys.readouterr().out)
        assert report == json.loads((tmp_path / "logs" / "t.json").read_text())
        return report

    return _run


def test_completed_session_reports_result_session_and_weighted_tokens(run):
    report = run("ok")
    assert report["status"] == "completed"
    assert report["session_id"] == "sess-1"
    assert report["result"] == "done: refine 3.7"
    assert report["tokens"] == 100 + 50 + 100
    assert report["cost_usd"] == 0.12
    assert Path(report["log"]).read_text().count("\n") == 3


def test_child_is_marked_unattended(run):
    assert run("env")["result"] == "1"


def test_cli_args_reach_the_child(run):
    report = run("argv", "--cli-args", "--permission-mode acceptEdits")
    assert json.loads(report["result"]) == [
        "-p", "--output-format", "stream-json", "--verbose", "--permission-mode", "acceptEdits"]


def test_silent_child_is_stopped_as_stalled(run):
    assert run("stall", "--stall-min", "0.03")["status"] == "stalled"


def test_child_past_its_token_budget_is_stopped(run):
    assert run("burn", "--max-tokens", "1000")["status"] == "over_budget"


def test_error_result_is_error(run):
    report = run("error")
    assert report["status"] == "error"
    assert report["result"] == "boom"


def test_cli_that_does_not_speak_stream_json_is_a_launch_failure(run):
    report = run("not_claude")
    assert report["status"] == "launch_failed"
    assert "usage: othercli" in report["result"]


def test_credit_exhaustion_is_not_waited_out(run):
    assert run("credits")["status"] == "credits_exhausted"


def test_session_limit_past_the_wait_allowance_reports_reset(run):
    report = run("session_limit", "--usage-wait-max-min", "0")
    assert report["status"] == "usage_limit"
    assert report["reset_at"].endswith("03:00")
    assert report["usage_waits"] == 0


def test_missing_prompt_file_is_a_usage_error(tmp_path):
    assert run_child.main(["--cwd", ".", "--prompt-file", str(tmp_path / "nope"), "--log-dir", str(tmp_path),
                           "--label", "x"]) == 2


@pytest.mark.parametrize("text,kind", [
    ("You've hit your session limit · resets 3am", "wait"),
    ("Claude AI usage limit reached|1766000000", "wait"),
    ("You're out of usage credits. Run /usage-credits", "credits"),
    ("Implemented rate limiting; limit reached tests pass", None),
    ("", None),
])
def test_limit_kind(text, kind):
    assert run_child.limit_kind(text) == kind


def test_reset_time_rolls_to_next_day_and_reads_epoch():
    now = datetime(2026, 12, 18, 23, 10)
    assert run_child.reset_time("resets 3am", now) == datetime(2026, 12, 19, 3, 0)
    assert run_child.reset_time("resets 11:30pm", now) == datetime(2026, 12, 18, 23, 30)
    assert run_child.reset_time("resets 12am", now) == datetime(2026, 12, 19, 0, 0)
    assert run_child.reset_time("limit reached|1766000000", now) == datetime.fromtimestamp(1766000000)
    assert run_child.reset_time("no time here", now) is None


def test_dirty_tree_is_refused_before_launch_and_commits_are_reported(run, tmp_path):
    import subprocess
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (["init", "-q"], ["config", "user.email", "t@example.com"], ["config", "user.name", "t"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True)
    (repo / "a.txt").write_text("a\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "init"], check=True)
    sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()

    clean = run("ok", cwd=repo)
    assert clean["status"] == "completed" and clean["start_commit"] == sha == clean["end_commit"]

    (repo / "stray.txt").write_text("x\n")
    dirty = run("ok", cwd=repo)
    assert dirty["status"] == "dirty_tree" and dirty["paths"] == ["stray.txt"]


def test_phase_prompt_is_rendered_from_the_template_and_kept(tmp_path, monkeypatch, capsys):
    FAKE.chmod(FAKE.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("FAKE_SCENARIO", "ok")
    ctx = tmp_path / "ctx.md"
    ctx.write_text("Last attempt stopped on X. Decided since: AP-3.\n")
    logs = tmp_path / "logs"
    code = run_child.main(["--cwd", str(tmp_path), "--log-dir", str(logs), "--label", "3.7-build-2", "--cli", str(FAKE),
                           "--phase", "build", "--ref", "3.7", "--initiative", "init-x", "--halt-after-planning",
                           "--context-file", str(ctx)])
    assert code == 0
    report = json.loads(capsys.readouterr().out)
    prompt = (logs / "3.7-build-2.prompt.md").read_text()
    assert prompt.startswith("Invoke the `bmad-build-auto` skill on ticket 3.7 of init-x. Halt after planning.")
    assert "Decided since: AP-3." in prompt and "You run unattended" in prompt and "{" not in prompt
    assert report["result"] == "done: " + prompt.strip()


def test_render_without_halt_or_context_leaves_no_gaps():
    text = run_child.render_prompt("review", "3.7", "i", "/r", False, "")
    assert "\n\n\n" not in text and "{" not in text and text.count("You run unattended") == 1
    probe = run_child.render_prompt("probe", "", "", "/runs/x", False, "")
    assert "/runs/x/probe.txt" in probe


def test_phase_and_prompt_file_are_exclusive(tmp_path):
    assert run_child.main(["--cwd", ".", "--log-dir", str(tmp_path), "--label", "x"]) == 2
    assert run_child.main(["--cwd", ".", "--log-dir", str(tmp_path), "--label", "x", "--phase", "build"]) == 2


def test_a_message_split_into_blocks_is_counted_once(run):
    assert run("blocks")["tokens"] == 250 + 15


def test_decide_report_carries_the_parsed_points(tmp_path, monkeypatch, capsys):
    FAKE.chmod(FAKE.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("FAKE_SCENARIO", "decide")
    ctx = tmp_path / "ctx.md"
    ctx.write_text("Point 1: does the preview show the seller?\n")
    assert run_child.main(["--cwd", str(tmp_path), "--log-dir", str(tmp_path / "l"), "--label", "3.7-decide-1",
                           "--cli", str(FAKE), "--phase", "decide", "--ref", "3.7", "--initiative", "i",
                           "--context-file", str(ctx)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["points"][0]["chosen"] == "a" and report["points_error"] is None


def test_decide_points_errors():
    assert run_child.decide_points("no block")[1] == "no fenced json block in the result"
    assert "does not parse" in run_child.decide_points("```json\n[{]\n```")[1]
    assert run_child.decide_points("```json\n{\"a\": 1}\n```")[1] == "the json block is not a list of objects"
