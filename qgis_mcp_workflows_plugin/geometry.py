"""Buffer CRS choice, dissolve groups, clip checks, voronoi cell claims.

Length and area use the same measurement CRS as a buffer: a geographic layer
is measured in a projected CRS and written back in the source CRS. A zone
length is the sum of pieces already cut to that polygon.

No PyQGIS import. The plugin applies these decisions to real geometries.
A geographic buffer is measured in a projected CRS and written back in the
source CRS. Dissolve is one feature, or one feature per field value.
"""

import math
import os

BUFFER_SEGMENTS = 8
VORONOI_MIN_POINTS = 3

# Map-unit length in metres. distance_m is divided by this to get map units.
METRES_PER_UNIT = {
    "m": 1.0,
    "km": 1000.0,
    "cm": 0.01,
    "mm": 0.001,
    "ft": 0.3048,
    "us_ft": 1200.0 / 3937.0,
    "yd": 0.9144,
    "mi": 1609.344,
    "nmi": 1852.0,
}

_OUTPUT_SUFFIXES = (".gpkg", ".geojson", ".json")


def _finite(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(value)


def utm_epsg(lon, lat):
    """EPSG code for the UTM zone of a WGS84 lon/lat, or None outside UTM."""
    if not _finite(lon) or not _finite(lat):
        return None
    if lon < -180.0 or lon > 180.0 or lat < -80.0 or lat > 84.0:
        return None
    zone = 60 if lon == 180.0 else int((lon + 180.0) / 6.0) + 1
    if zone < 1 or zone > 60:
        return None
    base = 32600 if lat >= 0.0 else 32700
    return base + zone


def _projected_epsg(lon, lat):
    """A metre CRS for a WGS84 lon/lat: UTM, or a polar stereographic."""
    if not _finite(lon) or not _finite(lat):
        return None
    if lon < -180.0 or lon > 180.0 or lat < -90.0 or lat > 90.0:
        return None
    if lat > 84.0:
        return 3995
    if lat < -80.0:
        return 3031
    return utm_epsg(lon, lat)


def plan_buffer(source_crs, geographic, unit, lon, lat):
    """Return ``(measure_crs, metres_per_unit, reproject)`` or None.

    ``reproject`` means buffer in ``measure_crs`` and transform the polygons
    back to the source CRS. A known linear unit on a named projected CRS is
    buffered in place after converting metres into that unit.
    """
    if geographic:
        epsg = _projected_epsg(lon, lat)
        if epsg is None:
            return None
        return (f"EPSG:{epsg}", 1.0, True)
    factor = METRES_PER_UNIT.get(unit)
    if factor is not None and source_crs and source_crs != "unknown":
        return (source_crs, factor, False)
    if not source_crs or source_crs == "unknown":
        return None
    epsg = _projected_epsg(lon, lat)
    if epsg is None:
        return None
    return (f"EPSG:{epsg}", 1.0, True)


def check_distance_m(distance_m):
    """A positive finite float, or None when ``distance_m`` is not metres."""
    if isinstance(distance_m, bool) or not isinstance(distance_m, (int, float)):
        return None
    value = float(distance_m)
    if not math.isfinite(value) or value <= 0.0:
        return None
    return value


def output_suffix_ok(path):
    return os.path.splitext(str(path))[1].lower() in _OUTPUT_SUFFIXES


def buffer_crs_detail(layer_crs):
    return f"BUFFER_CRS: no projected CRS can be chosen for layer CRS {layer_crs}."


def buffer_empty_detail(n, geom, crs):
    return f"BUFFER_EMPTY: 0 features to buffer ({geom}, {crs}, n={n})."


def buffer_geometry_detail(geom, crs):
    return f"BUFFER_GEOMETRY: layer must be point, line, or polygon. layer is {geom} ({crs})."


def group_key(value):
    """Equality key for a dissolve field. 1 and 1.0 match. The string '1' does not."""
    if value is None:
        return ("null",)
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, (int, float)):
        if isinstance(value, float) and value != value:
            return ("nan",)
        return ("num", float(value))
    return ("str", str(value))


def dissolve_groups(n, keys):
    """Index groups. ``keys is None`` is one group. Otherwise first-seen order."""
    if n <= 0:
        return []
    if keys is None:
        return [list(range(n))]
    order = []
    groups = {}
    for index, key in enumerate(keys):
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(index)
    return [groups[key] for key in order]


def dissolve_empty_detail(n, geom, crs):
    return f"DISSOLVE_EMPTY: 0 features to dissolve ({geom}, {crs}, n={n})."


def clip_roles_ok(input_geom, overlay_geom):
    return input_geom in ("point", "line", "polygon") and overlay_geom == "polygon"


def clip_empty_detail(n_input, input_geom, input_crs, n_overlay, overlay_geom, overlay_crs):
    return (
        f"CLIP_EMPTY: 0 of {n_input} input features ({input_geom}, {input_crs}) "
        f"fell inside {n_overlay} overlay features ({overlay_geom}, {overlay_crs})."
    )


