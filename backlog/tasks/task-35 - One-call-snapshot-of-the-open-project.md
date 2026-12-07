---
id: TASK-35
title: One-call snapshot of the open project
status: To Do
assignee: []
created_date: '2026-12-07 06:20'
labels:
  - proposed
  - feature
dependencies: []
priority: low
ordinal: 35000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Proposed by TASK-29 (`docs/mapsuke-evaluation.md`, idea 6). Not started. North keeps or drops it.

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
- [ ] #2 One call returns the fields above, with caps and counts reported, and changes nothing in the project
- [ ] #3 Works in plugin and headless transport (headless leaves out canvas fields)
- [ ] #4 FakeExecutor tests cover the response shape and the caps; docs and counts updated; versions bumped together
- [ ] #5 Checklist: no new pytest failure and no new ruff finding against `main`
<!-- AC:END -->
