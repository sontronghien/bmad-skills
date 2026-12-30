# BMad skills

Extra skills for projects that use [BMad](https://github.com/bmad-code-org/BMAD-METHOD). Not an official BMad module.

## bmad-remaining

Prints a table of every ticket and backlog item still to be built. It only reads files.

**Needs:** a BMad v7 project with the method module set up, and [uv](https://docs.astral.sh/uv/).

**Install**, from the project's root:

```bash
npx skills add sontronghien/bmad-skills --skill bmad-remaining
```

**Use:** type `/bmad-remaining`, or ask "what is left?". You can narrow it in plain words, such as "remaining
tickets in epic 3", "only the drafts" or "include built ones".

If tickets live in a tracker such as Jira or Linear, the list shows each ticket's status as of the last sync to the repo.

## Tests

```bash
python3 -m unittest discover -s tests/bmad-remaining
```
