---
id: TASK-35
title: One-call snapshot of the open project
status: Done
assignee: []
created_date: '2026-12-07 06:20'
labels:
  - feature
dependencies: []
priority: low
ordinal: 35000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Proposed by TASK-29 (`docs/mapsuke-evaluation.md`, idea 6). Kept by North on 2026-12-07 ("we can do all tasks and fold into one PR") and implemented in PR #58 (wattwong103/qgis-mcp-north).

No single call describes the project that is already open:
- The `qgis://project` resource returns at most 10 layers, with no fields, source, provider or layouts
  (`qgis_mcp_workflows_plugin/plugin.py:518-542`, `src/qgis_mcp_workflows/server.py:284-298`). Clients rarely read
  resources on their own.
- `qgis_project_load` loads a file first.
- `qgis_layer_inspect` takes one path at a time.

Mapsuke's `project_state` algorithm returns all of it in one call. Its code is not copied.

Proposal: a read-only tool that returns:
- the project path and CRS;
- layers in Layers-panel order, capped, each with id, name, type, provider, source (through `publicSource()`, so no
  passwords), CRS, validity and visibility;
- for vector layers, geometry type, feature and selection counts, and fields, capped;
- print layouts and their page counts, and map themes;
- in plugin transport, the canvas extent and scale (headless leaves them out).

It is most useful before `qgis_batch_render`, `qgis_export_layout` or `qgis_export_atlas` in plugin transport.

The design choice comes first: a new tool, or a wider `get_project_info` behind an existing one.

Files (for a new tool):
- `qgis_mcp_workflows_plugin/plugin.py` (handler)
- `src/qgis_mcp_workflows/server.py` (tool and result model)
- `src/qgis_mcp_workflows/compound.py`
- a FakeExecutor test
- tool counts in `CLAUDE.md`, `README.md` and `docs/DESIGN.md` (pinned by `tests/test_docs_consistency.py`)
- a version bump in `pyproject.toml` and `qgis_mcp_workflows_plugin/metadata.txt`, and `CHANGELOG.md`
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 North picks new tool or wider existing call, recorded in this task
- [x] #2 One call returns the fields above, with caps and counts reported, and changes nothing in the project
- [ ] #3 Works in plugin and headless transport (headless leaves out canvas fields)
- [x] #4 FakeExecutor tests cover the response shape and the caps; docs and counts updated; versions bumped together
- [x] #5 Checklist: no new pytest failure and no new ruff finding against `main`
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented on `chore/mapsuke-evaluation`, commit "feat: TASK-35 ...", version 1.28.0.
- #1 not ticked: North asked for all tasks without choosing. Claude chose a new read-only tool,
  `qgis_project_inspect`, because loading and describing differ in what they change; compound mode reaches it as
  `qgis_inspect(kind="open_project")`. North can reverse this in review.
- The plugin command `project_snapshot` lists layers in Layers-panel order, then any registry layers outside the
  tree. Sources come from `publicSource()` and are redacted again server-side with `datasources.redact`.
  `max_layers` (1 to 500, default 50) and `max_fields` (0 to 500, default 30) are reported through `n_layers`,
  `layers_truncated` and `n_fields`.
- #3 not ticked: headless was checked live (`tests/test_project_inspect.py`: panel order, an unchecked group,
  field caps, layouts, no canvas, and the project unchanged). Plugin transport runs the same handler, but the canvas
  fields need QGIS Desktop, which was not reachable.
- Tool counts went from 37 to 38. `pyproject.toml`, `metadata.txt` and `uv.lock` are at 1.28.0. CHANGELOG 1.28.0
  also carries the unreleased TASK-27 and TASK-28 entries.
<!-- SECTION:NOTES:END -->

Merged in PR #58 (wattwong103/qgis-mcp-north) on 2026-12-07. Closed on 2026-12-22 at North's request ("call it done") with AC #1, #3 not run; those checks moved to TASK-36.
