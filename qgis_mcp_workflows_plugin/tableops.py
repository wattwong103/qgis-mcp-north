"""Key joins, field summaries, nearest-feature picks, and CSV URIs.

No PyQGIS import. The plugin applies these decisions to real layers.
A key join compares text, so ``13101``, ``13101.0`` and ``"13101.0"`` match.
Nearest picks the lowest index on a tie. Distance is metres, measured by
the plugin in a projected CRS.
"""

import math
import os
import re
from urllib.parse import quote

PAIR_LIMIT = 250000
SAMPLE_LIMIT = 2000000
SUMMARY_LIST_LIMIT = 200000
DISTINCT_CAP = 10000
DISTINCT_SAMPLE = 50
_INTEGER_TEXT = re.compile(r"^[+-]?\d+$")


def delimited_csv_uri(absolute_path):
    """Delimited-text URI for a CSV. Windows ``C:\\...`` and macOS ``/Users/...``.

    Spaces and ``?`` are escaped, so a path cannot add provider options.
    ``detectTypes`` stays off: a code such as ``013101`` must stay text.
    Numeric text is still summarized and joined by the text rules.
    """
    normalized = os.fspath(absolute_path).replace("\\", "/")
    options = "?delimiter=,&detectTypes=no&geomType=none"
    if normalized.startswith("//"):
        return "file:" + quote(normalized, safe="/:") + options
    body = normalized if len(normalized) >= 2 and normalized[1] == ":" else normalized.lstrip("/")
    return "file:///" + quote(body, safe="/:") + options


def join_key(value):
    """Text key, or None when the value cannot join.

    A trailing ``.0`` is dropped, so ``13101``, ``13101.0`` and ``"13101.0"``
    match. A leading zero stays: ``"013101"`` is not ``13101``, and
    ``"011002"`` is not ``11002`` or ``"11002.0"``. A boolean is ``true`` or
    ``false``, not ``1``. Blank text and non-finite numbers do not join.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return _number_key(value)
    text = str(value).strip()
    if text == "":
        return None
    return _text_key(text)


def _number_key(number):
    if abs(number) < 1e15 and float(int(number)) == number:
        return str(int(number))
    return format(number, ".12g")


def _text_key(text):
    """Drop one trailing ``.0``. Leave every leading zero in place."""
    if len(text) > 2 and text.endswith(".0"):
        head = text[:-2]
        if _INTEGER_TEXT.match(head):
            return head
    return text


class SummaryTooMany(Exception):
    """A text summary passed ``SUMMARY_LIST_LIMIT`` while reading values."""

    def __init__(self, n):
        self.n = n
        Exception.__init__(self, field_too_many_detail(n))


def table_index(keys):
    """First row for each key, and how many later rows repeated a key."""
    first = {}
    duplicates = 0
    for index, key in enumerate(keys):
        if key is None:
            continue
        if key in first:
            duplicates += 1
            continue
        first[key] = index
    return first, duplicates


def match_keys(target_keys, index):
    """One table-row index per target key, or None. Returns ``(rows, n_matched)``."""
    rows = []
    matched = 0
    for key in target_keys:
        row = None if key is None else index.get(key)
        if row is not None:
            matched += 1
        rows.append(row)
    return rows, matched


def sample_keys(keys, limit=5):
    seen = []
    have = set()
    for key in keys:
        if key is None or key in have:
            continue
        have.add(key)
        seen.append(key)
        if len(seen) >= limit:
            break
    return seen


def joined_names(copy_names, target_names, prefix):
    """Output names for copied fields. A collision gets a ``_j`` suffix."""
    used = set()
    for name in target_names:
        used.add(str(name).lower())
    out = []
    prefix = prefix or ""
    for name in copy_names:
        base = "%s%s" % (prefix, name)
        candidate = base
        if candidate.lower() in used:
            candidate = base + "_j"
            n = 2
            while candidate.lower() in used:
                candidate = "%s_j%d" % (base, n)
                n += 1
        used.add(candidate.lower())
        out.append(candidate)
    return out


def as_number(value):
    """A finite float, or None. Booleans and blank text are not numbers."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if text == "":
            return None
        try:
            number = float(text)
        except ValueError:
            return None
    else:
        return None
    if not math.isfinite(number):
        return None
    return number


