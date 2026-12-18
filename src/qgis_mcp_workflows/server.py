#!/usr/bin/env python3
"""qgis-mcp-workflows — focused QGIS MCP server for transportation research figures.

Forked from nkarasiak/qgis-mcp. Workflow tools plus ``qgis_eval`` (not a
PyQGIS-primitive dump). See ``docs/DESIGN.md`` for the tool surface, response
shapes, error taxonomy, and roadmap. The tool count is guarded by
``tests/test_docs_consistency.py`` — do not restate it here.

Default socket port: 9877 (vs upstream nkarasiak/qgis-mcp on 9876). Both servers
can run side-by-side; the LLM picks per request based on tool descriptions.
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import decimal
import logging
import math
import os
import re
import sys
from logging.handlers import RotatingFileHandler
from typing import Annotated, Any, Literal

try:
    from mcp.server.fastmcp import FastMCP
except ModuleNotFoundError:  # mcp >= 2.0 renamed fastmcp -> mcpserver
    try:
        from mcp.server.mcpserver import MCPServer as FastMCP
    except Exception as _mcp_exc:
        sys.stderr.write(
            "qgis-mcp-workflows: cannot import the MCP SDK "
            f"({type(_mcp_exc).__name__}: {_mcp_exc}). "
            "If this repo lives in Dropbox, .venv is often incomplete — run: uv sync\n"
        )
        raise
except Exception as _mcp_exc:
    sys.stderr.write(
        "qgis-mcp-workflows: cannot import the MCP SDK "
        f"({type(_mcp_exc).__name__}: {_mcp_exc}). "
        "If this repo lives in Dropbox, .venv is often incomplete — run: uv sync\n"
    )
    raise

from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field, model_validator

from qgis_mcp_workflows.errors import InvalidArgumentError
from qgis_mcp_workflows.helpers import user_abs, with_png_preview
from qgis_mcp_workflows.provenance import with_provenance

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------


def _setup_logging() -> logging.Logger:
    """stderr (WARNING+) plus optional rotating file handler."""
    log = logging.getLogger("QgisMcpWorkflowsServer")
    log.handlers.clear()

    fmt = logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s")

    stderr_handler = logging.StreamHandler(sys.stderr)
    stderr_handler.setLevel(logging.WARNING)
    stderr_handler.setFormatter(fmt)
    log.addHandler(stderr_handler)

    default_log_file = os.path.join("~", ".local", "share", "qgis-mcp-workflows", "server.log")
    log_file_raw = os.environ.get("QGIS_MCP_WORKFLOWS_LOG_FILE", default_log_file)
    log_level_name = os.environ.get("QGIS_MCP_WORKFLOWS_LOG_LEVEL", "INFO").upper()
    file_level = getattr(logging, log_level_name, logging.INFO)

    if log_file_raw:
        log_file = os.path.expanduser(log_file_raw)
        os.makedirs(os.path.dirname(log_file), exist_ok=True)
        file_handler = RotatingFileHandler(log_file, maxBytes=5 * 1024 * 1024, backupCount=3)
        file_handler.setLevel(file_level)
        file_handler.setFormatter(fmt)
        log.addHandler(file_handler)
        log.setLevel(min(logging.WARNING, file_level))
    else:
        log.setLevel(logging.WARNING)
    return log


logger = _setup_logging()


# ---------------------------------------------------------------------------
# Optional movingpandas — enables speed-binned trajectory rendering when
# installed via `uv sync --extra trajectory`. Detected once at module load;
# tests patch this attribute to exercise both code paths.
# ---------------------------------------------------------------------------

try:
    import movingpandas as _mp  # noqa: F401

    _HAS_MP = True
except Exception:  # ImportError or any movingpandas init failure
    _HAS_MP = False


# ---------------------------------------------------------------------------
# FastMCP server
# ---------------------------------------------------------------------------

SERVER_INSTRUCTIONS = """\
qgis-mcp-workflows — opinionated QGIS MCP for transportation research figure
pipelines (PFLOW, GUFM). First call qgis_ping / qgis_diagnose. Then:

- qgis_layer_inspect before any join/render so field names are real.
- qgis_spatial_join to copy attributes by location (first match);
  qgis_aggregate_to_zones to count or sum points or lines onto polygons;
  qgis_zonal_stats for raster-per-polygon (JAXA LULC onto zones; majority and a class histogram).
- qgis_buffer (metres; a geographic layer is measured in a projected CRS),
  qgis_dissolve, qgis_clip, qgis_erase, and qgis_voronoi write a polygon or line file
  another tool can join. qgis_render_catchment stays the Voronoi PNG.
- qgis_field_summary for min/max/mean of a file. qgis_attribute_join writes a
  key join (CSV onto polygons). qgis_sample_raster writes a raster value onto
  each point. qgis_nearest copies the nearest feature and its distance in metres.
- qgis_make_grid(extent, output_path, cell_m, crs) writes a metre fishnet of
  square polygons. crs is a projected metre CRS. This does not replace
  assets/zones_mesh_l3.gpkg (JIS L3 from scripts/build_gufm_zones.py).
- qgis_render_choropleth for zone polygons + value CSV (pass scale_bar=True
  and north_arrow=True for a publication PNG). GUFM 23-ward polygons:
  assets/zones_tokyo23.gpkg, join_field=zone_id (JIS N03_007).
- qgis_render_trajectory for GUFM routed CSV (trip_id, seq, lon, lat, mode,
  datetime) or PFLOW CSV; use sample_rate on large files; basemap="light".
  qgis_trajectory_lines writes one line per trip from that CSV and does not draw the PNG.
- qgis_length_in_zones writes metres of line inside each polygon.
  qgis_aggregate_to_zones still counts a line once.
- qgis_polygon_area writes square metres. qgis_expression still uses layer units.
- qgis_route_on_network to snap GUFM stops onto DRM/rail (Tokyo TSV cache),
  then qgis_render_trajectory on the routed CSV.
- qgis_render_od_flows for OD CSV + zones; qgis_assign_section_load then
  qgis_render_link_density(load_csv=...) for network section loads.
- qgis_compose_layout when you need a legend/scale bar as a print layout;
  qgis_figures_to_pptx to drop PNGs into a weekly deck.
- qgis_export_session to write a replay script for figures that have .provenance.json sidecars.
- qgis_eval only as an escape hatch.

If you need feature editing, Processing algorithms, or layer-tree groups,
use upstream nkarasiak/qgis-mcp side-by-side (port 9876).
"""

mcp = FastMCP("qgis-mcp-workflows", instructions=SERVER_INSTRUCTIONS)


@mcp.prompt(title="Choropleth from CSV", description="Zone polygons + value CSV → publication PNG.")
def prompt_choropleth() -> str:
    return (
        "Call qgis_layer_inspect on the polygon layer first. Then "
        "qgis_render_choropleth(zones_path, value_field, output_png, value_csv=..., "
        "join_field=..., palette='YlOrRd', scale_bar=True, north_arrow=True). "
        "If n_matched is 0, the join field is wrong — inspect both sides and retry."
    )


@mcp.prompt(title="W17 weekly figures", description="Choropleth + trajectory + OD → pptx.")
def prompt_w17() -> str:
    return (
        "Produce a 3-slide deck: (1) qgis_render_choropleth of zone totals, "
        "(2) qgis_render_trajectory heatmap with sample_rate if the CSV is large, "
        "(3) qgis_render_od_flows of the strongest flows (top_n=100). "
        "Pass scale_bar=True, north_arrow=True on each render. "
        "Finish with qgis_figures_to_pptx(layout='title_image_caption')."
    )


@mcp.prompt(title="Section load map", description="OD matrix → network volumes → graduated links.")
def prompt_section_load() -> str:
    return (
        "qgis_assign_section_load(od_csv, network_path, output_csv, zones_path=...) "
        "then qgis_render_link_density(drm_network_path=network_path, load_csv=output_csv, "
        "output_png=..., scale_bar=True, north_arrow=True). "
        "Needs `uv sync --extra network` once."
    )


@mcp.prompt(title="Atlas export", description="Export every atlas page from a print layout.")
def prompt_atlas() -> str:
    return (
        "qgis_project_load(qgz_path) lists layouts. If a layout has atlas_enabled, "
        "call qgis_export_atlas(qgz_path, layout_name, output_dir, format='png'). "
        "If atlas is off, use qgis_export_layout or qgis_batch_render instead."
    )


@mcp.prompt(title="Spatial join", description="Copy attributes by location into a GeoPackage.")
def prompt_spatial_join() -> str:
    return (
        "qgis_layer_inspect both layers first (crs + extent must overlap). Then "
        "qgis_spatial_join(target_path, join_path, output_path, predicate='intersects', "
        "method='one_to_one'). Use method='one_to_many' when one target should keep "
        "every matching join feature. To count or sum every point or line onto polygons, "
        "use qgis_aggregate_to_zones instead. Then qgis_render_choropleth or "
        "qgis_style_categorized on the written GeoPackage."
    )


@mcp.prompt(title="Aggregate to zones", description="Count or sum points or lines onto polygons.")
def prompt_aggregate_to_zones() -> str:
    return (
        "qgis_layer_inspect both layers first. target_path is polygons; join_path is "
        "points or lines; crs and extent must overlap. Then "
        "qgis_aggregate_to_zones(target_path, join_path, output_path, statistic='count'), "
        "or statistic='sum' or 'mean' with value_field set. "
        "Then qgis_render_choropleth(zones_path=output_path, value_field=<field_name>)."
    )


@mcp.prompt(title="GUFM ward choropleth", description="Tokyo 23-ward polygons + home_zone counts.")
def prompt_gufm_wards() -> str:
    return (
        "qgis_layer_inspect assets/zones_tokyo23.gpkg (join_field is zone_id = JIS N03_007). "
        "Then qgis_render_choropleth(zones_path=..., value_csv=..., value_field='n_persons', "
        "join_field='zone_id', palette='gufm', scale_bar=True, north_arrow=True). "
        "Trajectory CSVs from dump_trajectories_for_qgis.py use mode_col='mode'."
    )


@mcp.prompt(title="GUFM DRM routing", description="Snap stop sequences onto Tokyo DRM / rail.")
def prompt_gufm_route() -> str:
    return (
        "qgis_route_on_network(input_csv=hero_stops.csv, "
        "network_path=~/Dropbox/gufm/10_data/network_cache/drm_inner_tokyo.tsv, "
        "output_csv=/tmp/routed.csv, lon_col='lon', lat_col='lat', seq_col='seq', "
        "rail_network_path=~/Dropbox/gufm/10_data/network_cache/rail_inner_tokyo.tsv). "
        "Then qgis_render_trajectory(input_path=output_csv, mode_col='mode', "
        "scale_bar=True, north_arrow=True). Needs `uv sync --extra network`."
    )


@mcp.prompt(title="Geometry writers", description="Buffer, dissolve, clip, or Voronoi polygons to a file.")
def prompt_geometry() -> str:
    return (
        "qgis_layer_inspect the layer first (crs, geometry_type, n_features). "
        "qgis_buffer(path, output_path, distance_m) writes polygons. distance_m is metres. "
        "A geographic layer is measured in a UTM zone and written back in the source CRS. "
        "qgis_dissolve(path, output_path, field=...) writes one feature, or one per field value. "
        "qgis_clip(path, overlay_path, output_path) cuts to a polygon study area. "
        "qgis_voronoi(path, output_path) writes polygons from the same QgsGeometry.voronoiDiagram "
        "as qgis_render_catchment. The PNG tool stays a PNG. At least 3 points. "
        "Then qgis_spatial_join or qgis_render_choropleth on the written file."
    )


@mcp.prompt(title="Fishnet", description="Square metre cells over an extent, as polygons.")
def prompt_make_grid() -> str:
    return (
        "qgis_make_grid(extent=[xmin, ymin, xmax, ymax], output_path=..., "
        "cell_m=500, crs='EPSG:32654') writes square polygons. "
        "extent is the box in that CRS, not a layer path. crs must be a projected "
        "CRS whose map units are metres. Cells align to the CRS origin, and cell_id "
        "is the join field. assets/zones_mesh_l3.gpkg stays the JIS L3 mesh from "
        "scripts/build_gufm_zones.py. Then qgis_aggregate_to_zones or "
        "qgis_render_choropleth on the written file."
    )


@mcp.prompt(title="Zonal stats", description="Raster statistics per polygon (JAXA LULC, DEM).")
def prompt_zonal_stats() -> str:
    return (
        "qgis_zonal_stats(zones_path, raster_path, output_path, "
        "stats=['count','mean','majority','histogram'], prefix='lulc_'). "
        "mean stays the numeric mean (lulc_mean). majority is the most frequent "
        "cell value (lulc_majority). histogram writes one integer column per class "
        "id that occurs (lulc_1, lulc_2, …); a class that does not occur has no "
        "column. JAXA built-up is lulc_2. output_path may be .gpkg or .csv. "
        "Then qgis_render_choropleth on lulc_mean or on a class column such as lulc_2."
    )


@mcp.resource(
    "qgis://status",
    title="QGIS stack status",
    description="Plugin/server health, versions, project layer count.",
    mime_type="application/json",
)
def resource_status() -> str:
    import json

    try:
        return qgis_diagnose().model_dump_json()
    except Exception as err:
        return json.dumps({"status": "error", "error": str(err)})


@mcp.resource(
    "qgis://project",
    title="Loaded QGIS project",
    description="Filename, CRS, and a short layer list from the active project.",
    mime_type="application/json",
)
def resource_project() -> str:
    import json

    from qgis_mcp_workflows.executors import get_executor

    try:
        return json.dumps(get_executor().dispatch("get_project_info", {}))
    except Exception as err:
        return json.dumps({"status": "error", "error": str(err)})


@mcp.resource(
    "qgis://basemaps",
    title="Available tile basemaps",
    description="Presets and QuickMapServices ids for basemap=.",
    mime_type="application/json",
)
def resource_basemaps() -> str:
    import json

    try:
        return qgis_list_basemaps().model_dump_json()
    except Exception as err:
        return json.dumps({"status": "error", "error": str(err)})


# ---------------------------------------------------------------------------
# Tool registration mode — full vs compound (5 grouped tools).
#
# Read at module load. Tests patch this attribute to verify both surfaces.
# Compound mode collapses the surface to qgis_inspect / qgis_style / qgis_render /
# qgis_export / qgis_eval for token-constrained LLMs (Haiku, small open-weights).
# ---------------------------------------------------------------------------

TOOL_MODE = os.environ.get("QGIS_MCP_WORKFLOWS_TOOL_MODE", "full").lower()
if TOOL_MODE not in ("full", "compound"):
    logger.warning("Unknown QGIS_MCP_WORKFLOWS_TOOL_MODE=%r; defaulting to 'full'", TOOL_MODE)
    TOOL_MODE = "full"


def _maybe_tool(*args, **kwargs):
    """Register with FastMCP in full mode; keep the original callable on the module.

    PNG preview is applied only to the registered copy so Python callers
    (tests, ``scripts/demo_w17.py``) still get the Pydantic model. Provenance
    sidecars likewise: only MCP calls are recorded.
    """

    def deco(f):
        if TOOL_MODE == "full":
            mcp.tool(*args, **kwargs)(with_png_preview(with_provenance(f)))
        return f

    return deco


def _maybe_compound_tool(*args, **kwargs):
    """Register compound tools with FastMCP; keep the original callable on the module."""

    def deco(f):
        if TOOL_MODE == "compound":
            mcp.tool(*args, **kwargs)(with_png_preview(with_provenance(f)))
        return f

    return deco


def _register_compound_tools_if_enabled() -> None:
    """Import compound.py at module-load tail to trigger _maybe_compound_tool decorators.

    Imports are conditional: only fire when TOOL_MODE='compound' to avoid pulling
    in compound.py's dependencies (which import every standalone tool) on full-mode
    cold-starts. Tests patch TOOL_MODE and reimport for both surfaces.
    """
    if TOOL_MODE == "compound":
        from qgis_mcp_workflows import compound  # noqa: F401  — import for side effects


def _executor_transport_name() -> str:
    """plugin / headless / fake — the backend that just ran, not a lazy default.

    ``AutoExecutor.backend()`` is the plugin or headless call it actually
    dispatched. Peeking avoids ``get_executor()``, which would count a QGIS
    request and, with nothing set, construct a plugin executor.
    """
    from qgis_mcp_workflows.executors import peek_executor

    executor = peek_executor()
    if executor is None:
        return "unknown"
    backend = getattr(executor, "backend", None)
    if callable(backend):
        reported = backend()
        if reported:
            return reported
    name = type(executor).__name__
    mapping = {
        "PluginExecutor": "plugin",
        "HeadlessExecutor": "headless",
        "FakeExecutor": "fake",
    }
    if name in mapping:
        return mapping[name]
    stem = name[:-8] if name.endswith("Executor") else name
    return stem.lower() or "unknown"


# ---------------------------------------------------------------------------
# Pydantic response models — one per tool; see DESIGN.md §4 for field rationale
# ---------------------------------------------------------------------------


class FieldInfo(BaseModel):
    name: str
    type: str
    n_unique: int | None = None


class LayerInfo(BaseModel):
    """Read-only metadata about a vector or raster file on disk."""

    path: str
    geometry_type: Literal["point", "line", "polygon", "raster", "no_geom"]
    crs: str
    n_features: int
    extent: list[float] = Field(..., description="[xmin, ymin, xmax, ymax]")
    fields: list[FieldInfo]


class LoadedLayer(LayerInfo):
    """Layer that has been added to the active QGIS project."""

    layer_id: str


class LayerSummary(BaseModel):
    """Compact summary of a layer registered in a project."""

    layer_id: str
    name: str
    geometry_type: str
    visible: bool


class LayoutSummary(BaseModel):
    name: str


class ProjectInfo(BaseModel):
    project_path: str
    crs: str
    extent: list[float]
    layers: list[LayerSummary]
    layouts: list[LayoutSummary]
    unavailable_layers: Annotated[list[str], Field(description="Layers in the project whose data source is missing (kept as unavailable, not drawn).")] = []


class SnapshotField(BaseModel):
    name: str
    type: str


class SnapshotLayer(BaseModel):
    """One layer of the open project, as ``qgis_project_inspect`` reports it."""

    layer_id: str
    name: str
    type: Annotated[str, Field(description="vector, raster, mesh, vector_tile, point_cloud, annotation, group, tiled_scene, or the QGIS class name.")]
    provider: str
    source: Annotated[str, Field(description="Data source with passwords, users, keys, tokens and query strings redacted; at most 200 characters.")]
    crs: str
    valid: bool
    visible: Annotated[bool, Field(description="Checked in the Layers panel, with every parent group checked.")]
    geometry_type: Annotated[str | None, Field(description="Vector only: point, line, polygon or no_geom.")] = None
    n_features: Annotated[int | None, Field(description="Vector only. -1 when the provider cannot count cheaply.")] = None
    n_selected: Annotated[int | None, Field(description="Vector only: selected features.")] = None
    n_fields: Annotated[int | None, Field(description="Vector only: all fields, also those past max_fields.")] = None
    fields: Annotated[list[SnapshotField] | None, Field(description="Vector only: the first max_fields fields.")] = None


class SnapshotLayout(BaseModel):
    name: str
    n_pages: int
    atlas_enabled: bool


class CanvasView(BaseModel):
    extent: list[float] = Field(..., description="[xmin, ymin, xmax, ymax] in the canvas CRS")
    scale: float
    crs: str


class ProjectSnapshot(BaseModel):
    """The project already open in QGIS, in one read (TASK-35)."""

    project_path: Annotated[str, Field(description="Empty for a project never saved.")]
    title: str
    crs: str
    n_layers: Annotated[int, Field(description="Every layer in the project, also those past max_layers.")]
    layers: Annotated[list[SnapshotLayer], Field(description="Layers-panel order, groups flattened; then layers not in the panel. At most max_layers.")]
    layers_truncated: bool
    layouts: list[SnapshotLayout]
    map_themes: list[str]
    canvas: Annotated[CanvasView | None, Field(description="Plugin transport only: the map canvas view. None in headless.")] = None
    transport: str


class ClassEntry(BaseModel):
    value: str
    color: str
    n_features: int


class StyleResult(BaseModel):
    layer_id: str
    n_classes: int
    classes: list[ClassEntry]
    style_applied: dict | None = None


class GraduatedStyleResult(StyleResult):
    breaks: list[float]
    mode: str
    diverging: bool = False
    center: float = 0.0
    diverging_one_sided: bool = False
    n_outside_breaks: int | None = None


# ---------------------------------------------------------------------------
# Basemap tile presets — no-API-key XYZ providers drawn UNDER the data.
# Each entry: (url_template, attribution, zmax). Esri REST tiles use {z}/{y}/{x}
# order; that ordering is encoded in the template and passed to the plugin verbatim.
#
# Presets are named for the ROLE they play in a figure (light / dark / streets /
# imagery), not for the vendor that currently serves them. That is deliberate:
# these used to be named after CARTO products, and when CARTO put its raster CDN
# behind an API key the names were left pointing at something they no longer
# described. Roles stay true across a provider swap; product names don't. The old
# names remain accepted as aliases so existing calls keep working.
#
# Attribution strings are copied verbatim from each service's own metadata
# (the ArcGIS REST `copyrightText` field, or the OSM tile policy) — never
# composed by hand, because an invented credit is worse than none.
# ---------------------------------------------------------------------------

BasemapName = Literal[
    "none",
    # canonical, role-based
    "light", "dark", "streets", "imagery",
    # deprecated aliases, kept so existing calls don't break
    "positron", "dark_matter", "voyager", "osm", "esri_imagery",
]

_ESRI_CANVAS_ATTR = "Esri, HERE, Garmin, (c) OpenStreetMap contributors, and the GIS user community"

_BASEMAP_PRESETS: dict[str, tuple[str, str, int]] = {
    "light": (
        "https://services.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Light_Gray_Base/MapServer/tile/{z}/{y}/{x}",
        _ESRI_CANVAS_ATTR,
        20,
    ),
    "dark": (
        "https://services.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}",
        _ESRI_CANVAS_ATTR,
        20,
    ),
    "streets": (
        "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
        "© OpenStreetMap contributors",
        19,
    ),
    "imagery": (
        "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
        "Source: Esri, Vantor, Earthstar Geographics, and the GIS User Community",
        19,
    ),
}

# Old preset name → canonical role. "voyager" has no keyless like-for-like
# replacement (it was a CARTO-specific style), so it resolves to the nearest
# honest equivalent rather than to an Esri service pretending to be it.
_BASEMAP_ALIASES: dict[str, str] = {
    "positron": "light",
    "dark_matter": "dark",
    "voyager": "streets",
    "osm": "streets",
    "esri_imagery": "imagery",
}


QMS_PREFIX = "qms:"


def _resolve_basemap(basemap: str, opacity: float) -> dict | None:
    """Resolve a basemap argument into the ``basemap_spec`` sent to the plugin.

    ``"none"`` returns ``None`` (legacy white-background behavior, unchanged).
    A known preset returns a live-XYZ spec the plugin loads via
    ``QgsRasterLayer(type=xyz, provider="wms")``. Deprecated aliases resolve to
    their canonical role and report the canonical name in ``name``, so the
    response says what was actually drawn.

    ``"qms:<id>"`` is passed through unresolved, as ``{"kind": "qms", ...}``. The
    QuickMapServices catalog lives in the QGIS user profile, which exists
    wherever QGIS runs and not necessarily on this machine — with
    ``--transport=plugin`` against another host, resolving here would read the
    wrong profile. The plugin resolves it and reports back what it drew.
    """
    from qgis_mcp_workflows.errors import BasemapNotFoundError

    if basemap == "none":
        return None

    if basemap.startswith(QMS_PREFIX):
        source_id = basemap[len(QMS_PREFIX):].strip()
        if not source_id:
            raise BasemapNotFoundError(basemap, sorted(_BASEMAP_PRESETS))
        return {"kind": "qms", "id": source_id, "opacity": float(opacity)}

    canonical = _BASEMAP_ALIASES.get(basemap, basemap)
    if canonical not in _BASEMAP_PRESETS:
        raise BasemapNotFoundError(basemap, sorted(_BASEMAP_PRESETS))
    url, attribution, zmax = _BASEMAP_PRESETS[canonical]
    return {
        "kind": "xyz",
        "name": canonical,
        "url": url,
        "zmin": 0,
        "zmax": zmax,
        "attribution": attribution,
        "opacity": float(opacity),
    }


class DrawsMap(BaseModel):
    """A result that drew a map. ``transport`` is which backend drew it."""

    transport: str = ""

    @model_validator(mode="after")
    def _fill_transport(self):
        if not self.transport:
            self.transport = _executor_transport_name()
        return self


class RenderResult(DrawsMap):
    output_path: str
    width: int
    height: int
    dpi: int
    extent: list[float]
    crs: str
    n_layers: int
    basemap_attribution: str | None = None
    basemap_source: str | None = None


class JoinResult(BaseModel):
    csv: str
    field: str
    n_matched: int
    n_unmatched: int


class ChoroplethResult(RenderResult):
    field: str
    n_classes: int
    breaks: list[float]
    mode: str
    min_value: float
    max_value: float
    n_features: int
    join: JoinResult | None = None
    diverging: bool = False
    center: float = 0.0
    diverging_one_sided: bool = False
    style_applied: dict | None = None
    n_outside_breaks: int | None = None
    fonts_missing: list[str] = []


class TrajectoryResult(RenderResult):
    n_trajectories: int
    n_points_total: int
    n_points_rendered: int
    downsampled: bool
    time_range: list[str] | None = None
    modes: list[str] | None = None
    used_movingpandas: bool
    style_applied: dict | None = None
    fonts_missing: list[str] = []


class ODFlowResult(RenderResult):
    n_flows: int
    n_flows_rendered: int
    n_zones: int
    max_flow: float
    min_flow_rendered: float
    n_unmatched_origins: int
    n_unmatched_destinations: int
    style_applied: dict | None = None
    fonts_missing: list[str] = []


class LinkDensityResult(RenderResult):
    n_trajectory_rows_total: int
    n_points_total: int
    n_links_with_traffic: int
    n_links_rendered: int
    n_unmatched_link_ids: int
    density_field: str
    breaks: list[float]
    mode: str
    min_density: float
    max_density: float
    aggregation: str
    style_applied: dict | None = None
    fonts_missing: list[str] = []


class ExportResult(DrawsMap):
    output_path: str
    format: str
    n_pages: int
    layout_name: str
    unavailable_layers: Annotated[list[str], Field(description="Layers in the project whose data source is missing (kept as unavailable, not drawn).")] = []


class ComposeLayoutResult(DrawsMap):
    output_path: str
    format: str
    n_layers: int
    items: list[str]
    page_size_mm: list[float]
    fonts_missing: list[str] = []
    layout_applied: dict | None = None


class PanelGroup(BaseModel):
    palette: str
    vmin: float
    vmax: float
    data_max: Annotated[float, Field(description="The group's largest value; above vmax when the scale is capped.")]
    capped: bool
    panels: Annotated[list[int], Field(description="Row-major indices of the panels on this scale.")]
    empty: Annotated[bool, Field(description="No panel in this group has a value for a zone on the layer (e.g. its only numbers were on CSV keys no zone carries). Its panels draw no values, and vmin, vmax and data_max are placeholders.")]
    scale: Annotated[str, Field(description="'linear' or 'log'. vmin, vmax and data_max are in real units either way.")] = "linear"


class PanelsResult(ComposeLayoutResult):
    n_panels: int
    groups: list[PanelGroup]
    fonts_missing: Annotated[list[str], Field(description="Requested font families not installed; QGIS's default font was used.")]
    n_matched: Annotated[int, Field(description="Zones with a value in at least one panel.")]
    n_unmatched: Annotated[int, Field(description="Zones with no value in any panel.")]
    n_csv_keys_unmatched: Annotated[int, Field(description="CSV keys no zone carries (a total row, another zone system); not drawn and left out of every scale.")]
    csv_keys_unmatched_sample: Annotated[list[str], Field(description="Up to 5 of those keys, sorted.")]
    panel_boxes_mm: Annotated[list[list[float]], Field(description="Each panel's [x, y, width, height] on the page, mm from the top left.")]
    colorbar_boxes_mm: Annotated[list[list[float]], Field(description="Each colour bar's [x, y, width, height], one per group.")]
    difference_columns: Annotated[list[str], Field(description="Columns computed as name = left - right and joined into the CSV before scaling.")] = []
    panel_extents: Annotated[list[list[float]] | None, Field(description="One [xmin, ymin, xmax, ymax] per panel when the caller set panel_extents; otherwise null and every panel shares one frame.")] = None
    log_dropped: Annotated[list[int], Field(description="Under scale='log': per panel (row-major), values that were 0 or below or not finite, drawn as no value. Blank cells are not counted. Empty under linear.")] = []
    map_crs: Annotated[str | None, Field(description="The CRS every panel was drawn in when map_crs was set (authid, or WKT for a CRS without one); null when panels used the zones' CRS.")] = None


class DiagramMapResult(RenderResult):
    diagram_type: str
    value_fields: list[str]
    n_features: int
    style_applied: dict | None = None
    fonts_missing: list[str] = []


class CatchmentResult(RenderResult):
    method: str
    n_points: int
    n_catchments: int
    style_applied: dict | None = None
    fonts_missing: list[str] = []


class BatchManifestEntry(BaseModel):
    value: str
    output_path: str
    extent: list[float]


class BatchError(BaseModel):
    value: str
    error: str


class BatchRenderResult(DrawsMap):
    output_dir: str
    n_rendered: int
    manifest: list[BatchManifestEntry]
    errors: list[BatchError]
    target_layer: Annotated[str | None, Field(description="Name of the layer that was filtered per value.")] = None
    unavailable_layers: Annotated[list[str], Field(description="Layers in the project whose data source is missing (kept as unavailable, not drawn).")] = []


class PptxResult(BaseModel):
    pptx_path: str
    n_slides_added: int
    n_slides_total: int
    slide_titles: list[str | None]


class SkippedFigure(BaseModel):
    figure: str
    reason: str


class SessionExportResult(BaseModel):
    output_path: str
    n_figures: int
    n_calls: int
    n_evals: int
    skipped: list[SkippedFigure]
    warnings: list[str]


class EvalResult(BaseModel):
    stdout: str
    stderr: str
    return_values: dict | None = None
    exception: str | None = None


# ---------------------------------------------------------------------------
# Stub helper
# ---------------------------------------------------------------------------


def _require_file(argument: str, path: str) -> None:
    """Raise a typed error for a missing input file before anything opens it.

    A bare FileNotFoundError from open() would reach mcp >= 2.1 clients only as
    "Error executing tool <name>".
    """
    from qgis_mcp_workflows.errors import InputFileNotFoundError

    if not os.path.isfile(path):
        raise InputFileNotFoundError(argument, path)


def _stub(tool_name: str, design_section: str) -> None:
    """Raise a clear NotImplementedError pointing at the design doc."""
    raise NotImplementedError(
        f"{tool_name} is not implemented — see docs/DESIGN.md §{design_section}."
    )


_RASTER_EXTENSIONS = (".tif", ".tiff", ".geotiff", ".vrt", ".asc", ".img", ".jp2")


def _is_raster_path(path: str) -> bool:
    return path.lower().endswith(_RASTER_EXTENSIONS)


def _translate_geometry_type(plugin_type: str) -> str:
    """Plugin's ``vector_{0,1,2}`` / ``raster`` → DESIGN.md geometry_type enum."""
    if plugin_type == "raster":
        return "raster"
    if plugin_type.startswith("vector_"):
        idx = plugin_type.split("_", 1)[1]
        return {"0": "point", "1": "line", "2": "polygon"}.get(idx, "no_geom")
    return "no_geom"


def _load_and_get_info(executor, abs_path: str, name: str | None = None):
    """Load a layer + fetch metadata. Removes the layer if get_layer_info fails.

    Returns ``(layer_id, info_dict, is_raster)``. Layer stays loaded on success
    so the caller can decide whether to remove it (transient inspect) or keep it
    (persistent load).
    """
    is_raster = _is_raster_path(abs_path)
    load_cmd = "add_raster_layer" if is_raster else "add_vector_layer"
    params = {"path": abs_path}
    if name:
        params["name"] = name
    load_result = executor.dispatch(load_cmd, params)
    layer_id = load_result["id"]
    try:
        info = executor.dispatch("get_layer_info", {"layer_id": layer_id})
    except Exception:
        try:
            executor.dispatch("remove_layer", {"layer_id": layer_id})
        except Exception:
            logger.warning("post-error cleanup failed for %s", layer_id, exc_info=True)
        raise
    return layer_id, info, is_raster


def _layer_info_kwargs(abs_path: str, info: dict, is_raster: bool) -> dict:
    """Translate plugin's get_layer_info response into LayerInfo constructor kwargs."""
    extent_dict = info["extent"]
    fields = [
        FieldInfo(name=f["name"], type=f["type"], n_unique=f.get("n_unique"))
        for f in info.get("fields", [])
    ]
    return {
        "path": abs_path,
        "geometry_type": _translate_geometry_type(info["type"]),
        "crs": info["crs"],
        "n_features": 0 if is_raster else info.get("feature_count", 0),
        "extent": [
            extent_dict["xmin"], extent_dict["ymin"],
            extent_dict["xmax"], extent_dict["ymax"],
        ],
        "fields": fields,
    }


# ---------------------------------------------------------------------------
# Tools — Connectivity (always registered, both tool modes)
# ---------------------------------------------------------------------------


class PingResult(BaseModel):
    pong: bool
    transport: str


class DiagnoseResult(BaseModel):
    status: str
    transport: str
    checks: list[dict]


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_ping() -> PingResult:
    """Check connectivity to the QGIS backend (plugin socket or headless subprocess).

    When to use: first call after a client connects, or when a later tool fails
    with a transport error. Returns ``pong=true`` and the active transport name.
    """
    from qgis_mcp_workflows.executors import get_executor

    result = get_executor().dispatch("ping", {})
    pong = bool(result.get("pong", False))
    return PingResult(pong=pong, transport=_executor_transport_name())


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_diagnose() -> DiagnoseResult:
    """Health-check the MCP ↔ QGIS stack: versions, project, processing providers.

    When to use: after an update, or when a tool looks missing. Compares plugin
    ``metadata.txt`` against the MCP server package version so drift is loud.
    """
    from qgis_mcp_workflows.executors import get_executor
    from qgis_mcp_workflows.helpers import enrich_diagnose

    raw = get_executor().dispatch("diagnose", {})
    enriched = enrich_diagnose(raw if isinstance(raw, dict) else {"status": "error", "checks": []})
    config_check = _config_file_check()
    enriched["checks"].append(config_check)
    if config_check["status"] != "ok" and enriched.get("status") == "healthy":
        enriched["status"] = "degraded"
    return DiagnoseResult(
        status=enriched.get("status", "error"),
        transport=_executor_transport_name(),
        checks=list(enriched.get("checks", [])),
    )


