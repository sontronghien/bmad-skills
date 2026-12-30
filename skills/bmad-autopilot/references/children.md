# Child sessions

A child is one headless coding-agent session doing one job, then exiting: a phase of a ticket (`refine`, `build`, `review`), a `decide` for Sofia, or the start-of-run `probe`. The project's instruction files load in it by themselves; its prompt is rendered from `{skill-root}/assets/prompt-<phase>.md` and carries what only the run knows.

`{skill-root}` is the run's skill copy and `{run-folder}` the run's folder, both named in the journal header.

## Launching one

Run as a background command, with `<label>` from `next_step.py pick`, or `<ref>-decide-<n>` / `probe-<n>` numbered after the reports already in `{run-folder}` (a probe takes no `--ref`):

```bash
uv run "{skill-root}/scripts/run_child.py" --cwd "{project-root}" --log-dir "{run-folder}" --label "<label>" \
  --phase <phase> --ref <ref> --initiative {active_initiative} \
  --cli "{workflow.child_cli}" --cli-args "{workflow.child_cli_args}" \
  --timeout-min {workflow.child_timeout_min} --stall-min {workflow.child_stall_min} \
  --max-tokens {workflow.child_max_tokens} --usage-wait-max-min {workflow.usage_wait_max_min}
```

- Add `--halt-after-planning` when `pick` says `halt_after_planning`.
- Add `--context-file "{run-folder}/<label>.context.md"` for a re-drive, holding what stopped the last attempt and what has been decided since: the decision in a sentence and where it is written (`AP-n` in the ledger, the plan's or story's Notes), or the failing check's output. Without it, the child halts on the same question again.
- A `decide` child always gets a context file: the open points per `unblock.md`. Its report adds `points`, or `points_error` when her final JSON could not be read.

Wait for its exit notification rather than polling or sleeping; the script holds the session to its limits and waits out a session-window usage limit itself. Its report is the last line of output and `<label>.json` beside the log (the rendered prompt is `<label>.prompt.md`); its `start_commit` is what `verify.md` checks against.

## Reading the report

`status` says how the session ended, not whether the work is right:

- `completed`: judge the work on disk per `verify.md` (a `decide` child per `unblock.md`, a `probe` by its file).
- `error`, `timeout`, `stalled`, `over_budget`: the phase halted; `unblock.md`, with `result` and the log's tail as evidence.
- `dirty_tree`: nothing was launched; the tree held the `paths` it lists. Commit the run's own changes (ledger entries, ticket notes, marks), settle a halted child's work per `unblock.md`, set aside anything else with `uv run "{skill-root}/scripts/set_aside.py" save --repo "{project-root}" --run <run id>`, and launch again; nothing is counted.
- `usage_limit` (the wait allowance ran out), `credits_exhausted` or `launch_failed`: no child can run; stop the run early, naming the cause.
