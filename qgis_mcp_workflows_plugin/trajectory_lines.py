"""One line per trip from a trajectory CSV. No PyQGIS.

The server copy lives at ``src/qgis_mcp_workflows/trajectory_lines.py``. The
plugin copy lives at ``qgis_mcp_workflows_plugin/trajectory_lines.py``. They
are the same file, as ``grid.py`` is: the installed server wheel does not
include the plugin package, and QGIS does not import the server package.
``tests/test_trajectory_length_area.py`` checks the bytes match. Keep it
Python 3.9 (QGIS-LTR on macOS).

Column defaults match ``qgis_render_trajectory``: lon, lat, datetime, trip_id,
and an optional mode column. Points stay in file order. A line needs two
points. The reader stops when the next kept point would pass the cap, so the
rest of the file is not read. Nothing is downsampled unless ``sample_rate``
is below 1. That stride is ``round(1/sample_rate)``, the same stride the PNG
tool uses after it has loaded the file.
"""

import math

MAX_POINTS = 2_000_000
MIN_LINE_POINTS = 2


def _finite(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(value)


def check_sample_rate(sample_rate):
    """A fraction in (0, 1], or None when it is not."""
    if isinstance(sample_rate, bool) or not isinstance(sample_rate, (int, float)):
        return None
    value = float(sample_rate)
    if not math.isfinite(value) or value <= 0.0 or value > 1.0:
        return None
    return value


def check_max_points(max_points):
    """An int from 1 through ``MAX_POINTS``, or None."""
    if isinstance(max_points, bool) or not isinstance(max_points, int):
        return None
    if max_points < 1 or max_points > MAX_POINTS:
        return None
    return max_points


def stride_for(sample_rate):
    """Keep row indexes 0, stride, 2*stride, … ``sample_rate`` of 1 keeps every row."""
    if sample_rate >= 1.0:
        return 1
    return max(1, round(1.0 / float(sample_rate)))


def cap_detail(kept, cap, sample_rate):
    return (
        f"TRAJECTORY_LINES_CAP: {kept} points kept would pass the cap of {cap} "
        f"(sample_rate={sample_rate}). The rest of the file was not read."
    )


def empty_detail(n_rows, n_points, n_short, n_skipped):
    return (
        f"TRAJECTORY_LINES_EMPTY: 0 lines from {n_rows} rows "
        f"({n_points} valid points, {n_short} trips with fewer than 2 points, "
        f"{n_skipped} skipped rows)."
    )


def arg_detail(name, value):
    return f"TRAJECTORY_LINES_ARG: {name}={value!r} is not accepted."


def encoding_detail(path):
    """A body byte is not UTF-8. The header may already have been read as ASCII."""
    return (
        f"TRAJECTORY_LINES_ENCODING: a byte in {path!r} is not UTF-8. "
        "The header can be ASCII, so this is the body. No lines were written."
    )


class CapExceeded(Exception):
    """The next kept point would pass the cap. Iteration has stopped."""

    def __init__(self, kept, cap, sample_rate):
        self.kept = kept
        self.cap = cap
        self.sample_rate = sample_rate
        Exception.__init__(self, cap_detail(kept, cap, sample_rate))


def _point(row, lon_col, lat_col, time_col, id_col, mode_col):
    """``(trip_id, lon, lat, time, mode)`` or None when the row is not a point."""
    if not isinstance(row, dict):
        return None
    raw_id = row.get(id_col)
    if raw_id is None:
        return None
    trip_id = str(raw_id).strip()
    if not trip_id:
        return None
    raw_lon = row.get(lon_col)
    raw_lat = row.get(lat_col)
    if isinstance(raw_lon, bool) or isinstance(raw_lat, bool):
        return None
    try:
        lon = float(raw_lon)
        lat = float(raw_lat)
    except (TypeError, ValueError):
        return None
    if not _finite(lon) or not _finite(lat):
        return None
    time_val = row.get(time_col)
    when = "" if time_val is None else str(time_val)
    mode = None
    if mode_col:
        raw_mode = row.get(mode_col)
        mode = "" if raw_mode is None else str(raw_mode)
    return (trip_id, lon, lat, when, mode)


def stream_lines(rows, lon_col, lat_col, time_col, id_col, mode_col, sample_rate, max_points):
    """Group ``rows`` into one line per trip id, in first-seen order.

    ``rows`` is read once. Points of a trip stay in file order. ``n_points``
    counts valid points after the stride, including trips too short to write.
    ``CapExceeded`` stops the read before that point is stored.
    """
    rate = check_sample_rate(sample_rate)
    cap = check_max_points(max_points)
    if rate is None:
        raise ValueError(arg_detail("sample_rate", sample_rate))
    if cap is None:
        raise ValueError(arg_detail("max_points", max_points))
    stride = stride_for(rate)
    order = []
    buckets = {}
    n_rows = 0
    n_points = 0
    n_skipped = 0
    for index, row in enumerate(rows):
        n_rows += 1
        if stride > 1 and (index % stride) != 0:
            continue
        parsed = _point(row, lon_col, lat_col, time_col, id_col, mode_col)
        if parsed is None:
            n_skipped += 1
            continue
        n_points += 1
        if n_points > cap:
            raise CapExceeded(n_points, cap, rate)
        trip_id, lon, lat, when, mode = parsed
        bucket = buckets.get(trip_id)
        if bucket is None:
            bucket = []
            buckets[trip_id] = bucket
            order.append(trip_id)
        bucket.append((lon, lat, when, mode))
    lines = []
    n_short = 0
    n_mixed = 0
    for trip_id in order:
        pts = buckets[trip_id]
        if len(pts) < MIN_LINE_POINTS:
            n_short += 1
            continue
        record = {
            "trip_id": trip_id,
            "n_points": len(pts),
            "datetime_start": pts[0][2],
            "datetime_end": pts[-1][2],
            "coordinates": [(item[0], item[1]) for item in pts],
        }
        if mode_col:
            modes = [item[3] for item in pts]
            shared = modes[0]
            if all(mode == shared for mode in modes):
                record["mode"] = shared
            else:
                record["mode"] = None
                n_mixed += 1
        lines.append(record)
    return {
        "lines": lines,
        "n_rows": n_rows,
        "n_points": n_points,
        "n_skipped": n_skipped,
        "n_short": n_short,
        "n_mixed_mode": n_mixed,
        "sample_rate": rate,
        "downsampled": rate < 1.0,
    }