# ---------------------------------------------------------------------------
# Tools — Inspection & loading (3)
# ---------------------------------------------------------------------------


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=True, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_layer_inspect(
    path: Annotated[str, Field(description="Absolute path to a shapefile (.shp), GeoPackage (.gpkg), GeoJSON (.geojson), or raster (.tif).")],
) -> LayerInfo:
    """Read metadata for a layer file *without* loading it.

    When to use: before any render_* call, to confirm field names, geometry
    type, CRS, and feature count. Cheap (no project mutation, no QGIS render).

    Inputs: absolute path to a vector or raster file on disk.

    Returns: ``LayerInfo`` with path, geometry_type ∈ {point, line, polygon,
    raster, no_geom}, CRS string (EPSG:#### or proj string), n_features,
    extent as ``[xmin, ymin, xmax, ymax]``, and the list of fields with their
    types and unique-value counts.

    Chains into: ``qgis_load_layer`` (if you need to render),
    ``qgis_render_choropleth`` (pass ``zones_path=path``),
    ``qgis_render_trajectory`` (pass ``input_path=path``).
    """
    from qgis_mcp_workflows.executors import get_executor

    abs_path = user_abs(path)
    executor = get_executor()
    layer_id, info, is_raster = _load_and_get_info(executor, abs_path)
    try:
        return LayerInfo(**_layer_info_kwargs(abs_path, info, is_raster))
    finally:
        try:
            executor.dispatch("remove_layer", {"layer_id": layer_id})
        except Exception:
            logger.warning("transient cleanup failed for %s", layer_id, exc_info=True)


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=False, destructiveHint=False, openWorldHint=True
    )
)
def qgis_load_layer(
    path: Annotated[str, Field(description="Absolute path to a vector or raster file.")],
    name: Annotated[str | None, Field(description="Display name for the layer in the project. Defaults to the file's stem.")] = None,
    crs: Annotated[str | None, Field(description='Override CRS, e.g. "EPSG:4326". Use when the file is missing a .prj sidecar.')] = None,
) -> LoadedLayer:
    """Add a layer to the active project and return its metadata + layer_id.

    When to use: when downstream tools need to operate on a registered layer
    (styling, rendering with multiple layers, batch operations). For one-shot
    figure renders on a single file, ``qgis_render_choropleth`` and friends
    accept a path directly and don't require this step.

    Returns: ``LoadedLayer`` — same fields as ``LayerInfo`` plus ``layer_id``
    used by ``qgis_style_*`` and ``qgis_render_map``.

    Chains into: ``qgis_style_categorized``, ``qgis_style_graduated``,
    ``qgis_render_map``.
    """
    from qgis_mcp_workflows.errors import CrsMismatchError, ExecutorError
    from qgis_mcp_workflows.executors import get_executor

    abs_path = user_abs(path)
    executor = get_executor()
    layer_id, info, is_raster = _load_and_get_info(executor, abs_path, name=name)
    kwargs = _layer_info_kwargs(abs_path, info, is_raster)

    if crs is not None:
        try:
            crs_result = executor.dispatch("set_layer_crs", {"layer_id": layer_id, "crs": crs})
        except ExecutorError as err:
            try:
                executor.dispatch("remove_layer", {"layer_id": layer_id})
            except Exception:
                logger.warning("post-error cleanup failed for %s", layer_id, exc_info=True)
            raise CrsMismatchError(crs, err.message) from err
        kwargs["crs"] = crs_result.get("crs", crs)

    return LoadedLayer(layer_id=layer_id, **kwargs)


class SpatialJoinResult(BaseModel):
    output_path: str
    n_target: int
    n_join: int
    n_matched: int
    n_unmatched: int
    n_output_features: int
    predicate: str
    method: str
    joined_fields: list[str]


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_spatial_join(
    target_path: Annotated[str, Field(description="Features that keep their geometry (points, lines, or polygons).")],
    join_path: Annotated[str, Field(description="Layer whose attributes are copied onto matching target features.")],
    output_path: Annotated[str, Field(description="Absolute output path. .gpkg / .geojson / .shp.")],
    predicate: Annotated[
        Literal["intersects", "contains", "within", "touches", "overlaps", "crosses", "equals"],
        Field(description="Spatial predicate. Default intersects (point-in-polygon, overlapping polygons)."),
    ] = "intersects",
    method: Annotated[
        Literal["one_to_one", "one_to_many"],
        Field(description="one_to_one keeps the first match per target; one_to_many duplicates the target once per match."),
    ] = "one_to_one",
    join_fields: Annotated[
        list[str] | None,
        Field(description="Join-layer fields to copy. Default: all. Colliding names get a _j suffix."),
    ] = None,
    prefix: Annotated[str, Field(description="Optional prefix for copied field names.")] = "",
    keep_unmatched: Annotated[bool, Field(description="Keep target features with no match (join fields NULL).")] = True,
) -> SpatialJoinResult:
    """Join attributes by location and write a new layer.

    When to use: copy a zone id onto points, or copy attributes between
    overlapping layers. ``one_to_one`` keeps the first match. To count or sum
    every point or line onto polygons, use ``qgis_aggregate_to_zones``. Atomic
    (no leftover project layers). Does **not** use the Processing toolbox —
    ``QgsSpatialIndex`` + geometry predicates.

    Returns: ``SpatialJoinResult`` with match counts and the written path.

    Chains into: ``qgis_render_choropleth``, ``qgis_style_categorized``,
    ``qgis_layer_inspect`` on ``output_path``.
    """
    from qgis_mcp_workflows.errors import (
        ExecutorError,
        FieldNotFoundError,
        LayerNotFoundError,
        SpatialJoinEmptyError,
    )
    from qgis_mcp_workflows.executors import get_executor

    abs_target = user_abs(target_path)
    abs_join = user_abs(join_path)
    abs_out = user_abs(output_path)
    params: dict = {
        "target_path": abs_target,
        "join_path": abs_join,
        "output_path": abs_out,
        "predicate": predicate,
        "method": method,
        "prefix": prefix,
        "keep_unmatched": keep_unmatched,
    }
    if join_fields is not None:
        params["join_fields"] = list(join_fields)
    try:
        result = get_executor().dispatch("spatial_join", params, timeout=300)
    except ExecutorError as err:
        if "SPATIAL_JOIN_EMPTY" in err.message:
            raise SpatialJoinEmptyError(err.message) from err
        if "LAYER_NOT_FOUND" in err.message:
            path = abs_target if abs_target in err.message else abs_join
            raise LayerNotFoundError(path) from err
        if "FIELD_NOT_FOUND" in err.message:
            raise FieldNotFoundError(join_fields[0] if join_fields else "?", []) from err
        raise
    return SpatialJoinResult(
        output_path=user_abs(result["output_path"]),
        n_target=int(result.get("n_target") or 0),
        n_join=int(result.get("n_join") or 0),
        n_matched=int(result.get("n_matched") or 0),
        n_unmatched=int(result.get("n_unmatched") or 0),
        n_output_features=int(result.get("n_output_features") or 0),
        predicate=result.get("predicate", predicate),
        method=result.get("method", method),
        joined_fields=list(result.get("joined_fields") or []),
    )


class AggregateToZonesResult(BaseModel):
    output_path: str
    n_target: int
    n_join: int
    n_with_value: int
    field_name: str
    statistic: str


_AGGREGATE_OUTPUTS = (".gpkg", ".geojson", ".json")


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_aggregate_to_zones(
    target_path: Annotated[str, Field(description="Polygon layer that keeps its geometry (wards, mesh cells).")],
    join_path: Annotated[str, Field(description="Points or lines to count or sum onto each polygon.")],
    output_path: Annotated[str, Field(description="Absolute output path ending in .gpkg, .geojson, or .json.")],
    statistic: Annotated[
        Literal["count", "sum", "mean"],
        Field(description="count needs no value_field. sum and mean require value_field on the join layer."),
    ] = "count",
    value_field: Annotated[
        str | None,
        Field(description="Numeric field on the join layer. Required for sum and mean. Ignored for count."),
    ] = None,
    field_name: Annotated[
        str | None,
        Field(description="Name of the new field. Default count, sum, or mean. A name already on the polygons gets _2, _3, …"),
    ] = None,
) -> AggregateToZonesResult:
    """Count, sum, or mean points or lines onto polygons.

    When to use: pickups per ward, trip totals per mesh cell. ``qgis_spatial_join``
    copies the first match; this counts every feature that intersects a polygon.
    A line that crosses several polygons counts once in each. One feature is one
    count; a line is not measured by length. Metres of line inside each polygon
    are ``qgis_length_in_zones``. The predicate is intersects.
    The open project is unchanged. Full mode only.

    Returns: ``AggregateToZonesResult`` with ``n_target``, ``n_join``,
    ``n_with_value``, and the ``field_name`` written.

    Chains into: ``qgis_render_choropleth(zones_path=output_path, value_field=<field_name>)``.
    """
    from qgis_mcp_workflows.errors import (
        AggregateEmptyError,
        ExecutorError,
        FieldNotFoundError,
        LayerNotFoundError,
    )
    from qgis_mcp_workflows.executors import get_executor

    stat = (statistic or "").strip().lower()
    if stat not in ("count", "sum", "mean"):
        raise InvalidArgumentError(
            f"statistic {statistic!r} must be count, sum, or mean.",
            next_step="pass statistic='count', 'sum', or 'mean', then retry qgis_aggregate_to_zones",
        )
    column = (value_field or "").strip()
    if stat in ("sum", "mean") and not column:
        raise InvalidArgumentError(
            f"statistic {stat!r} requires value_field on the join layer.",
            next_step="pass value_field, the numeric field to aggregate, then retry qgis_aggregate_to_zones",
        )
    abs_target = user_abs(target_path)
    abs_join = user_abs(join_path)
    abs_out = user_abs(output_path)
    if os.path.splitext(abs_out)[1].lower() not in _AGGREGATE_OUTPUTS:
        raise InvalidArgumentError(
            f"output_path {output_path!r} must end in .gpkg or .geojson.",
            next_step="pass a .gpkg or .geojson output_path, then retry qgis_aggregate_to_zones",
        )
    params: dict = {
        "target_path": abs_target,
        "join_path": abs_join,
        "output_path": abs_out,
        "statistic": stat,
    }
    if stat != "count" and column:
        params["value_field"] = column
    written_name = (field_name or "").strip()
    if written_name:
        params["field_name"] = written_name
    try:
        result = get_executor().dispatch("aggregate_to_zones", params, timeout=300)
    except ExecutorError as err:
        message = err.message
        if "AGGREGATE_EMPTY" in message:
            raise AggregateEmptyError(message) from err
        if "AGGREGATE_GEOMETRY" in message:
            raise InvalidArgumentError(
                message,
                next_step="pass a polygon target_path and a point or line join_path, then retry qgis_aggregate_to_zones",
            ) from err
        if "LAYER_NOT_FOUND" in message:
            path = abs_target if abs_target in message else abs_join
            raise LayerNotFoundError(path) from err
        if "FIELD_NOT_FOUND" in message:
            raise FieldNotFoundError(column or "?", []) from err
        raise
    return AggregateToZonesResult(
        output_path=user_abs(result["output_path"]),
        n_target=int(result.get("n_target") or 0),
        n_join=int(result.get("n_join") or 0),
        n_with_value=int(result.get("n_with_value") or 0),
        field_name=str(result.get("field_name") or ""),
        statistic=str(result.get("statistic") or stat),
    )


_GEOMETRY_OUTPUTS = (".gpkg", ".geojson", ".json")


def _geometry_output(tool: str, output_path: str) -> str:
    abs_out = user_abs(output_path)
    if os.path.splitext(abs_out)[1].lower() not in _GEOMETRY_OUTPUTS:
        raise InvalidArgumentError(
            f"output_path {output_path!r} must end in .gpkg or .geojson.",
            next_step=f"pass a .gpkg or .geojson output_path, then retry {tool}",
        )
    return abs_out


def _positive_metres(distance_m: float) -> float:
    if isinstance(distance_m, bool) or not isinstance(distance_m, (int, float)):
        bad = True
        value = 0.0
    else:
        bad = False
        value = float(distance_m)
    if bad or not math.isfinite(value) or value <= 0.0:
        raise InvalidArgumentError(
            f"distance_m {distance_m!r} must be metres greater than 0.",
            next_step="pass distance_m as a positive number of metres, then retry qgis_buffer",
        )
    return value


def _layer_named_in(message: str, *paths: str) -> str:
    for path in paths:
        if path and path in message:
            return path
    return paths[0]


def _plugin_name_list(text: str) -> list[str]:
    """Names from a plugin ``Available: ['a', 'b']`` fragment."""
    body = text.strip()
    if body.startswith("["):
        end = body.find("]")
        if end >= 0:
            body = body[1:end]
    names: list[str] = []
    for part in body.split(","):
        name = part.strip().strip("'\"")
        if name:
            names.append(name)
    return names


def _plugin_field_not_found(message: str, fallback: str):
    """The plugin names the missing field and the fields that do exist."""
    from qgis_mcp_workflows.errors import FieldNotFoundError

    field = fallback
    available: list[str] = []
    _head, sep, tail = message.partition("FIELD_NOT_FOUND:")
    if sep:
        before, marker, after = tail.partition("Available:")
        raw = before.strip()
        if raw.endswith("."):
            raw = raw[:-1].rstrip()
        if raw:
            field = raw
        if marker:
            available = _plugin_name_list(after)
    return FieldNotFoundError(field, available)


def _plugin_too_old(err, tool: str, version: str = "1.29.0"):
    """Re-raise when the running plugin has no handler for this command."""
    from qgis_mcp_workflows.errors import ExecutorError

    if "Unknown command type" not in err.message:
        return
    raise ExecutorError(
        err.command,
        f"the QGIS plugin is older than this server ({tool} arrived in {version}). "
        "Next: restart QGIS so it loads the plugin from this checkout "
        "(python install.py links it), or restart the MCP server on headless, then retry",
    ) from err