def _numeric_result(n, n_null, count, total, total_sq, minimum, maximum):
    mean = None
    stdev = None
    summed = None
    if count:
        mean = total / count
        summed = total
        var = total_sq / count - mean * mean
        if var < 0.0:
            var = 0.0
        stdev = math.sqrt(var)
    return {
        "kind": "numeric",
        "n_features": n,
        "n_null": n_null,
        "count": count,
        "minimum": minimum,
        "maximum": maximum,
        "sum": summed,
        "mean": mean,
        "stdev": stdev,
    }


def _text_result(values, n, n_null):
    distinct = []
    have = set()
    capped = False
    for value in values:
        if value is None:
            continue
        text = str(value).strip()
        if text in have:
            continue
        if len(have) >= DISTINCT_CAP:
            capped = True
            break
        have.add(text)
        distinct.append(text)
    return {
        "kind": "text",
        "n_features": n,
        "n_null": n_null,
        "count": n - n_null,
        "distinct_count": len(have),
        "distinct_values": distinct[:DISTINCT_SAMPLE],
        "distinct_capped": capped,
    }


def summarize_values(values, limit=SUMMARY_LIST_LIMIT):
    """Numeric summary, or a capped distinct list when any value is text.

    ``stdev`` is the population standard deviation (divide by ``count``),
    the same aggregate QGIS calls ``stdev``. An all-null column is numeric
    with ``count`` 0. ``distinct_capped`` means ``distinct_count`` stopped
    at ``DISTINCT_CAP``. Reading stops at ``limit`` values. One more raises
    ``SummaryTooMany`` without pulling the rest of the sequence, including
    when the caller does not know how many values there are.
    """
    rows = []
    n = 0
    n_null = 0
    count = 0
    total = 0.0
    total_sq = 0.0
    minimum = None
    maximum = None
    saw_text = False
    for value in values:
        n += 1
        if n > limit:
            raise SummaryTooMany(n)
        if isinstance(value, str) and value.strip() == "":
            value = None
        rows.append(value)
        if value is None:
            n_null += 1
            continue
        number = as_number(value)
        if number is None:
            saw_text = True
            continue
        count += 1
        total += number
        total_sq += number * number
        if minimum is None or number < minimum:
            minimum = number
        if maximum is None or number > maximum:
            maximum = number
    if saw_text:
        return _text_result(rows, n, n_null)
    return _numeric_result(n, n_null, count, total, total_sq, minimum, maximum)


def summarize_numeric(values):
    """One pass for a numeric column. Text values count as null."""
    n = 0
    n_null = 0
    count = 0
    total = 0.0
    total_sq = 0.0
    minimum = None
    maximum = None
    for value in values:
        n += 1
        number = as_number(value)
        if number is None:
            n_null += 1
            continue
        count += 1
        total += number
        total_sq += number * number
        if minimum is None or number < minimum:
            minimum = number
        if maximum is None or number > maximum:
            maximum = number
    return _numeric_result(n, n_null, count, total, total_sq, minimum, maximum)


def pick_nearest(distance_rows, max_distance=None):
    """One ``(index, distance)`` per row. None distances are skipped.

    The lowest index wins a tie. ``max_distance`` is inclusive. A row with
    no candidate is ``(None, None)``.
    """
    chosen = []
    for row in distance_rows:
        best_i = None
        best_d = None
        for index, dist in enumerate(row):
            if dist is None:
                continue
            if max_distance is not None and dist > max_distance:
                continue
            if best_d is None or dist < best_d or (dist == best_d and index < best_i):
                best_d = dist
                best_i = index
        chosen.append((best_i, best_d))
    return chosen


def pairs_exceed(n_target, n_join, limit=PAIR_LIMIT):
    """True when a known pair count is over ``limit``. Unknown counts are not."""
    if not isinstance(n_target, int) or not isinstance(n_join, int):
        return False
    if isinstance(n_target, bool) or isinstance(n_join, bool):
        return False
    if n_target <= 0 or n_join <= 0:
        return False
    return n_target * n_join > limit


def attr_join_empty_detail(n_target, n_join, target_field, join_field, target_sample, join_sample):
    return (
        "ATTR_JOIN_EMPTY: 0 of %s target features matched %s table rows on %s = %s. "
        "Sample target keys: %s. Sample table keys: %s."
        % (n_target, n_join, target_field, join_field, target_sample, join_sample)
    )


