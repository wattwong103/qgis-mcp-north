---
id: doc-10
title: handoff-2026-12-07-claude-task-29
type: other
created_date: '2026-12-07 06:40'
---


## Goal
North asked for a read-only review of the Mapsuke 1.6.2 QGIS plugin against this repo. The review covers:
- what each does that the other does not;
- ideas worth borrowing, ranked by value for the effort;
- the risks of installing it.

Deliverables:
- `docs/mapsuke-evaluation.md`;
- TASK-29 and this handoff;
- one proposed task per idea.

The rules: nothing implemented, nothing installed, and Mapsuke's code never imported or run.

## Done
- **Where it ran.** A cloud session. The local extracted folder and worktree from the brief were not reachable from
  it, and neither was the earlier draft. So the release zip was downloaded from the GitHub release `v1.6.2` into a
  scratch folder outside the repo.
  - Its sha256 matches the brief (`20c7b48e…f872d`).
  - Its files match tag `v1.6.2` except the `metadata.txt` version line.
  - Nothing from it was imported or run. It was read with file tools and grep only.
- **The leads.** Each one in the brief was checked against the code. All are confirmed, with these nuances:
  - The 1.6.2 settings dialog always saves skills and connectors as on, so every chat gets Claude Code's built-in
    tools in `dontAsk` mode with hooks off.
  - The approval buttons are labelled "Run Auto" and "Run Full auto", and each shows one consent dialog first.
  - There are 10 `waitForFinished()` calls here, plus 6 layout exports with no deadline.
- **Found in this repo along the way:**
  - `HeadlessExecutor.dispatch` ignores `timeout`.
  - `execute_code` does not catch `SystemExit`; traced in code, not run.
  - The plugin socket does not check `allow_python_eval`. Noted in the evaluation, with no task.
- **Ranked ideas**, one proposed task each, all To Do:
  - TASK-30: `BaseException` in `execute_code`.
  - TASK-31: scaled previews.
  - TASK-32: crash notes in `qgis_eval`.
  - TASK-33: headless deadline.
  - TASK-34: render deadline and cancel.
  - TASK-35: project snapshot.
  - Not proposed: exporting a recipe or replay as a Processing script (reasons in the evaluation).
- **Verification**, on this branch before the docs were added (Linux, Python 3.12, no QGIS):
  - `uv run --no-sync pytest tests/ -q`: 982 passed, 103 skipped, 19 deselected.
  - `uv tool run ruff check src/ tests/`: no findings.
  - The change is docs and backlog only.

## Files changed
`docs/mapsuke-evaluation.md`, `backlog/tasks/task-29 …` to `task-35 …`, this doc.

## Verify next
1. North reads the risk section and picks one of the three install choices (below).
2. North keeps or drops TASK-30 to TASK-35 in review. Deleting a task file drops it.
3. If TASK-30 is kept, its first step is checking on QGIS Desktop what a `SystemExit` from a plugin command does.

## Open questions
- **Install choice (North):**
  - don't install;
  - try it in a separate QGIS 4 profile, with Ask mode on and the skills prompt declined;
  - install it in the default profile.

  The evaluation recommends not installing for now, or a fixed trial in a separate profile.
- `backlog/docs/` has two files with id `doc-8`. Left as is. Renumber one?
- The repo's `.githooks` are not enabled in the cloud clone this ran in. The branch is not `main`, so they would have
  passed.

## Who owns next
North: review and merge the PR, answer the install question, keep or drop the proposed tasks.

Status: DONE (awaiting North's choices). Not run against a live QGIS. The plugin-transport `SystemExit` effect is unverified.