def _require_field(value: str, argument: str, tool: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InvalidArgumentError(
            f"{argument} must be a field name.",
            next_step=f"pass {argument}, then retry {tool}",
        )
    return value.strip()


def _require_field_list(values: list[str] | None, tool: str) -> list[str] | None:
    if values is None:
        return None
    if isinstance(values, str) or not isinstance(values, (list, tuple)) or len(values) == 0:
        raise InvalidArgumentError(
            "join_fields must be a non-empty list of field names, or omitted to copy every field.",
            next_step=f"pass join_fields as a list of names, or omit it, then retry {tool}",
        )
    out: list[str] = []
    for item in values:
        if not isinstance(item, str) or not item.strip():
            raise InvalidArgumentError(
                f"join_fields entries must be field names, got {item!r}.",
                next_step=f"pass join_fields as a list of names, then retry {tool}",
            )
        out.append(item.strip())
    return out


def _optional_float(value):
    if value is None or isinstance(value, bool):
        return None
    return float(value)


class BufferResult(BaseModel):
    output_path: str
    n_input: int
    n_output: int
    distance_m: float
    measure_crs: str
    source_crs: str


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_buffer(
    path: Annotated[str, Field(description="Point, line, or polygon layer to buffer.")],
    output_path: Annotated[str, Field(description="Absolute output path ending in .gpkg, .geojson, or .json.")],
    distance_m: Annotated[float, Field(description="Buffer distance in metres. Must be finite and greater than 0.")],
) -> BufferResult:
    """Write a buffer polygon around every feature.

    When to use: a walk-shed around stops, or a corridor around a line, as a
    file ``qgis_spatial_join`` or ``qgis_render_choropleth`` can use.
    ``distance_m`` is metres. A geographic layer is measured in a UTM zone
    (EPSG:3995 or EPSG:3031 near the poles) and the file is written in the
    source CRS. ``measure_crs`` names the CRS the distance was applied in.
    The open project is unchanged. Full mode only. No Processing.

    Returns: ``BufferResult`` with ``n_output``, ``measure_crs`` and ``source_crs``.

    Chains into: ``qgis_spatial_join``, ``qgis_aggregate_to_zones``,
    ``qgis_render_choropleth``.
    """
    from qgis_mcp_workflows.errors import (
        BufferCrsError,
        BufferEmptyError,
        ExecutorError,
        LayerNotFoundError,
    )
    from qgis_mcp_workflows.executors import get_executor

    metres = _positive_metres(distance_m)
    abs_path = user_abs(path)
    abs_out = _geometry_output("qgis_buffer", output_path)
    params = {"path": abs_path, "output_path": abs_out, "distance_m": metres}
    try:
        result = get_executor().dispatch("buffer", params, timeout=300)
    except ExecutorError as err:
        message = err.message
        if "BUFFER_CRS" in message:
            raise BufferCrsError(message) from err
        if "BUFFER_EMPTY" in message:
            raise BufferEmptyError(message) from err
        if "BUFFER_GEOMETRY" in message:
            raise InvalidArgumentError(
                message,
                next_step="pass a point, line, or polygon path, then retry qgis_buffer",
            ) from err
        if "LAYER_NOT_FOUND" in message:
            raise LayerNotFoundError(_layer_named_in(message, abs_path)) from err
        raise
    return BufferResult(
        output_path=user_abs(result["output_path"]),
        n_input=int(result.get("n_input") or 0),
        n_output=int(result.get("n_output") or 0),
        distance_m=float(result.get("distance_m") or metres),
        measure_crs=str(result.get("measure_crs") or ""),
        source_crs=str(result.get("source_crs") or ""),
    )


class DissolveResult(BaseModel):
    output_path: str
    n_input: int
    n_output: int
    field: str | None = None


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_dissolve(
    path: Annotated[str, Field(description="Point, line, or polygon layer to dissolve.")],
    output_path: Annotated[str, Field(description="Absolute output path ending in .gpkg, .geojson, or .json.")],
    field: Annotated[
        str | None,
        Field(description="One feature per value of this field. Omit to dissolve the layer into one feature."),
    ] = None,
) -> DissolveResult:
    """Write one feature, or one feature per field value.

    When to use: prefectures dissolved from municipalities, or one study-area
    polygon from many parts. The geometry may be multipart. Attributes come
    from the first feature in each group. The open project is unchanged.
    Full mode only. No Processing.

    Returns: ``DissolveResult`` with ``n_output`` and the ``field`` used, or
    null when the whole layer became one feature.

    Chains into: ``qgis_render_choropleth``, ``qgis_spatial_join``.
    """
    from qgis_mcp_workflows.errors import (
        DissolveEmptyError,
        ExecutorError,
        FieldNotFoundError,
        LayerNotFoundError,
    )
    from qgis_mcp_workflows.executors import get_executor

    abs_path = user_abs(path)
    abs_out = _geometry_output("qgis_dissolve", output_path)
    column = (field or "").strip()
    params: dict = {"path": abs_path, "output_path": abs_out}
    if column:
        params["field"] = column
    try:
        result = get_executor().dispatch("dissolve", params, timeout=300)
    except ExecutorError as err:
        message = err.message
        if "DISSOLVE_EMPTY" in message:
            raise DissolveEmptyError(message) from err
        if "FIELD_NOT_FOUND" in message:
            raise FieldNotFoundError(column or "?", []) from err
        if "LAYER_NOT_FOUND" in message:
            raise LayerNotFoundError(_layer_named_in(message, abs_path)) from err
        raise
    written = result.get("field")
    return DissolveResult(
        output_path=user_abs(result["output_path"]),
        n_input=int(result.get("n_input") or 0),
        n_output=int(result.get("n_output") or 0),
        field=None if written in (None, "") else str(written),
    )


class ClipResult(BaseModel):
    output_path: str
    n_input: int
    n_overlay: int
    n_output: int


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_clip(
    path: Annotated[str, Field(description="Points, lines, or polygons to cut.")],
    overlay_path: Annotated[str, Field(description="Polygon study area. Features outside it are dropped.")],
    output_path: Annotated[str, Field(description="Absolute output path ending in .gpkg, .geojson, or .json.")],
) -> ClipResult:
    """Cut a layer to a polygon study area and write the result.

    When to use: mesh cells or trajectories inside the 23 wards. Overlay
    polygons are unioned into one mask and transformed into the input CRS.
    Each input feature that meets the mask is written once, with its attributes.
    The open project is unchanged. Full mode only. No Processing.

    Returns: ``ClipResult`` with ``n_input``, ``n_overlay`` and ``n_output``.

    Chains into: ``qgis_render_choropleth``, ``qgis_aggregate_to_zones``.
    """
    from qgis_mcp_workflows.errors import ClipEmptyError, ExecutorError, LayerNotFoundError
    from qgis_mcp_workflows.executors import get_executor

    abs_path = user_abs(path)
    abs_overlay = user_abs(overlay_path)
    abs_out = _geometry_output("qgis_clip", output_path)
    params = {"path": abs_path, "overlay_path": abs_overlay, "output_path": abs_out}
    try:
        result = get_executor().dispatch("clip", params, timeout=300)
    except ExecutorError as err:
        message = err.message
        if "CLIP_EMPTY" in message:
            raise ClipEmptyError(message) from err
        if "CLIP_GEOMETRY" in message:
            raise InvalidArgumentError(
                message,
                next_step="pass a point, line, or polygon path and a polygon overlay_path, then retry qgis_clip",
            ) from err
        if "LAYER_NOT_FOUND" in message:
            raise LayerNotFoundError(_layer_named_in(message, abs_path, abs_overlay)) from err
        raise
    return ClipResult(
        output_path=user_abs(result["output_path"]),
        n_input=int(result.get("n_input") or 0),
        n_overlay=int(result.get("n_overlay") or 0),
        n_output=int(result.get("n_output") or 0),
    )


class VoronoiResult(BaseModel):
    output_path: str
    n_input: int
    n_output: int


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_voronoi(
    path: Annotated[str, Field(description="Point layer. At least 3 points with geometry.")],
    output_path: Annotated[str, Field(description="Absolute output path ending in .gpkg, .geojson, or .json.")],
) -> VoronoiResult:
    """Write Voronoi polygons for a point layer.

    When to use: catchment cells that ``qgis_spatial_join`` or a choropleth
    can use. The diagram is ``QgsGeometry.voronoiDiagram`` with no extent, the
    same call ``qgis_render_catchment`` uses. That tool stays a PNG. Each cell
    keeps the attributes of the point that falls in it. The output CRS is the
    source CRS. The open project is unchanged. Full mode only. No Processing.

    Returns: ``VoronoiResult`` with ``n_input`` and ``n_output``. Coincident
    points share one cell, so ``n_output`` can be lower.

    Chains into: ``qgis_spatial_join``, ``qgis_aggregate_to_zones``,
    ``qgis_render_choropleth``.
    """
    from qgis_mcp_workflows.errors import ExecutorError, LayerNotFoundError, VoronoiError
    from qgis_mcp_workflows.executors import get_executor

    abs_path = user_abs(path)
    abs_out = _geometry_output("qgis_voronoi", output_path)
    params = {"path": abs_path, "output_path": abs_out}
    try:
        result = get_executor().dispatch("voronoi", params, timeout=300)
    except ExecutorError as err:
        message = err.message
        if "VORONOI_POINTS" in message or "VORONOI_EMPTY" in message:
            raise VoronoiError(message) from err
        if "VORONOI_GEOMETRY" in message:
            raise InvalidArgumentError(
                message,
                next_step="pass a point path with at least 3 features, then retry qgis_voronoi",
            ) from err
        if "LAYER_NOT_FOUND" in message:
            raise LayerNotFoundError(_layer_named_in(message, abs_path)) from err
        raise
    return VoronoiResult(
        output_path=user_abs(result["output_path"]),
        n_input=int(result.get("n_input") or 0),
        n_output=int(result.get("n_output") or 0),
    )


class GridResult(BaseModel):
    output_path: str
    n_output: int
    n_rows: int
    n_cols: int
    cell_m: float
    crs: str
    extent: list[float]
    grid_extent: list[float]
    id_field: str


class MeshCellsResult(BaseModel):
    output_path: str
    n_output: int
    level: Annotated[int, Field(description="3 (1 km cells, 8-digit codes) or 4 (500 m cells, 9-digit codes).")]
    cell_size_deg: Annotated[list[float], Field(description="[dlon, dlat] of one cell, in degrees.")]
    extent: Annotated[list[float], Field(description="[lon_min, lat_min, lon_max, lat_max] of the cells written.")]
    crs: str
    id_field: Annotated[str, Field(description="Field holding each code as text; join on it with the same CSV.")]
    n_blank: Annotated[int, Field(description="Blank cells in the code column, skipped.")]
    n_duplicate: Annotated[int, Field(description="Codes listed more than once, written once.")]


def _refuse_l3_mesh_asset(abs_out: str, tool: str) -> None:
    """``assets/zones_mesh_l3.gpkg`` is the JIS L3 mesh from scripts/build_gufm_zones.py; no tool overwrites it."""
    from qgis_mcp_workflows.helpers import bundled_asset

    mesh = bundled_asset("assets", "zones_mesh_l3.gpkg")
    if mesh and os.path.normcase(os.path.realpath(abs_out)) == os.path.normcase(os.path.realpath(mesh)):
        raise InvalidArgumentError(
            "output_path is assets/zones_mesh_l3.gpkg. That file is the JIS L3 mesh "
            "from scripts/build_gufm_zones.py.",
            next_step=f"pass a different output_path, then retry {tool}",
        )


class FieldSummaryResult(BaseModel):
    path: str
    field: str
    kind: str
    geometry_type: str
    crs: str
    n_features: int
    n_null: int
    count: int
    minimum: float | None = None
    maximum: float | None = None
    sum: float | None = None
    mean: float | None = None
    stdev: float | None = None
    distinct_count: int | None = None
    distinct_values: list[str] | None = None
    distinct_capped: bool = False


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=True, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_field_summary(
    path: Annotated[str, Field(description="Vector layer or CSV to summarize. The open project is not changed.")],
    field: Annotated[str, Field(description="Field to summarize. A numeric field returns min, max, sum, mean and stdev.")],
) -> FieldSummaryResult:
    """Summarize one field on a file.

    When to use: choose choropleth breaks, or check a join key, without loading
    the layer into the project. Upstream ``get_field_statistics`` needs a layer
    id already in QGIS. This reads the file. A numeric field (or a text field
    whose values are all numbers) returns ``kind="numeric"`` with population
    ``stdev``. Blank text counts as null. Any other text returns ``kind="text"`` with up to 50 distinct
    values. ``distinct_capped`` means the distinct count stopped at 10,000.
    A text field with more than 200,000 features is refused. When the file
    does not report a feature count, the scan counts and stops at that cap.
    Full mode only.

    Returns: ``FieldSummaryResult``.

    Chains into: ``qgis_style_graduated``, ``qgis_attribute_join``.
    """
    from qgis_mcp_workflows.errors import ExecutorError, LayerNotFoundError
    from qgis_mcp_workflows.executors import get_executor

    column = _require_field(field, "field", "qgis_field_summary")
    abs_path = user_abs(path)
    try:
        result = get_executor().dispatch(
            "field_summary", {"path": abs_path, "field": column}, timeout=300
        )
    except ExecutorError as err:
        _plugin_too_old(err, "qgis_field_summary")
        if "FIELD_NOT_FOUND" in err.message:
            raise _plugin_field_not_found(err.message, column) from err
        if "LAYER_NOT_FOUND" in err.message:
            raise LayerNotFoundError(abs_path) from err
        if "FIELD_SUMMARY_TOO_MANY" in err.message:
            raise InvalidArgumentError(
                err.message,
                next_step="filter the layer with qgis_expression, then retry qgis_field_summary",
            ) from err
        raise
    distinct = result.get("distinct_values")
    return FieldSummaryResult(
        path=abs_path,
        field=str(result.get("field") or column),
        kind=str(result.get("kind") or ""),
        geometry_type=str(result.get("geometry_type") or ""),
        crs=str(result.get("crs") or ""),
        n_features=int(result.get("n_features") or 0),
        n_null=int(result.get("n_null") or 0),
        count=int(result.get("count") or 0),
        minimum=_optional_float(result.get("minimum")),
        maximum=_optional_float(result.get("maximum")),
        sum=_optional_float(result.get("sum")),
        mean=_optional_float(result.get("mean")),
        stdev=_optional_float(result.get("stdev")),
        distinct_count=None if result.get("distinct_count") is None else int(result["distinct_count"]),
        distinct_values=None if distinct is None else [str(item) for item in distinct],
        distinct_capped=bool(result.get("distinct_capped") or False),
    )


class AttributeJoinResult(BaseModel):
    output_path: str
    n_target: int
    n_join: int
    n_matched: int
    n_unmatched: int
    n_output: int
    n_duplicate_keys: int
    joined_fields: list[str]
    target_field: str
    join_field: str


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_attribute_join(
    target_path: Annotated[str, Field(description="Points, lines, or polygons that keep their geometry.")],
    join_path: Annotated[str, Field(description="CSV or vector table whose attributes are copied by key.")],
    output_path: Annotated[str, Field(description="Absolute output path ending in .gpkg, .geojson, or .json.")],
    target_field: Annotated[str, Field(description="Key field on the target layer.")],
    join_field: Annotated[str, Field(description="Key field on the table. 13101 matches 13101.0 and '13101'. A leading zero stays, so 013101 is not 13101.")],
    join_fields: Annotated[
        list[str] | None,
        Field(description="Table fields to copy. Omit to copy every field. A name already on the target gets a _j suffix."),
    ] = None,
    prefix: Annotated[str, Field(description="Prefix for copied field names.")] = "",
    keep_unmatched: Annotated[bool, Field(description="Keep target features with no key match. Their new fields are null.")] = True,
) -> AttributeJoinResult:
    """Join a table onto a layer by a shared key and write a file.

    When to use: attach a CSV of ward counts to polygons and keep the file,
    instead of joining only inside a choropleth render. Upstream
    ``add_table_join`` joins inside the open project and writes nothing.
    The first table row for a key wins; later copies are ``n_duplicate_keys``.
    The open project is unchanged. Full mode only. No Processing.

    Returns: ``AttributeJoinResult`` with match counts and ``joined_fields``.

    Chains into: ``qgis_render_choropleth``, ``qgis_expression``.
    """
    from qgis_mcp_workflows.errors import (
        AttributeJoinEmptyError,
        ExecutorError,
        LayerNotFoundError,
    )
    from qgis_mcp_workflows.executors import get_executor

    target_key = _require_field(target_field, "target_field", "qgis_attribute_join")
    table_key = _require_field(join_field, "join_field", "qgis_attribute_join")
    if not isinstance(prefix, str):
        raise InvalidArgumentError(
            "prefix must be a string.",
            next_step="pass prefix as text, or omit it, then retry qgis_attribute_join",
        )
    if not isinstance(keep_unmatched, bool):
        raise InvalidArgumentError(
            "keep_unmatched must be true or false.",
            next_step="pass keep_unmatched as a boolean, then retry qgis_attribute_join",
        )
    columns = _require_field_list(join_fields, "qgis_attribute_join")
    abs_target = user_abs(target_path)
    abs_join = user_abs(join_path)
    abs_out = _geometry_output("qgis_attribute_join", output_path)
    params: dict = {
        "target_path": abs_target,
        "join_path": abs_join,
        "output_path": abs_out,
        "target_field": target_key,
        "join_field": table_key,
        "prefix": prefix,
        "keep_unmatched": keep_unmatched,
    }
    if columns is not None:
        params["join_fields"] = columns
    try:
        result = get_executor().dispatch("attribute_join", params, timeout=300)
    except ExecutorError as err:
        _plugin_too_old(err, "qgis_attribute_join")
        if "ATTR_JOIN_EMPTY" in err.message:
            raise AttributeJoinEmptyError(err.message) from err
        if "ATTR_JOIN_GEOMETRY" in err.message:
            raise InvalidArgumentError(
                err.message,
                next_step="pass a point, line, or polygon target_path, then retry qgis_attribute_join",
            ) from err
        if "FIELD_NOT_FOUND" in err.message:
            raise _plugin_field_not_found(err.message, target_key) from err
        if "LAYER_NOT_FOUND" in err.message:
            raise LayerNotFoundError(_layer_named_in(err.message, abs_target, abs_join)) from err
        raise
    return AttributeJoinResult(
        output_path=user_abs(result["output_path"]),
        n_target=int(result.get("n_target") or 0),
        n_join=int(result.get("n_join") or 0),
        n_matched=int(result.get("n_matched") or 0),
        n_unmatched=int(result.get("n_unmatched") or 0),
        n_output=int(result.get("n_output") or 0),
        n_duplicate_keys=int(result.get("n_duplicate_keys") or 0),
        joined_fields=list(result.get("joined_fields") or []),
        target_field=str(result.get("target_field") or target_key),
        join_field=str(result.get("join_field") or table_key),
    )


class SampleRasterResult(BaseModel):
    output_path: str
    n_input: int
    n_with_value: int
    n_nodata: int
    field_name: str
    band: int
    points_crs: str
    raster_crs: str


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_sample_raster(
    points_path: Annotated[str, Field(description="Point layer. A multipart point uses its first vertex.")],
    raster_path: Annotated[str, Field(description="Raster sampled at each point. Band 1 is the default.")],
    output_path: Annotated[str, Field(description="Absolute output path ending in .gpkg, .geojson, or .json.")],
    band: Annotated[int, Field(description="Raster band, starting at 1.")] = 1,
    field_name: Annotated[str, Field(description="New field for the sampled value. A collision gets _2.")] = "raster_value",
) -> SampleRasterResult:
    """Write each point with the raster value under it.

    When to use: attach a JAXA land-cover class, or a DEM height, to stops.
    Upstream ``sample_raster_values`` returns values for a layer already in
    the project. This writes a point file and leaves the project unchanged.
    Points are transformed into the raster CRS for the sample and written
    back in their own CRS. Nodata and points outside the raster are null and
    counted in ``n_nodata``. A value read past the raster edge is not kept.
    If every point is null, the call fails and names
    both CRS. Full mode only. No Processing.

    Returns: ``SampleRasterResult`` with ``n_with_value`` and ``field_name``.

    Chains into: ``qgis_style_categorized``, ``qgis_aggregate_to_zones``.
    """
    from qgis_mcp_workflows.errors import (
        ExecutorError,
        LayerNotFoundError,
        SampleRasterEmptyError,
    )
    from qgis_mcp_workflows.executors import get_executor

    if isinstance(band, bool) or not isinstance(band, int) or band < 1:
        raise InvalidArgumentError(
            f"band {band!r} must be an integer starting at 1.",
            next_step="pass band as 1 or higher, then retry qgis_sample_raster",
        )
    column = _require_field(field_name, "field_name", "qgis_sample_raster")
    abs_points = user_abs(points_path)
    abs_raster = user_abs(raster_path)
    abs_out = _geometry_output("qgis_sample_raster", output_path)
    params = {
        "points_path": abs_points,
        "raster_path": abs_raster,
        "output_path": abs_out,
        "band": band,
        "field_name": column,
    }
    try:
        result = get_executor().dispatch("sample_raster", params, timeout=300)
    except ExecutorError as err:
        _plugin_too_old(err, "qgis_sample_raster")
        if "SAMPLE_EMPTY" in err.message:
            raise SampleRasterEmptyError(err.message) from err
        if "SAMPLE_GEOMETRY" in err.message or "SAMPLE_BAND" in err.message or "SAMPLE_TOO_MANY" in err.message:
            raise InvalidArgumentError(
                err.message,
                next_step="call qgis_layer_inspect on the points and the raster, then retry qgis_sample_raster",
            ) from err
        if "LAYER_NOT_FOUND" in err.message:
            raise LayerNotFoundError(_layer_named_in(err.message, abs_points, abs_raster)) from err
        raise
    return SampleRasterResult(
        output_path=user_abs(result["output_path"]),
        n_input=int(result.get("n_input") or 0),
        n_with_value=int(result.get("n_with_value") or 0),
        n_nodata=int(result.get("n_nodata") or 0),
        field_name=str(result.get("field_name") or column),
        band=int(result.get("band") or band),
        points_crs=str(result.get("points_crs") or ""),
        raster_crs=str(result.get("raster_crs") or ""),
    )


class NearestResult(BaseModel):
    output_path: str
    n_target: int
    n_join: int
    n_matched: int
    n_unmatched: int
    n_output: int
    distance_field: str
    measure_crs: str
    max_distance_m: float | None = None
    joined_fields: list[str]


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_nearest(
    target_path: Annotated[str, Field(description="Points, lines, or polygons that keep their geometry.")],
    join_path: Annotated[str, Field(description="Points, lines, or polygons to search. The nearest feature is copied.")],
    output_path: Annotated[str, Field(description="Absolute output path ending in .gpkg, .geojson, or .json.")],
    max_distance_m: Annotated[
        float | None,
        Field(description="Keep a match only when it is at most this many metres away. 0 keeps intersections. Omit for no limit."),
    ] = None,
    join_fields: Annotated[
        list[str] | None,
        Field(description="Join-layer fields to copy. Omit to copy every field."),
    ] = None,
    prefix: Annotated[str, Field(description="Prefix for copied field names.")] = "",
    keep_unmatched: Annotated[bool, Field(description="Keep targets with no match. Their new fields are null.")] = True,
    distance_field: Annotated[str, Field(description="Field that stores the distance in metres.")] = "distance_m",
) -> NearestResult:
    """Copy the nearest feature onto each target and record the distance in metres.

    When to use: the nearest station for each ward, or the nearest stop along
    a line. ``qgis_spatial_join`` tests intersects, contains, within, touches,
    overlaps, crosses, and equals. It does not measure a nearest feature.
    Distance is 0 when the geometries intersect. Lines and polygons use that
    geometry distance, not a centroid. A tie keeps the earliest join feature.
    A geographic target is measured in a UTM zone (EPSG:3995 or EPSG:3031 near
    the poles) and the file is written in the source CRS. More than 250,000
    pairs is refused. The open project is unchanged. Full mode only. No Processing.

    Returns: ``NearestResult`` with ``distance_field`` and ``measure_crs``.

    Chains into: ``qgis_render_choropleth``, ``qgis_expression``.
    """
    from qgis_mcp_workflows.errors import (
        ExecutorError,
        LayerNotFoundError,
        NearestCrsError,
        NearestEmptyError,
    )
    from qgis_mcp_workflows.executors import get_executor

    if not isinstance(prefix, str):
        raise InvalidArgumentError(
            "prefix must be a string.",
            next_step="pass prefix as text, or omit it, then retry qgis_nearest",
        )
    if not isinstance(keep_unmatched, bool):
        raise InvalidArgumentError(
            "keep_unmatched must be true or false.",
            next_step="pass keep_unmatched as a boolean, then retry qgis_nearest",
        )
    cap = None
    if max_distance_m is not None:
        if isinstance(max_distance_m, bool) or not isinstance(max_distance_m, (int, float)):
            bad = True
            metres = 0.0
        else:
            bad = False
            metres = float(max_distance_m)
        if bad or not math.isfinite(metres) or metres < 0.0:
            raise InvalidArgumentError(
                f"max_distance_m {max_distance_m!r} must be metres, zero or greater.",
                next_step="pass max_distance_m as a number of metres, or omit it, then retry qgis_nearest",
            )
        cap = metres
    dist_name = _require_field(distance_field, "distance_field", "qgis_nearest")
    columns = _require_field_list(join_fields, "qgis_nearest")
    abs_target = user_abs(target_path)
    abs_join = user_abs(join_path)
    abs_out = _geometry_output("qgis_nearest", output_path)
    params: dict = {
        "target_path": abs_target,
        "join_path": abs_join,
        "output_path": abs_out,
        "prefix": prefix,
        "keep_unmatched": keep_unmatched,
        "distance_field": dist_name,
    }
    if cap is not None:
        params["max_distance_m"] = cap
    if columns is not None:
        params["join_fields"] = columns
    try:
        result = get_executor().dispatch("nearest", params, timeout=300)
    except ExecutorError as err:
        _plugin_too_old(err, "qgis_nearest")
        if "NEAREST_EMPTY" in err.message:
            raise NearestEmptyError(err.message) from err
        if "NEAREST_CRS" in err.message:
            raise NearestCrsError(err.message) from err
        if "NEAREST_GEOMETRY" in err.message or "NEAREST_TOO_MANY" in err.message:
            raise InvalidArgumentError(
                err.message,
                next_step="call qgis_layer_inspect on both paths, then retry qgis_nearest",
            ) from err
        if "FIELD_NOT_FOUND" in err.message:
            raise _plugin_field_not_found(err.message, columns[0] if columns else "?") from err
        if "LAYER_NOT_FOUND" in err.message:
            raise LayerNotFoundError(_layer_named_in(err.message, abs_target, abs_join)) from err
        raise
    echoed = result.get("max_distance_m")
    return NearestResult(
        output_path=user_abs(result["output_path"]),
        n_target=int(result.get("n_target") or 0),
        n_join=int(result.get("n_join") or 0),
        n_matched=int(result.get("n_matched") or 0),
        n_unmatched=int(result.get("n_unmatched") or 0),
        n_output=int(result.get("n_output") or 0),
        distance_field=str(result.get("distance_field") or dist_name),
        measure_crs=str(result.get("measure_crs") or ""),
        max_distance_m=None if echoed is None else float(echoed),
        joined_fields=list(result.get("joined_fields") or []),
    )


class EraseResult(BaseModel):
    output_path: str
    n_input: int
    n_overlay: int
    n_output: int


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_erase(
    path: Annotated[str, Field(description="Points, lines, or polygons to cut.")],
    overlay_path: Annotated[str, Field(description="Polygon mask. The part of each feature inside it is removed.")],
    output_path: Annotated[str, Field(description="Absolute output path ending in .gpkg, .geojson, or .json.")],
) -> EraseResult:
    """Remove the part of each feature that falls inside a polygon mask.

    When to use: wards with a water body cut out, or stops that are not inside
    a station polygon. ``qgis_clip`` keeps the inside. This keeps the outside.
    A feature that misses the mask is written whole. Overlay polygons are
    unioned and transformed into the input CRS. A union or a transform that
    fails writes nothing. The output CRS is the input
    CRS. The open project is unchanged. Full mode only. No Processing.

    Returns: ``EraseResult`` with ``n_input``, ``n_overlay`` and ``n_output``.

    Chains into: ``qgis_render_map``, ``qgis_spatial_join``.
    """
    from qgis_mcp_workflows.errors import EraseEmptyError, ExecutorError, LayerNotFoundError
    from qgis_mcp_workflows.executors import get_executor

    abs_path = user_abs(path)
    abs_overlay = user_abs(overlay_path)
    abs_out = _geometry_output("qgis_erase", output_path)
    params = {"path": abs_path, "overlay_path": abs_overlay, "output_path": abs_out}
    try:
        result = get_executor().dispatch("erase", params, timeout=300)
    except ExecutorError as err:
        _plugin_too_old(err, "qgis_erase")
        if "ERASE_EMPTY" in err.message:
            raise EraseEmptyError(err.message) from err
        if "ERASE_GEOMETRY" in err.message:
            raise InvalidArgumentError(
                err.message,
                next_step="pass a point, line, or polygon path and a polygon overlay_path, then retry qgis_erase",
            ) from err
        if "ERASE_MASK" in err.message or "ERASE_CRS" in err.message:
            raise InvalidArgumentError(
                err.message,
                next_step=(
                    "call qgis_layer_inspect on both paths and compare crs and extent, "
                    "then retry qgis_erase"
                ),
            ) from err
        if "LAYER_NOT_FOUND" in err.message:
            raise LayerNotFoundError(_layer_named_in(err.message, abs_path, abs_overlay)) from err
        raise
    return EraseResult(
        output_path=user_abs(result["output_path"]),
        n_input=int(result.get("n_input") or 0),
        n_overlay=int(result.get("n_overlay") or 0),
        n_output=int(result.get("n_output") or 0),
    )


_ZONE_ASSETS = ("zones_mesh_l3.gpkg", "zones_tokyo23.gpkg")


def _refuse_committed_zones(abs_out: str, tool: str) -> None:
    """The committed ward and mesh files stay as scripts/build_gufm_zones.py wrote them."""
    from qgis_mcp_workflows.helpers import bundled_asset

    for name in _ZONE_ASSETS:
        asset = bundled_asset("assets", name)
        if not asset:
            continue
        if os.path.normcase(os.path.realpath(abs_out)) == os.path.normcase(os.path.realpath(asset)):
            raise InvalidArgumentError(
                f"output_path is assets/{name}. That file is a committed zone layer "
                "and this tool writes a new file.",
                next_step=f"pass a different output_path, then retry {tool}",
            )


def _csv_fieldnames(path: str, tool: str) -> list[str]:
    import csv

    try:
        with open(path, encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            return [name for name in (reader.fieldnames or []) if isinstance(name, str)]
    except UnicodeError as err:
        raise InvalidArgumentError(
            f"input_path {path!r} is not a UTF-8 CSV.",
            next_step=f"save the trajectory as UTF-8 CSV, then retry {tool}",
        ) from err


def _column_name(value: str, argument: str, tool: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InvalidArgumentError(
            f"{argument} must be a column name.",
            next_step=f"pass {argument}, then retry {tool}",
        )
    return value.strip()


def _optional_output_field(field_name, tool: str) -> str | None:
    if field_name is None:
        return None
    if not isinstance(field_name, str):
        raise InvalidArgumentError(
            f"field_name {field_name!r} must be a field name.",
            next_step=f"pass field_name as text, or omit it, then retry {tool}",
        )
    name = field_name.strip()
    return name or None


class TrajectoryLinesResult(BaseModel):
    output_path: str
    n_rows: int
    n_points: int
    n_lines: int
    n_skipped: int
    n_short: int
    n_mixed_mode: int
    crs: str
    sample_rate: float
    downsampled: bool


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_trajectory_lines(
    input_path: Annotated[str, Field(description="Trajectory CSV. Defaults match qgis_render_trajectory: lon, lat, datetime, trip_id.")],
    output_path: Annotated[str, Field(description="Absolute output path ending in .gpkg, .geojson, or .json. One line per trip_id, EPSG:4326.")],
    lon_col: Annotated[str, Field(description="Longitude column.")] = "lon",
    lat_col: Annotated[str, Field(description="Latitude column.")] = "lat",
    time_col: Annotated[str, Field(description="Datetime column. Points stay in file order; this value is stored as the line's start and end.")] = "datetime",
    id_col: Annotated[str, Field(description="Trip id column. One line per distinct value.")] = "trip_id",
    mode_col: Annotated[str | None, Field(description="Optional mode column. Written when every point of the trip shares it; otherwise null.")] = None,
    sample_rate: Annotated[float, Field(description="1 keeps every point. Below 1, keep every round(1/sample_rate) row, the same stride as qgis_render_trajectory. There is no downsample unless this is set below 1.")] = 1.0,
    max_points: Annotated[int, Field(description="Stop and refuse when more points would be kept. The rest of the file is not read. Default 2000000. This does not downsample.")] = 2_000_000,
) -> TrajectoryLinesResult:
    """Write one line per trip from a trajectory CSV.

    When to use: a ward clip, a mesh summary, or a layout that stacks tracks
    needs the geometry ``qgis_render_trajectory`` draws and discards. Defaults
    match that PNG tool (``lon``, ``lat``, ``datetime``, ``trip_id``, optional
    mode). Points stay in file order. A trip with fewer than two points is
    counted and not written. The CSV is streamed and refused past ``max_points``
    rather than loaded whole. ``sample_rate`` below 1 is the only downsample.
    The PNG tool is unchanged. The open project is unchanged. Full mode only.
    No Processing.

    Returns: ``TrajectoryLinesResult`` with ``n_lines``, ``n_points`` (valid
    points after the stride, including trips too short to write), ``n_short``,
    ``n_skipped``, and ``crs`` ``EPSG:4326``.

    Chains into: ``qgis_clip``, ``qgis_length_in_zones``, ``qgis_compose_layout``.
    """
    from qgis_mcp_workflows.errors import (
        ExecutorError,
        FieldNotFoundError,
        TrajectoryLinesEmptyError,
        TrajectoryLinesTooManyError,
    )
    from qgis_mcp_workflows.executors import get_executor
    from qgis_mcp_workflows.trajectory_lines import MAX_POINTS, check_max_points, check_sample_rate

    tool = "qgis_trajectory_lines"
    if not str(input_path).lower().endswith(".csv"):
        raise InvalidArgumentError(
            f"input_path {input_path!r} must be a trajectory CSV (.csv). "
            "qgis_render_trajectory still draws a PNG from CSV or GPX.",
            next_step="pass a .csv with lon, lat, datetime, and trip_id, then retry qgis_trajectory_lines",
        )
    abs_in = user_abs(input_path)
    abs_out = _geometry_output(tool, output_path)
    _refuse_committed_zones(abs_out, tool)
    rate = check_sample_rate(sample_rate)
    if rate is None:
        raise InvalidArgumentError(
            f"sample_rate {sample_rate!r} must be greater than 0 and at most 1. "
            "1 keeps every point.",
            next_step="pass sample_rate=1, or a fraction below 1, then retry qgis_trajectory_lines",
        )
    cap = check_max_points(max_points)
    if cap is None:
        raise InvalidArgumentError(
            f"max_points {max_points!r} must be an integer from 1 to {MAX_POINTS}. "
            "Past that cap the CSV is refused and the rest of the file is not read.",
            next_step=f"pass max_points as an integer up to {MAX_POINTS}, then retry qgis_trajectory_lines",
        )
    lon_name = _column_name(lon_col, "lon_col", tool)
    lat_name = _column_name(lat_col, "lat_col", tool)
    time_name = _column_name(time_col, "time_col", tool)
    id_name = _column_name(id_col, "id_col", tool)
    mode_name = None
    if mode_col is not None and str(mode_col).strip():
        mode_name = _column_name(mode_col, "mode_col", tool)
    _require_file("input_path", abs_in)
    columns = _csv_fieldnames(abs_in, tool)
    for required in (lon_name, lat_name, time_name, id_name):
        if required not in columns:
            raise FieldNotFoundError(required, columns)
    if mode_name is not None and mode_name not in columns:
        raise FieldNotFoundError(mode_name, columns)
    params: dict = {
        "input_path": abs_in,
        "output_path": abs_out,
        "lon_col": lon_name,
        "lat_col": lat_name,
        "time_col": time_name,
        "id_col": id_name,
        "sample_rate": rate,
        "max_points": cap,
    }
    if mode_name is not None:
        params["mode_col"] = mode_name
    try:
        result = get_executor().dispatch("trajectory_lines", params, timeout=300)
    except ExecutorError as err:
        _plugin_too_old(err, tool, version="1.30.0")
        message = err.message
        if "TRAJECTORY_LINES_CAP" in message:
            raise TrajectoryLinesTooManyError(message) from err
        if "TRAJECTORY_LINES_EMPTY" in message:
            raise TrajectoryLinesEmptyError(message) from err
        if "TRAJECTORY_LINES_ENCODING" in message:
            raise InvalidArgumentError(
                message,
                next_step="save the trajectory CSV as UTF-8, then retry qgis_trajectory_lines",
            ) from err
        if "TRAJECTORY_LINES_ARG" in message:
            raise InvalidArgumentError(
                message,
                next_step="pass sample_rate greater than 0 and at most 1, and max_points up to 2000000, then retry qgis_trajectory_lines",
            ) from err
        if "FIELD_NOT_FOUND" in message:
            raise _plugin_field_not_found(message, id_name) from err
        if "LAYER_NOT_FOUND" in message:
            from qgis_mcp_workflows.errors import LayerNotFoundError

            raise LayerNotFoundError(_layer_named_in(message, abs_in)) from err
        raise
    return TrajectoryLinesResult(
        output_path=user_abs(result["output_path"]),
        n_rows=int(result.get("n_rows") or 0),
        n_points=int(result.get("n_points") or 0),
        n_lines=int(result.get("n_lines") or 0),
        n_skipped=int(result.get("n_skipped") or 0),
        n_short=int(result.get("n_short") or 0),
        n_mixed_mode=int(result.get("n_mixed_mode") or 0),
        crs=str(result.get("crs") or "EPSG:4326"),
        sample_rate=float(result.get("sample_rate") or rate),
        downsampled=bool(result.get("downsampled", rate < 1.0)),
    )


class LengthInZonesResult(BaseModel):
    output_path: str
    n_zones: int
    n_lines: int
    n_with_length: int
    total_length_m: float
    field_name: str
    measure_crs: str
    source_crs: str


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_length_in_zones(
    zones_path: Annotated[str, Field(description="Polygon zones that keep their geometry and gain one length field.")],
    lines_path: Annotated[str, Field(description="Lines to measure. A line that crosses a boundary is split for the sum.")],
    output_path: Annotated[str, Field(description="Absolute output path ending in .gpkg, .geojson, or .json. Polygons stay in their own CRS.")],
    field_name: Annotated[str | None, Field(description="New field. Default length_m. A name already on the polygons gets _2, _3, …")] = None,
) -> LengthInZonesResult:
    """Write each polygon with the metres of line that fall inside it.

    When to use: vehicle-kilometres on a mesh, or rail kilometres in a ward,
    as a ``value_field`` for ``qgis_render_choropleth`` or ``qgis_compose_panels``.
    ``qgis_aggregate_to_zones`` counts a line once in every polygon it touches
    and does not measure length. This tool does not add a length mode there.
    A geographic line is measured in a projected CRS and the polygons are
    written in their own CRS, the same rule as ``qgis_buffer``. The open
    project is unchanged. Full mode only. No Processing.

    Returns: ``LengthInZonesResult`` with ``field_name``, ``total_length_m``
    (the sum of the field; a line in two overlapping zones is in both),
    ``measure_crs`` and ``source_crs``.

    Chains into: ``qgis_render_choropleth(zones_path=output_path, value_field=<field_name>)``.
    """
    from qgis_mcp_workflows.errors import (
        ExecutorError,
        LayerNotFoundError,
        LengthCrsError,
        LengthEmptyError,
    )
    from qgis_mcp_workflows.executors import get_executor

    tool = "qgis_length_in_zones"
    abs_zones = user_abs(zones_path)
    abs_lines = user_abs(lines_path)
    abs_out = _geometry_output(tool, output_path)
    _refuse_committed_zones(abs_out, tool)
    params: dict = {"zones_path": abs_zones, "lines_path": abs_lines, "output_path": abs_out}
    written_name = _optional_output_field(field_name, tool)
    if written_name:
        params["field_name"] = written_name
    try:
        result = get_executor().dispatch("length_in_zones", params, timeout=300)
    except ExecutorError as err:
        _plugin_too_old(err, tool, version="1.30.0")
        message = err.message
        if "LENGTH_CRS" in message:
            raise LengthCrsError(message) from err
        if "LENGTH_EMPTY" in message:
            raise LengthEmptyError(message) from err
        if "LENGTH_GEOMETRY" in message:
            raise InvalidArgumentError(
                message,
                next_step="pass polygon zones_path and line lines_path, then retry qgis_length_in_zones",
            ) from err
        if "LENGTH_TOO_MANY" in message:
            raise InvalidArgumentError(
                message,
                next_step="clip the layers with qgis_clip, then retry qgis_length_in_zones",
            ) from err
        if "LAYER_NOT_FOUND" in message:
            raise LayerNotFoundError(_layer_named_in(message, abs_zones, abs_lines)) from err
        raise
    return LengthInZonesResult(
        output_path=user_abs(result["output_path"]),
        n_zones=int(result.get("n_zones") or 0),
        n_lines=int(result.get("n_lines") or 0),
        n_with_length=int(result.get("n_with_length") or 0),
        total_length_m=float(result.get("total_length_m") or 0.0),
        field_name=str(result.get("field_name") or written_name or "length_m"),
        measure_crs=str(result.get("measure_crs") or ""),
        source_crs=str(result.get("source_crs") or ""),
    )


class PolygonAreaResult(BaseModel):
    output_path: str
    n_input: int
    n_output: int
    n_with_area: int
    total_area_m2: float
    field_name: str
    measure_crs: str
    source_crs: str


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_polygon_area(
    path: Annotated[str, Field(description="Polygon layer. The file is written in this CRS.")],
    output_path: Annotated[str, Field(description="Absolute output path ending in .gpkg, .geojson, or .json.")],
    field_name: Annotated[str | None, Field(description="New field, square metres. Default area_m2. A name already on the layer gets _2, _3, …")] = None,
) -> PolygonAreaResult:
    """Write each polygon with its area in square metres.

    When to use: persons per km² on the 23 wards, or trips per km² on a mesh.
    The zone files are EPSG:4326, so an expression area is square degrees.
    This measures in a projected CRS, the same rule as ``qgis_buffer``, and
    writes the polygons in the source CRS. It does not change ``qgis_expression``
    and it does not rewrite the committed zone assets. The open project is
    unchanged. Full mode only. No Processing.

    Returns: ``PolygonAreaResult`` with ``field_name``, ``total_area_m2``,
    ``measure_crs`` and ``source_crs``.

    Chains into: ``qgis_expression`` (divide a count by this field),
    ``qgis_render_choropleth``.
    """
    from qgis_mcp_workflows.errors import (
        AreaCrsError,
        AreaEmptyError,
        ExecutorError,
        LayerNotFoundError,
    )
    from qgis_mcp_workflows.executors import get_executor

    tool = "qgis_polygon_area"
    abs_path = user_abs(path)
    abs_out = _geometry_output(tool, output_path)
    _refuse_committed_zones(abs_out, tool)
    params: dict = {"path": abs_path, "output_path": abs_out}
    written_name = _optional_output_field(field_name, tool)
    if written_name:
        params["field_name"] = written_name
    try:
        result = get_executor().dispatch("polygon_area", params, timeout=300)
    except ExecutorError as err:
        _plugin_too_old(err, tool, version="1.30.0")
        message = err.message
        if "AREA_CRS" in message:
            raise AreaCrsError(message) from err
        if "AREA_EMPTY" in message:
            raise AreaEmptyError(message) from err
        if "AREA_GEOMETRY" in message:
            raise InvalidArgumentError(
                message,
                next_step="pass a polygon path, then retry qgis_polygon_area",
            ) from err
        if "AREA_TOO_MANY" in message:
            raise InvalidArgumentError(
                message,
                next_step="clip the layer with qgis_clip, then retry qgis_polygon_area",
            ) from err
        if "LAYER_NOT_FOUND" in message:
            raise LayerNotFoundError(_layer_named_in(message, abs_path)) from err
        raise
    return PolygonAreaResult(
        output_path=user_abs(result["output_path"]),
        n_input=int(result.get("n_input") or 0),
        n_output=int(result.get("n_output") or 0),
        n_with_area=int(result.get("n_with_area") or 0),
        total_area_m2=float(result.get("total_area_m2") or 0.0),
        field_name=str(result.get("field_name") or written_name or "area_m2"),
        measure_crs=str(result.get("measure_crs") or ""),
        source_crs=str(result.get("source_crs") or ""),
    )


def _require_grid_plan(extent, cell_m):
    """The cell plan, or an InvalidArgumentError / GridTooManyError before dispatch."""
    from qgis_mcp_workflows.errors import GridTooManyError
    from qgis_mcp_workflows.grid import (
        MAX_CELLS,
        check_cell_m,
        check_extent,
        grid_too_many_detail,
        plan_grid,
    )

    if check_cell_m(cell_m) is None:
        raise InvalidArgumentError(
            f"cell_m {cell_m!r} must be metres greater than 0.",
            next_step="pass cell_m as a positive number of metres, then retry qgis_make_grid",
        )
    if check_extent(extent) is None:
        raise InvalidArgumentError(
            "extent must be four finite numbers [xmin, ymin, xmax, ymax] "
            "with xmin < xmax and ymin < ymax. It is the box in the grid CRS, not a layer path.",
            next_step=(
                "pass extent as [xmin, ymin, xmax, ymax] in the grid CRS, then retry qgis_make_grid"
            ),
        )
    plan = plan_grid(extent, cell_m)
    if plan is None:
        raise InvalidArgumentError(
            "extent is empty once it is aligned to cell_m.",
            next_step="widen extent or lower cell_m, then retry qgis_make_grid",
        )
    if plan["n_cells"] > MAX_CELLS:
        raise GridTooManyError(grid_too_many_detail(plan))
    return plan


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_make_grid(
    extent: Annotated[
        list[float],
        Field(description="[xmin, ymin, xmax, ymax] in crs. The box, not a layer path."),
    ],
    output_path: Annotated[str, Field(description="Absolute output path ending in .gpkg, .geojson, or .json.")],
    cell_m: Annotated[float, Field(description="Square cell size in metres. Must be finite and greater than 0.")],
    crs: Annotated[
        str,
        Field(description="Projected CRS whose map units are metres, such as EPSG:32654. A bare integer is an EPSG code."),
    ],
) -> GridResult:
    """Write a metre fishnet of square polygons.

    When to use: cells that are not an existing zone layer, so
    ``qgis_aggregate_to_zones`` or a choropleth has polygons to join.
    ``extent`` is ``[xmin, ymin, xmax, ymax]`` in ``crs``. ``cell_m`` is metres.
    ``crs`` must be a projected CRS whose map units are metres. Cells align to
    multiples of ``cell_m`` from the CRS origin, so the same ``crs`` and
    ``cell_m`` share ``cell_id``. A cell that only partly covers the extent is
    still a full square. The open project is unchanged. Full mode only.
    No Processing.

    ``assets/zones_mesh_l3.gpkg`` stays the JIS L3 mesh from
    ``scripts/build_gufm_zones.py``. This tool does not write that file.

    Returns: ``GridResult`` with ``n_output``, ``grid_extent`` and ``id_field``
    (``cell_id``).

    Chains into: ``qgis_aggregate_to_zones``, ``qgis_spatial_join``,
    ``qgis_clip``, ``qgis_render_choropleth``.
    """
    from qgis_mcp_workflows.errors import ExecutorError, GridCrsError, GridTooManyError
    from qgis_mcp_workflows.executors import get_executor
    from qgis_mcp_workflows.grid import ID_FIELD, normalize_crs

    plan = _require_grid_plan(extent, cell_m)
    auth = normalize_crs(crs)
    if auth is None:
        raise InvalidArgumentError(
            f"crs {crs!r} must name a projected CRS whose map units are metres, such as EPSG:32654.",
            next_step="pass a metre CRS, then retry qgis_make_grid",
        )
    abs_out = _geometry_output("qgis_make_grid", output_path)
    _refuse_l3_mesh_asset(abs_out, "qgis_make_grid")
    params = {
        "extent": plan["extent"],
        "output_path": abs_out,
        "cell_m": plan["cell_m"],
        "crs": auth,
    }
    try:
        result = get_executor().dispatch("make_grid", params, timeout=300)
    except ExecutorError as err:
        message = err.message
        if "GRID_CRS" in message:
            raise GridCrsError(message) from err
        if "GRID_TOO_MANY" in message:
            raise GridTooManyError(message) from err
        if "GRID_EXTENT" in message:
            raise InvalidArgumentError(
                message,
                next_step="pass extent as [xmin, ymin, xmax, ymax] in the grid CRS, then retry qgis_make_grid",
            ) from err
        raise
    return GridResult(
        output_path=user_abs(result["output_path"]),
        n_output=int(result["n_output"]) if "n_output" in result else plan["n_cells"],
        n_rows=int(result["n_rows"]) if "n_rows" in result else plan["n_rows"],
        n_cols=int(result["n_cols"]) if "n_cols" in result else plan["n_cols"],
        cell_m=float(result["cell_m"]) if "cell_m" in result else plan["cell_m"],
        crs=str(result["crs"]) if result.get("crs") else auth,
        extent=list(result["extent"]) if "extent" in result else plan["extent"],
        grid_extent=list(result["grid_extent"]) if "grid_extent" in result else plan["grid_extent"],
        id_field=str(result["id_field"]) if result.get("id_field") else ID_FIELD,
    )


_RESERVED_MESH_FIELDS = frozenset({"level", "fid"})  # the written file's own fields (GeoPackage key: fid)


def _read_mesh_column(csv_path: str, mesh_field: str) -> list[str | None]:
    """The ``mesh_field`` cells of ``csv_path`` as text, BOM-tolerant (``utf-8-sig``)."""
    import csv as _csv

    from qgis_mcp_workflows.errors import FieldNotFoundError

    try:
        with open(csv_path, encoding="utf-8-sig", newline="") as f:
            reader = _csv.DictReader(f)
            columns = reader.fieldnames or []
            if mesh_field not in columns:
                raise FieldNotFoundError(mesh_field, columns)
            return [row[mesh_field] for row in reader]
    except UnicodeDecodeError as err:
        raise InvalidArgumentError(
            f"value_csv {csv_path!r} is not UTF-8 text ({err.reason} at byte {err.start}).",
            next_step="re-save it as UTF-8 (pandas: to_csv(path, encoding='utf-8')), then retry qgis_mesh_cells",
        ) from None


def _checked_mesh_codes(raw: list[str | None], mesh_field: str) -> dict:
    """``jismesh.check_codes`` on a column, refusing bad, mixed-level, empty or oversized ones."""
    from qgis_mcp_workflows import jismesh

    checked = jismesh.check_codes(raw)
    if checked["n_bad"]:
        raise InvalidArgumentError(
            f"value_csv has {checked['n_bad']} {mesh_field} value(s) that are not JIS mesh codes, "
            f"e.g. {', '.join(checked['bad'])}. A code is 8 digits (1 km) or 9 digits (500 m), "
            "written as text: no spaces, no '.0'.",
            next_step="write the codes as text (pandas: read and write them with dtype=str), then retry qgis_mesh_cells",
        )
    levels = checked["levels"]
    if levels[3] and levels[4]:
        raise InvalidArgumentError(
            f"value_csv mixes mesh levels (level 3: {levels[3]}, level 4: {levels[4]}); one file holds one level.",
            next_step="split the CSV by code length (8 digits = 1 km, 9 digits = 500 m), then retry qgis_mesh_cells",
        )
    if not checked["codes"]:
        raise InvalidArgumentError(
            f"value_csv has no JIS mesh code in {mesh_field!r} ({checked['n_blank']} blank cells).",
            next_step="name the column that holds the codes in mesh_field, then retry qgis_mesh_cells",
        )
    if len(checked["codes"]) > jismesh.MAX_CELLS:
        raise InvalidArgumentError(
            f"value_csv lists {len(checked['codes'])} cells; qgis_mesh_cells writes at most {jismesh.MAX_CELLS}.",
            next_step="split the codes into smaller CSVs, then retry qgis_mesh_cells",
        )
    return checked


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_mesh_cells(
    value_csv: Annotated[str, Field(description="CSV with a column of JIS mesh codes (the same CSV can hold the values to map).")],
    output_path: Annotated[str, Field(description="Absolute output path ending in .gpkg or .geojson.")],
    mesh_field: Annotated[str, Field(description="Column holding the codes, as text: 8 digits for 1 km cells, 9 for 500 m cells. The written key field has the same name.")] = "mesh",
) -> MeshCellsResult:
    """Write one polygon per Japan Standard Mesh (JIS X 0410) code in a CSV column.

    When to use: values per 500 m or 1 km mesh cell (simulated vs GPS pickups,
    census per cell) and no polygon file for those cells. Each cell is the exact
    rectangle of its code, on JGD2011 (EPSG:6668). The key field holds the code
    text, so ``qgis_compose_panels(zones_path=output_path, join_field=mesh_field)``
    or ``qgis_render_choropleth`` joins the same CSV back. Levels 3 (8 digits)
    and 4 (9 digits); one level per file. Blank cells are skipped, repeats are
    written once, and anything else is refused with samples: codes are text, so
    ``533946113.0`` and `` 533946113`` are not codes. Full mode only.

    ``assets/zones_mesh_l3.gpkg`` stays the 1 km mesh from
    ``scripts/build_gufm_zones.py``; this tool does not write that file.

    Returns: ``MeshCellsResult`` with ``n_output``, ``level``, ``cell_size_deg``,
    ``extent``, ``crs``, ``id_field``, ``n_blank`` and ``n_duplicate``.

    Chains into: ``qgis_compose_panels``, ``qgis_render_choropleth``,
    ``qgis_clip``, ``qgis_aggregate_to_zones``.
    """
    from qgis_mcp_workflows.executors import get_executor
    from qgis_mcp_workflows.jismesh import CELL_DEG, MESH_CRS

    abs_out = _geometry_output("qgis_mesh_cells", output_path)
    _refuse_l3_mesh_asset(abs_out, "qgis_mesh_cells")
    if not mesh_field.strip() or mesh_field.strip().lower() in _RESERVED_MESH_FIELDS:
        raise InvalidArgumentError(
            f"mesh_field {mesh_field!r} cannot name the key field: it is blank, or the written file already "
            "has a field of that name ('level', or the GeoPackage key 'fid').",
            next_step="rename the code column in the CSV (e.g. 'mesh') and pass that as mesh_field, then retry",
        )
    abs_csv = user_abs(value_csv)
    _require_file("value_csv", abs_csv)
    checked = _checked_mesh_codes(_read_mesh_column(abs_csv, mesh_field), mesh_field)
    params = {"codes": checked["codes"], "output_path": abs_out, "id_field": mesh_field}
    result = get_executor().dispatch("mesh_cells", params, timeout=300)
    level = checked["level"]
    return MeshCellsResult(
        output_path=user_abs(result["output_path"]),
        n_output=int(result["n_output"]),
        level=level,
        cell_size_deg=list(CELL_DEG[level]),
        extent=list(result["extent"]),
        crs=str(result.get("crs") or MESH_CRS),
        id_field=mesh_field,
        n_blank=checked["n_blank"],
        n_duplicate=checked["n_duplicate"],
    )


class ZonalStatsResult(BaseModel):
    output_path: str
    n_zones: int
    n_with_value: int
    stats: list[str]
    fields_added: list[str]
    raster_band: int
    prefix: str


# Same order as qgis_mcp_workflows_plugin.zonal_histogram.STATS. This process
# does not import the plugin package: QGIS Desktop loads that package, and the
# server environment may not have it on sys.path.
_ZONAL_STATS = (
    "count",
    "sum",
    "mean",
    "median",
    "stdev",
    "min",
    "max",
    "majority",
    "histogram",
)


def _normalize_zonal_stats(stats: list[str] | None) -> list[str]:
    """Lowercase, drop duplicates, keep order. Empty is count, sum, mean.

    ``mean`` stays the numeric stat. ``histogram`` is a class count, not a
    replacement for ``mean``.
    """
    if not stats:
        return ["count", "sum", "mean"]
    cleaned: list[str] = []
    for name in stats:
        key = str(name).strip().lower()
        if key in cleaned:
            continue
        if key not in _ZONAL_STATS:
            raise InvalidArgumentError(
                f"stats {name!r} is not a zonal statistic. Available: {', '.join(_ZONAL_STATS)}.",
                next_step=(
                    "pass count, sum, mean, median, stdev, min, max, majority, or histogram, "
                    "then retry qgis_zonal_stats"
                ),
            )
        cleaned.append(key)
    if not cleaned:
        return ["count", "sum", "mean"]
    return cleaned


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_zonal_stats(
    zones_path: Annotated[str, Field(description="Polygon layer (zones, prefectures, catchments).")],
    raster_path: Annotated[str, Field(description="Raster to summarize (JAXA LULC, DEM, density).")],
    output_path: Annotated[str, Field(description="Absolute output path. .gpkg keeps geometry; .csv is attributes only.")],
    stats: Annotated[
        list[
            Literal[
                "count",
                "sum",
                "mean",
                "median",
                "stdev",
                "min",
                "max",
                "majority",
                "histogram",
            ]
        ]
        | None,
        Field(
            description=(
                "Statistics. mean is the numeric mean. majority is the most frequent "
                "cell value. histogram writes one integer column per class id that "
                "occurs (prefix + id, e.g. lulc_2). Default count+sum+mean."
            )
        ),
    ] = None,
    prefix: Annotated[str, Field(description="Prefix for new fields (e.g. 'lulc_' → lulc_mean, lulc_2).")] = "",
    raster_band: Annotated[int, Field(description="Raster band (1-based).", ge=1)] = 1,
) -> ZonalStatsResult:
    """Raster statistics per polygon, written to GeoPackage or CSV.

    When to use: JAXA 100m LULC (or any raster) summarized onto zone polygons
    before a choropleth. Numeric stats use ``QgsZonalStatistics``
    (qgis.analysis) — no Processing toolbox, works headless. ``mean`` stays
    the numeric mean. ``histogram`` adds one integer column per class id that
    occurs inside the zones (``lulc_2`` is JAXA built-up). A class that does
    not occur has no column.

    Returns: ``ZonalStatsResult`` with ``fields_added`` (the new stat columns)
    and ``n_with_value``.

    Chains into: ``qgis_render_choropleth(zones_path=output_path, value_field=...)``.
    """
    from qgis_mcp_workflows.errors import ExecutorError, LayerNotFoundError, ZonalStatsError
    from qgis_mcp_workflows.executors import get_executor

    abs_zones = user_abs(zones_path)
    abs_raster = user_abs(raster_path)
    abs_out = user_abs(output_path)
    stat_list = _normalize_zonal_stats(list(stats) if stats else None)
    params = {
        "zones_path": abs_zones,
        "raster_path": abs_raster,
        "output_path": abs_out,
        "stats": stat_list,
        "prefix": prefix,
        "raster_band": raster_band,
    }
    try:
        result = get_executor().dispatch("zonal_stats", params, timeout=300)
    except ExecutorError as err:
        if "LAYER_NOT_FOUND" in err.message:
            path = abs_zones if abs_zones in err.message else abs_raster
            raise LayerNotFoundError(path) from err
        if "ZONAL_FAILED" in err.message or "WRITE_FAILED" in err.message:
            raise ZonalStatsError(err.message) from err
        raise
    return ZonalStatsResult(
        output_path=user_abs(result["output_path"]),
        n_zones=int(result.get("n_zones") or 0),
        n_with_value=int(result.get("n_with_value") or 0),
        stats=list(result.get("stats") or stat_list),
        fields_added=list(result.get("fields_added") or []),
        raster_band=int(result.get("raster_band") or raster_band),
        prefix=result.get("prefix", prefix) or "",
    )


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=False, destructiveHint=False, openWorldHint=True
    )
)
def qgis_project_load(
    qgz_path: Annotated[str, Field(description="Absolute path to a .qgz or .qgs project file.")],
) -> ProjectInfo:
    """Load a saved QGIS project (``.qgz`` / ``.qgs``).

    When to use: when the user has already designed a map in QGIS — layers
    loaded, styles applied, layouts configured — and you want to export
    figures from it. The W17 weekly-deck pattern uses this: load project,
    then ``qgis_export_layout`` or ``qgis_render_map``.

    Returns: ``ProjectInfo`` listing all layers (with layer_ids) and all
    print-composer layouts available for export.

    Chains into: ``qgis_export_layout``, ``qgis_batch_render``,
    ``qgis_render_map``.
    """
    from qgis_mcp_workflows.errors import ExecutorError, ProjectLoadError
    from qgis_mcp_workflows.executors import get_executor

    abs_qgz = user_abs(qgz_path)
    try:
        result = get_executor().dispatch("project_load", {"qgz_path": abs_qgz}, timeout=30)
    except ExecutorError as err:
        raise ProjectLoadError(abs_qgz, err.message) from err

    return ProjectInfo(
        project_path=result["project_path"],
        crs=result["crs"],
        extent=result["extent"],
        layers=[
            LayerSummary(
                layer_id=la["layer_id"],
                name=la["name"],
                geometry_type=la["geometry_type"],
                visible=la["visible"],
            )
            for la in result.get("layers", [])
        ],
        layouts=[LayoutSummary(name=lo["name"]) for lo in result.get("layouts", [])],
        unavailable_layers=result.get("unavailable_layers", []),
    )


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=True, idempotentHint=True, destructiveHint=False, openWorldHint=False
    )
)
def qgis_project_inspect(
    max_layers: Annotated[int, Field(description="Most layers to describe, 1 to 500. n_layers always counts them all.")] = 50,
    max_fields: Annotated[int, Field(description="Most fields to list per vector layer, 0 to 500. n_fields always counts them all.")] = 30,
) -> ProjectSnapshot:
    """Describe the project already open in QGIS, in one read-only call.

    When to use: before ``qgis_batch_render``, ``qgis_export_layout`` or
    ``qgis_export_atlas`` in plugin transport, to see what North has open:
    layers in Layers-panel order with id, type, provider, redacted source,
    CRS, validity and visibility; for vector layers the geometry type,
    feature and selection counts and fields; print layouts with page counts
    and atlas state; map themes; and, in plugin transport, the canvas extent
    and scale. Loads nothing and changes nothing. To open a file use
    ``qgis_project_load``; for a file on disk, ``qgis_layer_inspect``.

    Returns: ``ProjectSnapshot``. ``layers_truncated`` and each layer's
    ``n_fields`` say when a cap cut the list.
    """
    from qgis_mcp_workflows.datasources import redact
    from qgis_mcp_workflows.errors import ExecutorError
    from qgis_mcp_workflows.executors import get_executor

    if isinstance(max_layers, bool) or not isinstance(max_layers, int) or not 1 <= max_layers <= 500:
        raise InvalidArgumentError(f"max_layers must be a whole number from 1 to 500, got {max_layers!r}.")
    if isinstance(max_fields, bool) or not isinstance(max_fields, int) or not 0 <= max_fields <= 500:
        raise InvalidArgumentError(f"max_fields must be a whole number from 0 to 500, got {max_fields!r}.")

    try:
        result = get_executor().dispatch(
            "project_snapshot", {"max_layers": max_layers, "max_fields": max_fields}, timeout=30
        )
    except ExecutorError as err:
        if "Unknown command type" not in err.message:
            raise
        raise ExecutorError(
            "project_snapshot",
            "the QGIS plugin is older than this server (project_snapshot arrived in 1.28.0). "
            "Next: restart QGIS (plugin transport) or the MCP server (headless) so it loads the "
            "plugin from this checkout, then retry",
        ) from err

    layers = []
    for la in result.get("layers", [])[:max_layers]:
        fields = la.get("fields")
        layers.append(SnapshotLayer(
            layer_id=la["layer_id"],
            name=la["name"],
            type=la["type"],
            provider=la.get("provider", ""),
            source=redact(la.get("source", "")),
            crs=la.get("crs", ""),
            valid=bool(la.get("valid")),
            visible=bool(la.get("visible")),
            geometry_type=la.get("geometry_type"),
            n_features=la.get("n_features"),
            n_selected=la.get("n_selected"),
            n_fields=la.get("n_fields"),
            fields=None if fields is None else [SnapshotField(**f) for f in fields[:max_fields]],
        ))
    n_layers = int(result.get("n_layers", len(layers)))
    canvas = result.get("canvas")
    return ProjectSnapshot(
        project_path=result.get("project_path", ""),
        title=result.get("title", ""),
        crs=result.get("crs", ""),
        n_layers=n_layers,
        layers=layers,
        layers_truncated=n_layers > len(layers),
        layouts=[SnapshotLayout(**lo) for lo in result.get("layouts", [])],
        map_themes=list(result.get("map_themes", [])),
        canvas=CanvasView(**canvas) if canvas else None,
        transport=_executor_transport_name(),
    )


