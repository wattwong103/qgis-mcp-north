---
id: TASK-31
title: Large PNG figures attach a scaled preview instead of none
status: Done
assignee: []
created_date: '2026-12-07 06:20'
labels:
  - preview
dependencies: []
priority: high
ordinal: 31000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Proposed by TASK-29 (`docs/mapsuke-evaluation.md`, idea 2). Kept by North on 2026-12-07 ("we can do all tasks and fold into one PR") and implemented in PR #58 (wattwong103/qgis-mcp-north).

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
- [x] #1 A PNG over the cap gets an attached preview no larger than the cap, scaled with its aspect ratio kept, and the file on disk is unchanged
- [x] #2 The result says when the preview is scaled, and when it is left out and why
- [x] #3 `docs/DESIGN.md` and `CLAUDE.md` describe the new behaviour before the code changes
- [x] #4 Tests cover under the cap, over the cap, and Pillow missing
- [x] #5 Checklist: no new pytest failure and no new ruff finding against `main`
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented on `chore/mapsuke-evaluation`, commit "feat: TASK-31 ...".
- Open choice: Pillow stays optional. The pptx extra already brings it, and the project `.mcp.json` launches with
  that extra. Without it, the result says why there is no preview. No dependency or `uv.lock` change.
- `helpers.png_preview` returns the image and a note. Up to the cap the file goes as it is, with no note. Above it:
  1568 px long edge with the aspect ratio kept, PNG if that fits, otherwise JPEG on white, made smaller until it
  fits (floor 256 px). The note gives both pixel sizes. It goes in a text block after the image, not in
  `structuredContent`.
- #3: DESIGN.md (output discipline) and CLAUDE.md were edited before the code, in the same commit.
- #4: `tests/test_preview.py`: under the cap, over the cap (PNG path and JPEG path), Pillow missing, an unscalable
  file, the file unchanged (sha256), and the note's place in `CallToolResult`.
<!-- SECTION:NOTES:END -->

Merged in PR #58 (wattwong103/qgis-mcp-north) on 2026-12-07.
