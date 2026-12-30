---
name: bmad-remaining
description: 'Prints a table of every ticket and backlog item still to be built in a BMad v7 project. Use when the user says "what is left", "remaining tickets", "list open tickets", "remaining backlog" or "bmad-remaining". Not for choosing what to build next or changing tickets (bmad-agent-po).'
---

# Remaining Tickets

`{skill-root}` is this skill's folder. Run this from inside the project:

```bash
uv run "{skill-root}/scripts/remaining.py"
```

Reply with its output exactly as printed, every row included. The user often cannot see command output, so
a summary or a shortened table leaves them without the list.

Tickets that are built or in review are left out by default. When the user asks for part of the list, add a
filter and say what you filtered on:

- `--epic 3 7` for epics, by id or folder name; the backlog is then left out
- `--status draft blocked` for statuses, as the table shows them; `--status built` lists built tickets
- `--all` for everything not done or dropped, built and in review included

This skill only reads. If the script fails, show the error; do not rebuild the list by hand.