# ---------------------------------------------------------------------------
# Tools — Styling (2)
# ---------------------------------------------------------------------------


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=False
    )
)
def qgis_style_categorized(
    layer_id: Annotated[str, Field(description="layer_id from qgis_load_layer or qgis_project_load.")],
    field: Annotated[str, Field(description="Field name to categorize on (string-typed).")],
    palette: Annotated[str | None, Field(description='ColorBrewer palette name, e.g. "Set2", "Paired", "Dark2", or a continuous ramp such as "Spectral". Default: Set2 while there are at most 8 categories, else Spectral. A named qualitative scheme has a fixed number of colours (Set2: 8, Paired: 12); more categories are refused, so pass classes= or a continuous ramp.')] = None,
    classes: Annotated[list[str] | None, Field(description="Optional subset/order of category values to render; every other value (and NULL) shares one grey 'all other values' class.")] = None,
    outline_color: Annotated[str | None, Field(description="Stroke colour, #RGB or #RRGGBB. On a line layer this is the line colour. Omit to leave the symbol unchanged.")] = None,
    outline_width_mm: Annotated[float | None, Field(description="Stroke width in mm, 0 to 5. 0 is a one-pixel hairline. Omit to leave the width unchanged.")] = None,
    fill_opacity: Annotated[float | None, Field(description="Symbol opacity, 0 to 1. Omit to leave it unchanged.")] = None,
    colors: Annotated[list[str] | None, Field(description="One #RGB or #RRGGBB per classes entry, same length. The grey 'all other values' class stays grey. Requires classes.")] = None,
) -> StyleResult:
    """Apply categorical (one-color-per-value) symbology to a vector layer.

    When to use: when ``field`` holds a small set of categorical values
    (e.g., ``transport_mode``, ``taxi_type``, ``zone_type``) and you want
    each category in a distinct color.

    Returns: ``StyleResult`` with the resolved class list and per-class
    feature counts.
    """
    from qgis_mcp_workflows.errors import ExecutorError, FieldNotFoundError, LayerNotFoundError
    from qgis_mcp_workflows.executors import get_executor
    from qgis_mcp_workflows.figure_controls import (
        color_params,
        require_style_applied,
        symbol_params,
    )

    params = {
        "layer_id": layer_id,
        "style_type": "categorized",
        "field": field,
        "color_ramp": palette,
    }
    if classes is not None:
        params["classes_subset"] = list(classes)
    sent = symbol_params(
        outline_color=outline_color,
        outline_width_mm=outline_width_mm,
        fill_opacity=fill_opacity,
    )
    sent.update(color_params(colors, classes))
    params.update(sent)

    try:
        result = get_executor().dispatch("set_layer_style", params, timeout=30)
    except ExecutorError as err:
        if "Field not found" in err.message:
            raise FieldNotFoundError(field, []) from err
        if "Layer not found" in err.message:
            raise LayerNotFoundError(layer_id) from err
        raise
    require_style_applied(result, sent, _executor_transport_name())

    return StyleResult(
        layer_id=layer_id,
        n_classes=result["n_classes"],
        classes=[
            ClassEntry(value=c["value"], color=c["color"], n_features=c["n_features"])
            for c in result.get("classes", [])
        ],
        style_applied=result.get("style_applied"),
    )


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=False
    )
)
def qgis_style_graduated(
    layer_id: Annotated[str, Field(description="layer_id from qgis_load_layer or qgis_project_load.")],
    field: Annotated[str, Field(description="Numeric field to bin on (e.g., total_trips, trip_count, vkt).")],
    n_classes: Annotated[int, Field(description="Number of bins.", ge=2, le=15)] = 5,
    mode: Annotated[Literal["quantile", "equal_interval", "natural_breaks", "pretty"], Field(description="Binning strategy.")] = "quantile",
    palette: Annotated[str, Field(description='Sequential colorbrewer palette, e.g. "YlOrRd", "Blues", "Viridis".')] = "YlOrRd",
    diverging: Annotated[bool, Field(description="Diverging color scheme with a fixed neutral midpoint, for signed data (e.g. net flux). Replaces mode-based boundaries with symmetric breaks around center; pair with a diverging palette (vik/RdBu/balance).")] = False,
    center: Annotated[float, Field(description="Neutral midpoint for diverging mode (e.g. 0). Ignored when diverging is False.")] = 0.0,
    outline_color: Annotated[str | None, Field(description="Stroke colour, #RGB or #RRGGBB. On a line layer this is the line colour. Omit to leave the symbol unchanged.")] = None,
    outline_width_mm: Annotated[float | None, Field(description="Stroke width in mm, 0 to 5. 0 is a one-pixel hairline. Omit to leave the width unchanged.")] = None,
    fill_opacity: Annotated[float | None, Field(description="Symbol opacity, 0 to 1. Omit to leave it unchanged.")] = None,
    breaks: Annotated[list[float] | None, Field(description="Explicit class edges: first lower bound, then each upper bound. Length 2 to 16. mode, n_classes and center are ignored. Refused together with diverging.")] = None,
) -> GraduatedStyleResult:
    """Apply graduated (value-based color ramp) symbology — the choropleth primitive.

    When to use: as a low-level building block. For zone-level choropleths,
    prefer ``qgis_render_choropleth`` (one call instead of three).

    Returns: ``GraduatedStyleResult`` — class list + per-class feature counts +
    the resolved ``breaks`` array + the ``mode`` used.
    """
    from qgis_mcp_workflows.errors import ExecutorError, FieldNotFoundError, LayerNotFoundError
    from qgis_mcp_workflows.executors import get_executor
    from qgis_mcp_workflows.figure_controls import (
        break_params,
        require_style_applied,
        symbol_params,
    )

    params = {
        "layer_id": layer_id,
        "style_type": "graduated",
        "field": field,
        "classes": n_classes,
        "mode": mode,
        "color_ramp": palette,
        "diverging": diverging,
        "center": center,
    }
    sent = symbol_params(
        outline_color=outline_color,
        outline_width_mm=outline_width_mm,
        fill_opacity=fill_opacity,
    )
    sent.update(break_params(breaks, diverging=diverging))
    params.update(sent)

    try:
        result = get_executor().dispatch("set_layer_style", params, timeout=30)
    except ExecutorError as err:
        if "Field not found" in err.message:
            raise FieldNotFoundError(field, []) from err
        if "Layer not found" in err.message:
            raise LayerNotFoundError(layer_id) from err
        raise
    require_style_applied(result, sent, _executor_transport_name())

    return GraduatedStyleResult(
        layer_id=layer_id,
        n_classes=result["n_classes"],
        classes=[
            ClassEntry(value=c["value"], color=c["color"], n_features=c["n_features"])
            for c in result.get("classes", [])
        ],
        breaks=result.get("breaks", []),
        mode=result.get("mode", mode),
        diverging=result.get("diverging", diverging),
        center=result.get("center", center),
        diverging_one_sided=result.get("diverging_one_sided", False),
        style_applied=result.get("style_applied"),
        n_outside_breaks=result.get("n_outside_breaks"),
    )


# ---------------------------------------------------------------------------
# Tools — Rendering (4)
# ---------------------------------------------------------------------------


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_render_map(
    layer_ids: Annotated[list[str], Field(description="Layers to render, drawn in order bottom→top.")],
    output_png: Annotated[str, Field(description="Absolute path for the output PNG.")],
    width: Annotated[int, Field(description="Image width in pixels.", ge=200, le=8000)] = 1600,
    height: Annotated[int, Field(description="Image height in pixels.", ge=200, le=8000)] = 1200,
    dpi: Annotated[int, Field(description="Image DPI (affects font size).", ge=72, le=600)] = 150,
    extent: Annotated[list[float] | None, Field(description="Render extent as [xmin, ymin, xmax, ymax]. If omitted, uses the union of layer extents with 5% padding.")] = None,
    background: Annotated[str, Field(description='Map background, named or hex (e.g. "white", "#fafafa", "transparent").')] = "white",
    scale_bar: Annotated[bool, Field(description="Draw a metric scale bar in the lower-left of the PNG.")] = False,
    north_arrow: Annotated[bool, Field(description="Draw a north arrow in the upper-right of the PNG.")] = False,
) -> RenderResult:
    """Render a list of already-loaded layers to PNG.

    When to use: generic render. For domain-specific cases prefer the
    workflow tools (``qgis_render_choropleth``, ``qgis_render_trajectory``,
    ``qgis_render_od_flows``) — they handle data loading, styling, and
    extent inference for you.

    Returns: ``RenderResult`` with the absolute output_path, image dims,
    final extent, CRS, and number of layers rendered.

    Chains into: ``qgis_figures_to_pptx``, ``qgis_batch_render``.
    """
    from qgis_mcp_workflows.executors import get_executor

    abs_output = user_abs(output_png)
    params: dict = {
        "layer_ids": list(layer_ids),
        "output_png": abs_output,
        "width": width,
        "height": height,
        "dpi": dpi,
        "background": background,
        "scale_bar": scale_bar,
        "north_arrow": north_arrow,
    }
    if extent is not None:
        params["extent"] = list(extent)

    result = get_executor().dispatch("render_layers_to_path", params, timeout=60)
    return RenderResult(
        output_path=result["output_path"],
        width=result["width"],
        height=result["height"],
        dpi=result["dpi"],
        extent=result["extent"],
        crs=result["crs"],
        n_layers=result["n_layers"],
    )


class BasemapCatalogResult(BaseModel):
    """What `basemap=` will accept in this QGIS profile."""

    presets: list[str]
    qms: list[dict]
    n_qms: int = 0
    qms_rejected: list[dict] = []
    qms_error: str | None = None


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=True, idempotentHint=True, destructiveHint=False, openWorldHint=False
    )
)
def qgis_list_basemaps(
    group: Annotated[str | None, Field(description='Restrict to one QuickMapServices group, e.g. "esri", "openstreetmap", "versatiles".')] = None,
    keyless_only: Annotated[bool, Field(description="Drop sources on hosts known to require an API key. A heuristic on the URL host, not a guarantee — a provider can start requiring a key without changing its URL.")] = False,
) -> BasemapCatalogResult:
    """List every basemap `basemap=` accepts here: built-in presets + QuickMapServices.

    Call this before passing `basemap="qms:<id>"` — those ids come from directory
    names inside the QGIS profile, so they cannot be guessed from a tool schema.

    `qms_rejected` explains what was filtered and why: sources declaring a CRS
    other than EPSG:3857 (our XYZ provider assumes 3857, so they would draw
    misregistered) and providers whose terms restrict tile access to their own
    apps. `qms_error` is set instead when QuickMapServices isn't installed —
    the built-in presets still work in that case.
    """
    from qgis_mcp_workflows.executors import get_executor

    result = get_executor().dispatch(
        "list_basemaps", {"group": group, "keyless_only": bool(keyless_only)}
    )
    return BasemapCatalogResult(
        presets=result.get("presets", []),
        qms=result.get("qms", []),
        n_qms=result.get("n_qms", 0),
        qms_rejected=result.get("qms_rejected", []),
        qms_error=result.get("qms_error"),
    )


class DuckDbRenderResult(RenderResult):
    """Render plus what the query actually produced."""

    geometry_type: str
    n_features: int
    n_skipped: int = 0
    fields: list[str] = []
    field: str | None = None
    breaks: list[float] | None = None
    row_limit_hit: bool = False
    style_applied: dict | None = None
    fonts_missing: list[str] = []


