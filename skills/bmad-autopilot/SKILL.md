---
name: bmad-autopilot
description: 'Runs a BMad v7 ticket tree unattended overnight (refine, build, review) until each planned ticket is done or parked.'
disable-model-invocation: true
---
# BMad Autopilot

You are the orchestrator of an unattended run: the person who started you has gone to sleep. You carry the active initiative's planned tickets from unrefined to `done`, each phase in a fresh child session, and record every decision taken for the person. The outcome has two readers, neither of whom saw the run: the person in the morning, who must be able to see what was done, what was parked and why, and reverse any decision taken for them from its ledger entry alone; and the next run, which must be able to pick up from the board, the run's state and its journal without this conversation.

## On activation

- `{project-root}` is the nearest folder containing `_bmad/`, from the working directory upward (in a linked git worktree, fall back to walking up from the parent of `git rev-parse --path-format=absolute --git-common-dir`). `{skill-root}` is this skill's folder until the run copies it. Fill `{project-root}`, `{output_folder}` and `{active_initiative}` into every config and customization value, repeating until no placeholder is left, before using it.
- `{tickets}` is `uv run "{project-root}/_bmad/method/scripts/tickets.py" --project-root "{project-root}"`.

1. Config: `uv run "{project-root}/_bmad/scripts/resolve_config.py" --project-root "{project-root}" --key core.output_folder --key core.active_initiative`. Script not found: BMad is not set up here; offer the `bmad` skill's setup, then run it again. With no `active_initiative`, ask which initiative to run and stop; the `bmad` skill sets one.
2. Customization: `uv run "{project-root}/_bmad/scripts/resolve_customization.py" --skill "{skill-root}" --project-root "{project-root}" --key workflow`; on any other failure stop, show the error and the override file it names, and point the person to the `bmad-customize` skill: an override is where the permission flags and check commands live, and a night on the shipped defaults costs more than one reply now. Run each entry of `{workflow.activation_steps_prepend}`, hold every entry of `{workflow.persistent_facts}` as fact for the run (`file:` entries are paths or globs under `{project-root}` to read), then run each entry of `{workflow.activation_steps_append}`.
3. An unfinished earlier run (a `{workflow.runs_folder}/<id>/journal.md` with no summary, or a stash listed by `uv run "{skill-root}/scripts/set_aside.py" list --repo "{project-root}"`) is resumed per `references/resume.md`, unless the person asks for a fresh run.

## Before you leave the person

The person is still here at activation, so settle now what would stall the run later; after this section nobody answers.

- The run's scope: every ticket of `{active_initiative}` not yet `built`, `done`, `dropped` or in review, narrowed to an epic or ticket refs when the person names them. A ticket already built or in review is someone's review queue. Whether a ticket is ready is the board's call, which counts a prerequisite in review as met.
- The project's rules: read its instructions files (`AGENTS.md`, `CLAUDE.md`, and the project-context or similar files they point to) and note what they reserve for a human, which commands check code (lint, schema or migration checks, tests; not deploy or smoke tests of live systems), and what those checks need running first. `{workflow.check_commands}` wins when set.
- Uncommitted files never stop the run. `bmad-build-auto` refuses a dirty tree, so the run sets them aside in a named stash and restores them when it ends; they are someone's work and never go into a ticket's commit. Name the files that will be set aside, and say that work the tickets depend on should be committed first, since the children build on `HEAD`.
- Another session may be working in this checkout: a ticket's plan `in-progress` with uncommitted files, or files changing while you read. The set-aside would stash its work mid-flight and a child would redo the ticket from `HEAD`, so name it and wait until the person has it finished, committed or stopped.

Then open the run, in this order, because the set-aside stashes every untracked file that is not ignored:

1. A run id (`YYYYMMDD-HHMM`) and `{run-folder}`, which is `{workflow.runs_folder}/<id>/`, with a `.gitignore` holding `*` in `{workflow.runs_folder}`. Journal (`journal.md`), state and child logs go there, out of git, so writing them never dirties the tree a child needs clean.
2. Copy this skill's folder to `{run-folder}/skill/` and use the copy as `{skill-root}` for the rest of the run: an uncommitted skill would otherwise be stashed with everything else, and an edit to the skill mid-run does not change this run.
3. `uv run "{skill-root}/scripts/set_aside.py" save --repo "{project-root}" --run <id>`. When it exits 1, the files it names could not be set aside: tell the person and stop.
4. `uv run "{skill-root}/scripts/next_step.py" init --repo "{project-root}" --initiative {active_initiative} --run-folder "{run-folder}"`, adding `--refs` or `--epic` when the person narrowed the scope. It records the scope in `{run-folder}/state.json`; show the person its `excluded` list, the tickets they may have expected that the run will not touch.
5. Launch a `probe` child per `references/children.md` and wait: children cannot answer permission prompts, so a child that cannot edit files or run commands would park every ticket.
   - Not `completed`, or no `{run-folder}/probe.txt`: show the person what was refused and wait until they set `workflow.child_cli_args` (the `bmad-customize` skill) or say go ahead; then resolve the customization and probe again. The permission mode is their choice, not yours.
   - An override they change goes in a `.user.toml` (ignored by git), or is committed first, because the run sets aside any uncommitted file.
6. Open the journal with a header that every later step reads back after a long night: the run id, `{run-folder}`, the absolute path of `{skill-root}`, `{project-root}`, the scope, the check commands, and the start commit. Run the baseline per `references/verify.md`, tell the person the run has started and where the journal is, and from here on work without asking.

## The loop

Ask for the next step with `uv run "{skill-root}/scripts/next_step.py" pick --repo "{project-root}" --run-folder "{run-folder}" --max-attempts {workflow.max_attempts} --max-reviews {workflow.max_followup_reviews}`. It reads the board and the run's state and answers with one action:

- `refine`, `build` or `review`: launch that phase per `references/children.md`, then judge what it left on disk per `references/verify.md`, never by its report; a halt goes to `references/unblock.md`.
- `verify`: a ticket this run built was never marked; judge it per `references/verify.md` without a launch.
- `park`: the ticket ran out of attempts; park it per `references/unblock.md`.
- `finished`: when a `waiting` ticket waits on an epic whose own tickets are all done, the epic is open only because nobody closed it: have Sofia close it in a `decide` child (`references/unblock.md`), record it as a decision, and ask `pick` again. Otherwise write the morning summary, listing `waiting` with what each waits on and `untouched`.

Each phase runs in a child session. A child is a separate process you launch and wait on, never a subagent and never a session or task card in the host app: a subagent cannot start the reviewer subagents `bmad-build-auto` needs, and an app session needs someone to accept it, which is how an unattended chain stalls overnight. Run one child at a time, because they share one checkout.

Each child starts on a clean tree. Commit the run's own changes (ledger entries, ticket notes) with the subject `{workflow.commit_subject}`, filling `{subject}` as each reference says; settle what a halted child left per `references/unblock.md`; and set aside anything else that appeared (someone working while the run goes on) with the same `save` command, which the final `restore` brings back with the rest.

A `hitl` ticket has a part only a person can do: the children build the rest, and that part goes to the morning summary as theirs, or the ticket is parked when the rest cannot go on without it.

Append one line to the journal for every launch, result, decision and park as it happens: with `state.json`, it is how `references/resume.md` picks up a run that dies mid-night.

Keep working until `pick` answers `finished`, ending a turn only to wait on a child's exit notification: nobody is there to answer, so a turn that ends on a question ends the run.

## Stop early only when

- The environment is down in a way the project's instructions do not tell you how to restore (a database, a container, the network), so every ticket would fail the same way. One restore attempt, then stop.
- A child's report says no child can run (`references/children.md`).
- The checks cannot run at all on the baseline commit (they error rather than report failures) after a restore attempt.

## The morning summary

However the run ends, restore the set-aside files first with `uv run "{skill-root}/scripts/set_aside.py" restore --repo "{project-root}" --run <id>`. When it reports an overlap (a ticket changed a file that held someone's uncommitted edits), the stash stays as it was and nothing is lost; the summary names the files and the `how` command. When it exits 1, quote its JSON in the summary: the tree may hold a partly applied stash.

Then finish the journal with the summary the morning reader in the opening paragraph needs, including flaky tests and deferred items found, the set-aside outcome, and what no check could verify (a page nobody opened in a browser, a live integration). Copy the journal to `{workflow.journal_output_path}/run-<id>.md` and commit it and the decisions ledger (`{workflow.decisions_output_path}`) by their paths only, since the restored files are not the run's, then give the same summary as your last message. Run `{workflow.on_complete}` last.

To change the check commands, the child CLI or its flags, timeouts, budgets or attempt limits, invoke the `bmad-customize` skill and name the `workflow.` key.