def clip_geometry_detail(input_geom, input_crs, overlay_geom, overlay_crs):
    return (
        "CLIP_GEOMETRY: overlay must be polygon and input must be point, line, or polygon. "
        f"input is {input_geom} ({input_crs}); overlay is {overlay_geom} ({overlay_crs})."
    )


def voronoi_ready(n_points):
    return n_points >= VORONOI_MIN_POINTS


def claim_cells(n_points, pairs):
    """``(point_index, cell_index)`` pairs. The first pair wins a point or a cell."""
    used_cells = set()
    claimed = set()
    chosen = {}
    for point_i, cell_i in pairs:
        if point_i in claimed or cell_i in used_cells:
            continue
        if point_i < 0 or point_i >= n_points:
            continue
        claimed.add(point_i)
        used_cells.add(cell_i)
        chosen[point_i] = cell_i
    return [(index, chosen[index]) for index in range(n_points) if index in chosen]


def voronoi_points_detail(n, geom, crs):
    return (
        f"VORONOI_POINTS: need at least {VORONOI_MIN_POINTS} points with geometry, "
        f"got {n} ({geom}, {crs})."
    )


def voronoi_empty_detail(crs):
    return f"VORONOI_EMPTY: Voronoi diagram came out empty ({crs})."


def voronoi_geometry_detail(geom, crs):
    return f"VORONOI_GEOMETRY: layer must be points. layer is {geom} ({crs})."


def keep_single_part(type_matches, drop_other_type):
    """Whether a non-collection geometry is written.

    Clip leaves ``drop_other_type`` false, so a polygon that only shares an
    edge is written as that line. Erase sets it, so a line left from a
    polygon difference is dropped. ``type_matches`` is None when the type
    cannot be read, and that geometry is kept on either path.
    """
    if not drop_other_type:
        return True
    if type_matches is None:
        return True
    return bool(type_matches)


MAX_MEASURE_FEATURES = 250_000


def _positive_factor(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    factor = float(value)
    if not math.isfinite(factor) or factor <= 0.0:
        return None
    return factor


def _non_negative(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number < 0.0:
        return None
    return number


def map_length_m(length_map, metres_per_unit):
    """Map-unit length as metres, or None when it is not a length."""
    length = _non_negative(length_map)
    factor = _positive_factor(metres_per_unit)
    if length is None or factor is None:
        return None
    return length * factor


def map_area_m2(area_map, metres_per_unit):
    """Map-unit area as square metres, or None when it is not an area."""
    area = _non_negative(area_map)
    factor = _positive_factor(metres_per_unit)
    if area is None or factor is None:
        return None
    return area * factor * factor


def sum_zone_length(piece_lengths_m):
    """Metres of line inside one polygon.

    Each value is one piece already cut to the polygon. A line that crosses
    the boundary is split first; the uncut length is not an argument. Zero,
    negative, and non-numeric pieces add nothing.
    """
    total = 0.0
    for piece in piece_lengths_m:
        if isinstance(piece, bool) or not isinstance(piece, (int, float)):
            continue
        if not math.isfinite(piece) or piece <= 0.0:
            continue
        total += float(piece)
    return total


def length_roles_ok(zone_geom, line_geom):
    return zone_geom == "polygon" and line_geom == "line"


def area_geometry_ok(geom):
    return geom == "polygon"


def length_crs_detail(layer_crs):
    return f"LENGTH_CRS: no projected CRS can be chosen for line CRS {layer_crs}."


def length_empty_detail(n_lines, line_geom, line_crs, n_zones, zone_geom, zone_crs):
    return (
        f"LENGTH_EMPTY: 0 metres of line inside {n_zones} zones ({zone_geom}, {zone_crs}) "
        f"from {n_lines} lines ({line_geom}, {line_crs})."
    )


def length_geometry_detail(zone_geom, zone_crs, line_geom, line_crs):
    return (
        "LENGTH_GEOMETRY: zones must be polygons and lines must be lines. "
        f"zones are {zone_geom} ({zone_crs}); lines are {line_geom} ({line_crs})."
    )


def length_too_many_detail(n_zones, n_lines, cap):
    return (
        f"LENGTH_TOO_MANY: {n_zones} polygons and {n_lines} lines; "
        f"each layer is capped at {cap} features."
    )


def area_crs_detail(layer_crs):
    return f"AREA_CRS: no projected CRS can be chosen for layer CRS {layer_crs}."


def area_empty_detail(n, geom, crs):
    return f"AREA_EMPTY: 0 polygons with an area ({geom}, {crs}, n={n})."


def area_geometry_detail(geom, crs):
    return f"AREA_GEOMETRY: layer must be polygons. layer is {geom} ({crs})."


def area_too_many_detail(n, cap):
    return f"AREA_TOO_MANY: {n} polygons; the cap is {cap} features."