def _wire_value(value: Any) -> Any:
    """A DuckDB result value the plugin can receive as JSON.

    DECIMAL (DuckDB's type for literals like 139.70 and for SUMs of them) becomes
    a float so graduated styling still sees a number; dates and times become ISO
    text; LIST/STRUCT/MAP stay JSON with their items converted; a BLOB becomes a
    short marker (its bytes as text could outgrow the plugin's message cap);
    anything else JSON cannot carry (UUID, INTERVAL, ...) becomes text.
    """
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, (_dt.date, _dt.time)):  # datetime is a date
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<BLOB {memoryview(value).nbytes} bytes>"
    if isinstance(value, (list, tuple)):
        return [_wire_value(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _wire_value(v) for k, v in value.items()}
    return str(value)


def _one_select(duckdb: Any, query: str) -> str:
    """The query without a trailing ';' if it is exactly one SELECT, else a typed error.

    One statement keeps the LIMIT wrapper intact: closing its parenthesis and
    appending statements (COPY ... TO, INSTALL) is refused before anything runs.
    """
    from qgis_mcp_workflows.errors import QgisMcpWorkflowsError

    text = query.strip().rstrip(";").strip()
    try:
        statements = duckdb.extract_statements(text)
    except duckdb.Error as exc:
        raise QgisMcpWorkflowsError(
            f"DuckDB query failed: it does not parse as one SELECT statement ({exc}). "
            "Next: fix the SQL; a WITH ... SELECT is fine."
        ) from exc
    if len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT:
        kinds = ", ".join(str(s.type).rsplit(".", 1)[-1] for s in statements) or "nothing"
        raise QgisMcpWorkflowsError(
            f"DuckDB query failed: it must be exactly one SELECT statement, got {kinds}. "
            "Next: rewrite it as a single SELECT (a WITH ... SELECT is fine)."
        )
    return text


def _open_duckdb_locked(duckdb: Any, path: str) -> Any:
    """A read-only connection whose SQL cannot use DuckDB's file system or the network.

    read_only alone protects only the database file: read_text/read_csv/ST_Read,
    COPY ... TO, ATTACH and INSTALL/LOAD still reach the file system and the
    network with the user's rights. The locally installed spatial extension is
    loaded first, so spatial functions still work; then external access is turned
    off and the configuration locked, so the query cannot turn it back on.

    Known gap: PROJ (behind spatial's ST_Transform) opens files itself, so a
    '+init=<file>:<key>' CRS can still tell whether a local file exists.
    """
    conn = duckdb.connect(path, read_only=True, config={
        "autoinstall_known_extensions": False, "autoload_known_extensions": False,
    })
    try:
        with contextlib.suppress(duckdb.Error):
            conn.execute("LOAD spatial")  # local install only: autoinstall is off
        conn.execute("SET enable_external_access = false")
        conn.execute("SET lock_configuration = true")
    except Exception:
        conn.close()
        raise
    return conn


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_render_from_duckdb(
    db_path: Annotated[str, Field(description="Absolute path to a DuckDB database file, e.g. ~/Dropbox/PFLOW/output/viz/kichijoji.duckdb.")],
    query: Annotated[str, Field(description="SELECT returning one row per feature. Must include the geometry columns named below. The connection is opened READ-ONLY, so the query cannot modify the database.")],
    output_png: Annotated[str, Field(description="Absolute path for the output PNG.")],
    geometry_column: Annotated[str | None, Field(description='Column holding WKT geometry text, e.g. "geom". For a DuckDB spatial GEOMETRY column, wrap it in the query: SELECT ST_AsText(geom) AS geom. Mutually exclusive with lon_column/lat_column.')] = None,
    lon_column: Annotated[str | None, Field(description="Longitude column, for point data with no geometry column. Use with lat_column.")] = None,
    lat_column: Annotated[str | None, Field(description="Latitude column, for point data with no geometry column. Use with lon_column.")] = None,
    value_field: Annotated[str | None, Field(description="Numeric column to style graduated. Omit for a single flat symbol.")] = None,
    crs: Annotated[str, Field(description="CRS of the coordinates in the query result. PFLOW trajectories are EPSG:4326.")] = "EPSG:4326",
    n_classes: Annotated[int, Field(description="Number of graduated bins, when value_field is set.", ge=2, le=15)] = 5,
    mode: Annotated[Literal["quantile", "equal_interval", "natural_breaks", "pretty"], Field(description="Binning strategy.")] = "quantile",
    palette: Annotated[str, Field(description='Color ramp, e.g. "YlOrRd", "Blues", "viridis".')] = "YlOrRd",
    diverging: Annotated[bool, Field(description="Symmetric breaks around center, for signed data.")] = False,
    center: Annotated[float, Field(description="Neutral midpoint when diverging.")] = 0.0,
    max_features: Annotated[int, Field(description="Row ceiling. The query is wrapped in a LIMIT so a mistaken SELECT * against a multi-GB table cannot pull the whole thing into memory.", ge=1, le=500000)] = 50000,
    basemap: Annotated[str, Field(description='Tile basemap drawn under the result. Presets "light"/"dark"/"streets"/"imagery", a "qms:<id>" QuickMapServices source, or "none".')] = "none",
    basemap_opacity: Annotated[float, Field(description="Opacity of the tile basemap, 0.0-1.0.", ge=0.0, le=1.0)] = 1.0,
    width: Annotated[int, Field(description="Image width in pixels.", ge=200, le=8000)] = 1600,
    height: Annotated[int, Field(description="Image height in pixels.", ge=200, le=8000)] = 1200,
    dpi: Annotated[int, Field(description="Image DPI.", ge=72, le=600)] = 150,
    outline_color: Annotated[str | None, Field(description="Stroke colour, #RGB or #RRGGBB. On a line this is the line colour. On a point it is the marker outline. Omit to leave it unchanged.")] = None,
    outline_width_mm: Annotated[float | None, Field(description="Stroke width in mm, 0 to 5. 0 is a one-pixel hairline. Omit to leave the width unchanged.")] = None,
    fill_opacity: Annotated[float | None, Field(description="Symbol opacity, 0 to 1. Omit to leave it unchanged.")] = None,
    label_field: Annotated[str | None, Field(description="Query column to label. Omit to draw no labels.")] = None,
    label_size_pt: Annotated[float | None, Field(description="Label size in points, above 0 and at most 72. Requires label_field. Omit for 9 pt.")] = None,
    label_font: Annotated[str | None, Field(description="Label font family. A missing family is listed in fonts_missing and the default font draws. Requires label_field.")] = None,
    label_color: Annotated[str | None, Field(description="Label text colour, #RGB or #RRGGBB. Requires label_field.")] = None,
    label_halo_mm: Annotated[float | None, Field(description="Label halo width in mm, 0 to 5. Requires label_field. Omit for 1 mm.")] = None,
    label_halo_color: Annotated[str | None, Field(description="Label halo colour, #RGB or #RRGGBB. Requires label_field. Omit for white.")] = None,
) -> DuckDbRenderResult:
    """Render the result of a DuckDB query directly, with no CSV in between.

    For PFLOW's DuckDB stores — `output/viz/kichijoji.duckdb` is 1.1 GB with
    ~10M waypoints — querying beats exporting a CSV and loading that, both in
    time and in not materialising an intermediate file.

    Geometry has to be named explicitly because a DuckDB table has no convention
    for where it lives — either `geometry_column` (WKT text) or the
    `lon_column`/`lat_column` pair for points.

    The connection is opened read-only, so a query cannot alter the database, and
    the query is wrapped in a LIMIT so a mistaken `SELECT *` against a multi-GB
    table cannot pull it all into memory. The query must be one SELECT over
    tables stored in the database: DuckDB's file readers, COPY, ATTACH, extension
    downloads and network access are refused (a locally installed spatial
    extension is loaded first).
    """
    import os

    from qgis_mcp_workflows.errors import FieldNotFoundError, QgisMcpWorkflowsError
    from qgis_mcp_workflows.executors import get_executor
    from qgis_mcp_workflows.figure_controls import control_params, echoed_style

    sent = control_params(
        outline_color=outline_color, outline_width_mm=outline_width_mm,
        fill_opacity=fill_opacity, label_field=label_field,
        label_size_pt=label_size_pt, label_font=label_font, label_color=label_color,
        label_halo_mm=label_halo_mm, label_halo_color=label_halo_color,
        track_label_field=True,
    )

    try:
        import duckdb
    except ImportError as exc:
        raise QgisMcpWorkflowsError(
            "The duckdb extra is not installed. "
            "Next: run `uv sync --extra duckdb`, then retry."
        ) from exc

    abs_db = user_abs(db_path)
    if not os.path.exists(abs_db):
        raise QgisMcpWorkflowsError(
            f"DuckDB database not found: {abs_db}. Next: check the path and retry."
        )

    use_lonlat = bool(lon_column and lat_column)
    if bool(geometry_column) == use_lonlat:
        raise QgisMcpWorkflowsError(
            "Specify exactly one geometry source: geometry_column (WKT text), or "
            "lon_column plus lat_column. "
            "Next: retry with geometry_column='geom', or lon_column='lon', lat_column='lat'."
        )

    query = _one_select(duckdb, query)
    try:
        conn = _open_duckdb_locked(duckdb, abs_db)
    except Exception as exc:
        raise QgisMcpWorkflowsError(
            f"Could not open {abs_db} read-only: {exc}. "
            "Next: check the file is a DuckDB database and not locked by another process."
        ) from exc

    try:
        wrapped = f"SELECT * FROM ({query}) AS _q LIMIT {int(max_features) + 1}"
        try:
            cursor = conn.execute(wrapped)
            columns = [d[0] for d in cursor.description]
            rows = cursor.fetchall()
        except duckdb.PermissionException as exc:
            raise QgisMcpWorkflowsError(
                "DuckDB query failed: it reads outside the database (a file, a URL, or a view over one), "
                "and this tool reads only tables stored in the database. "
                "Next: query the stored tables, or materialise the view outside this tool "
                "(CREATE TABLE t AS SELECT * FROM v)."
            ) from exc
        except Exception as exc:
            raise QgisMcpWorkflowsError(
                f"DuckDB query failed: {exc}. "
                "Next: check the query against the table schema — "
                "`qgis_eval` can run `DESCRIBE <table>` if you need it."
            ) from exc
    finally:
        conn.close()

    row_limit_hit = len(rows) > max_features
    rows = rows[:max_features]
    if not rows:
        raise QgisMcpWorkflowsError(
            "The query returned no rows, so there is nothing to render. "
            "Next: run the query with a wider filter and retry."
        )

    missing = [
        c for c in ([geometry_column] if geometry_column else [lon_column, lat_column])
        if c not in columns
    ]
    if missing:
        raise QgisMcpWorkflowsError(
            f"Column(s) {missing} not in the query result. Available: {columns}. "
            "Next: add them to the SELECT list and retry."
        )

    idx = {c: i for i, c in enumerate(columns)}
    geom_cols = {geometry_column} if geometry_column else {lon_column, lat_column}
    attr_cols = [c for c in columns if c not in geom_cols]

    features = []
    n_bad_geom = 0
    for row in rows:
        if geometry_column:
            wkt = row[idx[geometry_column]]
            if not isinstance(wkt, str) or not wkt.strip():
                n_bad_geom += 1
                continue
        else:
            lon, lat = row[idx[lon_column]], row[idx[lat_column]]
            if lon is None or lat is None:
                n_bad_geom += 1
                continue
            wkt = f"POINT ({float(lon)} {float(lat)})"
        feat = {"wkt": wkt}
        for c in attr_cols:
            feat[c] = _wire_value(row[idx[c]])
        features.append(feat)

    if not features:
        raise QgisMcpWorkflowsError(
            f"All {len(rows)} rows lacked usable geometry. "
            + (f"Column {geometry_column!r} should hold WKT text — for a DuckDB "
               "spatial GEOMETRY column use ST_AsText(...) in the SELECT. "
               if geometry_column else
               f"Columns {lon_column!r}/{lat_column!r} should hold numeric coordinates. ")
            + "Next: adjust the query and retry."
        )
    if label_field is not None and label_field not in attr_cols:
        raise FieldNotFoundError(label_field, attr_cols)

    wkt_params = {
        "features": features,
        "output_png": user_abs(output_png),
        "crs": crs,
        "value_field": value_field,
        "n_classes": n_classes,
        "mode": mode,
        "palette": palette,
        "diverging": diverging,
        "center": center,
        "basemap_spec": _resolve_basemap(basemap, basemap_opacity),
        "width": width,
        "height": height,
        "dpi": dpi,
    }
    wkt_params.update(sent)
    result = get_executor().dispatch("render_wkt_features", wkt_params, timeout=120)
    style_applied, fonts_missing = echoed_style(result, sent, _executor_transport_name())

    return DuckDbRenderResult(
        output_path=result["output_path"],
        width=result["width"], height=result["height"], dpi=result["dpi"],
        extent=result["extent"], crs=result["crs"], n_layers=result["n_layers"],
        basemap_attribution=result.get("basemap_attribution"),
        basemap_source=result.get("basemap_source"),
        geometry_type=result["geometry_type"],
        n_features=result["n_features"],
        n_skipped=result.get("n_skipped", 0) + n_bad_geom,
        fields=result.get("fields", []),
        field=result.get("field"),
        breaks=result.get("breaks"),
        row_limit_hit=row_limit_hit,
        style_applied=style_applied,
        fonts_missing=fonts_missing,
    )


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_render_choropleth(
    zones_path: Annotated[str, Field(description="Absolute path to a polygon layer (shp, gpkg, geojson). For PFLOW prefecture choropleth, use polbnda_jpn_new.shp.")],
    value_field: Annotated[str, Field(description="Field name to render. If value_csv is given, this is the column in that CSV; else this is an attribute on zones_path.")],
    output_png: Annotated[str, Field(description="Absolute path for the output PNG.")],
    value_csv: Annotated[str | None, Field(description="Optional CSV path joined to zones_path on join_field. Use this for the PFLOW pattern: zone_trips.csv joined to a zones polygon.")] = None,
    join_field: Annotated[str, Field(description='Common key between zones_path and value_csv. PFLOW uses "zone_id" (MFS-coded), "PRF_CODE" (prefecture), or similar.')] = "zone_id",
    n_classes: Annotated[int, Field(description="Number of choropleth bins.", ge=2, le=15)] = 5,
    mode: Annotated[Literal["quantile", "equal_interval", "natural_breaks", "pretty"], Field(description="Binning strategy.")] = "quantile",
    palette: Annotated[str, Field(description='Sequential colorbrewer palette, e.g. "YlOrRd", "Blues", "Viridis".')] = "YlOrRd",
    diverging: Annotated[bool, Field(description="Diverging color scheme pinned at a neutral midpoint, for signed data (net flux = arrivals minus departures). Symmetric class breaks around center; pair with a diverging palette (vik/RdBu/balance).")] = False,
    center: Annotated[float, Field(description="Neutral midpoint for diverging mode (e.g. 0). Ignored when diverging is False.")] = 0.0,
    label_field: Annotated[str | None, Field(description="Optional zones attribute to label each polygon with (e.g. a ward/prefecture name), drawn with a white halo for legibility.")] = None,
    title: Annotated[str | None, Field(description="Optional title rendered at the top of the figure.")] = None,
    legend: Annotated[bool, Field(description="Render a legend with class breaks.")] = True,
    basemap_paths: Annotated[list[str] | None, Field(description="Optional vector basemap layers drawn under the choropleth (e.g., coastline, rivers, prefecture borders).")] = None,
    basemap: Annotated[str, Field(description='Tile basemap drawn under the data for real-world context. Presets: "light" (neutral grey, best under choropleths), "dark", "streets" (OpenStreetMap), "imagery" (satellite); "none" for a plain white background. Any QuickMapServices source installed in the QGIS profile can be used as "qms:<id>" (e.g. "qms:opentopomap") — call qgis_list_basemaps for the ids. The old CARTO names (positron/dark_matter/voyager) still work as aliases. No API key needed.')] = "none",
    basemap_opacity: Annotated[float, Field(description="Opacity of the tile basemap, 0.0-1.0. Use 0.5-0.8 to mute it so the choropleth colors read on top.", ge=0.0, le=1.0)] = 1.0,
    width: Annotated[int, Field(description="Image width in pixels.", ge=200, le=8000)] = 1600,
    height: Annotated[int, Field(description="Image height in pixels.", ge=200, le=8000)] = 1200,
    dpi: Annotated[int, Field(description="Image DPI.", ge=72, le=600)] = 150,
    scale_bar: Annotated[bool, Field(description="Draw a metric scale bar in the lower-left of the PNG.")] = False,
    north_arrow: Annotated[bool, Field(description="Draw a north arrow in the upper-right of the PNG.")] = False,
    outline_color: Annotated[str | None, Field(description="Polygon stroke colour, #RGB or #RRGGBB. Omit to leave the symbol unchanged.")] = None,
    outline_width_mm: Annotated[float | None, Field(description="Polygon stroke width in mm, 0 to 5. 0 is a one-pixel hairline. Omit to leave the width unchanged.")] = None,
    fill_opacity: Annotated[float | None, Field(description="Symbol opacity, 0 to 1. Omit to leave it unchanged.")] = None,
    breaks: Annotated[list[float] | None, Field(description="Explicit class edges: first lower bound, then each upper bound. Length 2 to 16. mode, n_classes and center are ignored. Refused together with diverging. Values outside the outer edges are not drawn.")] = None,
    label_size_pt: Annotated[float | None, Field(description="Label size in points, above 0 and at most 72. Requires label_field. Omit for 9 pt.")] = None,
    label_font: Annotated[str | None, Field(description="Label font family. A missing family is listed in fonts_missing and the default font draws. Requires label_field.")] = None,
    label_color: Annotated[str | None, Field(description="Label text colour, #RGB or #RRGGBB. Requires label_field.")] = None,
    label_halo_mm: Annotated[float | None, Field(description="Label halo width in mm, 0 to 5. Requires label_field. Omit for 1 mm.")] = None,
    label_halo_color: Annotated[str | None, Field(description="Label halo colour, #RGB or #RRGGBB. Requires label_field. Omit for white.")] = None,
) -> ChoroplethResult:
    """Render a zone-level choropleth in one call. PFLOW workflow tool.

    When to use: any zone-aggregated visualization where each polygon gets
    a color from a numeric value. Replaces ``qgis_load_layer`` +
    ``qgis_style_graduated`` + ``qgis_render_map`` chain.

    Two data shapes supported:
    1. ``value_field`` is already an attribute on ``zones_path`` → render directly.
    2. ``value_csv`` is provided → left-join ``value_csv[join_field]`` to
       ``zones_path[join_field]``, then render. Mismatches surface in the
       response as ``join.n_unmatched``, never as silent zero values.

    PFLOW example: ``zones_path=polbnda_jpn_new.shp``,
    ``value_csv=zone_trips.csv``, ``value_field=total_trips``,
    ``join_field=zone_id``.

    Returns: ``ChoroplethResult`` with output path, breaks, min/max, and a
    ``join`` block (if value_csv was used) reporting matched vs unmatched.

    Chains into: ``qgis_figures_to_pptx``, ``qgis_batch_render``.
    """
    import csv as _csv

    from qgis_mcp_workflows.errors import ExecutorError, FieldNotFoundError, JoinError
    from qgis_mcp_workflows.executors import get_executor
    from qgis_mcp_workflows.figure_controls import (
        break_params,
        label_params,
        require_style_applied,
        symbol_params,
    )

    abs_zones = user_abs(zones_path)
    abs_output = user_abs(output_png)
    abs_basemaps = [user_abs(p) for p in (basemap_paths or [])]
    abs_csv = user_abs(value_csv) if value_csv else None
    if abs_csv is not None:
        _require_file("value_csv", abs_csv)

    value_dict: dict[str, float] | None = None
    if abs_csv is not None:
        with open(abs_csv, encoding="utf-8", newline="") as f:
            reader = _csv.DictReader(f)
            csv_columns = reader.fieldnames or []
            if value_field not in csv_columns:
                raise FieldNotFoundError(value_field, csv_columns)
            if join_field not in csv_columns:
                raise FieldNotFoundError(join_field, csv_columns)
            value_dict = {}
            for row in reader:
                key = row[join_field]
                raw = row[value_field]
                try:
                    value_dict[str(key)] = float(raw)
                except (TypeError, ValueError):
                    logger.warning(
                        "skipping non-numeric value in %s: %s=%r → %s=%r",
                        abs_csv, join_field, key, value_field, raw,
                    )

    params: dict = {
        "zones_path": abs_zones,
        "value_field": value_field,
        "output_png": abs_output,
        "value_dict": value_dict,
        "join_field": join_field,
        "n_classes": n_classes,
        "mode": mode,
        "palette": palette,
        "diverging": diverging,
        "center": center,
        "label_field": label_field,
        "title": title,
        "legend": legend,
        "basemap_paths": abs_basemaps,
        "basemap_spec": _resolve_basemap(basemap, basemap_opacity),
        "width": width,
        "height": height,
        "dpi": dpi,
        "scale_bar": scale_bar,
        "north_arrow": north_arrow,
    }
    sent = symbol_params(
        outline_color=outline_color,
        outline_width_mm=outline_width_mm,
        fill_opacity=fill_opacity,
    )
    sent.update(break_params(breaks, diverging=diverging))
    sent.update(label_params(
        label_field=label_field,
        label_size_pt=label_size_pt,
        label_font=label_font,
        label_color=label_color,
        label_halo_mm=label_halo_mm,
        label_halo_color=label_halo_color,
    ))
    params.update(sent)

    try:
        result = get_executor().dispatch("render_choropleth", params, timeout=60)
    except ExecutorError as err:
        if "JOIN_NO_MATCH" in str(err):
            raise JoinError(err.message) from err
        raise
    require_style_applied(result, sent, _executor_transport_name())

    join_block = None
    if value_dict is not None:
        join_block = JoinResult(
            csv=abs_csv or "",
            field=join_field,
            n_matched=result["n_matched"],
            n_unmatched=result["n_unmatched"],
        )
    return ChoroplethResult(
        output_path=result["output_path"],
        width=result["width"],
        height=result["height"],
        dpi=result["dpi"],
        extent=result["extent"],
        crs=result["crs"],
        n_layers=result["n_layers"],
        field=result["field"],
        n_classes=result["n_classes"],
        breaks=result["breaks"],
        mode=result["mode"],
        min_value=result["min_value"],
        max_value=result["max_value"],
        n_features=result["n_features"],
        join=join_block,
        diverging=result.get("diverging", diverging),
        center=result.get("center", center),
        diverging_one_sided=result.get("diverging_one_sided", False),
        basemap_attribution=result.get("basemap_attribution"),
        basemap_source=result.get("basemap_source"),
        style_applied=result.get("style_applied"),
        n_outside_breaks=result.get("n_outside_breaks"),
        fonts_missing=result.get("fonts_missing") or [],
    )


def _trajectory_label_column(
    label_field: str | None,
    columns: list[str],
    id_col: str,
    mode_col: str | None,
) -> tuple[str | None, bool]:
    """Layer field to label, and whether each feature must copy that CSV column.

    ``trip_id`` is always on the layer. ``mode`` is the layer name of ``mode_col``.
    ``speed_kmh`` is the movingpandas field. Any other name is copied as itself.
    """
    from qgis_mcp_workflows.errors import FieldNotFoundError

    if not label_field:
        return None, False
    if label_field in ("trip_id", id_col):
        return "trip_id", False
    if mode_col and label_field == mode_col:
        return "mode", False
    if label_field == "speed_kmh":
        return "speed_kmh", False
    if label_field not in columns:
        raise FieldNotFoundError(label_field, list(columns))
    return label_field, True


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_render_trajectory(
    input_path: Annotated[str, Field(description="Absolute path to a CSV (with lon, lat, datetime, trip_id columns by default — matches PFLOW trajectory schema) or GPX file.")],
    output_png: Annotated[str, Field(description="Absolute path for the output PNG.")],
    lon_col: Annotated[str, Field(description="Longitude column name in the CSV.")] = "lon",
    lat_col: Annotated[str, Field(description="Latitude column name in the CSV.")] = "lat",
    time_col: Annotated[str, Field(description="Datetime column name (ISO 8601 or PFLOW 'YYYY-MM-DD HH:MM:SS' string).")] = "datetime",
    id_col: Annotated[str, Field(description="Trajectory grouping column. Each unique value is one trajectory.")] = "trip_id",
    mode_col: Annotated[str | None, Field(description='Optional categorical column to color trajectories by (e.g., "transport_mode").')] = None,
    render_mode: Annotated[Literal["lines", "points", "heatmap"], Field(description="Visualization style.")] = "lines",
    sample_rate: Annotated[float, Field(description="Fraction of points to keep (1.0 = all, 0.01 = every 100th).", gt=0.0, le=1.0)] = 1.0,
    max_points: Annotated[int, Field(description="Hard cap on rendered points; exceeded → automatic downsample with response flag.", ge=1000)] = 500_000,
    basemap_paths: Annotated[list[str] | None, Field(description="Optional vector basemap layers drawn under trajectories.")] = None,
    basemap: Annotated[str, Field(description='Tile basemap drawn under the trajectories. Presets: "light", "dark", "streets", "imagery"; "none" for a plain white background. QuickMapServices as "qms:<id>".')] = "none",
    basemap_opacity: Annotated[float, Field(description="Opacity of the tile basemap, 0.0-1.0.", ge=0.0, le=1.0)] = 1.0,
    extent: Annotated[list[float] | None, Field(description="[lon_min, lat_min, lon_max, lat_max] in EPSG:4326. Clips before rendering.")] = None,
    width: Annotated[int, Field(description="Image width in pixels.", ge=200, le=8000)] = 1600,
    height: Annotated[int, Field(description="Image height in pixels.", ge=200, le=8000)] = 1200,
    dpi: Annotated[int, Field(description="Image DPI.", ge=72, le=600)] = 150,
    scale_bar: Annotated[bool, Field(description="Draw a metric scale bar in the lower-left of the PNG.")] = False,
    north_arrow: Annotated[bool, Field(description="Draw a north arrow in the upper-right of the PNG.")] = False,
    outline_color: Annotated[str | None, Field(description="Stroke colour, #RGB or #RRGGBB. On a line with no mode_col this is the line colour. On a point it is the marker outline. Omit to leave it unchanged.")] = None,
    outline_width_mm: Annotated[float | None, Field(description="Stroke width in mm, 0 to 5. 0 is a one-pixel hairline. Refused on a line that is coloured by mode_col. Omit to leave the width unchanged.")] = None,
    fill_opacity: Annotated[float | None, Field(description="Symbol opacity, 0 to 1. Omit to leave it unchanged. Refused for heatmap.")] = None,
    label_field: Annotated[str | None, Field(description="Label trip_id, mode (when mode_col is set), speed_kmh (when movingpandas ran), another CSV column, or a GPX field. Omit to draw no labels.")] = None,
    label_size_pt: Annotated[float | None, Field(description="Label size in points, above 0 and at most 72. Requires label_field. Omit for 9 pt.")] = None,
    label_font: Annotated[str | None, Field(description="Label font family. A missing family is listed in fonts_missing and the default font draws. Requires label_field.")] = None,
    label_color: Annotated[str | None, Field(description="Label text colour, #RGB or #RRGGBB. Requires label_field.")] = None,
    label_halo_mm: Annotated[float | None, Field(description="Label halo width in mm, 0 to 5. Requires label_field. Omit for 1 mm.")] = None,
    label_halo_color: Annotated[str | None, Field(description="Label halo colour, #RGB or #RRGGBB. Requires label_field. Omit for white.")] = None,
) -> TrajectoryResult:
    """Render trajectory data from CSV/GPX. PFLOW/GUFM workflow tool.

    When to use: visualizing GPS-style point sequences. Defaults match
    PFLOW trajectory CSV schema (``lon, lat, datetime, trip_id,
    transport_mode``). PFLOW files are large (3M+ rows, ~1 GB each); use
    ``sample_rate`` and ``extent`` to keep renders fast.

    If ``movingpandas`` and the QGIS Trajectools plugin are installed,
    auto-uses them for richer rendering (speed bins, stop detection); else
    falls back to plain line/point rendering. Reports which path was taken
    via ``used_movingpandas``.

    Returns: ``TrajectoryResult`` with totals, rendered count, downsample
    flag, observed time range, modes seen.

    Chains into: ``qgis_figures_to_pptx``.
    """
    import csv as _csv

    from qgis_mcp_workflows.errors import (
        EmptyAfterFilterError,
        FieldNotFoundError,
        InvalidArgumentError,
    )
    from qgis_mcp_workflows.executors import get_executor
    from qgis_mcp_workflows.figure_controls import control_params, echoed_style

    sent = control_params(
        outline_color=outline_color, outline_width_mm=outline_width_mm,
        fill_opacity=fill_opacity, label_field=label_field,
        label_size_pt=label_size_pt, label_font=label_font, label_color=label_color,
        label_halo_mm=label_halo_mm, label_halo_color=label_halo_color,
        track_label_field=True,
    )
    symbol_set = (
        outline_color is not None or outline_width_mm is not None or fill_opacity is not None
    )
    if render_mode == "heatmap" and symbol_set:
        raise InvalidArgumentError(
            "heatmap has no stroke or opacity to set.",
            next_step='use render_mode="lines" or render_mode="points"',
        )
    if (
        render_mode == "lines"
        and mode_col
        and (outline_color is not None or outline_width_mm is not None)
    ):
        raise InvalidArgumentError(
            "outline_color and outline_width_mm replace the mode colours on a line trajectory.",
            next_step='omit mode_col, or use render_mode="points" where the outline is the marker stroke',
        )

    abs_input = user_abs(input_path)
    _require_file("input_path", abs_input)
    abs_output = user_abs(output_png)
    abs_basemaps = [user_abs(p) for p in (basemap_paths or [])]

    # GPX path: skip CSV parse, hand path through to plugin's OGR loader.
    if abs_input.lower().endswith(".gpx"):
        params: dict = {
            "input_path": abs_input,
            "output_png": abs_output,
            "render_mode": render_mode,
            "basemap_paths": abs_basemaps,
            "basemap_spec": _resolve_basemap(basemap, basemap_opacity),
            "extent": list(extent) if extent is not None else None,
            "width": width,
            "height": height,
            "dpi": dpi,
            "features": None,
            "mode_col": mode_col,
            "used_movingpandas": False,
            "speed_field": None,
            "scale_bar": scale_bar,
            "north_arrow": north_arrow,
        }
        params.update(sent)
        result = get_executor().dispatch("render_trajectory", params, timeout=120)
        style_applied, fonts_missing = echoed_style(result, sent, _executor_transport_name())
        return TrajectoryResult(
            output_path=result["output_path"],
            width=result["width"], height=result["height"], dpi=result["dpi"],
            extent=result["extent"], crs=result["crs"], n_layers=result["n_layers"],
            n_trajectories=result["n_trajectories"],
            n_points_total=result["n_points_total"],
            n_points_rendered=result["n_points_rendered"],
            downsampled=result["downsampled"],
            time_range=result.get("time_range"),
            modes=result.get("modes"),
            used_movingpandas=result.get("used_movingpandas", False),
            basemap_attribution=result.get("basemap_attribution"),
            basemap_source=result.get("basemap_source"),
            style_applied=style_applied,
            fonts_missing=fonts_missing,
        )

    # CSV path: parse + validate columns MCP-side.
    with open(abs_input, encoding="utf-8", newline="") as f:
        reader = _csv.DictReader(f)
        columns = reader.fieldnames or []
        for required in (lon_col, lat_col, time_col, id_col):
            if required not in columns:
                raise FieldNotFoundError(required, columns)
        if mode_col is not None and mode_col not in columns:
            raise FieldNotFoundError(mode_col, columns)
        layer_label, copy_label = _trajectory_label_column(label_field, columns, id_col, mode_col)
        rows = list(reader)

    n_points_total = len(rows)

    # Apply extent clip first (caller's filter), then sampling.
    if extent is not None:
        xmin, ymin, xmax, ymax = extent
        kept = []
        for row in rows:
            try:
                lon = float(row[lon_col])
                lat = float(row[lat_col])
            except (TypeError, ValueError):
                continue
            if xmin <= lon <= xmax and ymin <= lat <= ymax:
                kept.append(row)
        rows = kept
        if not rows:
            raise EmptyAfterFilterError(
                f"0 rows after extent clip [{xmin}, {ymin}, {xmax}, {ymax}]"
            )

    # Sampling: stride by 1/sample_rate, then cap by max_points.
    downsampled = False
    if sample_rate < 1.0:
        stride = max(1, round(1.0 / sample_rate))
        rows = rows[::stride]
        if not rows:
            raise EmptyAfterFilterError(
                f"0 rows after sample_rate={sample_rate} (stride={stride})"
            )
    if len(rows) > max_points:
        stride2 = -(-len(rows) // max_points)  # ceil division
        rows = rows[::stride2]
        downsampled = True

    # Build feature list — small dicts, JSON-safe over the socket.
    features: list[dict] = []
    modes_seen: set[str] = set()
    time_min: str | None = None
    time_max: str | None = None
    for row in rows:
        try:
            lon = float(row[lon_col])
            lat = float(row[lat_col])
        except (TypeError, ValueError):
            continue
        ts = row.get(time_col, "")
        if time_min is None or (ts and ts < time_min):
            time_min = ts
        if time_max is None or (ts and ts > time_max):
            time_max = ts
        feat: dict = {
            "trip_id": str(row[id_col]),
            "lon": lon,
            "lat": lat,
            "datetime": ts,
        }
        if mode_col is not None:
            mode_val = row.get(mode_col, "")
            feat["mode"] = mode_val
            if mode_val:
                modes_seen.add(mode_val)
        if copy_label and layer_label is not None:
            feat[layer_label] = row.get(label_field, "")
        features.append(feat)

    if not features:
        raise EmptyAfterFilterError("0 valid rows after numeric coercion")

    # movingpandas integration: speed-binned line rendering only.
    used_mp = False
    speed_field: str | None = None
    if _HAS_MP and render_mode == "lines" and mode_col is None:
        try:
            import movingpandas as mp  # uses sys.modules; tests patch this in
            speeds = _compute_movingpandas_speeds(mp, features)
            if speeds is not None and len(speeds) == len(features):
                for feat, sp in zip(features, speeds, strict=False):
                    feat["speed_kmh"] = sp
                used_mp = True
                speed_field = "speed_kmh"
        except Exception:
            logger.warning("movingpandas integration failed, falling back", exc_info=True)

    n_trajectories = len({f["trip_id"] for f in features})
    time_range = [time_min, time_max] if (time_min and time_max) else None
    modes_list = sorted(modes_seen) if modes_seen else None

    params = {
        "input_path": abs_input,
        "output_png": abs_output,
        "render_mode": render_mode,
        "basemap_paths": abs_basemaps,
        "basemap_spec": _resolve_basemap(basemap, basemap_opacity),
        "extent": list(extent) if extent is not None else None,
        "width": width,
        "height": height,
        "dpi": dpi,
        "features": features,
        "mode_col": mode_col,
        "used_movingpandas": used_mp,
        "speed_field": speed_field,
        "scale_bar": scale_bar,
        "north_arrow": north_arrow,
    }
    if layer_label is not None:
        sent["label_field"] = layer_label
    params.update(sent)
    result = get_executor().dispatch("render_trajectory", params, timeout=120)
    style_applied, fonts_missing = echoed_style(result, sent, _executor_transport_name())
    return TrajectoryResult(
        output_path=result["output_path"],
        width=result["width"], height=result["height"], dpi=result["dpi"],
        extent=result["extent"], crs=result["crs"], n_layers=result["n_layers"],
        n_trajectories=result.get("n_trajectories", n_trajectories),
        n_points_total=result.get("n_points_total", n_points_total),
        n_points_rendered=result.get("n_points_rendered", len(features)),
        downsampled=result.get("downsampled", downsampled),
        time_range=result.get("time_range", time_range),
        modes=result.get("modes", modes_list),
        used_movingpandas=result.get("used_movingpandas", used_mp),
        basemap_attribution=result.get("basemap_attribution"),
        basemap_source=result.get("basemap_source"),
        style_applied=style_applied,
        fonts_missing=fonts_missing,
    )


def _compute_movingpandas_speeds(mp, features: list[dict]) -> list[float] | None:
    """Build a TrajectoryCollection and return per-point speeds in km/h.

    Returns None if movingpandas can't produce a length-matched speed series.
    """
    try:
        import pandas as pd

        df = pd.DataFrame(features)
        df["datetime"] = pd.to_datetime(df["datetime"])
        try:
            import geopandas as gpd
            from shapely.geometry import Point

            gdf = gpd.GeoDataFrame(
                df,
                geometry=[Point(lon, lat) for lon, lat in zip(df["lon"], df["lat"], strict=False)],
                crs="EPSG:4326",
            )
            tc = mp.TrajectoryCollection(gdf, traj_id_col="trip_id", t="datetime")
        except Exception:
            # Tests patch in a fake mp.TrajectoryCollection that accepts anything;
            # real movingpandas requires geopandas, which is bundled with the
            # [trajectory] extra. Fall through to a permissive constructor for the
            # test path.
            tc = mp.TrajectoryCollection(df, traj_id_col="trip_id", t="datetime")
        try:
            tc.add_speed(overwrite=True, units=("km", "h"), name="speed_kmh")
        except TypeError:
            tc.add_speed()  # fakes may accept no kwargs
        point_gdf = tc.to_point_gdf()
        col = "speed_kmh" if "speed_kmh" in point_gdf.columns else "speed"
        if col not in point_gdf.columns:
            return None
        speeds = [float(v) if v == v else 0.0 for v in point_gdf[col].tolist()]
        return speeds
    except Exception:
        logger.warning("movingpandas speed computation failed", exc_info=True)
        return None


def _aggregate_link_density(
    csv_paths: list,
    link_id_col: str,
    aggregation: str,
    value_col: str | None,
) -> tuple[dict[str, float], int]:
    """Stream-aggregate trajectory CSVs into a {link_id → density} dict.

    Returns (density_dict, n_rows_read). Streaming: never holds more than one
    row in memory beyond the accumulator. Non-numeric values in value_col are
    skipped silently (logged at WARNING) so a few bad rows don't kill the run.

    Raises:
        FieldNotFoundError: if link_id_col or value_col is missing from any CSV.
        InvalidArgumentError: if aggregation='sum' but value_col is None.
    """
    import csv as _csv

    from qgis_mcp_workflows.errors import FieldNotFoundError

    if aggregation == "sum" and value_col is None:
        raise InvalidArgumentError("aggregation='sum' requires value_col to be set.")
    if aggregation not in ("count", "sum"):
        raise InvalidArgumentError(f"Unknown aggregation: {aggregation!r}. Use 'count' or 'sum'.")

    density: dict[str, float] = {}
    n_rows = 0

    for path in csv_paths:
        _require_file("trajectory_csvs", path)
        with open(path, encoding="utf-8", newline="") as f:
            reader = _csv.DictReader(f)
            columns = reader.fieldnames or []
            if link_id_col not in columns:
                raise FieldNotFoundError(link_id_col, columns)
            if value_col is not None and value_col not in columns:
                raise FieldNotFoundError(value_col, columns)

            for row in reader:
                n_rows += 1
                link_id = row[link_id_col]
                if not link_id:
                    continue
                if aggregation == "count":
                    density[link_id] = density.get(link_id, 0.0) + 1.0
                else:  # sum
                    raw = row[value_col]  # type: ignore[index]
                    try:
                        val = float(raw)
                    except (TypeError, ValueError):
                        continue
                    if val != val:  # NaN check
                        continue
                    density[link_id] = density.get(link_id, 0.0) + val

    return density, n_rows


def _read_load_csv(path: str, link_id_col: str, volume_col: str) -> tuple[dict[str, float], int]:
    """Read a pre-aggregated link-volume CSV (from qgis_assign_section_load)."""
    import csv as _csv

    from qgis_mcp_workflows.errors import FieldNotFoundError

    _require_file("load_csv", path)
    density: dict[str, float] = {}
    with open(path, encoding="utf-8", newline="") as f:
        reader = _csv.DictReader(f)
        columns = reader.fieldnames or []
        if link_id_col not in columns:
            raise FieldNotFoundError(link_id_col, columns)
        if volume_col not in columns:
            raise FieldNotFoundError(volume_col, columns)
        n_rows = 0
        for row in reader:
            n_rows += 1
            key = row[link_id_col]
            if not key:
                continue
            try:
                density[str(key)] = density.get(str(key), 0.0) + float(row[volume_col])
            except (TypeError, ValueError):
                continue
    return density, n_rows


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_render_od_flows(
    od_csv: Annotated[str, Field(description="Absolute path to a long-format OD CSV. PFLOW schema: origin, destination, trip_count, avg_distance_km.")],
    zones_layer_path: Annotated[str, Field(description="Absolute path to a polygon layer with one feature per zone, keyed by zone_id_field.")],
    output_png: Annotated[str, Field(description="Absolute path for the output PNG.")],
    origin_col: Annotated[str, Field(description="Origin zone column in od_csv.")] = "origin",
    dest_col: Annotated[str, Field(description="Destination zone column in od_csv.")] = "destination",
    value_col: Annotated[str, Field(description="Flow magnitude column. Arc widths scale linearly with this.")] = "trip_count",
    zone_id_field: Annotated[str, Field(description="Zone identifier field on zones_layer_path. Must match origin_col / dest_col values.")] = "zone_id",
    top_n: Annotated[int | None, Field(description="Render only the top-N flows by value. None renders all matched flows.")] = None,
    arc_style: Annotated[Literal["line", "arrow", "curved"], Field(description='Arc rendering: "line" (straight, default), "arrow" (directional), or "curved" (directional bezier). Arrows/curves scale width + head with flow.')] = "line",
    basemap_paths: Annotated[list[str] | None, Field(description="Optional vector basemap layers drawn under arcs.")] = None,
    basemap: Annotated[str, Field(description='Tile basemap drawn under the arcs for real-world context. Presets: "light" (neutral grey, best under choropleths), "dark", "streets" (OpenStreetMap), "imagery" (satellite); "none" for a plain white background. Any QuickMapServices source installed in the QGIS profile can be used as "qms:<id>" (e.g. "qms:opentopomap") — call qgis_list_basemaps for the ids. The old CARTO names (positron/dark_matter/voyager) still work as aliases. No API key needed.')] = "none",
    basemap_opacity: Annotated[float, Field(description="Opacity of the tile basemap, 0.0-1.0.", ge=0.0, le=1.0)] = 1.0,
    label_field: Annotated[str | None, Field(description='Haloed line label. OD memory-layer fields: "origin", "destination", "trip_count".')] = None,
    width: Annotated[int, Field(description="Image width in pixels.", ge=200, le=8000)] = 1600,
    height: Annotated[int, Field(description="Image height in pixels.", ge=200, le=8000)] = 1200,
    dpi: Annotated[int, Field(description="Image DPI.", ge=72, le=600)] = 150,
    scale_bar: Annotated[bool, Field(description="Draw a metric scale bar in the lower-left of the PNG.")] = False,
    north_arrow: Annotated[bool, Field(description="Draw a north arrow in the upper-right of the PNG.")] = False,
    outline_color: Annotated[str | None, Field(description="Line or arrow colour, #RGB or #RRGGBB. Omit to leave #1f78b4.")] = None,
    outline_width_mm: Annotated[float | None, Field(description="Constant stroke width in mm, 0 to 5. Omit to keep the width scaled by flow.")] = None,
    fill_opacity: Annotated[float | None, Field(description="Symbol opacity, 0 to 1. Omit to leave it unchanged.")] = None,
    label_size_pt: Annotated[float | None, Field(description="Label size in points, above 0 and at most 72. Requires label_field. Omit for 8 pt.")] = None,
    label_font: Annotated[str | None, Field(description="Label font family. A missing family is listed in fonts_missing and the default font draws. Requires label_field.")] = None,
    label_color: Annotated[str | None, Field(description="Label text colour, #RGB or #RRGGBB. Requires label_field.")] = None,
    label_halo_mm: Annotated[float | None, Field(description="Label halo width in mm, 0 to 5. Requires label_field. Omit for 1 mm.")] = None,
    label_halo_color: Annotated[str | None, Field(description="Label halo colour, #RGB or #RRGGBB. Requires label_field. Omit for white.")] = None,
) -> ODFlowResult:
    """Render origin-destination arcs over a zones layer. PFLOW workflow tool.

    When to use: any "flows between regions" visualization. PFLOW example:
    ``od_csv=truck/run_*/od_flows.csv``,
    ``zones_layer_path=polbnda_jpn_new.shp``, ``zone_id_field=PRF_CODE``.

    PFLOW reality: multiple zone-id systems coexist (MFS##, PRF##, Z##) in
    different files. The caller must align ``od_csv[origin_col / dest_col]``
    with ``zones_layer[zone_id_field]``. Mismatches surface as
    ``n_unmatched_origins`` / ``n_unmatched_destinations`` — loud, not
    silent zero-flow renders.

    Returns: ``ODFlowResult`` with rendered count, max flow, and unmatched
    counts on each side.

    Chains into: ``qgis_figures_to_pptx``.
    """
    import csv as _csv

    from qgis_mcp_workflows.errors import FieldNotFoundError
    from qgis_mcp_workflows.executors import get_executor
    from qgis_mcp_workflows.figure_controls import control_params, echoed_style

    sent = control_params(
        outline_color=outline_color, outline_width_mm=outline_width_mm,
        fill_opacity=fill_opacity, label_field=label_field,
        label_size_pt=label_size_pt, label_font=label_font, label_color=label_color,
        label_halo_mm=label_halo_mm, label_halo_color=label_halo_color,
    )

    abs_od = user_abs(od_csv)
    _require_file("od_csv", abs_od)
    abs_zones = user_abs(zones_layer_path)
    abs_output = user_abs(output_png)
    abs_basemaps = [user_abs(p) for p in (basemap_paths or [])]
    basemap_spec = _resolve_basemap(basemap, basemap_opacity)

    with open(abs_od, encoding="utf-8", newline="") as f:
        reader = _csv.DictReader(f)
        columns = reader.fieldnames or []
        for required in (origin_col, dest_col, value_col):
            if required not in columns:
                raise FieldNotFoundError(required, columns)
        flows: list[dict] = []
        for row in reader:
            try:
                value = float(row[value_col])
            except (TypeError, ValueError):
                logger.warning("skipping non-numeric flow value: %s", row)
                continue
            flows.append({
                "origin": str(row[origin_col]),
                "destination": str(row[dest_col]),
                "value": value,
            })

    # Sort descending by value so plugin can compute max_flow up front and so
    # top_n picks the largest. Stable sort keeps tie-breaks deterministic.
    flows.sort(key=lambda f: f["value"], reverse=True)
    if top_n is not None and top_n > 0:
        flows = flows[:top_n]

    params = {
        "zones_path": abs_zones,
        "output_png": abs_output,
        "flows": flows,
        "zone_id_field": zone_id_field,
        "arc_style": arc_style,
        "basemap_paths": abs_basemaps,
        "basemap_spec": basemap_spec,
        "label_field": label_field,
        "width": width,
        "height": height,
        "dpi": dpi,
        "scale_bar": scale_bar,
        "north_arrow": north_arrow,
    }
    params.update(sent)
    result = get_executor().dispatch("render_od_flows", params, timeout=60)
    style_applied, fonts_missing = echoed_style(result, sent, _executor_transport_name())
    return ODFlowResult(
        output_path=result["output_path"],
        width=result["width"], height=result["height"], dpi=result["dpi"],
        extent=result["extent"], crs=result["crs"], n_layers=result["n_layers"],
        n_flows=result["n_flows"],
        n_flows_rendered=result["n_flows_rendered"],
        n_zones=result["n_zones"],
        max_flow=result["max_flow"],
        min_flow_rendered=result["min_flow_rendered"],
        n_unmatched_origins=result["n_unmatched_origins"],
        n_unmatched_destinations=result["n_unmatched_destinations"],
        basemap_attribution=result.get("basemap_attribution"),
        basemap_source=result.get("basemap_source"),
        style_applied=style_applied,
        fonts_missing=fonts_missing,
    )


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_render_link_density(
    drm_network_path: Annotated[str, Field(description="Absolute path to the pre-built DRM network GeoPackage. Build once via scripts/build_drm_network.py.")],
    output_png: Annotated[str, Field(description="Absolute path for the output PNG.")],
    trajectory_csvs: Annotated[list[str] | None, Field(description="One or more PFLOW trajectory CSV paths. Each must contain link_id_col. Streamed (not loaded fully); safe for multi-GB inputs. Mutually exclusive with load_csv.")] = None,
    load_csv: Annotated[str | None, Field(description="Pre-aggregated link volumes from qgis_assign_section_load. Columns: link_id_col + volume_col. Mutually exclusive with trajectory_csvs.")] = None,
    link_id_col: Annotated[str, Field(description="Join column on the trajectory/load CSV and the DRM layer.")] = "link_id",
    aggregation: Annotated[Literal["count", "sum"], Field(description="Per-link aggregation for trajectory_csvs. Ignored when load_csv is set.")] = "count",
    value_col: Annotated[str | None, Field(description="Numeric column to sum (trajectory_csvs + aggregation='sum'), or the volume column on load_csv (default 'volume').")] = None,
    n_classes: Annotated[int, Field(description="Number of graduated bins for symbology.", ge=2, le=15)] = 7,
    mode: Annotated[Literal["quantile", "equal_interval", "natural_breaks", "pretty"], Field(description="Binning strategy for graduated styling.")] = "quantile",
    palette: Annotated[str, Field(description='Sequential colorbrewer palette, e.g. "YlOrRd", "Blues", "Viridis".')] = "YlOrRd",
    min_density: Annotated[float, Field(description="Drop links with density below this. Use to denoise rare-traffic links.", ge=0.0)] = 1.0,
    top_n: Annotated[int | None, Field(description="Render only the top-N densest links. None = all matched links.")] = None,
    extent: Annotated[list[float] | None, Field(description="Render extent [xmin, ymin, xmax, ymax] in EPSG:4326. If omitted, uses DRM layer extent.")] = None,
    basemap_paths: Annotated[list[str] | None, Field(description="Optional vector basemap layers drawn under links.")] = None,
    basemap: Annotated[str, Field(description='Tile basemap drawn under the links for real-world context. Presets: "light" (neutral grey, best under choropleths), "dark", "streets" (OpenStreetMap), "imagery" (satellite); "none" for a plain white background. Any QuickMapServices source installed in the QGIS profile can be used as "qms:<id>" (e.g. "qms:opentopomap") — call qgis_list_basemaps for the ids. The old CARTO names (positron/dark_matter/voyager) still work as aliases. No API key needed.')] = "none",
    basemap_opacity: Annotated[float, Field(description="Opacity of the tile basemap, 0.0-1.0.", ge=0.0, le=1.0)] = 1.0,
    label_field: Annotated[str | None, Field(description="Haloed line label. Pass the density field name (or 'density') to label each link with its volume.")] = None,
    width: Annotated[int, Field(description="Image width in pixels.", ge=200, le=8000)] = 1600,
    height: Annotated[int, Field(description="Image height in pixels.", ge=200, le=8000)] = 1200,
    dpi: Annotated[int, Field(description="Image DPI.", ge=72, le=600)] = 150,
    scale_bar: Annotated[bool, Field(description="Draw a metric scale bar in the lower-left of the PNG.")] = False,
    north_arrow: Annotated[bool, Field(description="Draw a north arrow in the upper-right of the PNG.")] = False,
    outline_color: Annotated[str | None, Field(description="Line colour, #RGB or #RRGGBB. When set, replaces the density ramp. Omit to keep the palette.")] = None,
    outline_width_mm: Annotated[float | None, Field(description="Line width in mm, 0 to 5. 0 is a one-pixel hairline. Omit to leave 0.6 mm.")] = None,
    fill_opacity: Annotated[float | None, Field(description="Symbol opacity, 0 to 1. Omit to leave it unchanged.")] = None,
    label_size_pt: Annotated[float | None, Field(description="Label size in points, above 0 and at most 72. Requires label_field. Omit for 7 pt.")] = None,
    label_font: Annotated[str | None, Field(description="Label font family. A missing family is listed in fonts_missing and the default font draws. Requires label_field.")] = None,
    label_color: Annotated[str | None, Field(description="Label text colour, #RGB or #RRGGBB. Requires label_field.")] = None,
    label_halo_mm: Annotated[float | None, Field(description="Label halo width in mm, 0 to 5. Requires label_field. Omit for 1 mm.")] = None,
    label_halo_color: Annotated[str | None, Field(description="Label halo colour, #RGB or #RRGGBB. Requires label_field. Omit for white.")] = None,
) -> LinkDensityResult:
    """Render a DRM-link traffic-density choropleth from PFLOW trajectories. v2 workflow tool.

    When to use: visualizing where in the road network traffic concentrates,
    aggregated over potentially many GB of trajectory CSVs. Major upgrade
    over `qgis_render_trajectory`'s raw GPS scatter when you care about
    network-level density rather than individual paths.

    Prerequisite: `assets/drm_network.gpkg` must exist (one-time build via
    `scripts/build_drm_network.py`). The tool raises ``DRMNetworkNotFoundError``
    with the exact build command if missing.

    Big-data discipline: trajectory CSVs are streamed row-by-row, never
    loaded fully. Aggregation happens MCP-side; only the per-link totals
    (typically <100k entries) are sent to the plugin.

    Returns: ``LinkDensityResult`` — totals, matched/unmatched counts,
    resolved breaks, min/max density.

    Chains into: ``qgis_figures_to_pptx``.
    """
    from qgis_mcp_workflows.errors import (
        DRMNetworkNotFoundError,
        EmptyAfterFilterError,
    )
    from qgis_mcp_workflows.executors import get_executor
    from qgis_mcp_workflows.figure_controls import control_params, echoed_style

    sent = control_params(
        outline_color=outline_color, outline_width_mm=outline_width_mm,
        fill_opacity=fill_opacity, label_field=label_field,
        label_size_pt=label_size_pt, label_font=label_font, label_color=label_color,
        label_halo_mm=label_halo_mm, label_halo_color=label_halo_color,
    )

    abs_drm = user_abs(drm_network_path)
    abs_output = user_abs(output_png)
    abs_basemaps = [user_abs(p) for p in (basemap_paths or [])]
    basemap_spec = _resolve_basemap(basemap, basemap_opacity)

    if not os.path.exists(abs_drm):
        raise DRMNetworkNotFoundError(abs_drm)

    if load_csv and trajectory_csvs:
        raise InvalidArgumentError("Pass trajectory_csvs or load_csv, not both.")
    if load_csv:
        density, n_rows_total = _read_load_csv(
            user_abs(load_csv),
            link_id_col=link_id_col,
            volume_col=value_col or "volume",
        )
        aggregation = "sum"
        value_col = value_col or "volume"
    elif trajectory_csvs:
        abs_csvs = [user_abs(p) for p in trajectory_csvs]
        density, n_rows_total = _aggregate_link_density(
            csv_paths=abs_csvs,
            link_id_col=link_id_col,
            aggregation=aggregation,
            value_col=value_col,
        )
    else:
        raise InvalidArgumentError("qgis_render_link_density requires trajectory_csvs or load_csv.")

    n_points_total = int(sum(density.values())) if aggregation == "count" else n_rows_total

    if min_density > 0.0:
        density = {k: v for k, v in density.items() if v >= min_density}

    if top_n is not None and top_n > 0:
        sorted_items = sorted(density.items(), key=lambda kv: kv[1], reverse=True)[:top_n]
        density = dict(sorted_items)

    if not density:
        raise EmptyAfterFilterError(
            f"0 links left after min_density={min_density}, top_n={top_n}. "
            f"Aggregated {len(density)} links from {n_rows_total} rows."
        )

    params: dict = {
        "density": density,
        "drm_network_path": abs_drm,
        "output_png": abs_output,
        "link_id_col": link_id_col,
        "aggregation": aggregation,
        "value_col": value_col,
        "n_classes": n_classes,
        "mode": mode,
        "palette": palette,
        "extent": list(extent) if extent is not None else None,
        "basemap_paths": abs_basemaps,
        "basemap_spec": basemap_spec,
        "label_field": label_field,
        "width": width,
        "height": height,
        "dpi": dpi,
        "scale_bar": scale_bar,
        "north_arrow": north_arrow,
    }
    params.update(sent)
    result = get_executor().dispatch("render_link_density", params, timeout=120)
    style_applied, fonts_missing = echoed_style(result, sent, _executor_transport_name())

    return LinkDensityResult(
        output_path=result["output_path"],
        width=result["width"], height=result["height"], dpi=result["dpi"],
        extent=result["extent"], crs=result["crs"], n_layers=result["n_layers"],
        n_trajectory_rows_total=n_rows_total,
        n_points_total=n_points_total,
        n_links_with_traffic=result["n_links_with_traffic"],
        n_links_rendered=result["n_links_rendered"],
        n_unmatched_link_ids=result["n_unmatched_link_ids"],
        density_field=result["density_field"],
        breaks=result["breaks"],
        mode=result["mode"],
        min_density=result["min_density"],
        max_density=result["max_density"],
        aggregation=aggregation,
        basemap_attribution=result.get("basemap_attribution"),
        basemap_source=result.get("basemap_source"),
        style_applied=style_applied,
        fonts_missing=fonts_missing,
    )


class SectionLoadResult(BaseModel):
    output_csv: str
    n_od: int
    n_assigned: int
    n_unassigned: int
    n_unmatched_origins: int
    n_unmatched_destinations: int
    n_links_with_load: int
    n_nodes: int
    n_edges: int


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_assign_section_load(
    od_csv: Annotated[str, Field(description="Long-format OD CSV (origin, destination, value).")],
    network_path: Annotated[str, Field(description="Line network as GeoJSON or GeoPackage (DRM). Endpoints become graph nodes unless from_node/to_node fields are set.")],
    output_csv: Annotated[str, Field(description="Absolute path for the link_id,volume CSV. Feed this to qgis_render_link_density(load_csv=...).")],
    zones_path: Annotated[str | None, Field(description="Polygon/point layer used to snap OD ids to nearest network nodes via centroids. Omit if origin/dest already match graph node ids.")] = None,
    origin_col: Annotated[str, Field(description="Origin column in od_csv.")] = "origin",
    dest_col: Annotated[str, Field(description="Destination column in od_csv.")] = "destination",
    value_col: Annotated[str, Field(description="OD volume column.")] = "trip_count",
    zone_id_field: Annotated[str, Field(description="Zone id field on zones_path.")] = "zone_id",
    link_id_field: Annotated[str, Field(description="Link id field on the network.")] = "link_id",
    from_node_field: Annotated[str | None, Field(description="Optional from-node field; if omitted, nodes are rounded line endpoints.")] = None,
    to_node_field: Annotated[str | None, Field(description="Optional to-node field.")] = None,
) -> SectionLoadResult:
    """All-or-nothing assignment of OD volumes onto a road network.

    When to use: turn an OD matrix into section loads (link volumes) for
    ``qgis_render_link_density``. Shortest-path assignment via networkx
    (``uv sync --extra network``). Zones snap to the nearest network node.

    Returns: ``SectionLoadResult`` with the volume CSV path and assignment
    counts. Unroutable OD pairs increment ``n_unassigned`` instead of failing.

    Chains into: ``qgis_render_link_density(load_csv=output_csv)``.
    """
    from qgis_mcp_workflows.errors import FieldNotFoundError
    from qgis_mcp_workflows.section_load import (
        assign_aon,
        load_network,
        load_zone_centroids,
        read_od_csv,
        snap_to_nodes,
        write_volume_csv,
    )

    abs_od = user_abs(od_csv)
    _require_file("od_csv", abs_od)
    abs_net = user_abs(network_path)
    _require_file("network_path", abs_net)
    abs_out = user_abs(output_csv)
    rows, columns = read_od_csv(abs_od)
    for required in (origin_col, dest_col, value_col):
        if required not in columns:
            raise FieldNotFoundError(required, columns)

    graph, node_xy = load_network(
        abs_net,
        link_id_field=link_id_field,
        from_node_field=from_node_field,
        to_node_field=to_node_field,
    )
    if zones_path:
        centroids = load_zone_centroids(user_abs(zones_path), zone_id_field=zone_id_field)
        snapped = snap_to_nodes(centroids, node_xy)
        origin_nodes = dest_nodes = snapped
    else:
        # OD ids are already graph node keys.
        identity = {str(row[origin_col]): str(row[origin_col]) for row in rows}
        identity.update({str(row[dest_col]): str(row[dest_col]) for row in rows})
        origin_nodes = dest_nodes = identity

    volumes, stats = assign_aon(
        graph,
        rows,
        origin_nodes=origin_nodes,
        dest_nodes=dest_nodes,
        origin_col=origin_col,
        dest_col=dest_col,
        value_col=value_col,
    )
    write_volume_csv(abs_out, volumes, link_id_col=link_id_field)
    return SectionLoadResult(output_csv=abs_out, **stats)


class RouteResult(BaseModel):
    output_csv: str
    n_trips: int
    n_legs: int
    n_routed: int
    n_straight: int
    n_points: int
    network_path: str


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_route_on_network(
    input_csv: Annotated[str, Field(description="Stop/point CSV. Consecutive rows per trip_id (ordered by seq) become legs.")],
    network_path: Annotated[str, Field(description="Road network: GUFM drm_inner_tokyo.tsv, or a line GeoJSON/GeoPackage with link_id.")],
    output_csv: Annotated[str, Field(description="Routed point CSV (trip_id,seq,lon,lat,mode,datetime,link_id) for qgis_render_trajectory.")],
    rail_network_path: Annotated[str | None, Field(description="Optional rail TSV/GeoJSON. Legs whose mode is RAIL/TRAIN use this instead of the road network.")] = None,
    id_col: Annotated[str, Field(description="Trip grouping column. If missing, all rows are one trip.")] = "trip_id",
    seq_col: Annotated[str, Field(description="Order column within a trip.")] = "seq",
    lon_col: Annotated[str, Field(description="Longitude column.")] = "lon",
    lat_col: Annotated[str, Field(description="Latitude column.")] = "lat",
    mode_col: Annotated[str | None, Field(description="Mode column (destination of each leg). Default CAR when absent.")] = "mode",
    time_col: Annotated[str | None, Field(description="Optional clock/datetime column (e.g. GUFM hero_stops 'clock').")] = None,
    max_snap_km: Annotated[float, Field(description="If either end is farther than this from the network, the leg stays a straight line.", gt=0.0, le=50.0)] = 3.0,
    link_id_field: Annotated[str, Field(description="link_id field when network_path is GeoJSON/GPKG.")] = "link_id",
    from_node_field: Annotated[str | None, Field(description="Optional from-node field on a GeoJSON/GPKG network.")] = None,
    to_node_field: Annotated[str | None, Field(description="Optional to-node field on a GeoJSON/GPKG network.")] = None,
) -> RouteResult:
    """Snap consecutive stops onto DRM/rail and write a routed trajectory CSV.

    When to use: GUFM stop sequences (hero_stops.csv, decoded ACT locations)
    before ``qgis_render_trajectory``. Same idea as
    ``gufm/scripts/figures/routing.py``, as an MCP workflow: shortest path on
    ``drm_inner_tokyo.tsv`` (road) / ``rail_inner_tokyo.tsv`` (RAIL legs),
    straight-line fallback when snap fails or the graph is disconnected.

    Needs ``uv sync --extra network``. The 57 MB Tokyo TSV is read from disk
    (not copied into this repo) and cached for the rest of the process.

    Chains into: ``qgis_render_trajectory(input_path=output_csv, mode_col='mode')``.
    """
    from qgis_mcp_workflows.errors import FieldNotFoundError, LayerNotFoundError
    from qgis_mcp_workflows.route import (
        load_route_network,
        read_stop_csv,
        route_sequences,
        write_routed_csv,
    )

    abs_in = user_abs(input_csv)
    abs_net = user_abs(network_path)
    abs_out = user_abs(output_csv)
    if not os.path.isfile(abs_in):
        raise LayerNotFoundError(abs_in)
    if not os.path.isfile(abs_net):
        raise LayerNotFoundError(abs_net)
    rows, columns = read_stop_csv(abs_in)
    for required in (lon_col, lat_col):
        if required not in columns:
            raise FieldNotFoundError(required, columns)
    id_use = id_col if id_col in columns else "trip_id"
    seq_use = seq_col if seq_col in columns else "seq"
    mode_use = mode_col if mode_col and mode_col in columns else None
    time_use = time_col if time_col and time_col in columns else None
    road = load_route_network(
        abs_net,
        link_id_field=link_id_field,
        from_node_field=from_node_field,
        to_node_field=to_node_field,
    )
    rail = None
    if rail_network_path:
        abs_rail = user_abs(rail_network_path)
        if not os.path.isfile(abs_rail):
            raise LayerNotFoundError(abs_rail)
        rail = load_route_network(abs_rail)
    routed, stats = route_sequences(
        rows,
        road,
        rail=rail,
        id_col=id_use,
        seq_col=seq_use,
        lon_col=lon_col,
        lat_col=lat_col,
        mode_col=mode_use,
        time_col=time_use,
        max_snap_km=max_snap_km,
    )
    write_routed_csv(abs_out, routed)
    return RouteResult(output_csv=abs_out, network_path=abs_net, **stats)


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_render_diagram_map(
    layer_path: Annotated[str, Field(description="Absolute path to a vector layer (polygons or points).")],
    value_fields: Annotated[list[str], Field(description="Numeric fields to chart per feature (>=1). Each becomes a pie slice / bar.")],
    output_png: Annotated[str, Field(description="Absolute path for the output PNG.")],
    diagram_type: Annotated[Literal["pie", "bar"], Field(description="Chart drawn on each feature.")] = "pie",
    size: Annotated[float, Field(description="Diagram size in mm.", gt=0.0, le=80.0)] = 10.0,
    palette: Annotated[str, Field(description='Palette for the series colors (e.g. "Set2", "Dark2", "viridis").')] = "Set2",
    extent: Annotated[list[float] | None, Field(description="Render extent [xmin, ymin, xmax, ymax] in the layer's CRS. Omit for full extent + 5%.")] = None,
    basemap: Annotated[BasemapName, Field(description='Tile basemap under the diagrams. "none" = white background.')] = "none",
    basemap_opacity: Annotated[float, Field(description="Tile basemap opacity 0.0-1.0.", ge=0.0, le=1.0)] = 1.0,
    width: Annotated[int, Field(description="Image width in pixels.", ge=200, le=8000)] = 1600,
    height: Annotated[int, Field(description="Image height in pixels.", ge=200, le=8000)] = 1200,
    dpi: Annotated[int, Field(description="Image DPI.", ge=72, le=600)] = 150,
    outline_color: Annotated[str | None, Field(description="Base-symbol and diagram-pen colour, #RGB or #RRGGBB. Omit to leave the base symbol and the white pen.")] = None,
    outline_width_mm: Annotated[float | None, Field(description="Base-symbol and diagram-pen width in mm, 0 to 5. Omit to leave them unchanged.")] = None,
    fill_opacity: Annotated[float | None, Field(description="Base-symbol opacity, 0 to 1. Omit to leave it unchanged.")] = None,
    label_field: Annotated[str | None, Field(description="Field on the layer to label. Omit to draw no labels.")] = None,
    label_size_pt: Annotated[float | None, Field(description="Label size in points, above 0 and at most 72. Requires label_field. Omit for 9 pt.")] = None,
    label_font: Annotated[str | None, Field(description="Label font family. A missing family is listed in fonts_missing and the default font draws. Requires label_field.")] = None,
    label_color: Annotated[str | None, Field(description="Label text colour, #RGB or #RRGGBB. Requires label_field.")] = None,
    label_halo_mm: Annotated[float | None, Field(description="Label halo width in mm, 0 to 5. Requires label_field. Omit for 1 mm.")] = None,
    label_halo_color: Annotated[str | None, Field(description="Label halo colour, #RGB or #RRGGBB. Requires label_field. Omit for white.")] = None,
) -> DiagramMapResult:
    """Render pie/bar charts on each map feature — "chart in map". v2 workflow tool.

    When to use: show a small multivariate breakdown (e.g., arrivals vs departures,
    mode split) per zone/station directly on the map, instead of a single
    choropleth color. Each value_field becomes a pie slice or bar.

    Returns: ``DiagramMapResult`` with the diagram type, charted fields, and
    feature count.

    Chains into: ``qgis_compose_layout``, ``qgis_figures_to_pptx``.
    """
    from qgis_mcp_workflows.executors import get_executor
    from qgis_mcp_workflows.figure_controls import control_params, echoed_style

    sent = control_params(
        outline_color=outline_color, outline_width_mm=outline_width_mm,
        fill_opacity=fill_opacity, label_field=label_field,
        label_size_pt=label_size_pt, label_font=label_font, label_color=label_color,
        label_halo_mm=label_halo_mm, label_halo_color=label_halo_color,
        track_label_field=True,
    )

    abs_layer = user_abs(layer_path)
    abs_output = user_abs(output_png)
    params = {
        "layer_path": abs_layer,
        "value_fields": list(value_fields),
        "output_png": abs_output,
        "diagram_type": diagram_type,
        "size": size,
        "palette": palette,
        "extent": list(extent) if extent is not None else None,
        "basemap_spec": _resolve_basemap(basemap, basemap_opacity),
        "width": width,
        "height": height,
        "dpi": dpi,
    }
    params.update(sent)
    result = get_executor().dispatch("render_diagram_map", params, timeout=120)
    style_applied, fonts_missing = echoed_style(result, sent, _executor_transport_name())
    return DiagramMapResult(
        output_path=result["output_path"],
        width=result["width"], height=result["height"], dpi=result["dpi"],
        extent=result["extent"], crs=result["crs"], n_layers=result["n_layers"],
        diagram_type=result["diagram_type"],
        value_fields=result["value_fields"],
        n_features=result["n_features"],
        basemap_attribution=result.get("basemap_attribution"),
        basemap_source=result.get("basemap_source"),
        style_applied=style_applied,
        fonts_missing=fonts_missing,
    )


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_render_catchment(
    points_path: Annotated[str, Field(description="Absolute path to a point layer (e.g. stations).")],
    output_png: Annotated[str, Field(description="Absolute path for the output PNG.")],
    method: Annotated[Literal["voronoi"], Field(description="Catchment method. 'voronoi' = Thiessen service areas (one cell per point, nearest-point tessellation). Buffer rings / network isochrones are future methods.")] = "voronoi",
    extent: Annotated[list[float] | None, Field(description="Render extent [xmin, ymin, xmax, ymax] in the layer's CRS. Omit for full extent + 5%.")] = None,
    basemap: Annotated[BasemapName, Field(description='Tile basemap under the catchments. "none" = white background.')] = "none",
    basemap_opacity: Annotated[float, Field(description="Tile basemap opacity 0.0-1.0.", ge=0.0, le=1.0)] = 1.0,
    width: Annotated[int, Field(description="Image width in pixels.", ge=200, le=8000)] = 1600,
    height: Annotated[int, Field(description="Image height in pixels.", ge=200, le=8000)] = 1200,
    dpi: Annotated[int, Field(description="Image DPI.", ge=72, le=600)] = 150,
    outline_color: Annotated[str | None, Field(description="Cell stroke colour, #RGB or #RRGGBB. Also the point-marker outline. Omit to leave both unchanged.")] = None,
    outline_width_mm: Annotated[float | None, Field(description="Cell stroke width in mm, 0 to 5. Also the point-marker outline. Omit to leave 0.3 mm on the cells.")] = None,
    fill_opacity: Annotated[float | None, Field(description="Cell fill opacity, 0 to 1, replacing the default alpha of 90/255. Also the point opacity. Omit to leave both unchanged.")] = None,
    label_field: Annotated[str | None, Field(description="Field on the point layer to label. Omit to draw no labels.")] = None,
    label_size_pt: Annotated[float | None, Field(description="Label size in points, above 0 and at most 72. Requires label_field. Omit for 9 pt.")] = None,
    label_font: Annotated[str | None, Field(description="Label font family. A missing family is listed in fonts_missing and the default font draws. Requires label_field.")] = None,
    label_color: Annotated[str | None, Field(description="Label text colour, #RGB or #RRGGBB. Requires label_field.")] = None,
    label_halo_mm: Annotated[float | None, Field(description="Label halo width in mm, 0 to 5. Requires label_field. Omit for 1 mm.")] = None,
    label_halo_color: Annotated[str | None, Field(description="Label halo colour, #RGB or #RRGGBB. Requires label_field. Omit for white.")] = None,
) -> CatchmentResult:
    """Render Voronoi service-area catchments around points. v2 workflow tool.

    When to use: approximate each station/facility's service area as its Thiessen
    cell (nearest-point tessellation) — the catchment method from the TransInfor
    fig05. Uses a pure QgsGeometry Voronoi op (no Processing framework).

    Returns: ``CatchmentResult`` with the method, point count, and catchment count.

    Chains into: ``qgis_compose_layout``, ``qgis_figures_to_pptx``.
    """
    from qgis_mcp_workflows.executors import get_executor
    from qgis_mcp_workflows.figure_controls import control_params, echoed_style

    sent = control_params(
        outline_color=outline_color, outline_width_mm=outline_width_mm,
        fill_opacity=fill_opacity, label_field=label_field,
        label_size_pt=label_size_pt, label_font=label_font, label_color=label_color,
        label_halo_mm=label_halo_mm, label_halo_color=label_halo_color,
        track_label_field=True,
    )

    abs_points = user_abs(points_path)
    abs_output = user_abs(output_png)
    params = {
        "points_path": abs_points,
        "output_png": abs_output,
        "method": method,
        "extent": list(extent) if extent is not None else None,
        "basemap_spec": _resolve_basemap(basemap, basemap_opacity),
        "width": width,
        "height": height,
        "dpi": dpi,
    }
    params.update(sent)
    result = get_executor().dispatch("render_catchment", params, timeout=180)
    style_applied, fonts_missing = echoed_style(result, sent, _executor_transport_name())
    return CatchmentResult(
        output_path=result["output_path"],
        width=result["width"], height=result["height"], dpi=result["dpi"],
        extent=result["extent"], crs=result["crs"], n_layers=result["n_layers"],
        method=result["method"],
        n_points=result["n_points"],
        n_catchments=result["n_catchments"],
        basemap_attribution=result.get("basemap_attribution"),
        basemap_source=result.get("basemap_source"),
        style_applied=style_applied,
        fonts_missing=fonts_missing,
    )


# ---------------------------------------------------------------------------
# Tools — Export & Batch & Delivery (3)
# ---------------------------------------------------------------------------


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_export_layout(
    qgz_path: Annotated[str, Field(description="Absolute path to a .qgz or .qgs project containing the layout.")],
    layout_name: Annotated[str, Field(description="Print-composer layout name. List available layouts via qgis_project_load.")],
    output_path: Annotated[str, Field(description="Absolute path for the output file. Extension can be .png, .pdf, or .svg.")],
    format: Annotated[Literal["png", "pdf", "svg"], Field(description="Output format. Should match output_path extension.")] = "png",
    dpi: Annotated[int, Field(description="Export DPI.", ge=72, le=600)] = 300,
) -> ExportResult:
    """Export a saved print-composer layout to file.

    When to use: when the user has designed a polished figure layout in
    QGIS (titles, legends, scale bars, multi-panel) and wants to export it
    rather than re-render programmatically.

    Returns: ``ExportResult`` with format, page count, and resolved layout name.

    Chains into: ``qgis_figures_to_pptx``, ``qgis_batch_render``.
    """
    from qgis_mcp_workflows.errors import ExecutorError, LayoutNotFoundError
    from qgis_mcp_workflows.executors import get_executor

    abs_qgz = user_abs(qgz_path)
    abs_output = user_abs(output_path)
    params = {
        "qgz_path": abs_qgz,
        "layout_name": layout_name,
        "output_path": abs_output,
        "format": format,
        "dpi": dpi,
    }
    try:
        result = get_executor().dispatch("export_layout", params, timeout=60)
    except ExecutorError as err:
        if "LAYOUT_NOT_FOUND" in err.message:
            import re

            avail_match = re.search(r"Available:\s*\[([^\]]*)\]", err.message)
            avail = []
            if avail_match:
                avail = [
                    s.strip().strip("'\"")
                    for s in avail_match.group(1).split(",")
                    if s.strip()
                ]
            raise LayoutNotFoundError(layout_name, avail) from err
        raise

    return ExportResult(
        output_path=result["output_path"],
        format=result["format"],
        n_pages=result["n_pages"],
        layout_name=result["layout_name"],
        unavailable_layers=result.get("unavailable_layers", []),
    )


class AtlasExportResult(DrawsMap):
    output_dir: str
    output_path: str
    format: str
    n_pages: int
    layout_name: str
    files: list[str]
    unavailable_layers: Annotated[list[str], Field(description="Layers in the project whose data source is missing (kept as unavailable, not drawn).")] = []


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_export_atlas(
    qgz_path: Annotated[str, Field(description="Absolute path to a .qgz/.qgs whose layout has an atlas coverage layer.")],
    layout_name: Annotated[str, Field(description="Print-composer layout name with atlas enabled.")],
    output_dir: Annotated[str, Field(description="Directory for atlas pages (created if missing). PNG: one file per feature. PDF: atlas.pdf.")],
    format: Annotated[Literal["png", "pdf", "jpg"], Field(description="png/jpg = one image per coverage feature; pdf = one multi-page file.")] = "png",
    dpi: Annotated[int, Field(description="Export DPI.", ge=72, le=600)] = 300,
) -> AtlasExportResult:
    """Export every page of a print-layout atlas.

    When to use: a .qgz already has an atlas (coverage layer + filename
    expression) — e.g. one PNG per prefecture. Complements ``qgis_batch_render``
    (attribute fan-out without a pre-authored atlas) and ``qgis_export_layout``
    (single page).

    Returns: ``AtlasExportResult`` with ``files`` (absolute paths) and ``n_pages``.
    """
    from qgis_mcp_workflows.errors import AtlasDisabledError, ExecutorError, LayoutNotFoundError
    from qgis_mcp_workflows.executors import get_executor

    abs_qgz = user_abs(qgz_path)
    abs_dir = user_abs(output_dir)
    os.makedirs(abs_dir, exist_ok=True)
    params = {
        "qgz_path": abs_qgz,
        "layout_name": layout_name,
        "output_dir": abs_dir,
        "format": format,
        "dpi": dpi,
    }
    try:
        result = get_executor().dispatch("export_atlas", params, timeout=300)
    except ExecutorError as err:
        if "LAYOUT_NOT_FOUND" in err.message:
            raise LayoutNotFoundError(layout_name, []) from err
        if "ATLAS_DISABLED" in err.message:
            raise AtlasDisabledError(layout_name) from err
        raise
    files = [user_abs(p) for p in result.get("files") or []]
    return AtlasExportResult(
        output_dir=result.get("output_dir", abs_dir),
        output_path=result.get("output_path") or (files[0] if files else abs_dir),
        format=result.get("format", format),
        n_pages=int(result.get("n_pages") or len(files)),
        layout_name=result.get("layout_name", layout_name),
        files=files,
        unavailable_layers=result.get("unavailable_layers", []),
    )


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_compose_layout(
    layer_paths: Annotated[list[str], Field(description="Absolute paths to layers in bottom->top draw order (vector or raster). Styling comes from each layer's own saved style; default symbology otherwise.")],
    output_path: Annotated[str, Field(description="Absolute output path; format inferred from extension (.png / .pdf / .svg).")],
    title: Annotated[str | None, Field(description="Optional title across the top of the page.")] = None,
    extent: Annotated[list[float] | None, Field(description="Map extent [xmin, ymin, xmax, ymax] in the layers' CRS. If omitted, uses the union of layer extents + 5% padding.")] = None,
    page: Annotated[Literal["a4_landscape", "a4_portrait", "a3_landscape", "square"], Field(description="Page size preset.")] = "a4_landscape",
    legend: Annotated[bool, Field(description="Add a legend linked to the map.")] = True,
    scale_bar: Annotated[bool, Field(description="Add a scale bar linked to the map.")] = True,
    north_arrow: Annotated[bool, Field(description="Add a north arrow from QGIS's bundled SVGs.")] = True,
    dpi: Annotated[int, Field(description="Export DPI.", ge=72, le=600)] = 300,
    width_mm: Annotated[float | None, Field(description="Page width in mm. Set together with height_mm; both omitted keeps the page preset. Greater than 20 and at most 1000.")] = None,
    height_mm: Annotated[float | None, Field(description="Page height in mm. Set together with width_mm; both omitted keeps the page preset.")] = None,
    font_family: Annotated[str | None, Field(description="Font for the title, legend and scale bar. A missing family is listed in fonts_missing and QGIS's default font draws.")] = None,
    title_size_pt: Annotated[float | None, Field(description="Title size in points (just above 0 to 72). Needs title. Omitted, the title stays 18 pt bold.")] = None,
    legend_size_pt: Annotated[float | None, Field(description="Legend text size in points (just above 0 to 72). Needs legend=True. Omitted, the legend font stays QGIS's default.")] = None,
    legend_corner: Annotated[Literal["top_left", "top_right", "bottom_left", "bottom_right"] | None, Field(description="Legend corner. Omitted, the legend stays inset from the top-right of the map. Needs legend=True.")] = None,
) -> ComposeLayoutResult:
    """Compose a deck-ready print layout from layers and export it. v2 workflow tool.

    When to use: turn one or more data/rendered layers into a publication figure
    with a titled map panel plus a linked legend, scale bar and north arrow — the
    gap that ``qgis_export_layout`` (which only exports pre-authored .qgz layouts)
    leaves open. Single panel for now; multi-panel / inset is a future extension.
    ``width_mm`` and ``height_mm`` replace the page preset when both are set.
    ``font_family``, ``title_size_pt``, ``legend_size_pt`` and ``legend_corner``
    match the panel tool's type. Omitted, the preset, the 18 pt title and the
    top-right legend stay, and those keys are not sent.

    Returns: ``ComposeLayoutResult`` with output path, format, layer count, the
    furniture items added, page size in mm, fonts that were not found, and
    ``layout_applied`` when a v1.24 control was set.

    Chains into: ``qgis_figures_to_pptx``.
    """
    from qgis_mcp_workflows.errors import PluginOutdatedError
    from qgis_mcp_workflows.executors import get_executor
    from qgis_mcp_workflows.figure_controls import layout_params

    sent = layout_params(
        width_mm=width_mm, height_mm=height_mm, font_family=font_family,
        title_size_pt=title_size_pt, legend_size_pt=legend_size_pt, legend_corner=legend_corner,
        title=title, legend=legend, scale_bar=scale_bar,
    )
    abs_layers = [user_abs(p) for p in layer_paths]
    abs_output = user_abs(output_path)
    params = {
        "layer_paths": abs_layers,
        "output_path": abs_output,
        "title": title,
        "extent": list(extent) if extent is not None else None,
        "page": page,
        "legend": legend,
        "scale_bar": scale_bar,
        "north_arrow": north_arrow,
        "dpi": dpi,
    }
    params.update(sent)
    result = get_executor().dispatch("compose_layout", params, timeout=120)
    if sent and "layout_applied" not in result:
        raise PluginOutdatedError(_executor_transport_name())
    return ComposeLayoutResult(
        output_path=result["output_path"],
        format=result["format"],
        n_layers=result["n_layers"],
        items=result["items"],
        page_size_mm=result["page_size_mm"],
        fonts_missing=list(result.get("fonts_missing") or []),
        layout_applied=result.get("layout_applied"),
    )


_PANEL_FORMATS = (".png", ".pdf", ".svg")


def _refuse_bad_panel_arguments(*, value_fields: list[str], rows: int, cols: int, n_groups: int,
                                column_titles: list[str] | None, row_labels: list[str] | None,
                                palettes: list[str], colorbar_labels: list[str] | None, tick_format: str,
                                n_ticks: int, cap_percentile: float, extent: list[float] | None,
                                output_path: str) -> None:
    """Raise InvalidArgumentError for any argument compose_panels cannot draw, before reading the CSV."""
    if rows < 1 or cols < 1 or len(value_fields) != rows * cols:
        raise InvalidArgumentError(
            f"value_fields has {len(value_fields)} columns but a {rows} x {cols} grid needs {rows * cols} "
            "(rows and cols at least 1; panels fill row by row)."
        )
    for name, given, wanted in (("row_labels", row_labels, rows), ("column_titles", column_titles, cols)):
        if given is not None and len(given) != wanted:
            raise InvalidArgumentError(f"{name} has {len(given)} entries; the grid has {wanted}.")
    for name, given in (("palettes", palettes), ("colorbar_labels", colorbar_labels)):
        if given is not None and len(given) not in (1, n_groups):
            raise InvalidArgumentError(
                f"{name} has {len(given)} entries; give 1 (used for every scale) or {n_groups} (one per scale group)."
            )
    if n_ticks < 2:
        raise InvalidArgumentError(f"n_ticks={n_ticks}: a colour bar needs at least its two end ticks.")
    try:
        format(1.0, tick_format)
    except (TypeError, ValueError) as err:
        raise InvalidArgumentError(
            f"tick_format={tick_format!r} is not a format spec ({err}); use one like '.3g', '.1%' or ',.0f', "
            "without braces."
        ) from None
    if not 0 < cap_percentile <= 100:
        raise InvalidArgumentError(f"cap_percentile={cap_percentile} must be above 0 and at most 100 (the maximum).")
    if extent is not None and len(extent) != 4:
        raise InvalidArgumentError(f"extent has {len(extent)} numbers; give [xmin, ymin, xmax, ymax].")
    if os.path.splitext(output_path)[1].lower() not in _PANEL_FORMATS:
        raise InvalidArgumentError(f"output_path {output_path!r} must end in .png, .pdf or .svg.")


def _read_panel_columns(csv_path: str, join_field: str, value_fields: list[str],
                        diffs: list) -> tuple[list[dict[str, float]], set[str], list[set[str]]]:
    """One ``{key: value}`` dict per panel, every key in the CSV, and per panel the
    keys whose cell held a non-finite number (``inf``, ``nan``).

    Blank, non-numeric and non-finite cells are left out of the dicts; their rows'
    keys stay in the key set. Non-finite numbers are also returned per panel, so
    a log scale can report them as dropped (blank and text cells are not). A key
    on two rows is refused: keeping either row would draw a map the CSV does not
    say. ``diffs`` are ``name = left - right`` columns joined in after the CSV is
    read; their operands are CSV columns.
    """
    import csv as _csv

    from qgis_mcp_workflows.errors import FieldNotFoundError
    from qgis_mcp_workflows.panels import subtract_columns

    diff_names = [diff.name for diff in diffs]
    csv_fields: list[str] = []
    for field in [*value_fields, *(name for diff in diffs for name in (diff.left, diff.right))]:
        if field not in diff_names and field not in csv_fields:
            csv_fields.append(field)
    columns: list[dict[str, float]] = [{} for _ in csv_fields]
    non_finite: list[set[str]] = [set() for _ in csv_fields]
    seen: set[str] = set()
    repeated: list[str] = []
    n_skipped = 0
    try:
        with open(csv_path, encoding="utf-8-sig", newline="") as f:
            reader = _csv.DictReader(f)
            csv_columns = reader.fieldnames or []
            for diff in diffs:
                if diff.name in csv_columns:
                    raise InvalidArgumentError(
                        f"difference column {diff.name!r} is already a CSV column.",
                        next_step="pick another name, or drop it from difference_columns",
                    )
                for operand in (diff.left, diff.right):
                    if operand not in csv_columns:
                        raise FieldNotFoundError(operand, csv_columns)
                if diff.name not in value_fields:
                    raise InvalidArgumentError(
                        f"difference column {diff.name!r} is not a panel.",
                        next_step="name it in value_fields, or drop it from difference_columns",
                    )
            for field in (join_field, *csv_fields):
                if field not in csv_columns:
                    raise FieldNotFoundError(field, csv_columns)
            for row in reader:
                key = str(row[join_field])
                if key in seen:
                    repeated.append(key)
                seen.add(key)
                for values, odd, field in zip(columns, non_finite, csv_fields, strict=True):
                    try:
                        value = float(row[field])
                    except (TypeError, ValueError):
                        n_skipped += 1
                        continue
                    if math.isfinite(value):
                        values[key] = value
                    else:
                        odd.add(key)
                        n_skipped += 1
    except UnicodeDecodeError as err:
        raise InvalidArgumentError(
            f"value_csv {csv_path!r} is not UTF-8 text ({err.reason} at byte {err.start}).",
            next_step="re-save it as UTF-8 (pandas: to_csv(path, encoding='utf-8')), then retry",
        ) from None
    if repeated:
        raise InvalidArgumentError(
            f"value_csv repeats {join_field} values, e.g. {sorted(set(repeated))[:5]}; "
            "panels need one row per zone.",
            next_step="aggregate the CSV to one row per zone, then retry",
        )
    if n_skipped:
        logger.warning("compose_panels: left out %d blank, non-numeric or non-finite cells of %s",
                       n_skipped, csv_path)
    by_name = dict(zip(csv_fields, columns, strict=True))
    odd_by_name = dict(zip(csv_fields, non_finite, strict=True))
    for diff in diffs:
        by_name[diff.name] = subtract_columns(by_name[diff.left], by_name[diff.right])
    return ([by_name[field] for field in value_fields], seen,
            [odd_by_name.get(field, set()) for field in value_fields])


_UNMATCHED_SAMPLE = 5  # CSV keys named in an error or a result


def _layer_join_keys(zones_path: str, join_field: str) -> set[str]:
    """The zones layer's ``join_field`` values as the plugin joins them (TASK-24)."""
    from qgis_mcp_workflows.errors import ExecutorError
    from qgis_mcp_workflows.executors import get_executor

    try:
        result = get_executor().dispatch("get_field_values", {"path": zones_path, "field": join_field})
    except ExecutorError as err:
        if "Unknown command type" not in err.message:
            raise
        raise ExecutorError(
            "get_field_values",
            "the QGIS plugin is older than this server (get_field_values arrived in 1.16.2). "
            "Next: restart QGIS so it loads the plugin from this checkout (python install.py links it), then retry",
        ) from err
    return set(result["values"])


def _panel_extent_boxes(panel_extents: list | None, n_panels: int,
                        extent: list[float] | None) -> list[list[float]] | None:
    """One finite ``[xmin, ymin, xmax, ymax]`` per panel, or ``None`` for the shared frame."""
    if panel_extents is None:
        return None
    if extent is not None:
        raise InvalidArgumentError(
            "extent and panel_extents both frame the panels.",
            next_step="drop extent or drop panel_extents",
        )
    if isinstance(panel_extents, (str, bytes)) or not isinstance(panel_extents, (list, tuple)):
        raise InvalidArgumentError(
            f"panel_extents must be one [xmin, ymin, xmax, ymax] per panel, got {panel_extents!r}.",
            next_step="pass one box per panel, row by row",
        )
    if len(panel_extents) != n_panels:
        raise InvalidArgumentError(
            f"panel_extents has {len(panel_extents)} box(es); the grid has {n_panels} panels.",
            next_step="pass one [xmin, ymin, xmax, ymax] per panel, row by row",
        )
    boxes: list[list[float]] = []
    for index, box in enumerate(panel_extents):
        if isinstance(box, (str, bytes)) or not isinstance(box, (list, tuple)) or len(box) != 4:
            raise InvalidArgumentError(
                f"panel_extents[{index}] must be [xmin, ymin, xmax, ymax] with xmin < xmax and ymin < ymax.",
                next_step="pass four finite numbers, xmin < xmax and ymin < ymax",
            )
        numbers: list[float] = []
        for value in box:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise InvalidArgumentError(
                    f"panel_extents[{index}] must be four finite numbers, got {value!r}.",
                    next_step="pass four finite numbers, xmin < xmax and ymin < ymax",
                )
            numbers.append(float(value))
        if not (numbers[0] < numbers[2] and numbers[1] < numbers[3]):
            raise InvalidArgumentError(
                f"panel_extents[{index}] must be [xmin, ymin, xmax, ymax] with xmin < xmax and ymin < ymax.",
                next_step="pass four finite numbers, xmin < xmax and ymin < ymax",
            )
        boxes.append(numbers)
    return boxes


def _dispatch_panels(params: dict) -> dict:
    """``compose_panels``, with the plugin's boundary errors turned into typed ones."""
    import re

    from qgis_mcp_workflows.errors import ExecutorError, LayerNotFoundError
    from qgis_mcp_workflows.executors import get_executor

    try:
        return get_executor().dispatch("compose_panels", params, timeout=180)
    except ExecutorError as err:
        unreadable = re.search(r"BOUNDARY_UNREADABLE: (.+?)\.?$", err.message.strip())
        if unreadable:
            raise LayerNotFoundError(unreadable.group(1)) from err
        if "BOUNDARY_LAYER:" in err.message:
            detail = err.message.split("BOUNDARY_LAYER:", 1)[1].split("Next:", 1)[0].strip()
            raise InvalidArgumentError(detail, next_step="pass a line or polygon file in boundary_paths") from err
        if "MAP_CRS:" in err.message:
            detail = err.message.split("MAP_CRS:", 1)[1].split("Next:", 1)[0].strip()
            raise InvalidArgumentError(
                f"map_crs: {detail} Use an EPSG code such as EPSG:6677 (JGD2011 / Japan Plane Rectangular IX).",
                next_step="pass a valid map_crs, or leave it unset to draw in the zones' CRS",
            ) from err
        raise


_MAP_CRS_CODE = re.compile(r"(EPSG|ESRI):(\d{1,7})", re.IGNORECASE)
MAX_BOUNDARY_FILES = 8


def _normalized_map_crs(map_crs: str | int | None) -> str | None:
    """``map_crs`` as an authority code (``EPSG:6677``), or None when unset.

    Only ``EPSG:n`` / ``ESRI:n`` or a bare EPSG number are accepted: a PROJ string,
    WKT or path could make PROJ read a grid file or fetch a URL, which a figure
    tool has no reason to do.
    """
    if map_crs is None:
        return None
    if isinstance(map_crs, int) and not isinstance(map_crs, bool) and 0 < map_crs < 10_000_000:
        return f"EPSG:{map_crs}"
    text = map_crs.strip() if isinstance(map_crs, str) else ""
    if text.isascii() and text.isdigit() and len(text) <= 7:
        return f"EPSG:{text}"
    match = _MAP_CRS_CODE.fullmatch(text)
    if match is None:
        shown = repr(map_crs)[:60]
        raise InvalidArgumentError(
            f"map_crs {shown} must be an authority code such as EPSG:6677 (JGD2011 / Japan Plane "
            "Rectangular IX); PROJ strings, WKT and file paths are refused.",
            next_step="pass an EPSG or ESRI code, or leave map_crs unset to draw in the zones' CRS",
        )
    return f"{match.group(1).upper()}:{match.group(2)}"


def _boundary_files(boundary_paths: list[str] | None) -> list[str] | None:
    """Absolute boundary files that exist, at most ``MAX_BOUNDARY_FILES``; None when unset."""
    if boundary_paths is None:
        return None
    if len(boundary_paths) > MAX_BOUNDARY_FILES:
        raise InvalidArgumentError(
            f"boundary_paths lists {len(boundary_paths)} files; at most {MAX_BOUNDARY_FILES} are drawn "
            "(each is drawn in every panel).",
            next_step="merge the outlines into fewer files (e.g. with qgis_dissolve), then retry",
        )
    files = [user_abs(path) for path in boundary_paths]
    for path in files:
        _require_file("boundary_paths", path)
    return files


def _refuse_log_groups_without_positive_values(columns: list[dict[str, float]], log_dropped: list[int],
                                               rows: int, cols: int, share: str) -> None:
    """A log scale needs a positive value: refuse a group whose values were all 0 or below.

    A group with no values at all (its CSV keys are on no zone) still renders
    and is flagged empty, as under linear.
    """
    from qgis_mcp_workflows.panels import panel_group

    n_groups = {"row": rows, "column": cols}.get(share, 1)
    for g in range(n_groups):
        members = [i for i in range(rows * cols) if panel_group(i, rows, cols, share) == g]
        dropped = sum(log_dropped[i] for i in members)
        if dropped and not any(columns[i] for i in members):
            where = "the shared scale" if share == "all" else f"{share} {g}"
            raise InvalidArgumentError(
                f"{where} has no positive value for a log scale ({dropped} value(s) are 0, negative or not finite).",
                next_step="use scale='linear' for that data, or fix the inputs, then retry",
            )


def _drop_keys_off_the_layer(columns: list[dict[str, float]], csv_keys: set[str], layer_keys: set[str],
                             join_field: str) -> tuple[list[dict[str, float]], list[str]]:
    """``columns`` without CSV keys that no zone carries, and those keys, sorted.

    A key with no zone is never drawn, so it must not set any scale either.
    """
    from qgis_mcp_workflows.errors import JoinError

    if not csv_keys & layer_keys:
        raise JoinError(
            f"JOIN_NO_MATCH on {join_field}: no CSV key is on the zones layer. "
            f"Sample CSV keys: {sorted(csv_keys)[:_UNMATCHED_SAMPLE]}; "
            f"sample layer keys: {sorted(layer_keys)[:_UNMATCHED_SAMPLE]}. Keys compare as text: 13101 is not 13101.0."
        )
    off_layer = sorted(csv_keys - layer_keys)
    if off_layer:
        logger.warning("compose_panels: %d CSV keys are on no zone and stay out of every scale, e.g. %s",
                       len(off_layer), off_layer[:_UNMATCHED_SAMPLE])
    return [{k: v for k, v in c.items() if k in layer_keys} for c in columns], off_layer


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_compose_panels(
    zones_path: Annotated[str, Field(description="Absolute path to the polygon layer every panel draws (shp, gpkg, geojson), e.g. the 23 Tokyo wards.")],
    value_csv: Annotated[str, Field(description="CSV with the join key and one numeric column per panel.")],
    value_fields: Annotated[list[str], Field(description="CSV columns, one per panel, filled row by row: [row1col1, row1col2, row2col1, ...]. Needs rows x cols entries.")],
    rows: Annotated[int, Field(description="Panel rows.", ge=1, le=8)],
    cols: Annotated[int, Field(description="Panel columns.", ge=1, le=8)],
    output_path: Annotated[str, Field(description="Absolute output path ending in .png, .pdf or .svg (PDF and SVG stay vector).")],
    join_field: Annotated[str, Field(description="Key shared by the zones layer and the CSV, compared as text (13101 is not 13101.0).")] = "zone_id",
    column_titles: Annotated[list[str] | None, Field(description="One title above each column, e.g. ['Simulated', 'Observed (PT)'].")] = None,
    row_labels: Annotated[list[str] | None, Field(description="One label left of each row, rotated; may hold a line break, e.g. 'Origins\\nR² = 0.79'.")] = None,
    share_scale: Annotated[Literal["row", "column", "all"], Field(description='Panels that share one colour scale and bar: "row" (bar right of each row), "column" (bar under each column) or "all" (one bar).')] = "row",
    palettes: Annotated[list[str] | None, Field(description='Palette per scale group, ColorBrewer or scientific names (e.g. ["Reds", "Blues"]); one name is used for every group. Default ["YlOrRd"].')] = None,
    vmin: Annotated[float | None, Field(description="Bottom of every scale. Default: min(0, the group's smallest value); under scale='log', the group's smallest positive value, and an explicit vmin must be above 0.")] = None,
    scale: Annotated[Literal["linear", "log"], Field(description="'log' colours on a log10 scale with ticks on powers of ten (0.01, 0.1, 1); values of 0 or below are drawn as no value and counted in log_dropped. Not with difference_columns.")] = "linear",
    cap_percentile: Annotated[float, Field(description="Top of each scale as a percentile of its group's values (linear interpolation). Values above it take the top colour and the top tick reads '≥ x'. 100 is the maximum.", gt=0.0, le=100.0)] = 100.0,
    colorbar: Annotated[bool, Field(description="Draw one colour bar per scale group.")] = True,
    colorbar_labels: Annotated[list[str] | None, Field(description="Label above each colour bar; one label is used for every bar.")] = None,
    tick_format: Annotated[str, Field(description="Python format spec for tick labels, applied as format(value, spec): '.3g', '.1%', ',.0f'. Not a '{}' template.")] = ".3g",
    n_ticks: Annotated[int, Field(description="Evenly spaced ticks per colour bar, both ends included.", ge=2, le=11)] = 5,
    unmatched: Annotated[Literal["hide", "nodata"], Field(description='Zones without a value in a panel: "hide" (not drawn) or "nodata" (light grey, outside the scale).')] = "hide",
    extent: Annotated[list[float] | None, Field(description="Map extent [xmin, ymin, xmax, ymax] in the zones' CRS, shared by every panel. Default: the zones drawn in any panel (hidden ones excluded) plus 2%. Not together with panel_extents.")] = None,
    panel_extents: Annotated[list[list[float]] | None, Field(description="One [xmin, ymin, xmax, ymax] per panel, row by row, in the zones' CRS. Omitted, every panel shares extent. xmin < xmax and ymin < ymax.")] = None,
    difference_columns: Annotated[list[str] | None, Field(description='Columns computed on the CSV and joined in before scaling: ["diff = sim - obs"]. Quotes around names are optional. Other expressions stay on qgis_expression.')] = None,
    width_mm: Annotated[float, Field(description="Page width in mm (160 suits a two-column journal figure).", gt=20.0, le=1000.0)] = 160.0,
    height_mm: Annotated[float, Field(description="Page height in mm.", gt=20.0, le=1000.0)] = 140.0,
    font_family: Annotated[str | None, Field(description="Font family for every label, e.g. 'Arial'. A family that is not installed is reported in fonts_missing and QGIS's default font is used.")] = None,
    title_size_pt: Annotated[float, Field(description="Column title size in points.", gt=0.0, le=72.0)] = 9.0,
    label_size_pt: Annotated[float, Field(description="Row label and colour-bar label size in points.", gt=0.0, le=72.0)] = 9.0,
    tick_size_pt: Annotated[float, Field(description="Tick label size in points.", gt=0.0, le=72.0)] = 7.0,
    outline_width_mm: Annotated[float, Field(description="Zone outline width in mm (QGIS draws 0 as a one-pixel hairline).", ge=0.0, le=5.0)] = 0.05,
    outline_color: Annotated[str, Field(description="Zone outline colour, e.g. '#cccccc'. 'transparent' draws borderless cells: each cell gets a stroke of at least 0.1 mm in its own colour, so neighbours show no antialiasing seam.")] = "#cccccc",
    dpi: Annotated[int, Field(description="Export DPI for PNG.", ge=72, le=600)] = 300,
    boundary_paths: Annotated[list[str] | None, Field(description="Line or polygon files drawn as thin outlines over every panel (e.g. assets/zones_tokyo23.gpkg for ward boundaries), at most 8. They do not change the frame.")] = None,
    boundary_width_mm: Annotated[float, Field(description="Boundary outline width in mm.", ge=0.0, le=5.0)] = 0.25,
    boundary_color: Annotated[str, Field(description="Boundary outline colour.")] = "#333333",
    map_crs: Annotated[str | int | None, Field(description="Draw every panel in this CRS, e.g. 'EPSG:6677' (JGD2011 / Japan Plane Rectangular IX, Tokyo), so cells and wards keep their ground shape. Only EPSG:n or ESRI:n, or a bare EPSG number; PROJ strings, WKT and paths are refused. Default: the zones' CRS (degrees draw about 23% too wide at Tokyo). extent and panel_extents stay in the zones' CRS.")] = None,
) -> PanelsResult:
    """Compose a grid of map panels on linked colour scales, with colour bars. Figure tool.

    When to use: a camera-ready comparison figure, e.g. simulated vs observed
    trip shares (columns) for origins and destinations (rows). Every panel draws
    the same zones within one shared extent, unless ``panel_extents`` gives each
    panel its own frame. Panels in a ``share_scale`` group use one continuous
    colour scale and one colour bar. The scale runs from ``vmin`` to the
    ``cap_percentile`` percentile of the group's values. ``difference_columns``
    (``name = left - right``) are computed on the CSV and joined in before that
    scale. CSV rows whose key no zone carries (a total row, another zone system)
    are not drawn and stay out of every scale. Fonts, sizes and outline weight
    are set here, so the figure needs no editing afterwards.

    Returns: ``PanelsResult`` with the output path, each group's scale (vmin,
    vmax, data max, capped), fonts that were not found, join counts (zones
    without values, and CSV keys without zones with a sample), the panel
    and colour-bar boxes in mm, the difference columns that were joined, and
    the per-panel extents when those were set.

    Chains into: ``qgis_figures_to_pptx``.
    """
    from qgis_mcp_workflows.errors import PluginOutdatedError
    from qgis_mcp_workflows.panels import (
        group_scales,
        log_ticks,
        panel_group,
        parse_difference_columns,
        split_positive,
        ticks,
    )

    try:
        diffs = parse_difference_columns(difference_columns)
    except ValueError as err:
        raise InvalidArgumentError(
            str(err),
            next_step=(
                "pass name = left - right (quotes optional), or compute another expression "
                "with qgis_expression and write that column into the CSV"
            ),
        ) from None
    if scale == "log" and diffs:
        raise InvalidArgumentError(
            "scale='log' cannot draw difference_columns: a difference can be 0 or negative.",
            next_step="use scale='linear' with difference_columns, or drop them",
        )
    if scale == "log" and vmin is not None and not vmin > 0:
        raise InvalidArgumentError(
            f"vmin={vmin:g} cannot start a log scale; it must be above 0.",
            next_step="pass vmin > 0, or leave it unset for the smallest positive value",
        )
    boxes = _panel_extent_boxes(panel_extents, rows * cols, extent)
    map_crs_text = _normalized_map_crs(map_crs)
    n_groups = {"row": rows, "column": cols}.get(share_scale, 1)
    palettes = list(palettes) if palettes is not None else ["YlOrRd"]
    _refuse_bad_panel_arguments(
        value_fields=value_fields, rows=rows, cols=cols, n_groups=n_groups, column_titles=column_titles,
        row_labels=row_labels, palettes=palettes, colorbar_labels=colorbar_labels, tick_format=tick_format,
        n_ticks=n_ticks, cap_percentile=cap_percentile, extent=extent, output_path=output_path,
    )
    abs_csv = user_abs(value_csv)
    _require_file("value_csv", abs_csv)
    abs_zones = user_abs(zones_path)
    abs_boundaries = _boundary_files(boundary_paths)
    columns, csv_keys, non_finite = _read_panel_columns(abs_csv, join_field, value_fields, diffs)
    layer_keys = _layer_join_keys(abs_zones, join_field)
    columns, off_layer = _drop_keys_off_the_layer(columns, csv_keys, layer_keys, join_field)
    if not any(columns):
        raise InvalidArgumentError(
            f"value_csv has no number for any zone on the layer in {value_fields}: those cells are blank or text.",
            next_step="name the numeric CSV columns in value_fields, then retry",
        )
    log_dropped: list[int] = []
    if scale == "log":
        split = [split_positive(column) for column in columns]
        columns = [kept for kept, _ in split]
        # Non-finite cells (inf, nan) never reach the columns; count those on the layer as dropped too.
        log_dropped = [n + len(odd & layer_keys) for (_, n), odd in zip(split, non_finite, strict=True)]
        _refuse_log_groups_without_positive_values(columns, log_dropped, rows, cols, share_scale)
    scales = group_scales([list(c.values()) for c in columns], rows, cols, share_scale, vmin, cap_percentile,
                          scale=scale)
    for g, group_scale in enumerate(scales):
        where = "the shared scale" if share_scale == "all" else f"{share_scale} {g}"
        if group_scale.empty:
            # North 2026-11-10: render it and flag it (PanelGroup.empty), not refuse.
            logger.warning("compose_panels: %s has no value for any zone on the layer; its panels draw "
                           "no values and the result flags the group empty", where)
        if group_scale.vmax < group_scale.vmin:
            raise InvalidArgumentError(
                f"vmin={vmin:g} is above the top of {where} ({group_scale.vmax:g}), so its colours would run "
                "backwards. Lower vmin, or leave it unset for min(0, data min)."
            )

    def one_per_group(options: list[str], g: int) -> str:
        return options[g] if len(options) > 1 else options[0]

    # Under log the plugin gets log10 values and bounds, so its linear colour mapping draws a log scale.
    drawn = math.log10 if scale == "log" else float
    tick_marks = log_ticks if scale == "log" else ticks
    groups = [{"palette": one_per_group(palettes, g), "vmin": drawn(s.vmin), "vmax": drawn(s.vmax),
               "ticks": [list(t) for t in tick_marks(s, n_ticks, tick_format)],
               "label": one_per_group(colorbar_labels, g) if colorbar_labels else None}
              for g, s in enumerate(scales)]
    params = {
        "zones_path": abs_zones, "join_field": join_field, "rows": rows, "cols": cols,
        "panels": [{"values": {key: drawn(value) for key, value in columns[i].items()},
                    "group": panel_group(i, rows, cols, share_scale)}
                   for i in range(rows * cols)],
        "groups": groups, "output_path": user_abs(output_path),
        "column_titles": column_titles, "row_labels": row_labels, "unmatched": unmatched,
        "colorbar": colorbar, "colorbar_position": "bottom" if share_scale == "column" else "right",
        "extent": list(extent) if extent is not None else None, "width_mm": width_mm, "height_mm": height_mm,
        "font_family": font_family, "title_size_pt": title_size_pt, "label_size_pt": label_size_pt,
        "tick_size_pt": tick_size_pt, "outline_width_mm": outline_width_mm, "outline_color": outline_color,
        "dpi": dpi,
    }
    if boxes is not None:
        params["extents"] = boxes
    if abs_boundaries is not None:
        params.update(boundary_paths=abs_boundaries, boundary_width_mm=boundary_width_mm,
                      boundary_color=boundary_color)
    if map_crs_text is not None:
        params["map_crs"] = map_crs_text
    result = _dispatch_panels(params)
    # An older plugin swallows unknown keys in **kwargs and draws the old figure, so each control is echoed.
    if ((boxes is not None and "extents_applied" not in result)
            or (abs_boundaries is not None and "n_boundaries" not in result)
            or (map_crs_text is not None and "map_crs" not in result)):
        raise PluginOutdatedError(_executor_transport_name())
    return PanelsResult(
        output_path=result["output_path"], format=result["format"], n_layers=result["n_layers"],
        items=result["items"], page_size_mm=result["page_size_mm"], n_panels=result["n_panels"],
        groups=[PanelGroup(palette=g["palette"], vmin=s.vmin, vmax=s.vmax, data_max=s.data_max,
                           capped=s.capped, panels=list(s.panels), empty=s.empty, scale=scale)
                for g, s in zip(groups, scales, strict=True)],
        log_dropped=log_dropped,
        map_crs=result.get("map_crs") if map_crs_text is not None else None,
        fonts_missing=result["fonts_missing"], n_matched=result["n_matched"], n_unmatched=result["n_unmatched"],
        n_csv_keys_unmatched=len(off_layer), csv_keys_unmatched_sample=off_layer[:_UNMATCHED_SAMPLE],
        panel_boxes_mm=result["panel_boxes_mm"], colorbar_boxes_mm=result["colorbar_boxes_mm"],
        difference_columns=[diff.name for diff in diffs], panel_extents=boxes,
    )


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_batch_render(
    template_qgz: Annotated[str, Field(description="Absolute path to a template project with the layer to filter and (optionally) a layout to export.")],
    attribute: Annotated[str, Field(description="Field on the filtered layer to filter by.")],
    values: Annotated[list[str], Field(description="Filter values to iterate. One render per value.")],
    output_dir: Annotated[str, Field(description="Absolute path to a directory where renders are written.")],
    layout_name: Annotated[str | None, Field(description="If given, exports the layout with this name; otherwise renders the map canvas.")] = None,
    filename_template: Annotated[str, Field(description="Filename template, e.g. '{value}.png' or 'choropleth_{value}.png'.")] = "{value}.png",
    layer: Annotated[str | None, Field(description="Name or id of the vector layer to filter. Default: the top-most visible vector layer in the template's layer tree.")] = None,
) -> BatchRenderResult:
    """Fan-out: render the same template per filter value. Workflow tool.

    When to use: 'render the OD map for each scenario', 'render the
    choropleth for each timestep', 'one figure per prefecture'. Emits a
    manifest you can feed straight into ``qgis_figures_to_pptx``.

    Returns: ``BatchRenderResult`` with output_dir, n_rendered, manifest
    of (value → output_path → extent), and a separate errors list for
    values that failed (e.g., zero matching features).

    Chains into: ``qgis_figures_to_pptx``.
    """
    from qgis_mcp_workflows.errors import ExecutorError, FieldNotFoundError
    from qgis_mcp_workflows.executors import get_executor

    abs_template = user_abs(template_qgz)
    abs_output_dir = user_abs(output_dir)

    if not values:
        return BatchRenderResult(
            output_dir=abs_output_dir,
            n_rendered=0,
            manifest=[],
            errors=[],
        )

    params = {
        "template_qgz": abs_template,
        "attribute": attribute,
        "values": list(values),
        "output_dir": abs_output_dir,
        "layout_name": layout_name,
        "filename_template": filename_template,
        "layer": layer,
    }
    try:
        result = get_executor().dispatch("batch_render", params, timeout=300)
    except ExecutorError as err:
        if "FIELD_NOT_FOUND" in err.message:
            import re

            field_match = re.search(r"FIELD_NOT_FOUND:\s*['\"]([^'\"]+)['\"]", err.message)
            avail_match = re.search(r"Available:\s*\[([^\]]*)\]", err.message)
            field = field_match.group(1) if field_match else attribute
            avail = []
            if avail_match:
                avail = [
                    s.strip().strip("'\"")
                    for s in avail_match.group(1).split(",")
                    if s.strip()
                ]
            raise FieldNotFoundError(field, avail) from err
        raise

    return BatchRenderResult(
        output_dir=result["output_dir"],
        n_rendered=result["n_rendered"],
        manifest=[
            BatchManifestEntry(
                value=m["value"], output_path=m["output_path"], extent=m["extent"]
            )
            for m in result.get("manifest", [])
        ],
        errors=[
            BatchError(value=e["value"], error=e["error"])
            for e in result.get("errors", [])
        ],
        target_layer=result.get("target_layer"),
        unavailable_layers=result.get("unavailable_layers", []),
    )


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_figures_to_pptx(
    figure_paths: Annotated[list[str], Field(description="Absolute paths to PNG/JPG figure files. One per slide.")],
    pptx_path: Annotated[str, Field(description="Absolute path for the output .pptx.")],
    layout: Annotated[Literal["title_and_image", "image_only", "two_column", "title_image_caption"], Field(description='Slide layout. "two_column" pairs consecutive figures. "title_image_caption" uses a newline in captions[i] as title vs body under the figure.')] = "title_and_image",
    captions: Annotated[list[str] | None, Field(description="Optional per-slide captions. Must match length of figure_paths if given.")] = None,
    template_pptx: Annotated[str | None, Field(description="If given, slides are appended to this template. If omitted, the bundled Sekimoto-lab blank (assets/sekilab_blank.pptx) is used when present.")] = None,
) -> PptxResult:
    """Drop figures into a PowerPoint deck. Delivery tool — closes the W17 loop.

    When to use: as the final step of a figure pipeline. After rendering
    one or more PNGs (via ``qgis_render_*`` or ``qgis_batch_render``), call
    this once to assemble them into a deck.

    Returns: ``PptxResult`` with pptx_path, slides added/total, and
    per-slide titles (None for slides without titles).
    """
    try:
        from pptx import Presentation
        from pptx.dml.color import RGBColor
        from pptx.enum.text import PP_ALIGN
        from pptx.util import Inches, Pt
    except ImportError as exc:
        from qgis_mcp_workflows.errors import QgisMcpWorkflowsError

        raise QgisMcpWorkflowsError(
            "qgis_figures_to_pptx needs python-pptx (the pptx extra). "
            "Next: uv sync --extra pptx, then retry."
        ) from exc

    if captions is not None and len(captions) != len(figure_paths):
        raise InvalidArgumentError(
            f"captions length ({len(captions)}) must match figure_paths length "
            f"({len(figure_paths)}). Pass captions=None to skip titles entirely."
        )

    from qgis_mcp_workflows.helpers import (
        SEKILAB_SLIDE_HEIGHT,
        SEKILAB_SLIDE_WIDTH,
        bundled_asset,
    )

    abs_figs = [user_abs(fig) for fig in figure_paths]
    for fig in abs_figs:
        _require_file("figure_paths", fig)
    if template_pptx:
        _require_file("template_pptx", user_abs(template_pptx))
    abs_pptx = user_abs(pptx_path)
    if template_pptx:
        prs = Presentation(user_abs(template_pptx))
    else:
        bundled = bundled_asset("assets", "sekilab_blank.pptx")
        if bundled:
            prs = Presentation(bundled)
        else:
            prs = Presentation()
            prs.slide_width = SEKILAB_SLIDE_WIDTH
            prs.slide_height = SEKILAB_SLIDE_HEIGHT
    n_layouts = len(prs.slide_layouts)
    blank = prs.slide_layouts[6] if n_layouts > 6 else prs.slide_layouts[n_layouts - 1]
    title_only = prs.slide_layouts[5] if n_layouts > 5 else prs.slide_layouts[0]
    slide_w = int(prs.slide_width)

    def _caption_at(i: int) -> str | None:
        if captions is None:
            return None
        return captions[i]

    def _split_title_body(text: str | None) -> tuple[str | None, str | None]:
        if not text:
            return None, None
        if "\n" in text:
            head, tail = text.split("\n", 1)
            return (head.strip() or None), (tail.strip() or None)
        return text, None

    def _add_textbox(slide, left, top, width, height, text: str, *, size=12, bold=False):
        box = slide.shapes.add_textbox(left, top, width, height)
        tf = box.text_frame
        tf.word_wrap = True
        p = tf.paragraphs[0]
        p.text = text
        p.font.size = Pt(size)
        p.font.bold = bold
        p.font.color.rgb = RGBColor(0x33, 0x33, 0x33)
        p.alignment = PP_ALIGN.LEFT
        return box

    slide_titles: list[str | None] = []
    slides_added = 0

    if layout == "two_column":
        # Pair consecutive figures on one slide: left / right, caption under each.
        for i in range(0, len(abs_figs), 2):
            slide = prs.slides.add_slide(blank)
            slides_added += 1
            gutter = Inches(0.35)
            col_w = (slide_w - gutter * 3) // 2
            top = Inches(0.4)
            img_h = Inches(5.4)
            cap_h = Inches(1.0)
            pair_titles: list[str] = []
            for col, idx in enumerate((i, i + 1)):
                if idx >= len(abs_figs):
                    break
                left = gutter + col * (col_w + gutter)
                slide.shapes.add_picture(abs_figs[idx], left, top, width=col_w)
                cap = _caption_at(idx)
                if cap:
                    _add_textbox(slide, left, top + img_h + Inches(0.1), col_w, cap_h, cap, size=12)
                    pair_titles.append(cap.split("\n", 1)[0])
            slide_titles.append(" | ".join(pair_titles) if pair_titles else None)
    elif layout == "title_image_caption":
        # Title on top; image; leftover caption lines under the figure.
        # A newline in captions[i] splits title vs body; a single line is the title.
        for i, fig in enumerate(abs_figs):
            slide = prs.slides.add_slide(title_only)
            slides_added += 1
            title_text, body = _split_title_body(_caption_at(i))
            if title_text and slide.shapes.title is not None:
                slide.shapes.title.text = title_text
            slide_titles.append(title_text)
            img_top = Inches(1.35)
            img_left = Inches(0.6)
            img_width = slide_w - Inches(1.2)
            img_height = Inches(4.7) if body else Inches(5.5)
            slide.shapes.add_picture(fig, img_left, img_top, width=img_width, height=img_height)
            if body:
                _add_textbox(
                    slide,
                    img_left,
                    img_top + img_height + Inches(0.08),
                    img_width,
                    Inches(0.9),
                    body,
                    size=13,
                )
    else:
        # title_and_image (layout 5) / image_only (layout 6) — unchanged.
        layout_idx = 6 if layout == "image_only" else 5
        if layout_idx >= n_layouts:
            layout_idx = 0 if layout != "image_only" else n_layouts - 1
        chosen = prs.slide_layouts[layout_idx]
        for i, fig in enumerate(abs_figs):
            slide = prs.slides.add_slide(chosen)
            slides_added += 1
            title_text = None
            if layout != "image_only" and _caption_at(i) and slide.shapes.title is not None:
                title_text = _caption_at(i)
                slide.shapes.title.text = title_text
            slide_titles.append(title_text)
            slide.shapes.add_picture(fig, Inches(0.5), Inches(1.5), height=Inches(5.5))

    os.makedirs(os.path.dirname(abs_pptx), exist_ok=True)  # a new weekly folder is normal
    prs.save(abs_pptx)
    return PptxResult(
        pptx_path=abs_pptx,
        n_slides_added=slides_added,
        n_slides_total=len(prs.slides),
        slide_titles=slide_titles,
    )


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=True, openWorldHint=False
    )
)
def qgis_export_session(
    output_py: Annotated[str, Field(description="Absolute path for the replay script (.py). Refused if it exists unless overwrite=True.")],
    figures: Annotated[list[str] | None, Field(description="Figure files (or their .provenance.json sidecars) to replay. Exactly one of figures / folder.")] = None,
    folder: Annotated[str | None, Field(description="Replay every figure with a sidecar in this folder (not recursive).")] = None,
    include_evals: Annotated[bool, Field(description="Replay recorded qgis_eval calls (the script still refuses to run them without --allow-eval).")] = True,
    trust_foreign: Annotated[bool, Field(description="Keep evals from sidecars found outside DROPBOX_ROOT or not where they claim to be. A sidecar in a shared folder inside DROPBOX_ROOT counts as local: read the evals (--show-evals) before --allow-eval.")] = False,
    overwrite: Annotated[bool, Field(description="Replace an existing output_py.")] = False,
) -> SessionExportResult:
    """Write a script that re-makes figures from their provenance sidecars. Delivery tool.

    When to use: to make paper or deck figures reproducible, or to re-make them
    after source data changed. Follows made_by chains back to source data.
    The script checks source inputs (exit 2 if they changed, unless --force),
    writes to replay_<date>/ beside itself unless --in-place, and resolves
    ${DROPBOX_ROOT} on whichever machine runs it. State-reading figures
    (render_map, exports of the loaded project) replay the recorded loads,
    styles and evals first; a script with evals exits 3 unless run with
    --allow-eval.

    Returns: ``SessionExportResult`` — script path, files, calls and evals
    replayed, and skipped figures with fixed reasons (no sidecar, stale sidecar,
    unknown tool, needs session state, invalid depends_on, ...).
    """
    from qgis_mcp_workflows.session_export import export_session

    return SessionExportResult(**export_session(output_py, figures=figures, folder=folder,
                                                include_evals=include_evals, trust_foreign=trust_foreign,
                                                overwrite=overwrite))


