# Resuming a run

A run that died mid-night (the host restarted, the session ended) left its board, its state, its journal and maybe a stash. Picking it up as the same run keeps its scope, attempt counts and set-aside files together, so the morning summary covers the whole night.

- Adopt the dead run: its id, its `{run-folder}`, and the skill copy whose path its journal header names, as `{skill-root}`; a run that died before writing the header uses `{run-folder}/skill/` and works out the check commands and baseline as at the start of a run. The header also holds the check commands and the start commit; `{run-folder}/state.json` holds the scope, the halts and what is done or parked, and `next_step.py pick` reads it as it is.
- The baseline in the journal still stands; run it again only when the journal has none.
- The tree may hold the dead child's unfinished work and someone's new edits. Files the interrupted ticket's plan names are the run's own: settle them per `references/unblock.md` as a halted child's, counting the halt. Set aside the rest with `uv run "{skill-root}/scripts/set_aside.py" save --repo "{project-root}" --run <id>`, under the same run id, so the final `restore` brings back everything the run set aside.
- Probe the children's permissions again, as `SKILL.md` says, since the person is here to fix them. Journal the resume, tell the person, then go back to the loop in `SKILL.md`.

When the person asks for a fresh run instead, restore the dead run's stash with `uv run "{skill-root}/scripts/set_aside.py" restore --repo "{project-root}" --run <its id>`, finish its journal with a summary marked abandoned, and start a new run.
