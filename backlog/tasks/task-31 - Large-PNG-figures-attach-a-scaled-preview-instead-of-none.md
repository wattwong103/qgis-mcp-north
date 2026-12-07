---
id: TASK-31
title: Large PNG figures attach a scaled preview instead of none
status: To Do
assignee: []
created_date: '2026-12-07 06:20'
labels:
  - proposed
  - preview
dependencies: []
priority: high
ordinal: 31000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Proposed by TASK-29 (`docs/mapsuke-evaluation.md`, idea 2). Not started. North keeps or drops it.

`png_preview_content` returns nothing above `PREVIEW_MAX_BYTES` = 1.5 MB (`src/qgis_mcp_workflows/helpers.py:24`,
`133`). A 300 dpi figure is often larger, so the model gets no image of the figures that matter most, and the result
does not say why. `docs/DESIGN.md:969` and `CLAUDE.md` document the drop, so the spec changes first.

Mapsuke scales an image to 1568 px on the long edge, and saves it as JPEG when the PNG is still over 2 MB. Its code is
not copied.

Proposal:
- Above the cap, attach a scaled copy.
- Say in the result that the preview is scaled, and from what pixel size.
- The file on disk stays as it is.

Open choice: Pillow is in `uv.lock` only through the `pptx` extra. Either make it a base dependency, or keep dropping
the preview when Pillow is missing and say so in the result.

Files: `src/qgis_mcp_workflows/helpers.py` (`png_preview_content`, `maybe_preview`), `tests/test_preview.py`,
`docs/DESIGN.md` (output discipline), `CLAUDE.md` (Key Details). Also `pyproject.toml` and `uv.lock` if Pillow moves.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A PNG over the cap gets an attached preview no larger than the cap, scaled with its aspect ratio kept, and the file on disk is unchanged
- [ ] #2 The result says when the preview is scaled, and when it is left out and why
- [ ] #3 `docs/DESIGN.md` and `CLAUDE.md` describe the new behaviour before the code changes
- [ ] #4 Tests cover under the cap, over the cap, and Pillow missing
- [ ] #5 Checklist: no new pytest failure and no new ruff finding against `main`
<!-- AC:END -->