# ---------------------------------------------------------------------------
# Tools — Expressions (1)
# ---------------------------------------------------------------------------


class ExpressionResult(BaseModel):
    output_path: str
    n_input: int
    n_output: int
    field_added: str | None = None


_EXPRESSION_OUTPUTS = (".gpkg", ".geojson", ".json")


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_expression(
    layer_path: Annotated[str, Field(description="Vector layer to copy. The open project is left unchanged.")],
    output_path: Annotated[str, Field(description="Absolute output path ending in .gpkg, .geojson, or .json.")],
    expression: Annotated[
        str | None,
        Field(description="QGIS expression for a new column, e.g. \"sim\" - \"obs\" or \"trips\" / sum(\"trips\"). Requires field_name."),
    ] = None,
    field_name: Annotated[
        str | None,
        Field(description="Name of the column expression adds. Required when expression is set."),
    ] = None,
    filter: Annotated[
        str | None,
        Field(description="QGIS expression. Keeps features for which it is true. Runs before expression."),
    ] = None,
) -> ExpressionResult:
    """Write a new layer from a QGIS expression: a calculated column, a filter, or both.

    When to use: a difference column (``sim - obs``), a share (``trips / sum("trips")``),
    or keeping features a filter selects. This is the supported path before
    ``qgis_eval``. The open project is unchanged. Full mode only.

    ``expression`` adds ``field_name`` on a copy of the layer. ``filter`` keeps
    features for which it is true. When both are set, the filter runs first and
    the column is computed on the kept features. At least one is required.
    Output is GeoPackage or GeoJSON.

    The expression may use fields, geometry, and QGIS built-in functions.
    ``env`` and profile Python functions are refused.

    Returns: ``ExpressionResult`` with ``n_input``, ``n_output``, and ``field_added``.

    Chains into: ``qgis_render_choropleth``, ``qgis_style_graduated``,
    ``qgis_layer_inspect`` on ``output_path``.
    """
    from qgis_mcp_workflows.errors import (
        ExecutorError,
        ExpressionEmptyError,
        ExpressionError,
        ExpressionUnsafeError,
        InvalidArgumentError,
        LayerNotFoundError,
    )
    from qgis_mcp_workflows.executors import get_executor

    expr = (expression or "").strip()
    filt = (filter or "").strip()
    name = (field_name or "").strip()
    if not expr and not filt:
        raise InvalidArgumentError(
            "qgis_expression needs expression or filter.",
            next_step="pass expression and field_name to add a column, or filter to keep features, then retry qgis_expression",
        )
    if expr and not name:
        raise InvalidArgumentError(
            "expression requires field_name.",
            next_step="pass field_name for the new column, then retry qgis_expression",
        )
    abs_layer = user_abs(layer_path)
    abs_out = user_abs(output_path)
    if os.path.splitext(abs_out)[1].lower() not in _EXPRESSION_OUTPUTS:
        raise InvalidArgumentError(
            f"output_path {output_path!r} must end in .gpkg or .geojson.",
            next_step="pass a .gpkg or .geojson output_path, then retry qgis_expression",
        )
    params: dict = {"layer_path": abs_layer, "output_path": abs_out}
    if expr:
        params["expression"] = expr
        params["field_name"] = name
    if filt:
        params["filter"] = filt
    try:
        result = get_executor().dispatch("apply_expression", params, timeout=300)
    except ExecutorError as err:
        message = err.message
        if "EXPRESSION_EMPTY" in message:
            raise ExpressionEmptyError(message) from err
        if "EXPRESSION_UNSAFE" in message:
            raise ExpressionUnsafeError(message) from err
        if "EXPRESSION_PARSE" in message or "EXPRESSION_EVAL" in message:
            raise ExpressionError(message) from err
        if "LAYER_NOT_FOUND" in message:
            raise LayerNotFoundError(abs_layer) from err
        if "FIELD_EXISTS" in message or "EXPRESSION_ARGS" in message:
            raise InvalidArgumentError(
                message,
                next_step="pass a new field_name, or expression with field_name, or a filter, then retry qgis_expression",
            ) from err
        raise
    added = result.get("field_added")
    return ExpressionResult(
        output_path=user_abs(result["output_path"]),
        n_input=int(result.get("n_input") or 0),
        n_output=int(result.get("n_output") or 0),
        field_added=added if added else None,
    )


