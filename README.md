# BMad skills

Extra skills for projects that use [BMad](https://github.com/bmad-code-org/BMAD-METHOD) v7. Not official BMad modules.

| Skill | What it does | Writes to |
|---|---|---|
| [bmad-remaining](#bmad-remaining) | Prints a table of every ticket and backlog item still to be built | nothing |
| [bmad-autopilot](#bmad-autopilot) | Refines, builds and reviews planned tickets unattended | your repo: commits, never pushes |
| [bmad-jira-sync](#bmad-jira-sync) | Mirrors tickets one way into a Jira project | Jira |
| [bmad-jira-bug](#bmad-jira-bug) | Checks a Jira report against the code and files real bugs as tickets | your repo |

**Needs:** a BMad v7 project with the method module set up, [uv](https://docs.astral.sh/uv/) and git.

**Install** one, from the project's root (leave out `--skill` to choose from a list):

```bash
npx skills add sontronghien/bmad-skills --skill bmad-remaining
```

## bmad-remaining

Type `/bmad-remaining`, or ask "what is left?". Narrow it in plain words, such as "remaining tickets in epic 3",
"only the drafts" or "include built ones". If tickets live in a tracker such as Jira or Linear, the list shows each
ticket's status as of the last sync to the repo.

## bmad-autopilot

Type `/bmad-autopilot` before you leave. It works through the active initiative's tickets, each step in a fresh
Claude Code session, and leaves a morning summary with every decision it took for you.

Before the first run, know that:

- It runs for hours and can use a lot of tokens. Limits per session are in the skill's `customize.toml`.
- Nobody is there to answer permission prompts, so you choose a permission mode for its sessions. Set
  `child_cli_args` in `_bmad/custom/bmad-autopilot.user.toml`. Use an account and machine you are happy to leave it on.
- It stashes uncommitted files at the start and restores them at the end. Commit work the tickets depend on first.
- It also needs the `bmad`, `bmad-agent-po` and `bmad-build-auto` skills, which come with BMad.

## bmad-jira-sync

Ask to "set up the Jira sync". It writes `_bmad/custom/jira.toml` (site, project, status names) and checks the project;
after that, "sync Jira" previews and pushes. The repo is the source of truth, so edits made in Jira to a synced
issue's title, description or status are overwritten.

- Jira Cloud only, for BMad projects that keep tickets as files, in an initiative sliced into epics.
- One Jira project per initiative. Issues are matched by ticket number, so two initiatives must not share one.
- You supply the credentials yourself: `JIRA_EMAIL` and `JIRA_API_TOKEN` in the environment or in a git-ignored `jira.txt`.
- Host names, e-mail addresses and phone-like numbers are masked, and text that looks like a secret is held back.
  This is a safety net, not a guarantee: read the preview before the first push.

## bmad-jira-bug

Paste a link to an issue in your project's Jira, or say "triage ABC-12". It decides whether the report is a real bug, with
evidence. A real bug becomes a ticket in an open epic; anything else gets a reply you can paste. It never writes to Jira.
It uses the same `_bmad/custom/jira.toml` and credentials as the sync, and works without the sync installed.

## Tests

```bash
uv run --with pytest --with pyyaml pytest tests -q --import-mode=importlib
```
