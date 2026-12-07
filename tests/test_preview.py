"""PNG preview helper — no QGIS required."""

from __future__ import annotations

import base64
import hashlib
import os
import sys

import pytest
from pydantic import BaseModel

from qgis_mcp_workflows.helpers import (
    PREVIEW_LONG_EDGE,
    PREVIEW_MAX_BYTES,
    maybe_preview,
    png_preview,
    png_preview_content,
)
from tests.mcp_compat import field


class _Result(BaseModel):
    output_path: str
    n: int = 1


def test_png_preview_none_when_missing():
    assert png_preview_content("/tmp/does-not-exist.png") is None


def test_png_preview_none_when_not_png(tmp_path):
    p = tmp_path / "out.pdf"
    p.write_bytes(b"%PDF")
    assert png_preview_content(str(p)) is None


def test_png_preview_reads_small_png(tmp_path):
    p = tmp_path / "out.png"
    p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    img = png_preview_content(str(p))
    assert img is not None
    assert field(img, "mimeType") == "image/png"
    assert img.data


def test_png_preview_skips_oversize(tmp_path):
    p = tmp_path / "huge.png"
    p.write_bytes(b"\x89PNG" + b"\x00" * (PREVIEW_MAX_BYTES + 1))
    assert png_preview_content(str(p)) is None


def test_maybe_preview_passthrough_when_missing():
    result = _Result(output_path="/tmp/nope.png")
    assert maybe_preview(result) is result


def test_maybe_preview_attaches_image(tmp_path):
    """A bare [text, image] list fails FastMCP's output validation for tools
    whose return annotation is a model (every render tool returned isError
    although the PNG was written). A CallToolResult carries both the content
    blocks and the structured payload, which FastMCP validates and passes on."""
    from mcp.types import CallToolResult

    p = tmp_path / "out.png"
    p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
    result = _Result(output_path=str(p), n=3)
    out = maybe_preview(result)
    assert isinstance(out, CallToolResult)
    assert field(out, "structuredContent") == {"output_path": str(p), "n": 3}
    text, image = out.content
    assert '"n": 3' in text.text or '"n":3' in text.text.replace(" ", "")
    assert field(image, "mimeType") == "image/png"
    assert not field(out, "isError")


async def test_registered_render_tool_returns_image_and_structured(fake_executor, tmp_path):
    """Drive the real FastMCP registration of qgis_render_choropleth with a
    real PNG on disk: this is the path that raised the validation error."""
    import importlib

    from mcp.types import CallToolResult, ImageContent

    # Not `from qgis_mcp_workflows import server`: test_compound_mode reloads
    # the package under TOOL_MODE=compound and restores sys.modules, but the
    # package attribute can still point at the compound-mode copy (no
    # qgis_render_choropleth registered there).
    server = importlib.import_module("qgis_mcp_workflows.server")

    png = tmp_path / "choropleth.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
    fake_executor.responses["render_choropleth"] = {
        "output_path": str(png),
        "width": 800, "height": 600, "dpi": 150,
        "extent": [139.5, 35.5, 140.0, 35.9], "crs": "EPSG:4326", "n_layers": 1,
        "field": "fid", "n_classes": 5,
        "breaks": [1.0, 5.4, 9.8, 14.2, 18.6, 23.0], "mode": "quantile",
        "min_value": 1.0, "max_value": 23.0,
        "n_features": 23, "n_matched": 23, "n_unmatched": 0,
    }
    out = await server.mcp.call_tool(
        "qgis_render_choropleth",
        {"zones_path": "/zones.gpkg", "value_field": "fid", "output_png": str(png)},
    )
    assert isinstance(out, CallToolResult)
    assert any(isinstance(b, ImageContent) for b in out.content)
    assert field(out, "structuredContent")["output_path"] == str(png)


# --- TASK-31: a PNG over the cap gets a scaled preview ---------------------

def _noise_png(path, size, mode="RGB"):
    """A PNG of random pixels: noise does not compress, so it stays large."""
    from PIL import Image

    channels = len(mode)
    img = Image.frombytes(mode, size, os.urandom(size[0] * size[1] * channels))
    img.save(path, format="PNG")
    return path