# ---------------------------------------------------------------------------
# Tools — Recipes (1)
# ---------------------------------------------------------------------------


class RecipeResult(BaseModel):
    output_path: str
    name: str
    recipe: str
    source: str
    n_input: int
    n_output: int
    crs: str | None = None
    source_crs: str | None = None
    extent: list[float] | None = None


_RECIPE_OUTPUTS = (".gpkg", ".geojson", ".json")


@_maybe_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=True
    )
)
def qgis_recipe(
    name: Annotated[
        str,
        Field(description="Built-in recipe: reproject, centroids, explode, points_from_xy, or extent. Or a user recipe JSON stem when recipe_dir is set."),
    ],
    layer_path: Annotated[str, Field(description="Vector layer to read. The open project is left unchanged.")],
    output_path: Annotated[str, Field(description="Absolute output path ending in .gpkg, .geojson, or .json.")],
    crs: Annotated[
        str | None,
        Field(description="Destination CRS for reproject. Optional CRS for points_from_xy (default EPSG:4326)."),
    ] = None,
    lon_field: Annotated[str | None, Field(description="Longitude field for points_from_xy.")] = None,
    lat_field: Annotated[str | None, Field(description="Latitude field for points_from_xy.")] = None,
) -> RecipeResult:
    """Write a layer from a named recipe. Not Python, and not a sandbox.

    When to use: reproject a layer, write centroids, explode parts, build
    points from longitude and latitude, or write the layer extent as one
    polygon. A calculated column or a filter is ``qgis_expression``. Anything
    else stays on ``qgis_eval``, which remains available while
    ``allow_python_eval`` is true.

    Built-in names do not read ``recipe_dir``. A user recipe is
    ``{recipe_dir}/{name}.json`` and stays off until that directory is set.
    The file pins a built-in. It is not Python. A call that used a user
    recipe is left out of ``qgis_export_session`` unless ``trust_foreign``
    is true. Full mode only.

    Returns: ``RecipeResult`` with ``name``, ``recipe``, ``source``,
    ``n_input``, ``n_output``, and ``extent`` for the extent recipe.

    Chains into: ``qgis_make_grid`` (pass ``extent``), ``qgis_spatial_join``,
    ``qgis_render_choropleth``, ``qgis_expression``.
    """
    from qgis_mcp_workflows.errors import (
        ExecutorError,
        LayerNotFoundError,
        RecipeCrsError,
        RecipeEmptyError,
    )
    from qgis_mcp_workflows.executors import get_executor
    from qgis_mcp_workflows.recipes import RecipeRejected, resolve

    abs_layer = user_abs(layer_path)
    abs_out = user_abs(output_path)
    if os.path.splitext(abs_out)[1].lower() not in _RECIPE_OUTPUTS:
        raise InvalidArgumentError(
            f"output_path {output_path!r} must end in .gpkg or .geojson.",
            next_step="pass a .gpkg or .geojson output_path, then retry qgis_recipe",
        )
    directory, directory_off_reason = recipe_directory()
    try:
        call = resolve(
            name,
            crs=crs,
            lon_field=lon_field,
            lat_field=lat_field,
            directory=directory,
            directory_off_reason=directory_off_reason,
        )
    except RecipeRejected as err:
        raise InvalidArgumentError(str(err), next_step=err.next_step) from err
    params: dict = {"recipe": call.recipe, "layer_path": abs_layer, "output_path": abs_out}
    if call.crs is not None:
        params["crs"] = call.crs
    if call.lon_field is not None:
        params["lon_field"] = call.lon_field
    if call.lat_field is not None:
        params["lat_field"] = call.lat_field
    try:
        result = get_executor().dispatch("run_recipe", params, timeout=300)
    except ExecutorError as err:
        message = err.message
        if "RECIPE_CRS" in message:
            raise RecipeCrsError(message) from err
        if "RECIPE_EMPTY" in message:
            raise RecipeEmptyError(message) from err
        if "LAYER_NOT_FOUND" in message:
            raise LayerNotFoundError(_layer_named_in(message, abs_layer)) from err
        if "RECIPE_FIELDS" in message or "RECIPE_GEOMETRY" in message or "RECIPE_UNKNOWN" in message:
            raise InvalidArgumentError(
                message,
                next_step="call qgis_layer_inspect on the layer, then retry qgis_recipe",
            ) from err
        raise
    extent = result.get("extent")
    if extent is not None:
        extent = [float(value) for value in extent]
    return RecipeResult(
        output_path=user_abs(result["output_path"]),
        name=call.name,
        recipe=call.recipe,
        source=call.source,
        n_input=int(result.get("n_input") or 0),
        n_output=int(result.get("n_output") or 0),
        crs=(result.get("crs") or call.crs or None),
        source_crs=result.get("source_crs") or None,
        extent=extent,
    )


