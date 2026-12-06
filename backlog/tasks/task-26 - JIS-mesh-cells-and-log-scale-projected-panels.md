---
id: TASK-26
title: JIS mesh cells, and log-scale projected panels with boundaries (qgis_mesh_cells)
status: In Progress
assignee: []
created_date: '2026-12-06 17:00'
labels:
  - feature
  - pflow
  - gufm
dependencies: []
priority: high
ordinal: 26000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Mesh-grid maps were the most common gap in the 2026-10-30 recon (GUFM about 10 scripts plus a paper figure; PFLOW GPS/Docomo/census validation). Nothing turns a JIS mesh-code column into polygons. North's first target (2026-11-17 to 2026-12-06): the BigData 2026 PFLOW validation figure, simulated pickups vs GPS road-vehicle origins on 500 m cells, side by side, shares on one log colour bar, 23-ward outlines, drawn true to shape.

Design approved by North on 2026-12-06: `docs/superpowers/specs/2026-12-06-jis-mesh-cells-design.md` (approach A, a new tool writing the grid file; log scale; boundary outlines; `map_crs`, option b). Plan: `docs/superpowers/plans/2026-12-06-jis-mesh-cells.md`.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 `qgis_mesh_cells` writes one exact JIS X 0410 cell per level-3 or level-4 code from a CSV column (.gpkg/.geojson, EPSG:6668, key field = the code text); bad, mixed-level and blank codes handled as the design says; the decoder agrees with PFLOW `spatial_bin` and GUFM `mobility.vocab` on pinned codes
- [ ] #2 `qgis_compose_panels(scale="log")`: shared log colour scales, decade ticks, values <= 0 reported and drawn as no value, log + difference refused
- [ ] #3 `qgis_compose_panels(boundary_paths=...)`: outline-only layers over every panel, recorded in provenance, extent unchanged
- [ ] #4 `qgis_compose_panels(map_crs=...)`: panels drawn in the chosen CRS (a 500 m cell keeps its ground shape under EPSG:6677); extents stay in the zones' CRS; an old plugin raises the restart hint instead of ignoring it
- [ ] #5 End to end through the MCP layer: the 1 x 2 sim | GPS figure on synthetic codes, vector PDF, sidecars chain and replay
- [ ] #6 Docs, version 1.27.0, tool count 37; full suite, pinned ruff, plugin parses as Python 3.9
<!-- AC:END -->
