"""Shared helpers for server.py.

Imports only from ``mcp`` and stdlib — no circular-import risk. Pillow is
imported lazily for scaled previews and is optional.
"""

from __future__ import annotations

import base64
import functools
import importlib.metadata
import inspect
import json
import os
import struct
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mcp.types import Annotations, CallToolResult, ImageContent, ResourceLink, TextContent
from pydantic import BaseModel

# A PNG up to this size is attached as it is. A larger one gets a scaled copy
# under this size (TASK-31), when Pillow is importable.
PREVIEW_MAX_BYTES = 1_500_000
# Long edge of a scaled preview. Claude downsizes larger images on input, so a
# bigger preview would cost bytes and show nothing more.
PREVIEW_LONG_EDGE = 1568
# Below this long edge a preview shows too little to be worth attaching.
PREVIEW_MIN_EDGE = 256

# ---------------------------------------------------------------------------
# Protocol constants — single source of truth for defaults across all modules
# ---------------------------------------------------------------------------

DEFAULT_HOST = "localhost"
DEFAULT_PORT = 9877  # qgis-mcp-workflows uses 9877 (vs upstream nkarasiak on 9876)
TIMEOUT_DEFAULT = 30  # seconds — most tool commands
TIMEOUT_LONG = 60  # seconds — execute_processing, render_map, execute_code, batch
RECV_CHUNK_SIZE = 65536  # bytes per recv/recv_into call
MAX_MESSAGE_SIZE = 10 * 1024 * 1024  # 10 MB — plugin-side buffer/message limit
HEADER_STRUCT = struct.Struct(">I")  # 4-byte big-endian uint32 length prefix



def render_deadline(call_seconds: float) -> float:
    """Seconds a render in a call of ``call_seconds`` may take (TASK-34).

    Sent to the plugin as ``deadline_s``. It ends before the transport gives up
    (the plugin socket's timeout, the headless watchdog), so QGIS cancels the
    render and answers with a typed error while it still can, and a headless
    runner keeps its project. The margin is 15 % of the call, at least 2 s and
    at most 10 s.
    """
    margin = min(10.0, max(2.0, 0.15 * call_seconds))
    return max(1.0, call_seconds - margin)


# Sekimoto-lab widescreen (matches 21_decks/_templates/Seki_Lab_Template_latest.pptx)
SEKILAB_SLIDE_WIDTH = 18288000
SEKILAB_SLIDE_HEIGHT = 10287000


def user_abs(path: str) -> str:
    """Absolute path with ``~`` expanded.

    ``os.path.abspath`` leaves a leading tilde in place, so ``~/Dropbox/...``
    never matches the file the caller named.
    """
    return os.path.abspath(os.path.expanduser(str(path)))


def repo_root() -> Path:
    """Repo root when running from a checkout; otherwise the package parent."""
    return Path(__file__).resolve().parents[2]


def bundled_asset(*parts: str) -> str | None:
    """Absolute path to a file under the repo, or None if it is not on disk."""
    path = repo_root().joinpath(*parts)
    return str(path) if path.is_file() else None

BATCH_BLOCKED_COMMANDS = frozenset(
    {
        "execute_code",
        "remove_layer",
        "delete_features",
        "set_setting",
        "reload_plugin",
    }
)


def enrich_diagnose(result: dict) -> dict:
    """Append server/plugin version-match check to a diagnose result."""
    try:
        server_version = importlib.metadata.version("qgis-mcp-workflows")
    except importlib.metadata.PackageNotFoundError:
        server_version = "unknown (editable install?)"

    plugin_version = None
    for check in result.get("checks", []):
        if check["name"] == "plugin_version":
            plugin_version = check.get("detail")
            break

    version_match = "ok" if plugin_version == server_version else "mismatch"
    result["checks"].append(
        {
            "name": "version_match",
            "status": version_match,
            "detail": {"server": server_version, "plugin": plugin_version},
        }
    )
    if version_match == "mismatch" and result["status"] == "healthy":
        result["status"] = "degraded"

    return result