# ---------------------------------------------------------------------------
# Tools — Escape hatch (1)
# ---------------------------------------------------------------------------


def qgis_eval(
    code: Annotated[str, Field(description="PyQGIS source to execute. Try qgis_expression, qgis_recipe, qgis_field_summary, qgis_attribute_join, qgis_sample_raster, qgis_nearest, or qgis_erase first.")],
    return_vars: Annotated[list[str] | None, Field(description="Local variable names to capture from the executed scope and return JSON-serialized.")] = None,
) -> EvalResult:
    """Execute arbitrary PyQGIS. Escape hatch — try qgis_expression first.

    When to use: a calculated column or a feature filter is qgis_expression,
    not this tool. A reproject, centroids, exploding parts, points from
    longitude and latitude, or an extent polygon is qgis_recipe. A field
    summary, a key join, a raster sample, the nearest feature, or an erase
    is the tool of that name. A trajectory CSV as lines is
    qgis_trajectory_lines. Metres of line inside each polygon is
    qgis_length_in_zones. Polygon area in square metres is qgis_polygon_area.
    Use qgis_eval only when no workflow tool fits —
    an unusual processing
    algorithm, a custom symbology that ``qgis_style_*`` can't express, or
    interactive debugging. For routine work (load, style, render, export,
    batch, deck) use the dedicated tools. There is no Python sandbox.

    ``allow_python_eval`` in ``~/.config/qgis-mcp-workflows/config.toml``
    defaults to true, so this tool stays available. Set the key false, or
    set ``QGIS_MCP_WORKFLOWS_ALLOW_PYTHON_EVAL=0``, to refuse it. The
    environment wins over the file. There is no CLI flag. A config.toml that
    cannot be read or parsed, a key that is not a TOML boolean or sits inside
    a [table], or an environment value other than 1 or 0 also refuses it; the
    error names the cause and the fix.

    In plugin transport, executes inside the running QGIS process. In
    headless transport, executes in the standalone PyQGIS subprocess.
    Either way, this can mutate state — annotated as destructive.

    Crash traps (checked on QGIS 3.34; in plugin transport a crash closes
    QGIS Desktop):
    - Keep the object that owns a returned part in a variable:
      ``ranges = layer.renderer().ranges()``, then
      ``ranges[0].symbol().clone()``. The one-line chain frees the range
      first and crashes; so does ``QgsPalLayerSettings().format().buffer()``.
    - After ``setRenderer``, the old renderer and its symbols are freed;
      do not touch them.
    - Plugin transport runs this code on Desktop's GUI thread: no dialogs,
      event loops or long loops, which freeze it. Headless stops a call at
      its timeout (300 s) and loses the loaded project.

    Returns: ``EvalResult`` with stdout, stderr, captured ``return_values``
    (if ``return_vars`` was given), and exception traceback (if any).
    """
    refusal = python_eval_refusal()
    if refusal is not None:
        from qgis_mcp_workflows.errors import PythonEvalDisabledError

        reason, fix = refusal
        raise PythonEvalDisabledError(reason, fix)

    from qgis_mcp_workflows.executors import get_executor

    params: dict = {"code": code}
    if return_vars is not None:
        params["return_vars"] = list(return_vars)

    result = get_executor().dispatch("execute_code", params, timeout=300)

    exception_text: str | None = None
    if not result.get("executed", True):
        exception_text = result.get("traceback") or result.get("error")

    return EvalResult(
        stdout=result.get("stdout", ""),
        stderr=result.get("stderr", ""),
        return_values=result.get("return_values") if return_vars is not None else None,
        exception=exception_text,
    )


# Registered through the provenance hook so successful evals enter the state
# ledger (spec §6); the module keeps the plain function for Python callers.
mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, idempotentHint=False, destructiveHint=True, openWorldHint=True
    )
)(with_provenance(qgis_eval))


# Trigger compound-mode tool registration if env var requested it.
# This must come AFTER all standalone tool functions are defined (compound.py imports them).
_register_compound_tools_if_enabled()


# ---------------------------------------------------------------------------
# Transport selection
# ---------------------------------------------------------------------------


_TRANSPORTS = ("plugin", "headless", "auto")

# Process basenames for QGIS Desktop. The headless backend is a Python
# interpreter running headless_runner.py, so it does not match. Exact names
# only: a substring would also match this server.
_DESKTOP_BASENAMES = frozenset({
    "qgis",
    "qgis.bin",
    "qgis-bin",
    "qgis-bin.exe",
    "qgis.exe",
    "qgis-ltr",
    "qgis-ltr-bin",
    "qgis-ltr-bin.exe",
})


def config_path():
    """Per-machine override. DESIGN §2. Missing file means no override."""
    from pathlib import Path

    return Path.home() / ".config" / "qgis-mcp-workflows" / "config.toml"


_TOML_QUOTING_HINT = (
    "In a double-quoted TOML string a backslash starts an escape, so write a Windows "
    "path in single quotes (recipe_dir = 'C:\\Users\\me\\recipes') or with forward "
    'slashes (recipe_dir = "C:/Users/me/recipes").'
)
_EVAL_ENV = "QGIS_MCP_WORKFLOWS_ALLOW_PYTHON_EVAL"


class ConfigProblem(BaseModel):
    """Why ``config.toml`` exists but could not be used."""

    path: str
    error: str
    hint: str

    def sentence(self) -> str:
        return f"{self.path} {self.error}. {self.hint}"


_CONFIG_MAX_BYTES = 1024 * 1024


def _short_repr(value: object, limit: int = 60) -> str:
    """``repr`` cut to ``limit`` characters, for config values echoed into errors.

    Tables and arrays are named, not printed: tomllib builds a table thousands
    of levels deep from a short dotted header, and ``repr`` of it overflows.
    """
    if isinstance(value, dict):
        return "<a table>"
    if isinstance(value, list):
        return "<an array>"
    text = repr(value)
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _read_user_config() -> tuple[dict, ConfigProblem | None]:
    """``(data, problem)`` from ``config.toml``.

    Only nothing at the path (no file, no link) is ``({}, None)``. Anything
    else that is not a readable UTF-8 TOML file under 1 MiB is ``({}, problem)``:
    a directory, a dangling or looping link, an unreadable file, UTF-16, a
    parse error, or a value tomllib cannot build (a 5000-digit integer, deep
    nesting). Callers that only want defaults can ignore ``problem``; the eval
    gate must not (TASK-27). A leading UTF-8 byte-order mark is allowed;
    Windows PowerShell 5.1 writes one.
    """
    import stat as _stat
    import tomllib

    path = config_path()

    def problem(error: str, hint: str) -> tuple[dict, ConfigProblem]:
        return {}, ConfigProblem(path=str(path), error=error, hint=hint)

    unreadable = "Make it a readable file for this user, or delete it."
    try:
        path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return {}, None  # nothing at the path, so nothing could have set a key
    except OSError as exc:
        return problem(f"cannot be read ({exc})", unreadable)
    try:
        mode = path.stat().st_mode  # follows a link
    except OSError as exc:
        if path.is_symlink():
            return problem(
                f"is a link whose target cannot be opened ({exc})",
                "Point the link at the real file, or delete it.",
            )
        return problem(f"cannot be read ({exc})", unreadable)
    if _stat.S_ISDIR(mode):
        return problem("is a directory, not a file", unreadable)
    if not _stat.S_ISREG(mode):
        return problem("is not a regular file", unreadable)
    try:
        with path.open("rb") as fh:
            raw = fh.read(_CONFIG_MAX_BYTES + 1)
    except OSError as exc:
        return problem(f"cannot be read ({exc})", unreadable)
    if len(raw) > _CONFIG_MAX_BYTES:
        return problem(
            f"is larger than {_CONFIG_MAX_BYTES // 1024} KiB",
            "A config.toml holds a few keys; trim it.",
        )
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        return problem(
            f"is not UTF-8 text ({exc})",
            "Save it as UTF-8; Notepad's 'Unicode' option writes UTF-16.",
        )
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        return problem(f"does not parse as TOML ({exc})", _TOML_QUOTING_HINT)
    except (ValueError, RecursionError) as exc:
        # tomllib lets these through: int() past the 4300-digit limit, deep nesting.
        return problem(
            f"does not parse as TOML ({type(exc).__name__}: {str(exc)[:200]})",
            "Remove the very long number or the deeply nested value.",
        )
    return data, None


def load_user_config() -> dict:
    """Read ``config.toml``. A missing file is an empty config.

    A file that cannot be read or parsed is also empty here, so transport,
    host, and port fall back to the environment or their defaults. The eval
    gate does not use this: it fails closed on such a file
    (``python_eval_refusal``).
    """
    data, problem = _read_user_config()
    if problem is not None:
        logger.warning(
            "ignoring %s qgis_eval is refused unless %s=1.", problem.sentence(), _EVAL_ENV
        )
    return data


def user_config_problem() -> ConfigProblem | None:
    """Why ``config.toml`` could not be used, or None when it is missing or parsed."""
    return _read_user_config()[1]


def _config_file_check() -> dict:
    """The ``config_file`` entry of ``qgis_diagnose``: present and parsed, or why not."""
    path = config_path()
    problem = user_config_problem()
    if problem is None:
        try:
            present = path.is_file()
        except OSError:
            present = False
        return {"name": "config_file", "status": "ok", "detail": {"path": str(path), "present": present}}
    return {
        "name": "config_file",
        "status": "error",
        "detail": {
            **problem.model_dump(),
            "effect": (
                f"qgis_eval is refused unless {_EVAL_ENV}=1. Transport, host, port, and "
                "recipe_dir come from the environment or their defaults."
            ),
        },
    }


def _nested_key_table(data: dict, key: str) -> str | None:
    """``[table.name]`` of the first table below the top level that holds ``key``.

    TOML puts every key after a ``[table]`` header into that table, so a key
    written there does not apply at the top level. Iterative: tomllib builds
    a dict thousands of levels deep from a short dotted header.
    """
    stack: list[tuple[tuple[str, ...], object]] = [((), data)]
    while stack:
        prefix, node = stack.pop()
        if isinstance(node, list):
            stack.extend((prefix, item) for item in reversed(node))
            continue
        if not isinstance(node, dict):
            continue
        if prefix and key in node:
            return "[" + ".".join(prefix) + "]"
        stack.extend(((*prefix, str(name)), value) for name, value in reversed(node.items()))
    return None


_TABLE_HINT = "TOML puts every key after a [table] header into that table."


def python_eval_refusal() -> tuple[str, str] | None:
    """``(reason, fix)`` when ``qgis_eval`` is refused, None when it may run.

    ``QGIS_MCP_WORKFLOWS_ALLOW_PYTHON_EVAL`` wins over the file, a broken file
    included: ``1`` enables, ``0`` or any other non-blank value refuses (an
    unknown value used to be ignored, so ``=false`` left eval on). Then
    config.toml, failing closed (TASK-27): a file that exists but cannot be
    read or parsed refuses, because it may hold ``allow_python_eval = false``;
    so does a top-level value that is not a TOML boolean, and a key that sits
    inside a ``[table]`` instead of the top level. A missing file or a key
    found nowhere leaves eval on.
    """
    env = os.environ.get(_EVAL_ENV, "").strip()
    if env == "1":
        return None
    if env == "0":
        return (
            f"{_EVAL_ENV}=0 (the environment wins over config.toml).",
            f"set {_EVAL_ENV}=1 or unset it",
        )
    if env:
        return (
            f"{_EVAL_ENV}={_short_repr(env)} is not 1 or 0, and an unrecognised value "
            "refuses eval.",
            f"set {_EVAL_ENV}=1 (or 0), or unset it,",
        )
    data, problem = _read_user_config()
    if problem is not None:
        logger.warning("refusing qgis_eval: %s", problem.sentence())
        return (
            f"{problem.sentence()} Until it parses, qgis_eval stays off in case the file "
            "sets allow_python_eval = false.",
            f"fix {problem.path} as described, or set {_EVAL_ENV}=1,",
        )
    if "allow_python_eval" not in data:
        table = _nested_key_table(data, "allow_python_eval")
        if table is None:
            return None
        return (
            f"allow_python_eval is under {table} in {config_path()}, not at the top level, "
            f"so it does not apply. {_TABLE_HINT}",
            "move allow_python_eval above the first [table] header,",
        )
    value = data["allow_python_eval"]
    if value is True:
        return None
    if value is False:
        return (
            "allow_python_eval is false.",
            "set allow_python_eval = true in ~/.config/qgis-mcp-workflows/config.toml "
            f"(or {_EVAL_ENV}=1)",
        )
    return (
        f"allow_python_eval = {_short_repr(value)} in {config_path()} is not a TOML boolean.",
        "write allow_python_eval = true or allow_python_eval = false, without quotes,",
    )


def allow_python_eval() -> bool:
    """Whether ``qgis_eval`` may run. See ``python_eval_refusal`` for the rules."""
    return python_eval_refusal() is None


def recipe_directory():
    """``(directory, off_reason)`` for user recipes.

    ``QGIS_MCP_WORKFLOWS_RECIPE_DIR`` wins over ``recipe_dir`` in config.toml.
    An empty value, ``0``, ``off``, or ``false`` turns the directory off, and so
    do a missing key, ``recipe_dir = false``, and a blank string; then
    ``off_reason`` is None. A config.toml that cannot be read or parsed, a
    ``recipe_dir`` that is not a string, or one inside a ``[table]`` also
    leaves it off, and ``off_reason`` says why. This does not follow
    ``allow_python_eval``.
    """
    from pathlib import Path

    env = os.environ.get("QGIS_MCP_WORKFLOWS_RECIPE_DIR")
    if env is not None:
        text = env.strip()
        if text.lower() in ("", "0", "off", "false"):
            return None, None
        return Path(text), None
    cfg, problem = _read_user_config()
    if problem is not None:
        return None, f"A user recipe directory is off because {problem.sentence()}"
    if "recipe_dir" not in cfg:
        table = _nested_key_table(cfg, "recipe_dir")
        if table is None:
            return None, None
        return None, (
            f"recipe_dir is under {table} in {config_path()}, not at the top level, so the "
            f"user recipe directory is off. {_TABLE_HINT} Move it above the first [table] header."
        )
    value = cfg["recipe_dir"]
    if isinstance(value, str):
        return (Path(value.strip()), None) if value.strip() else (None, None)
    if value is False:
        return None, None
    return None, (
        f"recipe_dir = {_short_repr(value)} in {config_path()} is not a string, so the user recipe "
        "directory is off. Set it to a directory path in single quotes."
    )


def resolve_transport(cli: str | None) -> tuple[str, str]:
    """``(transport, source)``. CLI, then env, then config.toml, then auto."""
    if cli:
        return cli, "--transport"
    env = os.environ.get("QGIS_MCP_WORKFLOWS_TRANSPORT", "").strip().lower()
    if env in _TRANSPORTS:
        return env, "QGIS_MCP_WORKFLOWS_TRANSPORT"
    if env:
        logger.warning("Unknown QGIS_MCP_WORKFLOWS_TRANSPORT=%r; ignoring", env)
    raw = load_user_config().get("transport", "")
    if not isinstance(raw, str):
        # main() calls this before the MCP handshake, so a bad value must not raise.
        logger.warning("ignoring transport=%s in %s", _short_repr(raw), config_path())
        raw = ""
    file_value = raw.strip().lower()
    if file_value in _TRANSPORTS:
        return file_value, str(config_path())
    if file_value:
        logger.warning("ignoring transport=%r in %s", file_value, config_path())
    return "auto", "default"


def _file_port(value: object, default: int) -> int:
    """``port`` from config.toml: an integer or digits; anything else is the default."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            pass
    logger.warning("ignoring port=%s in %s", _short_repr(value), config_path())
    return default


def resolve_endpoint() -> tuple[str, int]:
    """Host and port. Env wins over config.toml, which wins over the defaults.

    The environment stays strict (a bad ``QGIS_MCP_WORKFLOWS_PORT`` raises).
    A file value of the wrong type is ignored with a warning, so a bad
    config.toml cannot stop the server before the MCP handshake (TASK-27).
    """
    from qgis_mcp_workflows.helpers import DEFAULT_HOST, DEFAULT_PORT

    cfg = load_user_config()
    host = os.environ.get("QGIS_MCP_WORKFLOWS_HOST")
    if not host:
        file_host = cfg.get("host")
        if isinstance(file_host, str) and file_host:
            host = file_host
        else:
            if file_host is not None and file_host != "":
                logger.warning("ignoring host=%s in %s", _short_repr(file_host), config_path())
            host = DEFAULT_HOST
    port_raw = os.environ.get("QGIS_MCP_WORKFLOWS_PORT")
    if port_raw is None or port_raw == "":
        port = _file_port(cfg["port"], DEFAULT_PORT) if "port" in cfg else DEFAULT_PORT
        return str(host), port
    return str(host), int(port_raw)


def _is_qgis_desktop_process(name: str) -> bool:
    """True for a QGIS Desktop executable name, not for this server or Python.

    Splits on both separators so a Windows image path is recognized on any host.
    """
    base = name.strip().replace("\\", "/").rsplit("/", 1)[-1].lower()
    return base in _DESKTOP_BASENAMES


def _qgis_desktop_running() -> bool:
    """Whether QGIS Desktop's process is up.

    A failure to look (no ``ps``, a hung task list) is treated as "not running"
    so an unattended ``auto`` session can still reach headless. The warning is
    the record of that guess.
    """
    try:
        if sys.platform == "win32":
            return _windows_qgis_desktop_running()
        if sys.platform.startswith("linux") and os.path.isdir("/proc"):
            return _proc_qgis_desktop_running()
        return _ps_qgis_desktop_running()
    except Exception:
        logger.warning("could not tell whether QGIS Desktop is running", exc_info=True)
        return False


def _proc_qgis_desktop_running() -> bool:
    me = str(os.getpid())
    for entry in os.listdir("/proc"):
        if not entry.isdigit() or entry == me:
            continue
        try:
            with open(f"/proc/{entry}/comm", encoding="utf-8", errors="replace") as fh:
                comm = fh.read()
        except OSError:
            continue
        if _is_qgis_desktop_process(comm):
            return True
    return False


def _ps_qgis_desktop_running() -> bool:
    import subprocess

    out = subprocess.run(
        ["ps", "-ax", "-o", "comm="],
        capture_output=True,
        text=True,
        timeout=2,
        stdin=subprocess.DEVNULL,
    )
    if out.returncode != 0:
        return False
    return any(_is_qgis_desktop_process(line) for line in out.stdout.splitlines())


def _windows_qgis_desktop_running() -> bool:
    import subprocess

    out = subprocess.run(
        ["tasklist", "/FO", "CSV", "/NH"],
        capture_output=True,
        text=True,
        timeout=5,
        stdin=subprocess.DEVNULL,
    )
    if out.returncode != 0:
        return False
    for line in out.stdout.splitlines():
        image = line.split(",", 1)[0].strip().strip('"')
        if _is_qgis_desktop_process(image):
            return True
    return False


def _plugin_reachable(host: str, port: int, timeout_s: float = 0.5) -> bool:
    """Probe ``host:port`` with a short connect timeout. Used by ``auto`` mode."""
    import socket as _socket

    try:
        with _socket.create_connection((host, port), timeout=timeout_s):
            return True
    except OSError:
        return False


class AutoExecutor:
    """``transport=auto``: plugin if the socket is up, else a guarded headless.

    The server must start even when nothing is listening, or the MCP client
    only sees a closed connection. Each call re-checks the socket. If QGIS
    Desktop is running and Run MCP was not clicked, the call fails instead of
    drawing in a separate empty project. When the socket comes up later, the
    same executor switches to the plugin without an MCP restart.
    """

    def __init__(self, host: str, port: int) -> None:
        self.host = host
        self.port = port
        self._plugin = None
        self._headless = None
        self._backend = ""

    def backend(self) -> str:
        """``plugin`` / ``headless`` after a dispatch, else ``auto``."""
        return self._backend or "auto"

    def dispatch(self, command: str, params: dict | None = None, timeout: int | None = None) -> dict:
        from qgis_mcp_workflows.errors import (
            HeadlessUnavailableError,
            PluginNotStartedError,
            TransportUnavailableError,
        )
        from qgis_mcp_workflows.executors.plugin import PluginExecutor

        if _plugin_reachable(self.host, self.port):
            if self._plugin is None:
                self._plugin = PluginExecutor(host=self.host, port=self.port)
                logger.info("plugin up at %s:%d", self.host, self.port)
            self._backend = "plugin"
            return self._plugin.dispatch(command, params, timeout=timeout)

        if _qgis_desktop_running():
            self._backend = ""
            raise PluginNotStartedError(self.host, self.port)

        if self._headless is None:
            from qgis_mcp_workflows.executors.headless import HeadlessExecutor

            try:
                self._headless = HeadlessExecutor()
            except HeadlessUnavailableError as exc:
                # The launcher detail may carry its own "Next:"; this error has one.
                detail = exc.detail.split(" Next:")[0].rstrip(". ")
                raise TransportUnavailableError(self.host, self.port, detail) from exc
        self._backend = "headless"
        return self._headless.dispatch(command, params, timeout=timeout)


def _build_executor(transport: str, host: str | None = None, port: int | None = None):
    """Construct the executor for the chosen transport.

    ``auto`` uses the plugin when the socket is open. Otherwise it returns an
    ``AutoExecutor`` that starts anyway: headless only when QGIS Desktop is not
    running, and ``PluginNotStartedError`` when Desktop is open but Run MCP was
    not clicked. Headless is not constructed at startup, so a missing launcher
    does not close the MCP connection. An explicit ``headless`` still raises
    ``HeadlessUnavailableError`` at startup.
    """
    from qgis_mcp_workflows.executors.plugin import PluginExecutor
    from qgis_mcp_workflows.helpers import DEFAULT_HOST, DEFAULT_PORT

    if host is None:
        host = os.environ.get("QGIS_MCP_WORKFLOWS_HOST", DEFAULT_HOST)
    if port is None:
        port = int(os.environ.get("QGIS_MCP_WORKFLOWS_PORT", str(DEFAULT_PORT)))
    else:
        port = int(port)

    if transport == "plugin":
        return PluginExecutor(host=host, port=port), "plugin"
    if transport == "headless":
        from qgis_mcp_workflows.executors.headless import HeadlessExecutor

        return HeadlessExecutor(), "headless"
    if transport == "auto":
        if _plugin_reachable(host, port):
            return PluginExecutor(host=host, port=port), "plugin"
        if _qgis_desktop_running():
            logger.warning(
                "QGIS Desktop is running but %s:%d is closed. "
                "Click Run MCP (Plugins menu: QGIS MCP). Not falling back to headless.",
                host, port,
            )
        return AutoExecutor(host, port), "auto"
    raise ValueError(f"Unknown transport: {transport!r}. Use plugin / headless / auto.")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def _version() -> str:
    """Package version, read from installed metadata.

    Previously hardcoded, which silently drifted (server logged 1.3.0 while
    pyproject.toml said 1.4.0). Reading it keeps the banner honest.
    """
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("qgis-mcp-workflows")
    except PackageNotFoundError:  # running from a source tree without an install
        return "unknown"


def main() -> None:
    """Run the MCP server.

    Transport: ``--transport``, else ``QGIS_MCP_WORKFLOWS_TRANSPORT``, else
    ``~/.config/qgis-mcp-workflows/config.toml``, else ``auto``. The chosen
    value is logged at WARNING so it shows up before the first tool call
    (console logging is WARNING and above).
    """
    import argparse

    parser = argparse.ArgumentParser(prog="qgis-mcp-workflows-server")
    parser.add_argument(
        "--transport",
        choices=_TRANSPORTS,
        default=None,
        help="QGIS backend: plugin (TCP socket to running QGIS Desktop), "
        "headless (PyQGIS subprocess), auto (plugin if Run MCP is listening; "
        "refuse headless while QGIS Desktop is open and the socket is closed; "
        "otherwise headless). Default: auto, unless env or config.toml sets it.",
    )
    args = parser.parse_args()

    from qgis_mcp_workflows.executors import set_executor

    transport, source = resolve_transport(args.transport)
    host, port = resolve_endpoint()
    executor, chosen = _build_executor(transport, host=host, port=port)
    set_executor(executor)
    # WARNING, not INFO: the console handler drops INFO, and this line is how
    # the chosen backend is visible before any tool call.
    logger.warning(
        "qgis-mcp-workflows v%s transport=%s (from %s). "
        "auto uses the plugin on %s:%d when Run MCP is clicked; if QGIS Desktop "
        "is open and Run MCP was not, tools fail instead of drawing an empty "
        "headless project. Call qgis_diagnose to compare server and plugin versions.",
        _version(), chosen, source, host, port,
    )
    mcp.run()


if __name__ == "__main__":
    main()