def attr_join_geometry_detail(geom, crs):
    return "ATTR_JOIN_GEOMETRY: target must be point, line, or polygon. target is %s (%s)." % (
        geom,
        crs,
    )


def nearest_empty_detail(n_target, n_join, target_crs, join_crs, max_distance):
    cap = "no max_distance_m" if max_distance is None else "max_distance_m=%s" % max_distance
    return "NEAREST_EMPTY: 0 of %s target features (%s) found a join feature among %s (%s); %s." % (
        n_target,
        target_crs,
        n_join,
        join_crs,
        cap,
    )


def nearest_crs_detail(crs):
    return "NEAREST_CRS: no projected CRS can be chosen for target CRS %s." % crs


def nearest_geometry_detail(target_geom, target_crs, join_geom, join_crs):
    return (
        "NEAREST_GEOMETRY: target and join must be point, line, or polygon. "
        "target is %s (%s); join is %s (%s)." % (target_geom, target_crs, join_geom, join_crs)
    )


def nearest_transform_detail(n, join_crs, measure_crs):
    return "NEAREST_CRS: %s join features (%s) could not be measured in %s." % (
        n,
        join_crs,
        measure_crs,
    )


def nearest_too_many_detail(n_target, n_join):
    return (
        "NEAREST_TOO_MANY: %s target features x %s join features is over %s. "
        "Clip one layer first." % (n_target, n_join, PAIR_LIMIT)
    )


def sample_empty_detail(n_input, points_crs, raster_crs, band):
    return "SAMPLE_EMPTY: 0 of %s points (%s) hit a value on band %s of the raster (%s)." % (
        n_input,
        points_crs,
        band,
        raster_crs,
    )


def sample_geometry_detail(geom, crs):
    return "SAMPLE_GEOMETRY: points_path must be points. layer is %s (%s)." % (geom, crs)


def sample_band_detail(band, n_bands, raster_crs):
    return "SAMPLE_BAND: band %s is outside 1..%s on raster CRS %s." % (band, n_bands, raster_crs)


def sample_too_many_detail(n):
    return (
        "SAMPLE_TOO_MANY: %s points. Filter with qgis_expression, then retry qgis_sample_raster."
        % n
    )


def raster_sample_action(sample_ok, inside_extent):
    """``value``, ``identify``, or ``null`` for one point.

    A point outside the raster is null. ``sample()`` can report success with
    a 0 past the edge, and ``identify()`` can do the same when the band has
    no nodata. Inside the extent, a failed ``sample()`` may use ``identify()``.
    """
    if not inside_extent:
        return "null"
    if sample_ok:
        return "value"
    return "identify"


def erase_empty_detail(n_input, input_geom, input_crs, n_overlay, overlay_crs):
    return (
        "ERASE_EMPTY: 0 of %s input features (%s, %s) remained after subtracting "
        "%s overlay polygons (%s)." % (n_input, input_geom, input_crs, n_overlay, overlay_crs)
    )


def erase_keeps_all(n_parts):
    """An empty overlay subtracts nothing. A failed union of real parts does not."""
    return isinstance(n_parts, int) and not isinstance(n_parts, bool) and n_parts <= 0


def erase_mask_detail(n_parts, crs):
    return "ERASE_MASK: %s overlay polygons (%s) could not be unioned, so nothing was written." % (
        n_parts,
        crs,
    )


def erase_crs_detail(overlay_crs, input_crs):
    return "ERASE_CRS: overlay CRS %s could not be transformed into input CRS %s." % (
        overlay_crs,
        input_crs,
    )


def erase_geometry_detail(input_geom, input_crs, overlay_geom, overlay_crs):
    return (
        "ERASE_GEOMETRY: input must be point, line, or polygon and the overlay must be "
        "polygons. input is %s (%s); overlay is %s (%s)."
        % (input_geom, input_crs, overlay_geom, overlay_crs)
    )


def field_missing_detail(field, names):
    return "FIELD_NOT_FOUND: %s. Available: %s" % (field, names)


def field_too_many_detail(n):
    return (
        "FIELD_SUMMARY_TOO_MANY: %s features and the field is not numeric. "
        "A text summary stops at %s features." % (n, SUMMARY_LIST_LIMIT)
    )