def make_layer_response(result: dict, fallback_name: str = "Layer") -> list:
    """Build [TextContent, ResourceLink] for a layer-mutating tool response."""
    layer_id = result.get("layer_id", result.get("id", ""))
    return [
        TextContent(type="text", text=json.dumps(result)),
        ResourceLink(
            type="resource_link",
            uri=f"qgis://layers/{layer_id}/info",
            name=result.get("name", fallback_name),
        ),
    ]


def make_project_response(result: dict) -> list:
    """Build [TextContent, ResourceLink] for a project-mutating tool response."""
    return [
        TextContent(type="text", text=json.dumps(result)),
        ResourceLink(type="resource_link", uri="qgis://project", name="Project Info"),
    ]


class _NoPreview(Exception):
    """An oversize PNG could not be scaled; the message says why."""


def _image_content(data: bytes, mime: str) -> ImageContent:
    return ImageContent(
        type="image",
        data=base64.b64encode(data).decode("ascii"),
        mimeType=mime,
        annotations=Annotations(audience=["user", "assistant"], priority=1.0),
    )


def _scaled_preview(path: str) -> tuple[bytes, str, tuple[int, int], tuple[int, int]]:
    """A copy of the PNG at ``path`` under ``PREVIEW_MAX_BYTES``.

    Returns ``(data, mime, original_px, preview_px)``. Reads the file only.
    Raises ``_NoPreview`` with the reason when it cannot.
    """
    try:
        from PIL import Image
    except ImportError as exc:
        raise _NoPreview(
            "Pillow is not installed to scale it (the pptx extra brings it: uv sync --extra pptx)"
        ) from exc
    import io

    try:
        with Image.open(path) as src:
            original = src.size
            img = src.copy()
        # Before the resize: a palette image would be resized with NEAREST.
        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGBA" if "A" in img.mode or "transparency" in img.info else "RGB")
        img.thumbnail((PREVIEW_LONG_EDGE, PREVIEW_LONG_EDGE), Image.Resampling.LANCZOS)

        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        if buf.tell() <= PREVIEW_MAX_BYTES:
            return buf.getvalue(), "image/png", original, img.size

        # JPEG has no alpha: flatten onto white, the page a figure sits on.
        if img.mode == "RGBA":
            flat = Image.new("RGB", img.size, (255, 255, 255))
            flat.paste(img, mask=img.getchannel("A"))
            img = flat
        while True:
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=85, optimize=True)
            if buf.tell() <= PREVIEW_MAX_BYTES:
                return buf.getvalue(), "image/jpeg", original, img.size
            smaller = (max(1, img.width * 3 // 4), max(1, img.height * 3 // 4))
            if max(smaller) < PREVIEW_MIN_EDGE:
                raise _NoPreview(
                    f"it does not fit the cap even at {img.width}x{img.height} px as JPEG"
                )
            img = img.resize(smaller, Image.Resampling.LANCZOS)
    except _NoPreview:
        raise
    except (OSError, ValueError, MemoryError, Image.DecompressionBombError) as exc:
        raise _NoPreview(f"it could not be scaled ({type(exc).__name__}: {exc})") from exc


def png_preview(path: str | None) -> tuple[ImageContent | None, str | None]:
    """Image content for the PNG at ``path``, and a note when it is scaled or left out.

    - Missing, empty, unreadable or non-PNG path: ``(None, None)``. FakeExecutor
      tests pass fake ``/tmp/*.png`` paths and keep the Pydantic model.
    - Up to ``PREVIEW_MAX_BYTES``: the file as it is, no note.
    - Larger: a scaled copy and a note naming both pixel sizes (TASK-31), or no
      image and a note saying why.

    The file on disk is only read.
    """
    if not path or not str(path).lower().endswith(".png"):
        return None, None
    try:
        size = os.path.getsize(path)
    except OSError:
        return None, None
    if size <= 0:
        return None, None
    if size <= PREVIEW_MAX_BYTES:
        try:
            with open(path, "rb") as fh:
                return _image_content(fh.read(), "image/png"), None
        except OSError:
            return None, None

    cap_mb = f"{PREVIEW_MAX_BYTES / 1_000_000:g} MB"
    try:
        data, mime, (w0, h0), (w1, h1) = _scaled_preview(str(path))
    except _NoPreview as why:
        return None, (
            f"No preview attached: the PNG is {size / 1_000_000:.1f} MB, over the {cap_mb} "
            f"preview cap, and {why}. The file on disk is unchanged."
        )
    kind = "PNG" if mime == "image/png" else "JPEG"
    return _image_content(data, mime), (
        f"The preview is scaled: {w0}x{h0} px ({size / 1_000_000:.1f} MB) shown at {w1}x{h1} px "
        f"as {kind} to fit the {cap_mb} preview cap. The file on disk is unchanged."
    )


def png_preview_content(path: str | None) -> ImageContent | None:
    """The image half of ``png_preview``: None when nothing is attached."""
    return png_preview(path)[0]


def maybe_preview(result: Any, wrap_structured: bool = False) -> Any:
    """Attach ``ImageContent`` when ``result.output_path`` is a real PNG.

    Otherwise return ``result`` unchanged (the Python/test contract).

    Returns a ``CallToolResult``, not a bare ``[text, image]`` list: the wrapped
    tools keep their model return annotation (``functools.wraps``), so FastMCP
    validates the return value against that model, and a list failed every
    render whose PNG existed ("validation error for ChoroplethResult") even
    though the file was written. FastMCP validates ``structuredContent``
    against the model and passes the result through unchanged.

    A scaled or left-out preview adds a text block after the image saying so
    (TASK-31). It is not in ``structuredContent``, which must match the model.

    ``wrap_structured``: FastMCP wraps the structured output of tools whose
    return type is not a single model (the compound tools return a Union) as
    ``{"result": ...}``; the payload must match that schema.
    """
    img, note = png_preview(getattr(result, "output_path", None))
    if img is None and note is None:
        return result
    payload = result.model_dump(mode="json") if hasattr(result, "model_dump") else result
    content: list = [TextContent(type="text", text=json.dumps(payload))]
    if img is not None:
        content.append(img)
    if note is not None:
        content.append(
            TextContent(
                type="text",
                text=note,
                annotations=Annotations(audience=["assistant"], priority=0.5),
            )
        )
    return CallToolResult(
        content=content,
        structuredContent={"result": payload} if wrap_structured else payload,
    )


def _returns_single_model(fn: Callable) -> bool:
    """True when ``fn``'s return annotation is one pydantic model class.

    Mirrors FastMCP's rule for unwrapped structured output; anything else
    (Union, list, dict, unresolvable) is wrapped as ``{"result": ...}``.
    """
    try:
        ann = inspect.signature(fn, eval_str=True).return_annotation
    except Exception:
        return False
    return isinstance(ann, type) and issubclass(ann, BaseModel)


def with_png_preview(fn: Callable) -> Callable:
    """Decorator: wrap a tool that returns a model with ``output_path``."""

    wrap_structured = not _returns_single_model(fn)

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        return maybe_preview(fn(*args, **kwargs), wrap_structured=wrap_structured)

    return wrapper


def make_render_response(result: dict, width: int, height: int, path: str | None) -> list:
    """Build [ImageContent, optional TextContent] for a render_map response."""
    content: list = [
        ImageContent(
            type="image",
            data=result["base64_data"],
            mimeType="image/png",
            annotations=Annotations(audience=["user", "assistant"], priority=1.0),
        )
    ]
    if path:
        content.append(
            TextContent(
                type="text",
                text=json.dumps({"saved": path, "width": width, "height": height}),
                annotations=Annotations(audience=["assistant"], priority=0.5),
            )
        )
    return content
