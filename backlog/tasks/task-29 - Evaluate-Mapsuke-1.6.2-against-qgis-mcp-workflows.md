---
id: TASK-29
title: Evaluate Mapsuke 1.6.2 against qgis-mcp-workflows
status: Done
assignee: []
created_date: '2026-12-07 06:20'
labels:
  - evaluation
  - security
dependencies: []
priority: medium
ordinal: 29000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
North asked, on 2026-12-07, for a review of Mapsuke 1.6.2, a QGIS plugin by MIERUNE Inc. (GPL v2) that runs Claude Code
or Codex as an agent inside QGIS Desktop. The review covers:
- what Mapsuke does that this repo does not, and the reverse;
- ideas worth borrowing, ranked by value for the effort;
- the risks of installing it.

The rules: read only. Do not install, import or run Mapsuke. Do not touch QGIS profiles or the user skills folder.
Borrow ideas, not code.

The review is of the 1.6.2 release zip. Its sha256 matches the brief, and its files match tag `v1.6.2` except the
version line. The result is `docs/mapsuke-evaluation.md`:
- Every lead from the brief was checked against the code.
- Six ideas, ranked, each with a proposed task (TASK-30 to TASK-35). None is implemented here.
- One idea is not proposed (exporting a recipe or replay as a Processing script).
- The install risks, and the three install choices for North.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 `docs/mapsuke-evaluation.md` covers what Mapsuke does that this repo does not and the reverse, ranked ideas with the files each would touch here, and the risks of installing it
- [x] #2 Every lead from the brief is checked against the 1.6.2 source and given a verdict with file:line evidence
- [x] #3 The reviewed source is shown to be the release North named (sha256 match), and nothing from it was imported or run
- [x] #4 One proposed task per recommended idea (TASK-30 to TASK-35), none implemented in this PR
- [x] #5 No machine paths, personal settings, hook names or allow rules in the committed files
- [x] #6 No new pytest failure and no new ruff finding against `main`
- [x] #7 North chooses: don't install, try it in a separate QGIS 4 profile (Ask mode on, skills prompt declined), or install it in the default profile
- [x] #8 North keeps or drops each proposed task
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
- #7: North chose "Don't install" on 2026-12-07.
- #8: North kept all six on 2026-12-07: "we can do all tasks and fold into one PR". TASK-30 to TASK-35 are
  implemented in PR #58 (wattwong103/qgis-mcp-north) and released as 1.28.0. Their task files say which criteria are
  met; QGIS Desktop and Windows checks are still open.
- `docs/mapsuke-evaluation.md` gains "Decisions and outcome", which corrects the analysis where running the ideas
  changed it. The Qt timer finding is one of those corrections (TASK-34).
- The PR's file count passes the 15-file guideline, at North's request to fold everything into one PR.
<!-- SECTION:NOTES:END -->

Merged in PR #58 (wattwong103/qgis-mcp-north) on 2026-12-07.
