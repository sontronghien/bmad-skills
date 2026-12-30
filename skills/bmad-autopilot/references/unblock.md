# Unblocking a halted phase

A halted ticket costs the whole chain behind it, so the aim is to get it moving again with a decision a person could reverse in the morning, and to park it only when no such decision is the run's to take.

`{tickets}` is `uv run "{project-root}/_bmad/method/scripts/tickets.py" --project-root "{project-root}"`; `{skill-root}` and `{run-folder}` are named in the journal header.

Count the halt first with `uv run "{skill-root}/scripts/next_step.py" record --run-folder "{run-folder}" --ref <ref> --event halt --max-attempts {workflow.max_attempts}`. Every halt counts, decided or not, so a ticket that keeps raising new questions is parked: when the answer says `exhausted`, park it now (below) instead of re-driving.

Every child, the `decide` child too, needs a clean tree, so then commit what the halted child left, which is the run's own work, subject `<ref> work in progress`, an intent-gap patch included: it is the evidence a later attempt reads.

## What stopped it

Gather the evidence before judging: the plan's `blocked_reason` and `## Auto Run Result`, an intent-gap patch saved beside the plan, `plan_error` and `open_questions` from `check_phase.py`, the child's `result` and the tail of its log, and any failing check from `verify.md`. Then sort it:

- **Environment:** a container, database, network or tool the work needs is down, or the child was refused a permission. Restore it once the way the project's instructions say. A refused permission is the person's setting (`workflow.child_cli_args`), so park the ticket naming the tool that was refused. When every ticket would hit the same fault, the run stops early.
- **Reserved:** the decision is one the project's instructions keep for a person, or acting on it is irreversible or outward-facing (pushing, deploying, deleting data, secrets, permission from a third party). Park the ticket with the question written so the person can answer it in one reply.
- **Decision:** a product, UX or design question the ticket's sources do not settle, a contradiction between sources, or an intent gap. Sofia decides, below.
- **Work:** the code is wrong, a check failed, a plan's frontmatter will not parse, the review did not converge, or the child ran out of time. Nothing needs deciding; re-drive with the evidence.

## Sofia decides

Write the open points to `{run-folder}/<ref>-decide-<n>.context.md`, each with its evidence (the line and the file it is in, the sources in tension, the patch), and launch a `decide` child for the ticket per `children.md`. Sofia runs in her own session so her persona and workflow stay out of this thread; her prompt carries the person's standing permission to take provisional decisions, which her headless rules otherwise forbid. She replaces each line she settles with a `Decision:` line in the same file (the story's or epic's Notes; the plan's `## Implementation Notes` only for a plan under review), so a re-plan cannot drop it and the board stops counting it as open. Her ticket changes stay uncommitted for you.

Her report carries `points`, parsed from her final JSON:

- `points_error`: launch the `decide` child once more with the error added to the context; a second failure parks the ticket as Reserved.
- A point she marks `reserved`, or leaves open, parks the ticket as Reserved.
- Each settled point becomes an `AP-<n>` entry in `{workflow.decisions_output_path}`, below. Commit the entries with her ticket changes, subject `AP-<n> <ref>`, one commit per decision child, before the next child starts.

Routine implementation choices a child makes inside its plan are not ledger entries. The entry stands alone, because the person reads it weeks later without the run:

```markdown
## AP-<n>: <ticket ref> <ticket title>: <the question in a few words>

- Run: <run id>, <phase> attempt <n>
- Question: <what was open, and why it stopped the ticket>
- Options: <each option in a line, with what it would mean for the product>
- Chosen: <the option> because <the reason, citing the source that tipped it>
- Sources: <files and sections read>
- Touched: <files changed by the decision and by the work built on it; the commits>
- To reverse: <what a new ticket would change, and what else depends on it>
```

## Checkpoints

A checkpoint is a step the person would take; a `decide` child takes it, and it is recorded as an `AP-<n>` decision like any other. A checkpoint is not a halt: record no `halt` event for it.

- `plan_checkpoint`: the first build halts after planning with the plan `ready-for-dev`, which is the expected stop and leaves the plan uncommitted. Commit it, subject `<ref> plan`, then ask Sofia, as the open point, whether the plan meets the ticket and its sources, writing any change into the plan. Record `--event plan_reviewed`; the next `pick` re-drives the build without "Halt after planning".
- `done_checkpoint` (`pick` says `done_review_owed`): after the ticket passes `verify.md` and before it is marked `done`, ask Sofia whether the finished work meets the ticket's acceptance, and record `--event done_reviewed`. No gap: mark it done per `verify.md`. A gap she names is a halt, re-driven as Work.

## Re-driving and parking

To re-drive, mark the plan where the next phase resumes (`{tickets} mark <ref> <status>`; a refine needs none) and commit the mark, subject `<ref> re-drive`; the next `pick` returns the re-drive:

- implement again: `ready-for-dev`
- review again, after applying an intent-gap patch whose intent now matches: `in-review`
- plan again: `draft`

Park a ticket when it is reserved, when a halt is `exhausted`, or when `pick` answers `park`, in this order, so the revert cannot undo the mark:

1. Revert this ticket's work-in-progress commits with `git revert --no-edit`, newest first, keeping its `AP-` decision commits, so later tickets build on code that passed its checks; the work stays in history for whoever picks it up.
2. `{tickets} mark <ref> blocked --blocked "autopilot: <reason and the question it needs answered>"`, and commit it, subject `<ref> parked`.
3. `next_step.py record --run-folder "{run-folder}" --ref <ref> --event parked --reason "<reason>"`, and a journal line. The board keeps every ticket that waits on it out of `ready_to_start`, so the loop moves to work that does not.
