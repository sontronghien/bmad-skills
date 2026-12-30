---
name: bmad-jira-sync
description: 'Mirrors a BMad v7 ticket tree and backlog one way into a Jira Cloud project, with checks before each push. Use when the user says "sync Jira", "push tickets to Jira", "set up the Jira sync" or "jira sync". Not for triaging an issue someone filed in Jira (bmad-jira-bug), and not when BMad already keeps its tickets in a tracker (bmad-agent-po).'
---

# BMad Jira Sync

Act as the operator of `scripts/jira_sync.py`, the one-way mirror of one initiative's tickets and the backlog
into a Jira project. The repository is the source of truth. People outside the project read Jira, and may file
their own reports there. `{skill-root}` is this skill's folder and `{project-root}` the nearest folder holding
`_bmad/`; run everything from inside the project. `{sync}` is:

```bash
uv run "{skill-root}/scripts/jira_sync.py"
```

Run `{sync} --help` once for its commands and rules; do not read the source.

The outcome is Jira matching the repo, with nothing done that the repo did not mean. The script is deterministic:
it creates a duplicate when a ticket is renamed, and it prunes whatever a title pattern now matches. Your job
is to catch what it cannot judge before it writes, and to prove afterwards that the sync converged.

Every Jira write goes through the script. When something needs a write it cannot express, stop and say so
rather than calling the Jira API yourself, because an ad-hoc write leaves Jira out of step with
`jira-map.json`. The script refuses unattended runs.

## Set up, when `_bmad/custom/jira.toml` is missing

1. Ask for the Jira site address, the project key and, when BMad's output folder holds several, which
   `initiative-*` folder to mirror. Ask whether anything else already syncs into that Jira project: it must be this
   initiative's alone, because issues are matched by ticket number and another initiative's would be overwritten.
2. Copy `{skill-root}/assets/jira.toml` to `{project-root}/_bmad/custom/jira.toml` and fill it in. Offer
   `mask_domains` for the project's own host names, since ticket text often names them.
3. The person supplies the credentials themselves: `JIRA_EMAIL` and `JIRA_API_TOKEN` in the environment, or two
   `NAME=value` lines in `jira.txt` at the project root. Add `jira.txt` to `.gitignore` first. The token comes from
   their Atlassian account's security settings. Never ask for it in chat, and never open or print the file.
4. Run `{sync} check`. A status marked ✗ is either created in Jira by the person or mapped to an existing one under
   `[jira.status]`. A missing date field or work type is a Jira project setting.

## Before pushing

Run `{sync} check`, then `{sync} plan` (narrowed with `--epic`/`--backlog` when the user asked for part).
Read the summary line and the sections of `.jira-sync/preview.md` above `## Issues`; a section appears only
when it has entries. Updates include adoptions, and status moves split out those on issues this run creates
(a new Done ticket is created, then moved). Below `## Issues` is one `### <ref> · <type> · <action> · <status>`
heading per issue; grep those headings instead of reading the file whole.

Look into each of these:

- **Held back, secret-like text:** the entry names the pattern, the redacted match and the source files. A false positive (a file name, a ticket id) is released with `--allow <ref>`; say why it is harmless. Real secret material is redacted in the repo, with the user's OK, before any push.
- **Held back, mentions an unknown issue:** a new ticket cites a human-filed issue. When the ticket is the triage of that report, propose adding `jira: <KEY>` to the ticket file's frontmatter (a repo edit, with the user's OK); the sync then adopts the issue instead of creating a duplicate. When the mention is incidental ("found while investigating ABC-2"), release it with `--allow <ref>`. Two tickets citing one key is the usual pair: the triage adopts it, and once that is adopted the other is no longer held.
- **Orphans:** a synced issue whose ticket is gone. Find out why: renamed or moved (`git log --follow`, the same title under a new ref, or a `create` in this plan for the same title) or deleted. A rename makes the script create a duplicate and orphan the original, so it is never pushed as is; propose reverting the rename.
- **Adoptions** (`adopt ABC-n`, from a ticket's `jira:` frontmatter): open the issue in Jira, or read it with the `bmad-jira-bug` skill, and confirm its summary describes the same defect as the ticket. A wrong key would put our labels and status on someone else's report. A held adoption (missing issue, key already synced elsewhere) names its reason; explain it.
- **Prune:** deleting from Jira is permanent. List every issue with its key and title, and run `prune --yes` only on the user's explicit yes in this conversation.
- **Work type differs:** the script does not change types. Report it so a person can change it in Jira.
- **Large batches:** more than 20 creates, or many status moves on existing issues. Say where they come from (the first push, a new epic, a mass status edit).
- **"already holds … synced issue(s)" refusal:** Jira has synced issues but this initiative has no `jira-map.json`. Find out whose they are. `--rebuild-map` rewrites them as this initiative's, so use it only when the user confirms the map was lost.

## Push

Run `plan` again with the `--allow` refs you chose, so the summary you judge is the one you will push.
Push without asking when the user asked to sync and that plan is clean: nothing held without a justified
`--allow`, no orphans, no prune, every adoption confirmed, at most 20 creates and no unexplained batch of status
moves on existing issues. Otherwise give the user the summary and the open items, each with your
recommendation, and wait for their answer.

`{sync} push` with the same selection and `--allow` refs. A non-zero exit or a `! … failed` line needs a cause.
A missing status or field is a Jira project setting (`check` names it). Repo text Jira rejects is fixed in the
repo, then pushed again. When a create fails with a network or server error, run `plan` before pushing again:
Jira may have created some of the batch, and the next plan finds them by label.

## Done when

`plan` run again with the same selection shows 0 creates, 0 updates, 0 status moves and 0 links, apart from
items the user chose to leave held. Report what was created, updated, moved, adopted and held, with the issue keys
of anything new or adopted. Then offer to commit `jira-map.json` (the push prints its path). The map must be
committed, or the next sync no longer knows which issues are its own.