def _decoded(img_content):
    import io

    from PIL import Image

    raw = base64.b64decode(img_content.data)
    with Image.open(io.BytesIO(raw)) as im:
        return len(raw), im.size, im.format


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_oversize_png_gets_a_scaled_preview_and_the_file_is_kept(tmp_path):
    pytest.importorskip("PIL")
    png = _noise_png(tmp_path / "wide.png", (3000, 1000))
    before = _sha(png)
    assert png.stat().st_size > PREVIEW_MAX_BYTES

    img, note = png_preview(str(png))

    assert img is not None and note is not None
    n_bytes, (w, h), fmt = _decoded(img)
    assert n_bytes <= PREVIEW_MAX_BYTES
    assert max(w, h) <= PREVIEW_LONG_EDGE
    assert abs(w / h - 3.0) < 0.01  # aspect ratio kept
    assert field(img, "mimeType") == f"image/{fmt.lower()}"
    assert "3000x1000 px" in note and f"{w}x{h} px" in note and "unchanged" in note
    assert _sha(png) == before


def test_an_rgba_figure_falls_back_to_jpeg_on_white(tmp_path):
    pytest.importorskip("PIL")
    # Noise stays over the cap as PNG even at 1568 px, so this takes the JPEG path.
    png = _noise_png(tmp_path / "rgba.png", (1600, 1200), mode="RGBA")
    img, note = png_preview(str(png))
    n_bytes, (w, h), fmt = _decoded(img)
    assert fmt == "JPEG" and field(img, "mimeType") == "image/jpeg"
    assert n_bytes <= PREVIEW_MAX_BYTES
    assert abs(w / h - 4 / 3) < 0.01
    assert "as JPEG" in note


def test_under_the_cap_is_attached_as_it_is_with_no_note(tmp_path):
    pytest.importorskip("PIL")
    png = _noise_png(tmp_path / "small.png", (300, 200))
    img, note = png_preview(str(png))
    assert note is None
    assert base64.b64decode(img.data) == png.read_bytes()


def test_without_pillow_the_preview_is_left_out_and_the_note_says_why(tmp_path, monkeypatch):
    p = tmp_path / "huge.png"
    p.write_bytes(b"\x89PNG" + b"\x00" * (PREVIEW_MAX_BYTES + 1))
    monkeypatch.setitem(sys.modules, "PIL", None)  # import PIL now raises ImportError
    img, note = png_preview(str(p))
    assert img is None
    assert "Pillow is not installed" in note and "--extra pptx" in note
    assert "1.5 MB" in note


def test_a_file_that_cannot_be_scaled_says_so(tmp_path):
    pytest.importorskip("PIL")
    p = tmp_path / "broken.png"
    p.write_bytes(b"\x89PNG" + b"\x00" * (PREVIEW_MAX_BYTES + 1))
    img, note = png_preview(str(p))
    assert img is None
    assert "could not be scaled" in note


def test_maybe_preview_adds_the_note_after_the_image(tmp_path):
    pytest.importorskip("PIL")
    from mcp.types import CallToolResult

    png = _noise_png(tmp_path / "big.png", (2000, 1000))
    out = maybe_preview(_Result(output_path=str(png)))
    assert isinstance(out, CallToolResult)
    _text, image, note = out.content
    assert field(image, "type") == "image"
    assert "scaled" in note.text
    # The note stays out of the structured payload, which must match the model.
    assert field(out, "structuredContent") == {"output_path": str(png), "n": 1}


def test_maybe_preview_reports_a_left_out_preview(tmp_path, monkeypatch):
    from mcp.types import CallToolResult

    p = tmp_path / "huge.png"
    p.write_bytes(b"\x89PNG" + b"\x00" * (PREVIEW_MAX_BYTES + 1))
    monkeypatch.setitem(sys.modules, "PIL", None)
    out = maybe_preview(_Result(output_path=str(p)))
    assert isinstance(out, CallToolResult)
    _text, note = out.content
    assert "No preview attached" in note.text
