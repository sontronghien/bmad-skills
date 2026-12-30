"""Tests for skills/bmad-autopilot/scripts/next_step.py.

Run: uv run --with pytest --with pyyaml pytest tests/bmad-autopilot -q
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parents[1] / "skills/bmad-autopilot/scripts/next_step.py"
spec = importlib.util.spec_from_file_location("next_step", SCRIPT)
next_step = importlib.util.module_from_spec(spec)
spec.loader.exec_module(next_step)

FAKE = f"{sys.executable} {HERE / 'fake_tickets.py'}"


def row(ref, status="", **kw):
    return {"ref": ref, "title": f"Story {ref}", "type": "story", "status": status, "epic": "epic-a", **kw}


@pytest.fixture
def env(tmp_path, monkeypatch, capsys):
    board_file = tmp_path / "board.json"
    run_folder = tmp_path / "run"

    def set_board(status, nxt, find=None):
        board_file.write_text(json.dumps({"status": {"tickets": status}, "next": nxt, "find": find or {}}))
        monkeypatch.setenv("FAKE_BOARD", str(board_file))

    def call(*args):
        code = next_step.main([*args, "--run-folder", str(run_folder), "--tickets", FAKE, "--repo", str(tmp_path)])
        return code, json.loads(capsys.readouterr().out)

    return set_board, call, run_folder, tmp_path


def plan_file(tmp_path, name, **front):
    path = tmp_path / f"{name}-plan.md"
    path.write_text("---\n" + "".join(f"{k}: {json.dumps(v)}\n" for k, v in front.items()) + "---\n# plan\n")
    return str(path)


def test_init_scopes_unbuilt_tickets_and_keeps_an_existing_state(env):
    set_board, call, run_folder, _ = env
    set_board([row("1.1", "done"), row("3.6", "built"), row("3.9", "in-review"), row("3.7", "in-progress"),
               row("3.8", ""), row("2.1", "", epic="epic-b"), row("9.9", "dropped")], {})
    code, state = call("init", "--initiative", "init-x")
    assert code == 0 and state["scope"] == ["3.7", "3.8", "2.1"] and state["excluded"] == []
    code, again = call("init", "--initiative", "init-x", "--refs", "3.8")
    assert again["resumed"] is True and again["scope"] == ["3.7", "3.8", "2.1"]


def test_init_narrows_by_refs_or_epic(env):
    set_board, call, run_folder, _ = env
    set_board([row("3.7"), row("3.8"), row("2.1", epic="epic-b")], {})
    assert call("init", "--initiative", "i", "--epic", "epic-b")[1]["scope"] == ["2.1"]
    (run_folder / "state.json").unlink()
    assert call("init", "--initiative", "i", "--refs", "3.8, 3.7")[1]["scope"] == ["3.7", "3.8"]


def test_pick_order_review_then_started_then_ready_then_refine(env):
    set_board, call, run_folder, tmp = env
    set_board([row("3.5"), row("3.6"), row("3.7"), row("3.8")], {})
    call("init", "--initiative", "i")
    built_plan = plan_file(tmp, "a", status="built", followup_review_recommended=True)
    nxt = {"in_progress": [row("3.5", "built"), row("3.6", "ready-for-dev")],
           "ready_to_start": [row("3.7")], "ready_to_refine": [row("3.8")]}
    finds = {"3.5": {"plan": built_plan, "story_file": "s5"}, "3.6": {"plan": "p6"}, "3.7": {"plan": "p7"},
             "3.8": {"plan": None}}
    set_board([], nxt, finds)
    _, out = call("pick", "--max-attempts", "2", "--max-reviews", "1")
    assert (out["action"], out["ref"], out["label"]) == ("review", "3.5", "3.5-review-1")

    (run_folder / "3.5-review-1.jsonl").write_text("{}\n")
    _, out = call("pick", "--max-attempts", "2", "--max-reviews", "1")
    assert (out["action"], out["ref"]) == ("verify", "3.5")

    set_board([], {**nxt, "in_progress": [row("3.6", "ready-for-dev")]}, finds)
    _, out = call("pick", "--max-attempts", "2", "--max-reviews", "1")
    assert (out["action"], out["ref"], out["plan"]) == ("build", "3.6", None)

    set_board([], {"ready_to_start": [row("3.7")], "ready_to_refine": [row("3.8")]}, finds)
    assert call("pick", "--max-attempts", "2", "--max-reviews", "1")[1]["ref"] == "3.7"
    set_board([], {"ready_to_refine": [row("3.8")]}, finds)
    _, out = call("pick", "--max-attempts", "2", "--max-reviews", "1")
    assert (out["action"], out["label"]) == ("refine", "3.8-refine-1")


def test_pick_ignores_out_of_scope_and_closed_tickets(env):
    set_board, call, run_folder, _ = env
    set_board([row("3.7"), row("3.8")], {})
    call("init", "--initiative", "i")
    call("record", "--ref", "3.7", "--event", "done")
    set_board([], {"in_progress": [row("3.9", "built")], "ready_to_start": [row("3.7")],
                   "blocked": [row("3.8")]})
    _, out = call("pick", "--max-attempts", "2", "--max-reviews", "1")
    assert out == {"action": "finished", "done": ["3.7"], "parked": {}, "waiting": [{"ref": "3.8", "waiting_on": []}],
                   "untouched": []}


def test_halts_past_the_limit_ask_for_a_park(env):
    set_board, call, run_folder, _ = env
    set_board([row("3.7")], {})
    call("init", "--initiative", "i")
    set_board([], {"ready_to_start": [row("3.7")]}, {"3.7": {"plan": None}})
    for _ in range(2):
        call("record", "--ref", "3.7", "--event", "halt")
    assert call("pick", "--max-attempts", "2", "--max-reviews", "1")[1]["action"] == "build"
    call("record", "--ref", "3.7", "--event", "halt")
    _, out = call("pick", "--max-attempts", "2", "--max-reviews", "1")
    assert out["action"] == "park" and out["ref"] == "3.7" and out["halts"] == 3
    call("record", "--ref", "3.7", "--event", "parked", "--reason", "max_attempts")
    assert call("pick", "--max-attempts", "2", "--max-reviews", "1")[1]["action"] == "finished"


def test_plan_checkpoint_halts_after_planning_until_reviewed(env):
    set_board, call, run_folder, _ = env
    set_board([row("3.7")], {})
    call("init", "--initiative", "i")
    set_board([], {"ready_to_start": [row("3.7", plan_checkpoint=True)]}, {"3.7": {"plan": None}})
    assert call("pick", "--max-attempts", "2", "--max-reviews", "1")[1]["halt_after_planning"] is True
    call("record", "--ref", "3.7", "--event", "plan_reviewed")
    assert call("pick", "--max-attempts", "2", "--max-reviews", "1")[1]["halt_after_planning"] is False


def test_unreadable_board_and_missing_state_are_errors(env, monkeypatch):
    set_board, call, run_folder, tmp = env
    code, out = call("pick", "--max-attempts", "2", "--max-reviews", "1")
    assert code == 1 and "run init first" in out["error"]
    monkeypatch.setenv("FAKE_BOARD", str(tmp / "missing.json"))
    code, out = call("init", "--initiative", "i")
    assert code == 1 and "tickets.py status" in out["error"]


def test_usage_errors(env):
    _, call, _, _ = env
    assert next_step.main(["init", "--run-folder", "x"]) == 2
    assert next_step.main(["record", "--run-folder", "x", "--ref", "1"]) == 2


def test_a_plan_left_in_review_is_re_driven(env):
    set_board, call, run_folder, _ = env
    set_board([row("3.7")], {})
    call("init", "--initiative", "i")
    set_board([], {"in_progress": [row("3.7", "in-review")]}, {"3.7": {"plan": "p"}})
    assert call("pick", "--max-attempts", "2", "--max-reviews", "1")[1]["action"] == "build"


def test_spikes_are_in_scope_and_epic_gates_are_reported(env):
    set_board, call, run_folder, _ = env
    set_board([row("4.1", type="spike"), row("4.2")], {})
    assert call("init", "--initiative", "i")[1]["scope"] == ["4.1", "4.2"]
    set_board([], {"blocked": [row("4.2", waiting_on=["epic-a"])]})
    out = call("pick", "--max-attempts", "2", "--max-reviews", "1")[1]
    assert out["waiting"] == [{"ref": "4.2", "waiting_on": ["epic-a"]}] and out["untouched"] == ["4.1"]


def test_dirty_tree_reports_do_not_use_up_a_review(env):
    set_board, call, run_folder, tmp = env
    set_board([row("3.5")], {})
    call("init", "--initiative", "i")
    plan = plan_file(tmp, "b", status="built", followup_review_recommended=True)
    set_board([], {"in_progress": [row("3.5", "built")]}, {"3.5": {"plan": plan}})
    (run_folder / "3.5-review-1.json").write_text(json.dumps({"status": "dirty_tree"}))
    _, out = call("pick", "--max-attempts", "2", "--max-reviews", "1")
    assert out["action"] == "review" and out["label"] == "3.5-review-1"


def test_done_checkpoint_is_owed_until_recorded(env):
    set_board, call, run_folder, _ = env
    set_board([row("3.7")], {})
    call("init", "--initiative", "i")
    set_board([], {"in_progress": [row("3.7", "built", done_checkpoint=True)]}, {"3.7": {"plan": None}})
    assert call("pick", "--max-attempts", "2", "--max-reviews", "1")[1]["done_review_owed"] is True
    call("record", "--ref", "3.7", "--event", "done_reviewed")
    assert call("pick", "--max-attempts", "2", "--max-reviews", "1")[1]["done_review_owed"] is False


def test_init_reports_named_refs_it_leaves_out(env):
    set_board, call, run_folder, _ = env
    set_board([row("3.7"), row("3.9", "in-review"), row("E3", type="epic")], {})
    _, out = call("init", "--initiative", "i", "--refs", "3.7,3.9,3.99,E3")
    assert out["scope"] == ["3.7"]
    assert out["excluded"] == [{"ref": "3.9", "reason": "already in-review"}, {"ref": "E3", "reason": "type epic"},
                               {"ref": "3.99", "reason": "not on the board"}]


def test_halt_reports_exhaustion_and_a_blocked_ticket_past_it_is_parked(env):
    set_board, call, run_folder, _ = env
    set_board([row("3.7")], {})
    call("init", "--initiative", "i")
    assert call("record", "--ref", "3.7", "--event", "halt", "--max-attempts", "1")[1]["exhausted"] is False
    assert call("record", "--ref", "3.7", "--event", "halt", "--max-attempts", "1")[1]["exhausted"] is True
    set_board([], {"blocked": [row("3.7", "blocked")]})
    out = call("pick", "--max-attempts", "1", "--max-reviews", "1")[1]
    assert out["action"] == "park" and out["ref"] == "3.7"


def test_step_carries_since_plan_error_and_a_null_missing_plan(env):
    set_board, call, run_folder, tmp = env
    set_board([row("3.7")], {})
    call("init", "--initiative", "i")
    (run_folder / "3.7-build-1.jsonl").write_text("{}\n")
    (run_folder / "3.7-build-1.json").write_text(json.dumps({"status": "error", "start_commit": "abc123"}))
    bad = tmp / "bad-plan.md"
    bad.write_text("---\nstatus: [unclosed\n---\n")
    set_board([], {"in_progress": [row("3.7", "in-progress")]}, {"3.7": {"plan": str(bad)}})
    out = call("pick", "--max-attempts", "2", "--max-reviews", "1")[1]
    assert out["since"] == "abc123" and out["label"] == "3.7-build-2"
    assert out["plan_error"].startswith("plan frontmatter is not valid YAML")
    set_board([], {"in_progress": [row("3.7", "in-progress")]}, {"3.7": {"plan": str(tmp / "missing-plan.md")}})
    out = call("pick", "--max-attempts", "2", "--max-reviews", "1")[1]
    assert out["plan"] is None and out["plan_error"] is None


def test_a_torn_state_file_is_an_error_not_a_traceback(env):
    set_board, call, run_folder, _ = env
    set_board([row("3.7")], {})
    call("init", "--initiative", "i")
    (run_folder / "state.json").write_text('{"initiative": ')
    code, out = call("pick", "--max-attempts", "2", "--max-reviews", "1")
    assert code == 1 and "not valid JSON" in out["error"]
