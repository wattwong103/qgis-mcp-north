"""Japan Standard Mesh (JIS X 0410) codes to cells. No PyQGIS.

The server copy lives at ``src/qgis_mcp_workflows/jismesh.py``. The plugin copy
lives at ``qgis_mcp_workflows_plugin/jismesh.py``. They are the same file, as
``grid.py`` is: the installed server wheel does not include the plugin package,
and QGIS does not import the server package. ``tests/test_jismesh.py`` reads
both and checks the bytes match. Keep it Python 3.9 (QGIS-LTR on macOS).

Levels 3 (1 km, 8 digits) and 4 (500 m, 9 digits). A code is
``pp uu q v r w [k]``: first-order lat ``pp`` (40' bands) and lon ``uu``
(degrees past 100 E), second-order ``q v`` (0-7, 5' x 7.5'), third-order ``r w``
(0-9, 30" x 45"), and the level-4 quadrant ``k`` (1 SW, 2 SE, 3 NW, 4 NE).
The cells are defined on JGD2011 (EPSG:6668). Pinned against PFLOW
``spatial_bin`` and GUFM ``mobility.vocab`` in the tests.
"""

MESH_CRS = "EPSG:6668"
MAX_CELLS = 250_000
LEVEL_DIGITS = {3: 8, 4: 9}
CELL_DEG = {3: (1.0 / 80.0, 1.0 / 120.0), 4: (1.0 / 160.0, 1.0 / 240.0)}  # (dlon, dlat)
_DIGITS = frozenset("0123456789")


def code_level(code):
    """3 or 4 when ``code`` is the text of a valid level-3 or level-4 code, else None."""
    if not isinstance(code, str) or len(code) not in (8, 9) or not set(code) <= _DIGITS:
        return None
    if int(code[0:2]) < 30 or not 22 <= int(code[2:4]) <= 53:
        return None
    if int(code[4]) > 7 or int(code[5]) > 7:
        return None
    if len(code) == 9:
        return 4 if code[8] in "1234" else None
    return 3


def cell_bounds(code):
    """``(lon_min, lat_min, lon_max, lat_max)`` of a valid code's cell, in degrees (JGD2011).

    Raises ValueError for anything ``code_level`` rejects.
    """
    level = code_level(code)
    if level is None:
        raise ValueError(f"not a level-3 or level-4 JIS mesh code: {code!r}")
    p, u = int(code[0:2]), int(code[2:4])
    q, v, r, w = int(code[4]), int(code[5]), int(code[6]), int(code[7])
    # Count whole 500 m steps (1/240 deg lat, 1/160 deg lon) and divide once, so a
    # cell's east or north edge is bit-for-bit its neighbour's west or south edge.
    lat_steps = p * 160 + q * 20 + r * 2
    lon_steps = u * 160 + v * 20 + w * 2
    size = 2
    if level == 4:
        quadrant = int(code[8])
        lat_steps += 1 if quadrant in (3, 4) else 0
        lon_steps += 1 if quadrant in (2, 4) else 0
        size = 1
    return (100.0 + lon_steps / 160.0, lat_steps / 240.0,
            100.0 + (lon_steps + size) / 160.0, (lat_steps + size) / 240.0)


def check_codes(raw):
    """Sort a column of code texts into valid, blank, duplicate and bad.

    Returns a dict: ``codes`` (valid unique codes, first-seen order), ``level``
    (3 or 4 when every valid code shares one, else None), ``levels``
    (``{3: n, 4: n}`` over the valid unique codes), ``n_blank`` (empty or
    whitespace-only cells), ``n_duplicate`` (repeats of a valid code),
    ``n_bad`` and ``bad`` (``repr`` of up to 5 invalid entries, first seen).
    Nothing is trimmed or repaired: ``" 533946113"`` and ``"533946113.0"`` are bad.
    """
    codes = []
    seen = set()
    levels = {3: 0, 4: 0}
    n_blank = n_duplicate = n_bad = 0
    bad = []
    for entry in raw:
        if entry is None or (isinstance(entry, str) and not entry.strip()):
            n_blank += 1
            continue
        level = code_level(entry)
        if level is None:
            n_bad += 1
            if len(bad) < 5:
                bad.append(repr(entry))
            continue
        if entry in seen:
            n_duplicate += 1
            continue
        seen.add(entry)
        codes.append(entry)
        levels[level] += 1
    present = [lv for lv in (3, 4) if levels[lv]]
    return {
        "codes": codes,
        "level": present[0] if len(present) == 1 else None,
        "levels": levels,
        "n_blank": n_blank,
        "n_duplicate": n_duplicate,
        "n_bad": n_bad,
        "bad": bad,
    }
