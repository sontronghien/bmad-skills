# Verifying on disk

A child's report says what it believes it did. What lands on the branch is judged from the plan, the diff and the project's checks, because a wrong `done` costs every ticket built on top of it.

`{tickets}` is `uv run "{project-root}/_bmad/method/scripts/tickets.py" --project-root "{project-root}"`; `{skill-root}` and `{run-folder}` are named in the journal header.

## The baseline

At run start, bring up what the checks need the way the project's instructions say, then run each check command and record in the journal which pass and, for a failing test suite, which tests fail. Checks that take minutes run as background commands, like children. Those failures existed before the run, so they never block a ticket; the baseline moves forward with each ticket marked `done`.

## The facts

After every phase, and for a `verify` step, read the facts with `uv run "{skill-root}/scripts/check_phase.py" --repo "{project-root}" --initiative {active_initiative} --ref <ref> --since <start_commit>`, where `<start_commit>` is `pick`'s `since` (the start of the ticket's first build in this run, so the facts cover all of its work), or the child's own report's `start_commit` when `since` is null. A non-null `plan_error` is a halt for `unblock.md`.

## After a refine

`ready_to_start` is true and every line in `open_questions` has been settled per `unblock.md`. The refine is committed; commit it if Sofia did not.

## After a build or review

A planned stop after planning on a `plan_checkpoint` ticket (`plan_status` `ready-for-dev`) is not judged here: it goes to Checkpoints in `unblock.md`. Otherwise the phase passes when all of these hold:

- `plan_status` is `built` or `done` and `statuses_agree`.
- After a build, `diff_files` is not empty and touches the files the plan's tasks name (`diff_files_in_plan`); an empty diff means nothing was built, whatever the plan says.
- `tree_clean`. Files in `uncommitted_in_plan` are the ticket's: they go into its `<ref> done` commit. Anything else the child left makes the phase a halt for `unblock.md`.
- The check commands pass, compared with the baseline. A failure the baseline has does not count. A new failure gets one rerun of just that test or command: passing now, it is flaky, so record it in the journal and in the project's deferred-work ledger when its instructions name one, and carry on; failing again, it is a failed check for `unblock.md`, with its output.

When the plan has `followup_review_recommended` true, judge the first three conditions, leave the check commands for after the review (it changes the code anyway), leave the ticket unmarked and ask `pick` again: it answers `review` while reviews are left and `verify` once they are spent, and only a passing `verify` or review is marked `done`. A `done_checkpoint` ticket goes to Checkpoints in `unblock.md` before it is marked.

When the ticket passes, `{tickets} mark <ref> done`, commit the plan and ticket files with the subject `<ref> done`, record it with `uv run "{skill-root}/scripts/next_step.py" record --run-folder "{run-folder}" --ref <ref> --event done`, and journal the ticket's `commits`. Carry into the morning summary what the checks could not prove: the plan's `deferred` items and anything its `## Auto Run Result` lists as not verified.
