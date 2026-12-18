from __future__ import annotations

import base64
import contextlib
import fnmatch
import io
import json
import os
import socket
import struct
import sys
import time
import traceback
from collections import deque
from datetime import datetime, timezone
from typing import ClassVar

from qgis.core import (
    Qgis,
    QgsApplication,
    QgsDiagramLayerSettings,
    QgsDiagramSettings,
    QgsHistogramDiagram,
    QgsPieDiagram,
    QgsSingleCategoryDiagramRenderer,
    QgsCategorizedSymbolRenderer,
    QgsClassificationEqualInterval,
    QgsClassificationJenks,
    QgsClassificationPrettyBreaks,
    QgsClassificationQuantile,
    QgsColorBrewerColorRamp,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsDistanceArea,
    QgsExpression,
    QgsExpressionContext,
    QgsExpressionContextUtils,
    QgsFeature,
    QgsFeatureRequest,
    QgsField,
    QgsFields,
    QgsGeometry,
    QgsGraduatedSymbolRenderer,
    QgsHeatmapRenderer,
    QgsLayerTreeGroup,
    QgsLayerTreeLayer,
    QgsLayoutExporter,
    QgsLayoutItemLabel,
    QgsLayoutItemLegend,
    QgsLayoutItemMap,
    QgsLayoutItemPicture,
    QgsLayoutItemScaleBar,
    QgsLayoutPoint,
    QgsLayoutSize,
    QgsPrintLayout,
    QgsArrowSymbolLayer,
    QgsFillSymbol,
    QgsLineSymbol,
    QgsMapRendererParallelJob,
    QgsMapSettings,
    QgsMarkerSymbol,
    QgsMessageLog,
    QgsPalettedRasterRenderer,
    QgsPointXY,
    QgsProject,
    QgsProperty,
    QgsRasterLayer,
    QgsRectangle,
    QgsRendererCategory,
    QgsRendererRange,
    QgsSettings,
    QgsSingleSymbolRenderer,
    QgsSpatialIndex,
    QgsStyle,
    QgsSymbol,
    QgsSymbolLayer,
    QgsVectorFileWriter,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.PyQt.QtCore import (
    QBuffer,
    QByteArray,
    QCoreApplication,
    QEventLoop,
    QObject,
    QSize,
    QSizeF,
    QTimer,
    QUrl,
    QVariant,
)
from qgis.PyQt.QtGui import QColor, QDesktopServices, QIcon
from qgis.PyQt.QtWidgets import (
    QAction,
    QApplication,
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QMenu,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)
from qgis.utils import active_plugins, available_plugins, pluginMetadata, reloadPlugin

from .compat import (
    AGG_ARRAY,
    AGG_COUNT,
    AGG_MAX,
    AGG_MEAN,
    AGG_MIN,
    AGG_STDEV,
    AGG_SUM,
    GEOM_LINE,
    GEOM_POINT,
    GEOM_POLYGON,
    GRADIENT_FROM_RAMP,
    IODEVICE_WRITEONLY,
    LAYER_RASTER,
    LAYER_VECTOR,
    LAYOUT_MM,
    LAYOUT_SUCCESS,
    LEGEND_TEXT_STYLES,
    REF_LOWER_LEFT,
    REF_LOWER_RIGHT,
    REF_UPPER_LEFT,
    REF_UPPER_RIGHT,
    PEN_NONE,
    PEN_SOLID,
    MSG_CRITICAL,
    MSG_INFO,
    MSG_WARNING,
    PROCESSING_OPTIONAL,
    PROP_FILL_COLOR,
    PROP_STROKE_COLOR,
    RASTER_STATS_ALL,
    RENDER_MM,
    RENDER_PIXELS,
    SYMBOL_FILL,
    SYMBOL_LINE,
    SYMBOL_MARKER,
    SHAPE_RECTANGLE,
    TOOLBUTTON_ICON_ONLY,
    TOOLBUTTON_MENU_POPUP,
    font_families,
    is_offscreen,
    register_system_fonts,
)


_DEFAULT_HOST = "localhost"
_DEFAULT_PORT = 9877  # qgis-mcp-workflows uses 9877 (vs upstream nkarasiak on 9876)
_UNIQUE_SCAN_MAX = 10000  # skip n_unique on huge layers (trajectory CSVs)
_RECV_CHUNK_SIZE = 65536
_MAX_MESSAGE_SIZE = 10 * 1024 * 1024  # 10 MB
_HEADER_STRUCT = struct.Struct(">I")


# TASK-34: the server sends ``deadline_s`` with a command. A map render still
# running then is cancelled, and the error starts with this text, which the
# server turns into RenderTimeoutError (``errors.RENDER_DEADLINE_MARKER``).
RENDER_DEADLINE_MARKER = "Render cancelled at its deadline"


class RenderDeadlineError(Exception):
    """A map render was cancelled at its command's deadline (TASK-34)."""


class QgisMCPServer(QObject):
    """Server class to handle socket connections and execute QGIS commands"""

    LOG_TAG: ClassVar[str] = "MCP-WORKFLOWS"
    MAX_CLIENTS: ClassVar[int] = 10

    def __init__(self, host=_DEFAULT_HOST, port=_DEFAULT_PORT, iface=None):
        super().__init__()
        self.host = host
        self.port = port
        self.iface = iface
        self.running = False
        self.socket = None
        self.clients: dict[socket.socket, bytes] = {}
        self.timer = None
        self._message_log = deque(maxlen=1000)
        # TASK-34: when the running command's render must end (time.monotonic()),
        # and whether a command is running, so none starts inside another.
        self._command_deadline = None
        self._in_command = False

    def start(self):
        """Start the server"""
        self.running = True
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

        try:
            self.socket.bind((self.host, self.port))
            self.socket.listen(5)
            self.socket.setblocking(False)

            self.timer = QTimer()
            self.timer.timeout.connect(self.process_server)
            self.timer.start(25)  # 25ms interval

            msg_log = QgsApplication.messageLog()
            if hasattr(msg_log, "messageReceivedWithFormat"):
                msg_log.messageReceivedWithFormat.connect(self._capture_message)
            else:
                msg_log.messageReceived.connect(self._capture_message)
            QgsMessageLog.logMessage(
                f"QGIS MCP server started on {self.host}:{self.port}", self.LOG_TAG, MSG_INFO
            )
            return True
        except Exception as e:
            QgsMessageLog.logMessage(f"Failed to start server: {e!s}", self.LOG_TAG, MSG_CRITICAL)
            self.stop()
            return False

    def stop(self):
        """Stop the server"""
        self.running = False

        with contextlib.suppress(Exception):
            msg_log = QgsApplication.messageLog()
            if hasattr(msg_log, "messageReceivedWithFormat"):
                msg_log.messageReceivedWithFormat.disconnect(self._capture_message)
            else:
                msg_log.messageReceived.disconnect(self._capture_message)

        if self.timer:
            self.timer.stop()
            self.timer = None

        if self.socket:
            self.socket.close()
        for client_sock in list(self.clients):
            with contextlib.suppress(Exception):
                client_sock.close()
        self.clients.clear()

        self.socket = None
        QgsMessageLog.logMessage("QGIS MCP server stopped", self.LOG_TAG, MSG_INFO)

    def _disconnect_client(self, client_sock, message="Client disconnected", level=MSG_INFO):
        """Close and remove a client socket."""
        with contextlib.suppress(Exception):
            client_sock.close()
        self.clients.pop(client_sock, None)
        QgsMessageLog.logMessage(f"{message} ({len(self.clients)} active)", self.LOG_TAG, level)

    def _send_response(self, client_sock, response):
        """Send a length-prefixed JSON response to a client."""
        resp_bytes = json.dumps(response).encode("utf-8")
        header = _HEADER_STRUCT.pack(len(resp_bytes))
        client_sock.sendall(header + resp_bytes)

    def process_server(self):
        """Process server operations (called by timer)"""
        if not self.running:
            return
        # TASK-34: a render waits in a local event loop. Qt does not deliver
        # this timer again while this slot runs (checked on Qt 5), so this is a
        # second line for any other path in. Queued bytes wait in the socket.
        if self._in_command:
            return

        try:
            # Accept new connections (loop until no pending or at capacity)
            if self.socket:
                while len(self.clients) < self.MAX_CLIENTS:
                    try:
                        client_sock, address = self.socket.accept()
                        client_sock.setblocking(False)
                        self.clients[client_sock] = b""
                        QgsMessageLog.logMessage(
                            f"Connected to client: {address} ({len(self.clients)} active)",
                            self.LOG_TAG,
                            MSG_INFO,
                        )
                    except BlockingIOError:
                        break
                    except Exception as e:
                        QgsMessageLog.logMessage(
                            f"Error accepting connection: {e!s}", self.LOG_TAG, MSG_WARNING
                        )
                        break

            # Process each connected client
            for client_sock in list(self.clients):
                try:
                    data = client_sock.recv(_RECV_CHUNK_SIZE)
                    if data:
                        buf = self.clients[client_sock] + data
                        if len(buf) > _MAX_MESSAGE_SIZE:
                            raise ValueError("Buffer exceeded 10 MB limit")
                        # Process complete length-prefixed messages
                        while len(buf) >= 4:
                            msg_len = _HEADER_STRUCT.unpack(buf[:4])[0]
                            if msg_len > _MAX_MESSAGE_SIZE:
                                raise ValueError(f"Message too large: {msg_len} bytes")
                            if len(buf) < 4 + msg_len:
                                break  # Incomplete message
                            msg_bytes = buf[4 : 4 + msg_len]
                            buf = buf[4 + msg_len :]
                            try:
                                command = json.loads(msg_bytes.decode("utf-8"))
                            except (json.JSONDecodeError, UnicodeDecodeError) as e:
                                QgsMessageLog.logMessage(
                                    f"Malformed request: {e!s}", self.LOG_TAG, MSG_WARNING
                                )
                                self._send_response(
                                    client_sock,
                                    {"status": "error", "message": f"Invalid JSON: {e!s}"},
                                )
                                continue
                            response = self.execute_command(command)
                            self._send_response(client_sock, response)
                        self.clients[client_sock] = buf
                    else:
                        self._disconnect_client(client_sock)
                except BlockingIOError:
                    pass
                except Exception as e:
                    self._disconnect_client(client_sock, f"Error with client: {e!s}", MSG_WARNING)

        except Exception as e:
            QgsMessageLog.logMessage(f"Server error: {e!s}", self.LOG_TAG, MSG_CRITICAL)

    def execute_command(self, command):
        """Execute a command"""
        if self._in_command:
            return {
                "status": "error",
                "message": "Busy: another command is still running in QGIS. Retry when it ends.",
            }
        self._in_command = True
        self._command_deadline = self._deadline_from(command)
        try:
            cmd_type = command.get("type")
            params = command.get("params", {})

            handlers = {
                "ping": self.ping,
                "get_qgis_info": self.get_qgis_info,
                "load_project": self.load_project,
                "get_project_info": self.get_project_info,
                "project_snapshot": self.project_snapshot,
                "execute_code": self.execute_code,
                "add_vector_layer": self.add_vector_layer,
                "add_raster_layer": self.add_raster_layer,
                "get_layers": self.get_layers,
                "remove_layer": self.remove_layer,
                "zoom_to_layer": self.zoom_to_layer,
                "get_layer_features": self.get_layer_features,
                "execute_processing": self.execute_processing,
                "save_project": self.save_project,
                "render_map_base64": self.render_map_base64,
                "render_layers_to_path": self.render_layers_to_path,
                "render_choropleth": self.render_choropleth,
                "list_basemaps": self.list_basemaps,
                "render_wkt_features": self.render_wkt_features,
                "render_diagram_map": self.render_diagram_map,
                "render_catchment": self.render_catchment,
                "render_trajectory": self.render_trajectory,
                "render_od_flows": self.render_od_flows,
                "render_link_density": self.render_link_density,
                "project_load": self.project_load,
                "batch_render": self.batch_render,
                "create_new_project": self.create_new_project,
                "get_field_statistics": self.get_field_statistics,
                "set_layer_visibility": self.set_layer_visibility,
                "get_canvas_extent": self.get_canvas_extent,
                "set_canvas_extent": self.set_canvas_extent,
                "get_raster_info": self.get_raster_info,
                "get_layer_info": self.get_layer_info,
                "get_layer_schema": self.get_layer_schema,
                "batch": self.batch,
                # Phase 2 new handlers
                "add_features": self.add_features,
                "update_features": self.update_features,
                "delete_features": self.delete_features,
                "set_layer_style": self.set_layer_style,
                "select_features": self.select_features,
                "get_selection": self.get_selection,
                "clear_selection": self.clear_selection,
                "create_memory_layer": self.create_memory_layer,
                "list_processing_algorithms": self.list_processing_algorithms,
                "get_algorithm_help": self.get_algorithm_help,
                "find_layer": self.find_layer,
                "list_layouts": self.list_layouts,
                "export_layout": self.export_layout,
                "export_atlas": self.export_atlas,
                "spatial_join": self.spatial_join,
                "aggregate_to_zones": self.aggregate_to_zones,
                "buffer": self.buffer,
                "dissolve": self.dissolve,
                "clip": self.clip,
                "voronoi": self.voronoi,
                "field_summary": self.field_summary,
                "attribute_join": self.attribute_join,
                "sample_raster": self.sample_raster,
                "nearest": self.nearest,
                "erase": self.erase,
                "trajectory_lines": self.trajectory_lines,
                "length_in_zones": self.length_in_zones,
                "polygon_area": self.polygon_area,
                "make_grid": self.make_grid,
                "mesh_cells": self.mesh_cells,
                "run_recipe": self.run_recipe,
                "apply_expression": self.apply_expression,
                "zonal_stats": self.zonal_stats,
                "compose_layout": self.compose_layout,
                "compose_panels": self.compose_panels,
                "get_field_values": self.get_field_values,
                # Phase 3 — Plugin development & system management
                "get_message_log": self.get_message_log,
                "list_plugins": self.list_plugins,
                "get_plugin_info": self.get_plugin_info,
                "reload_plugin": self.reload_plugin,
                "get_layer_tree": self.get_layer_tree,
                "create_layer_group": self.create_layer_group,
                "move_layer_to_group": self.move_layer_to_group,
                "set_layer_property": self.set_layer_property,
                "get_layer_extent": self.get_layer_extent,
                "get_project_variables": self.get_project_variables,
                "set_project_variable": self.set_project_variable,
                "validate_expression": self.validate_expression,
                "get_setting": self.get_setting,
                "set_setting": self.set_setting,
                # Phase 4 — MCP modernization
                "get_canvas_screenshot": self.get_canvas_screenshot,
                "transform_coordinates": self.transform_coordinates,
                "diagnose": self.diagnose,
                # Phase 5 — High-value capabilities
                "get_active_layer": self.get_active_layer,
                "set_active_layer": self.set_active_layer,
                "get_canvas_scale": self.get_canvas_scale,
                "set_canvas_scale": self.set_canvas_scale,
                "get_layer_labeling": self.get_layer_labeling,
                "set_layer_labeling": self.set_layer_labeling,
                "get_layer_crs": self.get_layer_crs,
                "set_layer_crs": self.set_layer_crs,
                "get_bookmarks": self.get_bookmarks,
                "add_bookmark": self.add_bookmark,
                "remove_bookmark": self.remove_bookmark,
                "get_map_themes": self.get_map_themes,
                "add_map_theme": self.add_map_theme,
                "remove_map_theme": self.remove_map_theme,
                "apply_map_theme": self.apply_map_theme,
                "set_project_crs": self.set_project_crs,
            }

            handler = handlers.get(cmd_type)
            if handler:
                try:
                    QgsMessageLog.logMessage(f"Executing: {cmd_type}", self.LOG_TAG, MSG_INFO)
                    result = handler(**params)
                    return {"status": "success", "result": result}
                except Exception as e:
                    QgsMessageLog.logMessage(
                        f"Error in {cmd_type}: {e!s}", self.LOG_TAG, MSG_CRITICAL
                    )
                    return {"status": "error", "message": str(e)}
            else:
                QgsMessageLog.logMessage(f"Unknown command: {cmd_type}", self.LOG_TAG, MSG_WARNING)
                return {"status": "error", "message": f"Unknown command type: {cmd_type}"}

        except Exception as e:
            QgsMessageLog.logMessage(f"Error executing command: {e!s}", self.LOG_TAG, MSG_CRITICAL)
            return {"status": "error", "message": str(e)}
        finally:
            self._in_command = False
            self._command_deadline = None

    @staticmethod
    def _deadline_from(command):
        """``time.monotonic()`` by which a render in this command must end, or None.

        Servers before TASK-34 send no ``deadline_s``: renders then wait as before.
        """
        seconds = command.get("deadline_s") if isinstance(command, dict) else None
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not seconds > 0:
            return None
        return time.monotonic() + float(seconds)

    def _wait_for_render(self, job):
        """Wait for a started ``QgsMapRendererParallelJob`` until the command's deadline.

        Without a deadline this is ``job.waitForFinished()``. With one, the wait
        runs in a local event loop that a single-shot timer ends; the job is then
        cancelled and ``RenderDeadlineError`` raised, so the partial image is
        never saved. ``process_server`` returns at once while this loop runs.
        """
        deadline = self._command_deadline
        if deadline is None:
            job.waitForFinished()
            return
        remaining = deadline - time.monotonic()
        expired = remaining <= 0
        if not expired and job.isActive():
            loop = QEventLoop()
            timer = QTimer()
            timer.setSingleShot(True)
            state = {"expired": False}

            def _expire():
                state["expired"] = True
                loop.quit()

            timer.timeout.connect(_expire)
            job.finished.connect(loop.quit)
            timer.start(max(1, int(remaining * 1000)))
            run = getattr(loop, "exec", None) or loop.exec_  # PyQt6 has exec() only
            if job.isActive():  # finished is delivered through this loop, so none is missed
                run()
            timer.stop()
            with contextlib.suppress(TypeError, RuntimeError):
                job.finished.disconnect(loop.quit)
            expired = state["expired"] and job.isActive()
        if expired:
            # Blocking, but the workers stop at their next check of the flag.
            job.cancel()
            raise RenderDeadlineError(
                f"{RENDER_DEADLINE_MARKER}: the map was still drawing when the call's time ran out, "
                f"so it was stopped and nothing was written. "
                f"Next: draw less (fewer layers or features, labels off, a smaller size or dpi), then retry."
            )

    # -----------------------------------------------------------------------
    # Command handlers
    # -----------------------------------------------------------------------

    def ping(self, **kwargs):
        return {"pong": True}

    def diagnose(self, **kwargs):
        """Run diagnostic checks and return health status."""
        checks = []
        overall = "healthy"

        # 1. QGIS info
        try:
            from qgis.PyQt.QtCore import QT_VERSION_STR as qt_ver

            info = {
                "qgis_version": Qgis.version(),
                "python_version": sys.version.split()[0],
                "qt_version": qt_ver,
            }
            checks.append({"name": "qgis", "status": "ok", "detail": info})
        except Exception as e:
            checks.append({"name": "qgis", "status": "error", "detail": str(e)})
            overall = "error"

        # 2. Plugin version
        try:
            import configparser

            metadata_path = os.path.join(os.path.dirname(__file__), "metadata.txt")
            config = configparser.ConfigParser()
            config.read(metadata_path)
            plugin_version = config.get("general", "version", fallback="unknown")
            checks.append({"name": "plugin_version", "status": "ok", "detail": plugin_version})
        except Exception as e:
            checks.append({"name": "plugin_version", "status": "error", "detail": str(e)})
            overall = "degraded" if overall == "healthy" else overall

        # 3. Connected clients
        client_count = len(self.clients)
        checks.append({"name": "connected_clients", "status": "ok", "detail": client_count})

        # 4. Processing providers
        try:
            registry = QgsApplication.processingRegistry()
            providers = [p.id() for p in registry.providers() if p.isActive()]
            checks.append({"name": "processing_providers", "status": "ok", "detail": providers})
        except Exception as e:
            checks.append({"name": "processing_providers", "status": "degraded", "detail": str(e)})
            overall = "degraded" if overall == "healthy" else overall

        # 5. Project status
        try:
            project = QgsProject.instance()
            checks.append(
                {
                    "name": "project",
                    "status": "ok",
                    "detail": {
                        "loaded": bool(project.fileName()),
                        "path": project.fileName() or None,
                        "layer_count": len(project.mapLayers()),
                    },
                }
            )
        except Exception as e:
            checks.append({"name": "project", "status": "error", "detail": str(e)})
            overall = "degraded" if overall == "healthy" else overall

        return {"status": overall, "checks": checks}

    def get_qgis_info(self, **kwargs):
        return {
            "qgis_version": Qgis.version(),
            "profile_folder": QgsApplication.qgisSettingsDirPath(),
            "plugins_count": len(active_plugins),
        }

    def get_project_info(self, **kwargs):
        project = QgsProject.instance()

        info = {
            "filename": project.fileName(),
            "title": project.title(),
            "layer_count": len(project.mapLayers()),
            "crs": project.crs().authid(),
            "layers": [],
        }

        layers = list(project.mapLayers().values())
        for layer in layers[:10]:
            layer_info = {
                "id": layer.id(),
                "name": layer.name(),
                "type": self._get_layer_type(layer),
                "visible": False,
            }
            node = project.layerTreeRoot().findLayer(layer.id())
            if node is not None:
                layer_info["visible"] = bool(layer.isValid() and node.isVisible())
            info["layers"].append(layer_info)

        return info

    _SNAPSHOT_KINDS: ClassVar[dict] = {
        "QgsVectorLayer": "vector",
        "QgsRasterLayer": "raster",
        "QgsMeshLayer": "mesh",
        "QgsVectorTileLayer": "vector_tile",
        "QgsPointCloudLayer": "point_cloud",
        "QgsAnnotationLayer": "annotation",
        "QgsGroupLayer": "group",
        "QgsTiledSceneLayer": "tiled_scene",
    }

    def project_snapshot(self, max_layers=50, max_fields=30, **kwargs):
        """The open project in one read (TASK-35). Changes nothing.

        Layers come in Layers-panel order (groups flattened), then any layer in
        the registry but not in the tree. Sources are ``publicSource()``; the
        server redacts them again before they reach the model.
        """
        project = QgsProject.instance()
        max_layers = max(0, int(max_layers))
        max_fields = max(0, int(max_fields))

        ordered = []
        seen = set()
        for node in project.layerTreeRoot().findLayers():
            layer = node.layer()
            if layer is not None and layer.id() not in seen:
                seen.add(layer.id())
                ordered.append((layer, node))
        for layer in project.mapLayers().values():
            if layer.id() not in seen:
                seen.add(layer.id())
                ordered.append((layer, None))

        layers = []
        for layer, node in ordered[:max_layers]:
            entry = {
                "layer_id": layer.id(),
                "name": layer.name(),
                "type": self._SNAPSHOT_KINDS.get(type(layer).__name__, type(layer).__name__),
                "provider": layer.providerType() or "",
                "source": layer.publicSource(),
                "crs": self._crs_label(layer),
                "valid": bool(layer.isValid()),
                "visible": bool(node is not None and node.isVisible()),
            }
            if layer.type() == LAYER_VECTOR:
                fields = layer.fields()
                entry["geometry_type"] = self._geom_label(layer)
                entry["n_features"] = int(layer.featureCount())
                entry["n_selected"] = int(layer.selectedFeatureCount())
                entry["n_fields"] = fields.count()
                entry["fields"] = [
                    {"name": fields.at(i).name(), "type": fields.at(i).typeName()}
                    for i in range(min(fields.count(), max_fields))
                ]
            layers.append(entry)

        layouts = []
        for layout in project.layoutManager().printLayouts():
            atlas = layout.atlas()
            layouts.append({
                "name": layout.name(),
                "n_pages": int(layout.pageCollection().pageCount()),
                "atlas_enabled": bool(atlas is not None and atlas.enabled()),
            })

        snapshot = {
            "project_path": project.fileName() or "",
            "title": project.title() or "",
            "crs": project.crs().authid() or "",
            "n_layers": len(ordered),
            "layers": layers,
            "layouts": layouts,
            "map_themes": list(project.mapThemeCollection().mapThemes()),
            "canvas": None,
        }
        # Plugin transport only: headless has no canvas, and its stub raises.
        try:
            canvas = self.iface.mapCanvas() if self.iface is not None else None
            rect = canvas.extent() if canvas is not None else None
            if rect is not None:
                snapshot["canvas"] = {
                    "extent": [rect.xMinimum(), rect.yMinimum(), rect.xMaximum(), rect.yMaximum()],
                    "scale": float(canvas.scale()),
                    "crs": canvas.mapSettings().destinationCrs().authid() or "",
                }
        except Exception:
            snapshot["canvas"] = None
        return snapshot

    def _get_layer_type(self, layer):
        if layer.type() == LAYER_VECTOR:
            return f"vector_{layer.geometryType()}"
        elif layer.type() == LAYER_RASTER:
            return "raster"
        else:
            return str(layer.type())

    def _convert_to_python_type(self, qvariant):
        if qvariant.isNull():
            return None
        value = qvariant.value()
        if isinstance(value, (int, float, str, bool, type(None))):
            return value
        elif hasattr(value, "toPyDate"):
            return value.toPyDate().isoformat()
        elif hasattr(value, "toPyDateTime"):
            return value.toPyDateTime().isoformat()
        else:
            try:
                return str(value)
            except Exception:
                return None

    def _convert_attribute(self, value):
        """Convert a feature attribute value to a JSON-serializable type."""
        if isinstance(value, QVariant):
            return self._convert_to_python_type(value)
        if isinstance(value, (int, float, str, bool, type(None))):
            return value
        try:
            return str(value)
        except Exception:
            return None

    def execute_code(self, code, return_vars=None, **kwargs):
        """Execute arbitrary PyQGIS. Optionally capture named local-scope variables
        and return them JSON-serialized (falling back to repr() for non-serializable
        PyQGIS objects like QgsGeometry / QgsVectorLayer).

        Unbound variable names in return_vars are omitted from the response (a
        deliberate choice — None would be ambiguous with "var was assigned None").
        """
        QgsMessageLog.logMessage(f"Executing code ({len(code)} chars)", self.LOG_TAG, MSG_INFO)
        stdout_capture = io.StringIO()
        stderr_capture = io.StringIO()
        original_stdout = sys.stdout
        original_stderr = sys.stderr

        try:
            sys.stdout = stdout_capture
            sys.stderr = stderr_capture

            namespace = {
                "qgis": Qgis,
                "QgsProject": QgsProject,
                "iface": self.iface,
                "QgsApplication": QgsApplication,
                "QgsVectorLayer": QgsVectorLayer,
                "QgsRasterLayer": QgsRasterLayer,
                "QgsCoordinateReferenceSystem": QgsCoordinateReferenceSystem,
            }

            exec(code, namespace)  # nosec B102 — intentional: MCP execute_code tool

            captured = {}
            if return_vars:
                for var in return_vars:
                    if var in namespace:
                        captured[var] = self._json_safe(namespace[var])

            response = {
                "executed": True,
                "stdout": stdout_capture.getvalue(),
                "stderr": stderr_capture.getvalue(),
            }
            if return_vars:
                response["return_values"] = captured
            return response
        # BaseException, not Exception (TASK-30): sys.exit() or KeyboardInterrupt in
        # eval code would otherwise pass every handler above this one, end the
        # headless runner with its loaded project, or leave QGIS Desktop's timer slot.
        except BaseException as e:
            error_traceback = traceback.format_exc()
            return {
                "executed": False,
                "error": str(e) if isinstance(e, Exception) else f"{type(e).__name__}: {e}",
                "traceback": error_traceback,
                "stdout": stdout_capture.getvalue(),
                "stderr": stderr_capture.getvalue(),
            }
        finally:
            sys.stdout = original_stdout
            sys.stderr = original_stderr

    @staticmethod
    def _json_safe(value):
        """Best-effort JSON-serializable form of a Python or PyQGIS value.

        Tries json.dumps round-trip; on failure, falls back to repr(). This lets
        callers capture QgsGeometry / QgsVectorLayer / QgsRectangle as their
        debugging repr() string rather than failing the whole call.
        """
        try:
            json.dumps(value)
            return value
        except (TypeError, ValueError):
            return repr(value)

    def add_vector_layer(self, path, name=None, provider="ogr", **kwargs):
        if not name:
            name = os.path.basename(path)

        layer = self._new_vector_layer(path, name, provider)
        if not layer.isValid():
            raise Exception(f"Layer is not valid: {path}")

        QgsProject.instance().addMapLayer(layer)
        QgsMessageLog.logMessage(f"Vector layer added: {name}", self.LOG_TAG, MSG_INFO)

        return {
            "id": layer.id(),
            "name": layer.name(),
            "type": self._get_layer_type(layer),
            "feature_count": layer.featureCount(),
        }

    def add_raster_layer(self, path, name=None, provider="gdal", **kwargs):
        if not name:
            name = os.path.basename(path)

        layer = QgsRasterLayer(path, name, provider)
        if not layer.isValid():
            raise Exception(f"Layer is not valid: {path}")

        QgsProject.instance().addMapLayer(layer)
        QgsMessageLog.logMessage(f"Raster layer added: {name}", self.LOG_TAG, MSG_INFO)

        return {
            "id": layer.id(),
            "name": layer.name(),
            "type": "raster",
            "width": layer.width(),
            "height": layer.height(),
        }

    def get_layers(self, limit=50, offset=0, **kwargs):
        project = QgsProject.instance()
        all_layers = list(project.mapLayers().items())
        total_count = len(all_layers)
        page = all_layers[offset : offset + limit]

        layers = []
        for layer_id, layer in page:
            layer_info = {
                "id": layer_id,
                "name": layer.name(),
                "type": self._get_layer_type(layer),
                "visible": project.layerTreeRoot().findLayer(layer_id).isVisible(),
            }

            if layer.type() == LAYER_VECTOR:
                layer_info.update(
                    {"feature_count": layer.featureCount(), "geometry_type": layer.geometryType()}
                )
            elif layer.type() == LAYER_RASTER:
                layer_info.update({"width": layer.width(), "height": layer.height()})

            layers.append(layer_info)

        return {"layers": layers, "total_count": total_count, "offset": offset, "limit": limit}

    def remove_layer(self, layer_id, **kwargs):
        project = QgsProject.instance()
        if layer_id in project.mapLayers():
            layer_name = project.mapLayer(layer_id).name()
            project.removeMapLayer(layer_id)
            QgsMessageLog.logMessage(f"Layer removed: {layer_name}", self.LOG_TAG, MSG_INFO)
            return {"ok": True}
        else:
            raise Exception(f"Layer not found: {layer_id}")

    def zoom_to_layer(self, layer_id, **kwargs):
        project = QgsProject.instance()
        if layer_id in project.mapLayers():
            layer = project.mapLayer(layer_id)
            self.iface.setActiveLayer(layer)
            self.iface.zoomToActiveLayer()
            return {"ok": True}
        else:
            raise Exception(f"Layer not found: {layer_id}")

    def get_layer_features(
        self,
        layer_id,
        limit=10,
        offset=0,
        expression=None,
        include_geometry=False,
        geometry_format="summary",
        geometry_precision=6,
        simplify_tolerance=0.0,
        **kwargs,
    ):
        """Read features, optionally with geometry.

        ``geometry_format`` controls what polygons and lines return:

        - ``"summary"`` (default) — type, wkb_type, a point count and a bbox.
          Points have always returned real WKT; only polygons and lines were
          summarised, because a single prefecture boundary can run to megabytes
          of WKT and this travels over a length-prefixed socket.
        - ``"wkt"`` — real WKT for every geometry type. Opt-in precisely because
          of that size: pair it with a small ``limit``, a modest
          ``geometry_precision``, and ``simplify_tolerance`` when the consumer
          only needs shape rather than survey-grade vertices.

        ``simplify_tolerance`` is in layer CRS units and applies only to the WKT
        path; 0.0 disables it. The summary path keeps its historical fixed 0.001
        simplification, which exists only to make the point count cheap.
        """
        if geometry_format not in ("summary", "wkt"):
            raise Exception(
                "Unknown geometry_format %r. Use 'summary' (default) or 'wkt'."
                % (geometry_format,)
            )

        project = QgsProject.instance()

        if layer_id not in project.mapLayers():
            raise Exception(f"Layer not found: {layer_id}")

        layer = project.mapLayer(layer_id)
        if layer.type() != LAYER_VECTOR:
            raise Exception(f"Layer is not a vector layer: {layer_id}")

        field_names = [field.name() for field in layer.fields()]
        feature_count = layer.featureCount()

        request = QgsFeatureRequest()
        if expression:
            request.setFilterExpression(expression)

        features = []
        skipped = 0
        for feature in layer.getFeatures(request):
            if skipped < offset:
                skipped += 1
                continue
            if len(features) >= limit:
                break

            # Phase 1C: Flatten to {"_fid": id, ...attrs} instead of nested "attributes"
            feature_obj = {"_fid": feature.id()}
            for field in layer.fields():
                feature_obj[field.name()] = self._convert_attribute(feature.attribute(field.name()))

            if include_geometry and feature.hasGeometry():
                geom = feature.geometry()
                geom_type = geom.type()

                wkb_type_name = QgsWkbTypes.displayString(geom.wkbType())

                if geometry_format == "wkt":
                    out_geom = geom
                    if simplify_tolerance and simplify_tolerance > 0:
                        simplified = geom.simplify(float(simplify_tolerance))
                        # simplify() can return an empty geometry on degenerate
                        # input; keep the original rather than emit nothing.
                        if not simplified.isEmpty():
                            out_geom = simplified
                    bbox = geom.boundingBox()
                    geom_obj = {
                        "type": geom_type,
                        "wkb_type": wkb_type_name,
                        "wkt": out_geom.asWkt(precision=int(geometry_precision)),
                        "bbox": [
                            bbox.xMinimum(), bbox.yMinimum(),
                            bbox.xMaximum(), bbox.yMaximum(),
                        ],
                    }
                elif geom_type in [GEOM_POLYGON, GEOM_LINE]:
                    simplified_geom = geom.simplify(0.001)
                    points_count = len(simplified_geom.asWkt().split(","))
                    geom_obj = {
                        "type": geom_type,
                        "wkb_type": wkb_type_name,
                        "wkt_summary": f"{wkb_type_name} with {points_count} points",
                        "bbox": [
                            geom.boundingBox().xMinimum(),
                            geom.boundingBox().yMinimum(),
                            geom.boundingBox().xMaximum(),
                            geom.boundingBox().yMaximum(),
                        ],
                    }
                else:
                    geom_obj = {
                        "type": geom_type,
                        "wkb_type": wkb_type_name,
                        "wkt": geom.asWkt(precision=3),
                    }

                feature_obj["_geometry"] = geom_obj

            features.append(feature_obj)

        # Phase 1B: Stripped layer_id, layer_name, geometry_included
        return {
            "feature_count": feature_count,
            "fields": field_names,
            "features": features,
        }

    def get_field_statistics(self, layer_id, field_name, **kwargs):
        project = QgsProject.instance()
        if layer_id not in project.mapLayers():
            raise Exception(f"Layer not found: {layer_id}")

        layer = project.mapLayer(layer_id)
        if layer.type() != LAYER_VECTOR:
            raise Exception(f"Layer is not a vector layer: {layer_id}")

        field_idx = layer.fields().indexOf(field_name)
        if field_idx < 0:
            raise Exception(f"Field not found: {field_name}")

        field = layer.fields().at(field_idx)
        is_numeric = field.isNumeric()

        # Phase 1B: Stripped layer_id, field_name
        stats = {"is_numeric": is_numeric}

        if is_numeric:
            for stat_name, stat_enum in [
                ("count", AGG_COUNT),
                ("sum", AGG_SUM),
                ("mean", AGG_MEAN),
                ("min", AGG_MIN),
                ("max", AGG_MAX),
                ("stdev", AGG_STDEV),
            ]:
                val, ok = layer.aggregate(stat_enum, field_name)
                if ok:
                    stats[stat_name] = val
        else:
            count_val, ok = layer.aggregate(AGG_COUNT, field_name)
            if ok:
                stats["count"] = count_val
            distinct_val, ok = layer.aggregate(AGG_ARRAY, field_name)
            if ok and isinstance(distinct_val, list):
                unique = list(set(str(v) for v in distinct_val if v is not None))
                stats["distinct_count"] = len(unique)
                stats["distinct_values"] = unique[:50]

        return stats

    def set_layer_visibility(self, layer_id, visible, **kwargs):
        project = QgsProject.instance()
        if layer_id not in project.mapLayers():
            raise Exception(f"Layer not found: {layer_id}")

        tree_layer = project.layerTreeRoot().findLayer(layer_id)
        if tree_layer is None:
            raise Exception(f"Layer not found in layer tree: {layer_id}")

        tree_layer.setItemVisibilityChecked(visible)
        # Phase 1B: Stripped layer_id, return only visible state
        return {"visible": visible}

    def get_canvas_extent(self, **kwargs):
        canvas = self.iface.mapCanvas()
        extent = canvas.extent()
        crs = canvas.mapSettings().destinationCrs()
        return {
            "xmin": extent.xMinimum(),
            "ymin": extent.yMinimum(),
            "xmax": extent.xMaximum(),
            "ymax": extent.yMaximum(),
            "crs": crs.authid(),
            "width": canvas.width(),
            "height": canvas.height(),
        }

    def set_canvas_extent(self, xmin, ymin, xmax, ymax, crs=None, **kwargs):
        canvas = self.iface.mapCanvas()
        rect = QgsRectangle(xmin, ymin, xmax, ymax)

        if crs:
            src_crs = QgsCoordinateReferenceSystem(crs)
            dst_crs = canvas.mapSettings().destinationCrs()
            if src_crs != dst_crs:
                transform = QgsCoordinateTransform(src_crs, dst_crs, QgsProject.instance())
                rect = transform.transformBoundingBox(rect)

        canvas.setExtent(rect)
        canvas.refresh()
        return {"extent": [rect.xMinimum(), rect.yMinimum(), rect.xMaximum(), rect.yMaximum()]}

    def get_raster_info(self, layer_id, **kwargs):
        project = QgsProject.instance()
        if layer_id not in project.mapLayers():
            raise Exception(f"Layer not found: {layer_id}")

        layer = project.mapLayer(layer_id)
        if layer.type() != LAYER_RASTER:
            raise Exception(f"Layer is not a raster layer: {layer_id}")

        dp = layer.dataProvider()
        extent = layer.extent()

        # Phase 1B: Stripped layer_id, name
        info = {
            "width": layer.width(),
            "height": layer.height(),
            "band_count": layer.bandCount(),
            "crs": layer.crs().authid(),
            "extent": {
                "xmin": extent.xMinimum(),
                "ymin": extent.yMinimum(),
                "xmax": extent.xMaximum(),
                "ymax": extent.yMaximum(),
            },
            "bands": [],
        }

        for band in range(1, layer.bandCount() + 1):
            band_info = {"band": band}
            try:
                stats = dp.bandStatistics(band, RASTER_STATS_ALL)
                band_info.update(
                    {
                        "min": stats.minimumValue,
                        "max": stats.maximumValue,
                        "mean": stats.mean,
                        "stdev": stats.stdDev,
                    }
                )
            except Exception as e:
                QgsMessageLog.logMessage(
                    f"Could not compute stats for band {band}: {e}", self.LOG_TAG, MSG_WARNING
                )
            nodata = dp.sourceNoDataValue(band)
            if nodata is not None:
                band_info["nodata"] = nodata
            info["bands"].append(band_info)

        return info

    def get_layer_info(self, layer_id, **kwargs):
        project = QgsProject.instance()
        if layer_id not in project.mapLayers():
            raise Exception(f"Layer not found: {layer_id}")

        layer = project.mapLayer(layer_id)
        extent = layer.extent()

        info = {
            "id": layer.id(),
            "name": layer.name(),
            "type": self._get_layer_type(layer),
            "crs": layer.crs().authid(),
            "extent": {
                "xmin": extent.xMinimum(),
                "ymin": extent.yMinimum(),
                "xmax": extent.xMaximum(),
                "ymax": extent.yMaximum(),
            },
            "source": layer.source(),
            "provider": layer.providerType(),
            "is_valid": layer.isValid(),
        }

        if layer.type() == LAYER_VECTOR:
            info["feature_count"] = layer.featureCount()
            info["geometry_type"] = layer.geometryType()
            info["fields"] = [
                {"name": f.name(), "type": f.typeName(), "length": f.length()}
                for f in layer.fields()
            ]
            n_feat = info["feature_count"]
            if 0 <= n_feat <= _UNIQUE_SCAN_MAX and info["fields"]:
                names = [f["name"] for f in info["fields"]]
                buckets = {n: set() for n in names}
                req = QgsFeatureRequest()
                try:
                    req.setFlags(QgsFeatureRequest.NoGeometry)
                except Exception:
                    try:
                        req.setFlags(QgsFeatureRequest.Flag.NoGeometry)
                    except Exception:
                        req = QgsFeatureRequest()
                for feat in layer.getFeatures(req):
                    for n in names:
                        val = feat[n]
                        if val is None:
                            continue
                        try:
                            buckets[n].add(val)
                        except TypeError:
                            buckets[n].add(str(val))
                for field_info in info["fields"]:
                    field_info["n_unique"] = len(buckets[field_info["name"]])
        elif layer.type() == LAYER_RASTER:
            info["width"] = layer.width()
            info["height"] = layer.height()
            info["band_count"] = layer.bandCount()

        return info

    def get_layer_schema(self, layer_id, **kwargs):
        project = QgsProject.instance()
        if layer_id not in project.mapLayers():
            raise Exception(f"Layer not found: {layer_id}")

        layer = project.mapLayer(layer_id)
        if layer.type() != LAYER_VECTOR:
            raise Exception(f"Layer is not a vector layer: {layer_id}")

        # Phase 1B: Stripped layer_id, layer_name
        return {
            "geometry_type": layer.geometryType(),
            "crs": layer.crs().authid(),
            "fields": [
                {
                    "name": f.name(),
                    "type": f.typeName(),
                    "length": f.length(),
                    "precision": f.precision(),
                    "is_numeric": f.isNumeric(),
                }
                for f in layer.fields()
            ],
        }

    def batch(self, commands, **kwargs):
        """Execute multiple commands in sequence, return array of results."""
        results = []
        for cmd in commands:
            cmd_type = cmd.get("type")
            params = cmd.get("params", {})
            result = self.execute_command({"type": cmd_type, "params": params})
            results.append(result)
        return results

    def execute_processing(self, algorithm, parameters, **kwargs):
        try:
            import processing

            QgsMessageLog.logMessage(f"Processing: {algorithm}", self.LOG_TAG, MSG_INFO)
            result = processing.run(algorithm, parameters)
            return {"algorithm": algorithm, "result": {k: str(v) for k, v in result.items()}}
        except Exception as e:
            raise Exception(f"Processing error: {e!s}") from e

    def save_project(self, path=None, **kwargs):
        project = QgsProject.instance()

        if not path and not project.fileName():
            raise Exception("No project path specified and no current project path")

        save_path = path if path else project.fileName()
        if project.write(save_path):
            QgsMessageLog.logMessage(f"Project saved: {save_path}", self.LOG_TAG, MSG_INFO)
            return {"saved": save_path}
        else:
            raise Exception(f"Failed to save project to {save_path}")

    def load_project(self, path, **kwargs):
        unavailable = self._open_project(path, force=True)
        project = QgsProject.instance()
        self.iface.mapCanvas().refresh()
        QgsMessageLog.logMessage(f"Project loaded: {path}", self.LOG_TAG, MSG_INFO)
        return {
            "loaded": path,
            "layer_count": len(project.mapLayers()),
            "unavailable_layers": unavailable,
        }

    def create_new_project(self, path, **kwargs):
        project = QgsProject.instance()
        if project.fileName():
            project.clear()
        project.setFileName(path)
        self.iface.mapCanvas().refresh()
        if project.write():
            QgsMessageLog.logMessage(f"Project created: {path}", self.LOG_TAG, MSG_INFO)
            return {
                "created": f"Project created and saved successfully at: {path}",
                "layer_count": len(project.mapLayers()),
            }
        else:
            raise Exception(f"Failed to save project to {path}")

    def render_map_base64(self, width=800, height=600, path=None, **kwargs):
        """Render the map and return base64-encoded PNG data."""
        try:
            ms = QgsMapSettings()
            layers = list(QgsProject.instance().mapLayers().values())
            ms.setLayers(layers)
            rect = self.iface.mapCanvas().extent()
            ms.setExtent(rect)
            ms.setOutputSize(QSize(width, height))
            ms.setBackgroundColor(QColor(255, 255, 255))
            ms.setOutputDpi(96)

            render = QgsMapRendererParallelJob(ms)
            render.start()
            self._wait_for_render(render)

            img = render.renderedImage()

            if path:
                img.save(path)

            ba = QByteArray()
            buf = QBuffer(ba)
            buf.open(IODEVICE_WRITEONLY)
            img.save(buf, "PNG")
            buf.close()
            b64 = base64.b64encode(bytes(ba)).decode("utf-8")

            return {"base64_data": b64, "mime_type": "image/png", "width": width, "height": height}

        except Exception as e:
            raise Exception(f"Render error: {e!s}") from e

    def render_layers_to_path(
        self,
        layer_ids,
        output_png,
        width=1600,
        height=1200,
        dpi=150,
        extent=None,
        background="white",
        **kwargs,
    ):
        """Render specified layers to a PNG file. Returns metadata only (no base64).

        v0.3 addition for qgis-mcp-workflows qgis_render_map. Differs from
        render_map_base64: explicit layer list, configurable DPI/background,
        path-only output, extent inferred from union of layer extents (5%
        padding) when not provided. No base64 in the response — DESIGN.md §5.
        """
        project = QgsProject.instance()
        layers = []
        for layer_id in layer_ids:
            if layer_id not in project.mapLayers():
                raise Exception(f"Layer not found: {layer_id}")
            layers.append(project.mapLayer(layer_id))
        if not layers:
            raise Exception("render_layers_to_path requires at least one layer")

        if extent is not None:
            rect = QgsRectangle(float(extent[0]), float(extent[1]), float(extent[2]), float(extent[3]))
        else:
            rect = QgsRectangle(layers[0].extent())
            for layer in layers[1:]:
                rect.combineExtentWith(layer.extent())
            dx = rect.width() * 0.05
            dy = rect.height() * 0.05
            rect = QgsRectangle(
                rect.xMinimum() - dx, rect.yMinimum() - dy,
                rect.xMaximum() + dx, rect.yMaximum() + dy,
            )

        ms = QgsMapSettings()
        # QGIS renders ms.setLayers in TOP→BOTTOM order; our spec is bottom→top.
        ms.setLayers(list(reversed(layers)))
        ms.setExtent(rect)
        ms.setOutputSize(QSize(int(width), int(height)))
        ms.setOutputDpi(int(dpi))
        ms.setDestinationCrs(layers[0].crs())

        color = QColor(background)
        if not color.isValid():
            color = QColor(255, 255, 255)
        ms.setBackgroundColor(color)

        render = QgsMapRendererParallelJob(ms)
        render.start()
        self._wait_for_render(render)
        img = render.renderedImage()
        self._save_map_image(img, output_png, ms, kwargs)

        return {
            "output_path": output_png,
            "width": int(width),
            "height": int(height),
            "dpi": int(dpi),
            "extent": [rect.xMinimum(), rect.yMinimum(), rect.xMaximum(), rect.yMaximum()],
            "crs": layers[0].crs().authid(),
            "n_layers": len(layers),
        }

    # Named for discovery only — the MCP server owns the preset URLs.
    _BUILTIN_PRESET_NAMES: ClassVar[tuple] = ("light", "dark", "streets", "imagery")

    _CLASSIFICATION_METHODS: ClassVar[dict] = {
        "quantile": QgsClassificationQuantile,
        "equal_interval": QgsClassificationEqualInterval,
        "natural_breaks": QgsClassificationJenks,
        "pretty": QgsClassificationPrettyBreaks,
    }

    # The catch-all class qgis_style_categorized(classes=...) adds for values
    # outside the subset (and NULL). ColorBrewer Greys-3 middle.
    _OTHER_CATEGORY_LABEL: ClassVar[str] = "all other values"
    _OTHER_CATEGORY_COLOR: ClassVar[str] = "#bdbdbd"
    # ColorBrewer's qualitative schemes: one distinct colour per category, a fixed
    # number of them. QGIS ships them (QgsColorBrewerColorRamp) but its default
    # style has none, so they are resolved by name in _resolve_color_ramp.
    _QUALITATIVE_SCHEMES: ClassVar[tuple[str, ...]] = (
        "Accent", "Dark2", "Paired", "Pastel1", "Pastel2", "Set1", "Set2", "Set3",
    )

    @staticmethod
    def _is_null(value):
        """True for None and for a NULL QVariant (what PyQt5 builds may return)."""
        return value is None or (isinstance(value, QVariant) and value.isNull())

    @staticmethod
    def _order_category_subset(unique_values, classes_subset):
        """Map the caller's ``classes`` onto the layer's own values, in the caller's order.

        ``classes_subset`` arrives as strings over MCP; ``unique_values`` are the
        layer's typed values (int, float, str, or NULL), so match on ``str(value)``.
        Returns the values that get their own palette colour, first to last.

        A requested value the layer lacks stays as a 0-feature class (its own
        string), so a batch of weekly figures keeps one legend and one colour per
        value even when a mode is absent that week. Repeats keep their first
        position. NULL is never matched by name: a NULL-valued category acts as
        QGIS's catch-all, so NULL always lands in the "all other values" class.
        """
        by_text = {str(v): v for v in unique_values if not QgisMCPServer._is_null(v)}
        return [by_text.get(text, text) for text in dict.fromkeys(str(c) for c in classes_subset)]

    def list_basemaps(self, group=None, keyless_only=False, **kwargs):
        """Catalog of basemaps available to render tools, for discovery.

        Without this, a ``qms:<id>`` argument is unguessable — the ids live in
        INI directory names inside the QGIS profile, not in any tool schema.

        Returns the built-in presets plus every usable QuickMapServices source,
        and — when QMS is installed — the entries that were filtered out with
        the reason, so an absence is explainable rather than mysterious.
        """
        out = {"presets": list(self._BUILTIN_PRESET_NAMES), "qms": [], "qms_rejected": []}
        try:
            from qgis_mcp_workflows_plugin.quickmapservices import (
                QmsUnavailableError,
                catalog,
                is_keyed,
            )
        except ImportError as exc:  # pragma: no cover — packaging error, not user error
            out["qms_error"] = "quickmapservices module unavailable: %r" % (exc,)
            return out

        try:
            entries, rejected = catalog(include_rejected=True)
        except QmsUnavailableError as exc:
            out["qms_error"] = str(exc)
            return out

        for e in entries:
            if group and e["group"].lower() != group.lower():
                continue
            # "keyless" is a heuristic on known key-walled hosts, not a promise:
            # a provider can start requiring a key without changing its URL, which
            # is exactly how the CARTO presets broke.
            if keyless_only and is_keyed(e["url"]):
                continue
            out["qms"].append({
                "id": e["id"], "alias": e["alias"], "group": e["group"],
                "zmin": e["zmin"], "zmax": e["zmax"],
                "attribution": e["attribution"], "licence": e["licence"],
            })
        out["qms_rejected"] = [
            {"id": i, "reason": k, "detail": d} for i, k, d in rejected
        ]
        out["n_qms"] = len(out["qms"])
        return out

    def render_wkt_features(
        self,
        features,
        output_png,
        crs="EPSG:4326",
        value_field=None,
        n_classes=5,
        mode="quantile",
        palette="YlOrRd",
        diverging=False,
        center=0.0,
        line_width=0.6,
        point_size=2.5,
        basemap_spec=None,
        width=1600,
        height=1200,
        dpi=150,
        background="white",
        outline_color=None,
        outline_width_mm=None,
        fill_opacity=None,
        label_field=None,
        label_size_pt=None,
        label_font=None,
        label_color=None,
        label_halo_mm=None,
        label_halo_color=None,
        **kwargs,
    ):
        """Render a list of WKT features. Transport-agnostic rendering primitive.

        ``features`` is ``[{"wkt": "...", **attributes}]``. Geometry type is taken
        from the first feature that parses; mixed-type inputs are rendered on one
        layer, which QGIS allows but styles with a single symbol.

        Exists so callers holding geometry from somewhere other than a file — a
        DuckDB query, a database cursor — can render without first writing a
        shapefile. Loads nothing into the user's project permanently.
        """
        if not features:
            raise Exception("render_wkt_features: features list is empty")

        project = QgsProject.instance()
        transient_ids = []

        try:
            # Geometry type from the first parseable WKT; QGIS memory layers are
            # single-type, so this decides the layer.
            first_geom = None
            for f in features:
                g = QgsGeometry.fromWkt(f.get("wkt") or "")
                if g and not g.isNull():
                    first_geom = g
                    break
            if first_geom is None:
                raise Exception(
                    "render_wkt_features: no feature carried parseable WKT. "
                    "Check the geometry column actually holds WKT text."
                )
            type_name = {
                GEOM_POINT: "Point", GEOM_LINE: "LineString", GEOM_POLYGON: "Polygon",
            }.get(first_geom.type())
            if type_name is None:
                raise Exception(
                    "render_wkt_features: unsupported geometry type %s" % first_geom.type()
                )

            # Attribute schema from the union of keys, typed by first non-null value.
            attr_names = []
            for f in features:
                for k in f:
                    if k != "wkt" and k not in attr_names:
                        attr_names.append(k)
            field_types = {}
            for name in attr_names:
                field_types[name] = "string"
                for f in features:
                    v = f.get(name)
                    if v is None:
                        continue
                    if isinstance(v, bool):
                        field_types[name] = "string"
                    elif isinstance(v, (int, float)):
                        field_types[name] = "double"
                    break

            uri = "%s?crs=%s" % (type_name, crs)
            for name in attr_names:
                uri += "&field=%s:%s" % (name, field_types[name])
            mem = QgsVectorLayer(uri, "_duckdb_features", "memory")
            if not mem.isValid():
                raise Exception("Failed to create memory layer: %s" % uri)
            project.addMapLayer(mem)
            transient_ids.append(mem.id())

            n_skipped = 0
            new_features = []
            for f in features:
                geom = QgsGeometry.fromWkt(f.get("wkt") or "")
                if not geom or geom.isNull():
                    n_skipped += 1
                    continue
                feat = QgsFeature(mem.fields())
                feat.setGeometry(geom)
                feat.setAttributes([f.get(name) for name in attr_names])
                new_features.append(feat)
            mem.dataProvider().addFeatures(new_features)
            mem.updateExtents()

            breaks = None
            if value_field:
                if value_field not in attr_names:
                    raise Exception(
                        "Field %r not found on the query result; available: %s"
                        % (value_field, attr_names)
                    )
                renderer, breaks, _one_sided = self._build_graduated_renderer(
                    mem, value_field, n_classes=n_classes, mode=mode,
                    palette=palette, diverging=diverging, center=center,
                )
                self._paint_renderer(renderer, outline_color, outline_width_mm, fill_opacity)
                mem.setRenderer(renderer)
            elif type_name == "LineString":
                symbol = QgsLineSymbol.createSimple(
                    {"line_color": "#1f78b4", "line_width": str(line_width)})
                self._apply_figure_symbol(symbol, outline_color, outline_width_mm, fill_opacity)
                mem.setRenderer(QgsSingleSymbolRenderer(symbol))
            elif type_name == "Point":
                symbol = QgsMarkerSymbol.createSimple(
                    {"color": "#1f78b4", "size": str(point_size), "outline_style": "no"})
                self._apply_figure_symbol(symbol, outline_color, outline_width_mm, fill_opacity)
                mem.setRenderer(QgsSingleSymbolRenderer(symbol))
            elif outline_color is not None or outline_width_mm is not None or fill_opacity is not None:
                symbol = QgsSymbol.defaultSymbol(mem.geometryType())
                self._apply_figure_symbol(symbol, outline_color, outline_width_mm, fill_opacity)
                mem.setRenderer(QgsSingleSymbolRenderer(symbol))

            fonts_missing = self._label_layer(
                mem, label_field,
                size=9.0 if label_size_pt is None else float(label_size_pt),
                buffer_mm=1.0 if label_halo_mm is None else float(label_halo_mm),
                along_line=(type_name == "LineString"),
                font_family=label_font, text_color=label_color, halo_color=label_halo_color,
            )

            tile_bm, basemap_source, basemap_spec = self._load_basemap_layer(
                basemap_spec, project, transient_ids
            )
            ordered_layers = [mem] + ([tile_bm] if tile_bm is not None else [])

            extent_rect = QgsRectangle(mem.extent())
            dx = extent_rect.width() * 0.05 or 0.001
            dy = extent_rect.height() * 0.05 or 0.001
            extent_rect = QgsRectangle(
                extent_rect.xMinimum() - dx, extent_rect.yMinimum() - dy,
                extent_rect.xMaximum() + dx, extent_rect.yMaximum() + dy,
            )

            ms = QgsMapSettings()
            ms.setLayers(ordered_layers)
            ms.setOutputSize(QSize(int(width), int(height)))
            ms.setOutputDpi(int(dpi))
            if tile_bm is not None:
                out_crs = QgsCoordinateReferenceSystem("EPSG:3857")
                extent_rect = self._reproject_extent_to_3857(extent_rect, mem.crs())
                ms.setDestinationCrs(out_crs)
            else:
                out_crs = mem.crs()
                ms.setDestinationCrs(out_crs)
            ms.setExtent(extent_rect)
            color = QColor(background)
            if not color.isValid():
                color = QColor(255, 255, 255)
            ms.setBackgroundColor(color)

            job = QgsMapRendererParallelJob(ms)
            job.start()
            self._wait_for_render(job)
            img = job.renderedImage()
            attr = basemap_spec.get("attribution") if basemap_spec else None
            self._save_map_image(img, output_png, ms, kwargs, attr)

            response = {
                "output_path": output_png,
                "width": int(width), "height": int(height), "dpi": int(dpi),
                "extent": [
                    extent_rect.xMinimum(), extent_rect.yMinimum(),
                    extent_rect.xMaximum(), extent_rect.yMaximum(),
                ],
                "crs": out_crs.authid() or crs,
                "n_layers": len(ordered_layers),
                "geometry_type": type_name,
                "n_features": len(new_features),
                "n_skipped": n_skipped,
                "fields": attr_names,
                "field": value_field,
                "breaks": breaks,
                "basemap_attribution": basemap_spec.get("attribution") if basemap_spec else None,
                "basemap_source": basemap_source,
            }
            return self._attach_style(
                response, fonts_missing,
                outline_color=outline_color, outline_width_mm=outline_width_mm,
                fill_opacity=fill_opacity, label_field=label_field,
                label_size_pt=label_size_pt, label_font=label_font,
                label_color=label_color, label_halo_mm=label_halo_mm,
                label_halo_color=label_halo_color,
            )
        finally:
            for layer_id in transient_ids:
                with contextlib.suppress(Exception):
                    project.removeMapLayer(layer_id)

    def _load_basemap_layer(self, basemap_spec, project, transient_ids):
        """Load an XYZ tile basemap from a basemap_spec, or return (None, ...).

        Returns ``(layer_or_None, source_label_or_None, resolved_spec_or_None)``.
        The third element matters for ``kind="qms"`` specs, where the URL,
        zoom range and attribution are only known after resolution — callers
        rebind their ``basemap_spec`` to it so the response reports the credit
        that belongs to what was actually drawn. On success the raster
        layer is added to ``project`` and its id appended to ``transient_ids`` so
        the existing ``finally`` teardown removes it. The user's project keeps no
        surviving state. source_label is for the response (e.g. "light (live xyz)").

        ``isValid()`` is the only check available here, and it is weaker than it
        looks: it says the *provider* was constructed, not that a single tile
        ever arrived. A tile server that has moved behind an API key is
        indistinguishable at this layer — CARTO's key-walled CDN answers
        HTTP 200 with a well-formed PNG that happens to read "API KEY REQUIRED"
        in every tile. No status code, content type, or QGIS API call
        distinguishes that from a real basemap; only looking at the pixels does.
        Do not add a runtime "is the basemap alive" probe here — it would cost a
        network round trip per render and still not answer the question.
        Preset liveness is covered instead by ``tests/test_basemap_liveness.py``
        (``pytest -m network``), which inspects tile colour complexity.
        """
        if not basemap_spec:
            return None, None, None
        # A {"kind": "qms", "id": ...} spec is resolved against the local
        # QuickMapServices catalog here rather than MCP-side: the catalog lives in
        # the QGIS profile, which exists wherever QGIS does and not necessarily on
        # the machine running the MCP server.
        if basemap_spec.get("kind") == "qms":
            from qgis_mcp_workflows_plugin.quickmapservices import resolve as _qms_resolve

            basemap_spec = _qms_resolve(
                basemap_spec["id"], opacity=basemap_spec.get("opacity", 1.0)
            )
        name = basemap_spec.get("name", "basemap")
        url = basemap_spec["url"]
        zmin = basemap_spec.get("zmin", 0)
        zmax = basemap_spec.get("zmax", 19)
        uri = f"type=xyz&url={url}&zmax={zmax}&zmin={zmin}"
        bm = QgsRasterLayer(uri, "_basemap_xyz", "wms")
        if not bm.isValid():
            QgsMessageLog.logMessage(
                f"Basemap {name!r} failed to load: {uri}", self.LOG_TAG, MSG_WARNING
            )
            return None, f"{name} (failed)", basemap_spec
        opacity = float(basemap_spec.get("opacity", 1.0))
        if opacity < 1.0:
            try:
                bm.renderer().setOpacity(opacity)
            except Exception:
                pass
        project.addMapLayer(bm)
        transient_ids.append(bm.id())
        return bm, f"{name} (live xyz)", basemap_spec

    def _load_underlay_layers(self, basemap_paths, project, transient_ids):
        """Load vector or raster files listed in basemap_paths (bottom layers).

        Rasters named like JAXA HRLULC get the published 15-class palette when
        GDAL does not already attach a colour table.
        """
        layers = []
        for bm_path in basemap_paths or []:
            bm = self._load_underlay_layer(bm_path, project, transient_ids)
            if bm is not None:
                layers.append(bm)
        return layers

    def _load_underlay_layer(self, bm_path, project, transient_ids):
        ext = os.path.splitext(bm_path)[1].lower()
        raster_exts = (".tif", ".tiff", ".geotiff", ".vrt", ".asc", ".img", ".jp2")
        if ext in raster_exts:
            bm = QgsRasterLayer(bm_path, os.path.basename(bm_path))
            if not bm.isValid():
                QgsMessageLog.logMessage(
                    "Basemap skipped (invalid raster): %s" % bm_path, self.LOG_TAG, MSG_WARNING
                )
                return None
            self._maybe_style_jaxa_lulc(bm_path, bm)
        else:
            bm = QgsVectorLayer(bm_path, os.path.basename(bm_path), "ogr")
            if not bm.isValid():
                QgsMessageLog.logMessage(
                    "Basemap skipped (invalid): %s" % bm_path, self.LOG_TAG, MSG_WARNING
                )
                return None
            self._style_underlay_vector(bm)
        project.addMapLayer(bm)
        transient_ids.append(bm.id())
        return bm

    def _new_vector_layer(self, path, name, provider="ogr"):
        """A vector layer drawn in its own default style, or in a colour fixed by its file name.

        File layers (ogr) load their default style here rather than in the
        constructor, to learn whether one exists: a .qml beside the file or a
        style stored in the GeoPackage wins. Other providers keep the
        constructor's behaviour (a service may bring its own renderer).
        """
        if provider != "ogr":
            return QgsVectorLayer(path, name, provider)
        options = QgsVectorLayer.LayerOptions()
        options.loadDefaultStyle = False
        layer = QgsVectorLayer(path, name, provider, options)
        if layer.isValid():
            _, has_style = layer.loadDefaultStyle()
            if not has_style:
                self._apply_stable_default_color(layer, path)
        return layer

    def _apply_stable_default_color(self, layer, source):
        """Swap QGIS's random default colour for one fixed by the file name.

        ColorBrewer Set2 (built directly, so a profile ramp named "Set2" cannot
        change it) at colormaps.stable_index of the file name: one file, one
        colour, in every session, on every machine and in every replay. A project
        that turned random colours off keeps the default colour it chose.
        """
        from . import colormaps

        settings = getattr(QgsProject.instance(), "styleSettings", lambda: None)()
        randomizes = getattr(settings, "randomizeDefaultSymbolColor", None)
        if randomizes is not None and not randomizes():
            return
        symbol = QgsSymbol.defaultSymbol(layer.geometryType())
        if symbol is None:  # no geometry, or a geometry type QGIS has no default symbol for
            return
        ramp = QgsColorBrewerColorRamp("Set2", 8)
        index = colormaps.stable_index(colormaps.layer_color_key(source), ramp.count())
        symbol.setColor(ramp.color(ramp.value(index)))
        layer.setRenderer(QgsSingleSymbolRenderer(symbol))

    def _style_underlay_vector(self, layer):
        """Mute default QGIS brown fill so underlays don't hide the data."""
        gtype = layer.geometryType()
        if gtype == GEOM_POLYGON:
            fill = QgsFillSymbol.createSimple({
                "color": "247,249,251,220",
                "outline_color": "212,219,227",
                "outline_width": "0.3",
            })
            layer.setRenderer(QgsSingleSymbolRenderer(fill))
        elif gtype == GEOM_LINE:
            line = QgsLineSymbol.createSimple({
                "line_color": "#C6CFD9",
                "line_width": "0.45",
            })
            layer.setRenderer(QgsSingleSymbolRenderer(line))
        elif gtype == GEOM_POINT:
            mark = QgsMarkerSymbol.createSimple({
                "name": "circle",
                "color": "#7F8C8D",
                "size": "1.2",
                "outline_style": "no",
            })
            layer.setRenderer(QgsSingleSymbolRenderer(mark))

    def _maybe_style_jaxa_lulc(self, path, layer):
        """Apply JAXA HRLULC classes when the filename looks like that product."""
        name = os.path.basename(path).lower()
        if not any(token in name for token in ("lulc", "jaxa", "2024jpn", "jpn_v")):
            return
        try:
            from .colormaps import JAXA_LULC_CLASSES
        except Exception:
            return
        classes = []
        for value, rgba, label in JAXA_LULC_CLASSES:
            r, g, b, a = rgba
            classes.append(
                QgsPalettedRasterRenderer.Class(int(value), QColor(r, g, b, a), label)
            )
        try:
            layer.setRenderer(QgsPalettedRasterRenderer(layer.dataProvider(), 1, classes))
        except Exception:
            QgsMessageLog.logMessage(
                "JAXA LULC palette not applied: %s" % path, self.LOG_TAG, MSG_WARNING
            )

    def _reproject_extent_to_3857(self, rect, src_crs):
        """Reproject a QgsRectangle from src_crs to EPSG:3857 (Web Mercator).

        XYZ tiles are served in 3857; the map canvas CRS and extent must match
        the tiles or the data and basemap won't align.
        """
        dest = QgsCoordinateReferenceSystem("EPSG:3857")
        if src_crs == dest:
            return QgsRectangle(rect)
        xform = QgsCoordinateTransform(src_crs, dest, QgsProject.instance())
        return xform.transformBoundingBox(rect)

    def _resolve_color_ramp(self, name):
        """Resolve a palette name to a QgsColorRamp, or refuse it.

        Order: vendored scientific ramp (colormaps.build_ramp) → QGIS default
        style ramp (YlOrRd, Blues, Spectral, ...) → a ColorBrewer scheme QGIS
        ships but its default style lacks (Set2, Paired, Dark2, ...), at its
        largest variant. An unknown name raises: a stand-in ramp would draw the
        figure in colours nobody asked for, and say nothing.
        """
        from . import colormaps

        ramp = colormaps.build_ramp(name)
        if ramp is None:
            ramp = QgsStyle.defaultStyle().colorRamp(name)
        if ramp is None and name in QgsColorBrewerColorRamp.listSchemeNames():
            variants = QgsColorBrewerColorRamp.listSchemeVariants(name)
            ramp = QgsColorBrewerColorRamp(name, max(variants))
        if ramp is None:
            raise Exception(
                f"Unknown palette {self._shown(name)}. Next: use a ColorBrewer name (YlOrRd, Blues, RdBu, "
                f"Set2, Paired, Dark2), a scientific colormap ({', '.join(sorted(colormaps.COLORMAPS))}), "
                "or another ramp from QGIS's default style (names are case-sensitive)"
            )
        return ramp

    @staticmethod
    def _shown(name):
        """A caller's palette name for an error message, cut to a sane length."""
        text = str(name)
        return repr(text if len(text) <= 64 else text[:61] + "...")

    def _check_palette_size(self, palette, ramp, n, what, fix=None):
        """Refuse ``n`` classes of a qualitative scheme that has fewer colours.

        ``fix`` is the caller's hint, ``{k}`` standing for the scheme's size
        (substituted, never formatted: hints are literals, but keep it that way).
        """
        if palette not in self._QUALITATIVE_SCHEMES or not isinstance(ramp, QgsColorBrewerColorRamp):
            return
        size = ramp.count()
        if n > size:
            hint = f"{fix.replace('{k}', str(size))}, or use" if fix else "Use"
            raise Exception(
                f"Palette {self._shown(palette)} has {size} colours for {n} {what}. "
                f"Next: {hint} a continuous palette such as 'Spectral' or 'viridis'"
            )

    @staticmethod
    def _default_category_palette(n):
        """The palette when none is asked for: distinct Set2 colours while they last."""
        return "Set2" if n <= 8 else "Spectral"

    def _category_colors(self, palette, n, what, fix=None):
        """``n`` colours for ``n`` categories, ``what`` naming them in errors.

        A qualitative scheme gives its first ``n`` colours and refuses more
        categories than it has; any other ramp is sampled evenly end to end.
        """
        ramp = self._resolve_color_ramp(palette)
        self._check_palette_size(palette, ramp, n, what, fix)
        if palette in self._QUALITATIVE_SCHEMES and isinstance(ramp, QgsColorBrewerColorRamp):
            return [ramp.color(ramp.value(i)) for i in range(n)]
        step = max(n - 1, 1)
        return [ramp.color(i / step) for i in range(n)]

    def _apply_figure_symbol(self, symbol, outline_color=None, outline_width_mm=None, fill_opacity=None):
        """Stroke, line colour, and opacity. The fill colour stays the palette colour.

        A line symbol has no separate stroke: ``outline_color`` and
        ``outline_width_mm`` are the line. A marker keeps its fill and takes
        the stroke. ``None`` leaves that property alone, so an omitted control
        does not redraw the symbol.
        """
        if symbol is None:
            return
        if fill_opacity is not None:
            symbol.setOpacity(float(fill_opacity))
        kind = symbol.type()
        color = QColor(outline_color) if outline_color is not None else None
        width = None if outline_width_mm is None else float(outline_width_mm)
        if kind == SYMBOL_LINE and color is not None:
            symbol.setColor(color)
        for _index in range(symbol.symbolLayerCount()):
            layer = symbol.symbolLayer(_index)
            if kind == SYMBOL_LINE:
                if color is not None and hasattr(layer, "setColor"):
                    layer.setColor(color)
                if width is not None and hasattr(layer, "setWidth"):
                    layer.setWidth(width)
                    if hasattr(layer, "setWidthUnit"):
                        layer.setWidthUnit(RENDER_MM)
            elif kind in (SYMBOL_FILL, SYMBOL_MARKER):
                if color is not None and hasattr(layer, "setStrokeColor"):
                    layer.setStrokeColor(color)
                if width is not None and hasattr(layer, "setStrokeWidth"):
                    layer.setStrokeWidth(width)
                    if hasattr(layer, "setStrokeWidthUnit"):
                        layer.setStrokeWidthUnit(RENDER_MM)
                if (
                    kind == SYMBOL_MARKER
                    and (color is not None or width is not None)
                    and hasattr(layer, "strokeStyle")
                    and hasattr(layer, "setStrokeStyle")
                ):
                    try:
                        if layer.strokeStyle() == PEN_NONE:
                            layer.setStrokeStyle(PEN_SOLID)
                    except Exception:
                        pass

    def _paint_renderer(self, renderer, outline_color=None, outline_width_mm=None, fill_opacity=None):
        """Apply figure controls to every symbol of a categorized or graduated renderer."""
        if outline_color is None and outline_width_mm is None and fill_opacity is None:
            return
        source = renderer.sourceSymbol()
        if source is not None:
            cloned = source.clone()
            self._apply_figure_symbol(cloned, outline_color, outline_width_mm, fill_opacity)
            renderer.setSourceSymbol(cloned)
        if isinstance(renderer, QgsGraduatedSymbolRenderer):
            for index, rng in enumerate(renderer.ranges()):
                cloned = rng.symbol().clone()
                self._apply_figure_symbol(cloned, outline_color, outline_width_mm, fill_opacity)
                renderer.updateRangeSymbol(index, cloned)
        elif isinstance(renderer, QgsCategorizedSymbolRenderer):
            for index, category in enumerate(renderer.categories()):
                cloned = category.symbol().clone()
                self._apply_figure_symbol(cloned, outline_color, outline_width_mm, fill_opacity)
                renderer.updateCategorySymbol(index, cloned)

    def _refuse_if_breaks_miss_the_data(self, layer, field, breaks):
        """Values outside the outer edges are not drawn. None inside is an error."""
        from .figure_style import outside_breaks

        numeric = []
        for feat in layer.getFeatures():
            try:
                numeric.append(float(feat.attribute(field)))
            except (TypeError, ValueError):
                continue
        n_outside, data_min, data_max, all_outside = outside_breaks(numeric, breaks)
        if all_outside:
            if numeric:
                raise Exception(
                    "All values of %s fall outside breaks [%s, %s]; data min %s, max %s. "
                    "Next: widen the outer edges to include the data min and max"
                    % (field, breaks[0], breaks[-1], data_min, data_max)
                )
            raise Exception(
                "No numeric values in %s to class. "
                "Next: check the field has numbers, then retry" % field
            )
        return n_outside

    def _figure_style_applied(
        self, outline_color=None, outline_width_mm=None, fill_opacity=None,
        breaks=None, colors=None, label_size_pt=None, label_font=None,
        label_color=None, label_halo_mm=None, label_halo_color=None,
        label_field=None, label_size_default=9.0,
    ):
        """The controls the caller set. Empty when every control was omitted.

        ``label_size_default`` is the size drawn when a label control is set
        and ``label_size_pt`` is not. Choropleth stays 9. OD is 8, link
        density is 7. ``label_field`` is recorded only for tools that did
        not label before this argument existed.
        """
        applied = {}
        if outline_color is not None:
            applied["outline_color"] = outline_color
        if outline_width_mm is not None:
            applied["outline_width_mm"] = float(outline_width_mm)
        if fill_opacity is not None:
            applied["fill_opacity"] = float(fill_opacity)
        if breaks is not None:
            applied["breaks"] = [float(edge) for edge in breaks]
        if colors is not None:
            applied["colors"] = list(colors)
        if label_field is not None:
            applied["label_field"] = label_field
        label_set = (
            label_size_pt is not None or label_font is not None or label_color is not None
            or label_halo_mm is not None or label_halo_color is not None
        )
        if label_set:
            applied["label_size_pt"] = float(label_size_default if label_size_pt is None else label_size_pt)
            applied["label_halo_mm"] = float(1.0 if label_halo_mm is None else label_halo_mm)
            applied["label_halo_color"] = "#ffffff" if label_halo_color is None else label_halo_color
            if label_font is not None:
                applied["label_font"] = label_font
            if label_color is not None:
                applied["label_color"] = label_color
        return applied

    def _attach_style(self, result, fonts_missing=None, **controls):
        applied = self._figure_style_applied(**controls)
        if applied:
            result["style_applied"] = applied
        if fonts_missing:
            result["fonts_missing"] = list(fonts_missing)
        return result

    def _paint_drawn_symbol(self, layer, outline_color=None, outline_width_mm=None, fill_opacity=None):
        """Stroke and opacity on the renderer already attached to ``layer``."""
        if outline_color is None and outline_width_mm is None and fill_opacity is None:
            return
        renderer = layer.renderer()
        if renderer is None:
            return
        if isinstance(renderer, (QgsGraduatedSymbolRenderer, QgsCategorizedSymbolRenderer)):
            self._paint_renderer(renderer, outline_color, outline_width_mm, fill_opacity)
            return
        symbol = None
        try:
            symbol = renderer.symbol()
        except Exception:
            symbol = None
        if symbol is None:
            return
        cloned = symbol.clone()
        self._apply_figure_symbol(cloned, outline_color, outline_width_mm, fill_opacity)
        try:
            renderer.setSymbol(cloned)
        except Exception:
            pass

    def _label_layer(
        self, layer, field, size, buffer_mm, along_line=False,
        font_family=None, text_color=None, halo_color=None,
    ):
        if not field:
            return []
        names = [f.name() for f in layer.fields()]
        if field not in names:
            raise Exception(
                "label_field %r not on the layer; available: %s. "
                "Next: pass a field the layer has" % (field, names)
            )
        return self._apply_label_halo(
            layer, field, size=size, buffer_mm=buffer_mm, along_line=along_line,
            font_family=font_family, text_color=text_color, halo_color=halo_color,
        ) or []

    def _build_graduated_renderer(
        self, layer, field, *, n_classes, mode, palette, diverging=False, center=0.0,
        breaks=None,
    ):
        """Build a graduated renderer; return (renderer, breaks, one_sided).

        Sequential (default): QGIS classification over the resolved ramp —
        identical to the legacy path. Diverging: symmetric class breaks around
        ``center`` with colors sampled so ``center`` sits on the ramp's neutral
        midpoint (``mode`` is ignored). See colormaps.diverging_breaks.
        ``breaks``, when set, is the class edges (first lower, then each upper)
        and replaces both of those.
        """
        if breaks is not None:
            if diverging:
                raise Exception(
                    "breaks and diverging both classify the field. "
                    "Next: drop diverging or drop breaks"
                )
            n = len(breaks) - 1
            symbol = QgsSymbol.defaultSymbol(layer.geometryType())
            colors = self._category_colors(
                palette, n, "classes", "ask for at most {k} classes"
            )
            ranges = []
            for index in range(n):
                low = float(breaks[index])
                high = float(breaks[index + 1])
                cloned = symbol.clone()
                cloned.setColor(colors[index])
                ranges.append(QgsRendererRange(low, high, cloned, "%s-%s" % (low, high)))
            renderer = QgsGraduatedSymbolRenderer(field, ranges)
            return renderer, [float(edge) for edge in breaks], False

        symbol = QgsSymbol.defaultSymbol(layer.geometryType())
        ramp = self._resolve_color_ramp(palette)
        self._check_palette_size(palette, ramp, int(n_classes), "classes", "ask for at most {k} classes")

        if not diverging:
            renderer = QgsGraduatedSymbolRenderer(field)
            renderer.setSourceSymbol(symbol.clone())
            renderer.setSourceColorRamp(ramp)
            renderer.setClassificationMethod(self._CLASSIFICATION_METHODS[mode]())
            renderer.updateClasses(layer, int(n_classes))
            ranges = list(renderer.ranges())
            breaks = []
            if ranges:
                breaks.append(float(ranges[0].lowerValue()))
                for r in ranges:
                    breaks.append(float(r.upperValue()))
            return renderer, breaks, False

        from . import colormaps

        values = []
        for feat in layer.getFeatures():
            try:
                values.append(float(feat.attribute(field)))
            except (TypeError, ValueError):
                continue
        vmin = min(values) if values else center
        vmax = max(values) if values else center
        bc = colormaps.diverging_breaks(
            vmin, vmax, center=center, n_classes=int(n_classes)
        )
        ranges = []
        for i in range(len(bc.positions)):
            lo, hi = bc.breaks[i], bc.breaks[i + 1]
            sym = symbol.clone()
            sym.setColor(ramp.color(bc.positions[i]))
            ranges.append(QgsRendererRange(lo, hi, sym, f"{lo:.4g}-{hi:.4g}"))
        renderer = QgsGraduatedSymbolRenderer(field, ranges)
        return renderer, list(bc.breaks), bc.one_sided

    def _apply_label_halo(
        self, layer, field, size=9.0, buffer_mm=1.0, along_line=False,
        font_family=None, text_color=None, halo_color=None,
    ):
        """Enable simple labeling on ``field`` with a halo.

        Defaults stay 9 pt, a 1 mm white halo, the default font and text colour.
        A missing ``font_family`` is returned and the default font draws.
        Headless Qt is shown the OS fonts before that check.
        """
        from qgis.core import (
            QgsPalLayerSettings,
            QgsTextBufferSettings,
            QgsTextFormat,
            QgsVectorLayerSimpleLabeling,
        )

        settings = QgsPalLayerSettings()
        settings.fieldName = field
        if along_line:
            try:
                settings.placement = QgsPalLayerSettings.Line
            except Exception:
                try:
                    settings.placement = QgsPalLayerSettings.Placement.Line
                except Exception:
                    pass
        fmt = QgsTextFormat()
        missing = []
        if font_family:
            if is_offscreen():
                register_system_fonts()
            if font_family not in font_families():
                missing.append(font_family)
            else:
                from qgis.PyQt.QtGui import QFont
                fmt.setFont(QFont(str(font_family)))
        try:
            fmt.setSize(float(size))
        except Exception:
            pass
        if text_color:
            fmt.setColor(QColor(text_color))
        buf = QgsTextBufferSettings()
        buf.setEnabled(True)
        buf.setSize(float(buffer_mm))
        buf.setColor(QColor(halo_color) if halo_color else QColor("white"))
        fmt.setBuffer(buf)
        settings.setFormat(fmt)
        layer.setLabeling(QgsVectorLayerSimpleLabeling(settings))
        layer.setLabelsEnabled(True)
        return missing

    @staticmethod
    @staticmethod
    def _nice_map_length(meters):
        """Round a metre length to 1/2/5 * 10^n for a readable scale bar."""
        import math

        if meters <= 0:
            return 1.0
        exp = int(math.floor(math.log10(meters)))
        frac = meters / float(10 ** exp)
        if frac < 1.5:
            nice = 1
        elif frac < 3.5:
            nice = 2
        elif frac < 7.5:
            nice = 5
        else:
            nice = 10
        return nice * float(10 ** exp)

    def _fmt_legend_num(self, v):
        try:
            fv = float(v)
        except (TypeError, ValueError):
            return str(v)
        if abs(fv) >= 10:
            return "{:,.0f}".format(fv)
        return "{:g}".format(fv)

    def _overlay_map_furniture(
        self,
        img,
        ms,
        scale_bar=False,
        north_arrow=False,
        attribution=None,
        title=None,
        legend_items=None,
    ):
        """Paint scale bar / north arrow / title / legend / attribution onto a PNG.

        Canvas decorations (View > Decorations) need iface; this is the
        headless-safe equivalent for workflow PNGs. No-op when every flag is off
        and attribution is empty, so existing renders stay byte-identical.
        """
        if (
            not scale_bar
            and not north_arrow
            and not attribution
            and not title
            and not legend_items
        ):
            return
        from qgis.core import QgsDistanceArea, QgsPointXY
        from qgis.PyQt.QtCore import QPoint, Qt
        from qgis.PyQt.QtGui import QBrush, QFont, QPainter, QPen, QPolygon

        painter = QPainter(img)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            margin = max(12, int(img.width() * 0.015))
            if scale_bar:
                extent = ms.extent()
                da = QgsDistanceArea()
                try:
                    da.setSourceCrs(ms.destinationCrs(), QgsProject.instance().transformContext())
                    ell = ms.destinationCrs().ellipsoidAcronym()
                    da.setEllipsoid(ell if ell else "WGS84")
                except Exception:
                    pass
                try:
                    width_m = da.measureLine(
                        QgsPointXY(extent.xMinimum(), extent.yMinimum()),
                        QgsPointXY(extent.xMaximum(), extent.yMinimum()),
                    )
                except Exception:
                    width_m = 0.0
                if width_m and width_m > 0:
                    target_m = width_m / 5.0
                    nice_m = self._nice_map_length(target_m)
                    bar_px = max(24, int(round(nice_m / width_m * img.width())))
                    if nice_m >= 1000:
                        label = "%g km" % (nice_m / 1000.0)
                    else:
                        label = "%g m" % nice_m
                    x0 = margin
                    y0 = img.height() - margin - 18
                    painter.setPen(QPen(QColor(0, 0, 0), 2))
                    painter.setBrush(QBrush(QColor(255, 255, 255)))
                    painter.drawRect(x0, y0 - 6, bar_px, 8)
                    painter.fillRect(x0, y0 - 6, bar_px // 2, 8, QColor(0, 0, 0))
                    painter.setPen(QPen(QColor(0, 0, 0)))
                    painter.setFont(QFont("sans-serif", 9))
                    painter.drawText(x0, y0 - 10, label)
            if title:
                painter.setFont(QFont("sans-serif", 13, QFont.Weight.Bold))
                painter.setPen(QPen(QColor(255, 255, 255), 3))
                painter.drawText(
                    0, 6, img.width(), 28, int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop), str(title)
                )
                painter.setPen(QPen(QColor(20, 20, 20)))
                painter.drawText(
                    0, 6, img.width(), 28, int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop), str(title)
                )
            if legend_items:
                painter.setFont(QFont("sans-serif", 9))
                fm = painter.fontMetrics()
                swatch = 12
                pad = 8
                row_h = max(16, fm.height() + 2)
                text_w = max(fm.horizontalAdvance(str(lab)) for lab, _col in legend_items)
                box_w = pad * 2 + swatch + 6 + text_w
                box_h = pad * 2 + row_h * len(legend_items)
                bx = img.width() - margin - box_w
                by = img.height() - margin - 18 - box_h
                painter.setPen(QPen(QColor(80, 80, 80), 1))
                painter.setBrush(QBrush(QColor(255, 255, 255, 230)))
                painter.drawRect(bx, by, box_w, box_h)
                for i, (lab, col) in enumerate(legend_items):
                    yy = by + pad + i * row_h
                    color = col if (col is not None and col.isValid()) else QColor(180, 180, 180)
                    painter.setBrush(QBrush(color))
                    painter.setPen(QPen(QColor(60, 60, 60), 1))
                    painter.drawRect(bx + pad, yy + 2, swatch, swatch)
                    painter.setPen(QPen(QColor(20, 20, 20)))
                    painter.drawText(
                        bx + pad + swatch + 6,
                        yy,
                        text_w,
                        row_h,
                        int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                        str(lab),
                    )
            if north_arrow:
                size = max(16, int(img.width() * 0.03))
                cx = img.width() - margin - size
                cy = margin + size + (22 if title else 0)
                painter.setPen(QPen(QColor(0, 0, 0), 1))
                painter.setBrush(QBrush(QColor(0, 0, 0)))
                painter.drawPolygon(QPolygon([
                    QPoint(cx, cy - size),
                    QPoint(cx - size // 3, cy + size // 3),
                    QPoint(cx, cy - size // 6),
                    QPoint(cx + size // 3, cy + size // 3),
                ]))
                painter.setFont(QFont("sans-serif", 9, QFont.Weight.Bold))
                painter.drawText(cx - 4, cy - size - 2, "N")
            if attribution:
                painter.setPen(QPen(QColor(40, 40, 40)))
                painter.setFont(QFont("sans-serif", 8))
                painter.drawText(
                    margin,
                    img.height() - 6,
                    img.width() - 2 * margin,
                    14,
                    int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                    str(attribution),
                )
        finally:
            painter.end()

    def _save_map_image(self, img, output_png, ms, kwargs=None, attribution=None):
        """Overlay optional furniture then write PNG. kwargs from MCP scale_bar/north_arrow."""
        kwargs = kwargs or {}
        self._overlay_map_furniture(
            img,
            ms,
            scale_bar=bool(kwargs.get("scale_bar")),
            north_arrow=bool(kwargs.get("north_arrow")),
            attribution=attribution,
            title=kwargs.get("title"),
            legend_items=kwargs.get("legend_items") or None,
        )
        parent = os.path.dirname(output_png)
        if parent and not os.path.isdir(parent):  # as spatial_join, atlas and batch exports do
            try:
                os.makedirs(parent, exist_ok=True)
            except OSError as err:
                raise Exception(
                    "Cannot create the folder %s for %s (%s). Next: pick a folder path that is "
                    "not an existing file and has no characters such as ? or *" % (parent, output_png, err)
                ) from err
        if not img.save(output_png):
            raise Exception(
                "Failed to save render to %s. Next: check the folder is writable and the "
                "file is not open elsewhere, and use a .png path" % output_png
            )

    def render_choropleth(
        self,
        zones_path,
        value_field,
        output_png,
        value_dict=None,
        join_field="zone_id",
        n_classes=5,
        mode="quantile",
        palette="YlOrRd",
        diverging=False,
        center=0.0,
        label_field=None,
        title=None,
        legend=True,
        basemap_paths=None,
        basemap_spec=None,
        width=1600,
        height=1200,
        dpi=150,
        background="white",
        outline_color=None,
        outline_width_mm=None,
        fill_opacity=None,
        breaks=None,
        label_size_pt=None,
        label_font=None,
        label_color=None,
        label_halo_mm=None,
        label_halo_color=None,
        **kwargs,
    ):
        """Render a zone-level choropleth in one call. v0.3 workflow primitive.

        Algorithm: load zones (transient) → memory-layer rebuild with optional
        CSV-merged value column → graduated style → render with optional
        basemaps → cleanup. The user's project sees no surviving state changes.
        """
        explicit_breaks = breaks
        if explicit_breaks is None:
            method_cls = self._CLASSIFICATION_METHODS.get(mode)
            if method_cls is None:
                raise Exception(
                    f"Unknown mode {mode!r}. Use one of: {list(self._CLASSIFICATION_METHODS)}."
                )

        project = QgsProject.instance()
        transient_ids = []  # everything we need to remove on cleanup

        try:
            zones = QgsVectorLayer(zones_path, "_zones_in", "ogr")
            if not zones.isValid():
                raise Exception(f"Layer not found or invalid: {zones_path}")
            project.addMapLayer(zones)
            transient_ids.append(zones.id())

            if zones.geometryType() != GEOM_POLYGON:
                raise Exception(
                    f"render_choropleth requires polygon zones, got geometryType={zones.geometryType()}"
                )

            zone_field_names = [f.name() for f in zones.fields()]
            if value_dict is not None:
                if join_field not in zone_field_names:
                    raise Exception(
                        f"Field {join_field!r} not found on zones; available: {zone_field_names}"
                    )
            elif value_field not in zone_field_names:
                raise Exception(
                    f"Field {value_field!r} not found on zones; available: {zone_field_names}"
                )

            crs_authid = zones.crs().authid() or "EPSG:4326"
            label_clause = "&field=_label:string" if label_field else ""
            uri = (
                f"Polygon?crs={crs_authid}"
                f"&field={join_field}:string&field={value_field}:double{label_clause}"
            )
            mem = QgsVectorLayer(uri, "_choropleth", "memory")
            if not mem.isValid():
                raise Exception(f"Failed to create memory layer: {uri}")
            project.addMapLayer(mem)
            transient_ids.append(mem.id())

            mem_provider = mem.dataProvider()
            join_idx_mem = mem.fields().indexOf(join_field)
            value_idx_mem = mem.fields().indexOf(value_field)
            label_idx_mem = mem.fields().indexOf("_label") if label_field else -1
            n_matched = 0
            n_unmatched = 0
            sample_layer_keys: list[str] = []
            new_features = []
            for f in zones.getFeatures():
                key = f.attribute(join_field) if value_dict is not None else None
                if value_dict is not None:
                    key_str = str(key) if key is not None else ""
                    if len(sample_layer_keys) < 5:
                        sample_layer_keys.append(key_str)
                    val = value_dict.get(key_str)
                    if val is None:
                        n_unmatched += 1
                    else:
                        n_matched += 1
                else:
                    key_str = ""
                    val = f.attribute(value_field)
                    n_matched += 1

                new_f = QgsFeature(mem.fields())
                new_f.setGeometry(QgsGeometry(f.geometry()))
                new_f.setAttribute(join_idx_mem, key_str)
                new_f.setAttribute(value_idx_mem, val if val is not None else None)
                if label_idx_mem >= 0:
                    try:
                        lab = f.attribute(label_field)
                    except Exception:
                        lab = None
                    new_f.setAttribute(label_idx_mem, str(lab) if lab is not None else "")
                new_features.append(new_f)

            ok, _ = mem_provider.addFeatures(new_features)
            if not ok:
                raise Exception("Failed to add features to memory layer")
            mem.updateExtents()

            if value_dict is not None and n_matched == 0:
                csv_sample = list(value_dict.keys())[:5]
                raise Exception(
                    f"JOIN_NO_MATCH on {join_field}: 0 matches. "
                    f"Sample CSV keys: {csv_sample}; sample layer keys: {sample_layer_keys}"
                )

            renderer, breaks, diverging_one_sided = self._build_graduated_renderer(
                mem, value_field, n_classes=n_classes, mode=mode,
                palette=palette, diverging=diverging, center=center,
                breaks=explicit_breaks,
            )
            self._paint_renderer(renderer, outline_color, outline_width_mm, fill_opacity)
            mem.setRenderer(renderer)
            fonts_missing = []
            if label_field:
                fonts_missing = self._apply_label_halo(
                    mem, "_label",
                    size=9.0 if label_size_pt is None else float(label_size_pt),
                    buffer_mm=1.0 if label_halo_mm is None else float(label_halo_mm),
                    font_family=label_font,
                    text_color=label_color,
                    halo_color=label_halo_color,
                ) or []
            ranges = list(renderer.ranges())
            n_outside_breaks = None
            if explicit_breaks is not None:
                n_outside_breaks = self._refuse_if_breaks_miss_the_data(
                    mem, value_field, explicit_breaks
                )
                mode = "explicit"

            values_only = []
            for feat in mem.getFeatures():
                v = feat.attribute(value_field)
                if v is not None:
                    try:
                        values_only.append(float(v))
                    except (TypeError, ValueError):
                        pass
            min_value = min(values_only) if values_only else 0.0
            max_value = max(values_only) if values_only else 0.0

            basemap_layers = self._load_underlay_layers(
                basemap_paths, project, transient_ids
            )

            tile_bm, basemap_source, basemap_spec = self._load_basemap_layer(
                basemap_spec, project, transient_ids
            )
            # top→bottom for setLayers: data, vector basemaps, then tile basemap at the very bottom
            ordered_layers = [mem, *basemap_layers]
            if tile_bm is not None:
                ordered_layers.append(tile_bm)

            extent_rect = QgsRectangle(mem.extent())
            for bm in basemap_layers:
                extent_rect.combineExtentWith(bm.extent())
            dx = extent_rect.width() * 0.05
            dy = extent_rect.height() * 0.05
            extent_rect = QgsRectangle(
                extent_rect.xMinimum() - dx, extent_rect.yMinimum() - dy,
                extent_rect.xMaximum() + dx, extent_rect.yMaximum() + dy,
            )

            ms = QgsMapSettings()
            ms.setLayers(ordered_layers)
            ms.setOutputSize(QSize(int(width), int(height)))
            ms.setOutputDpi(int(dpi))
            # A tile basemap forces Web Mercator so the XYZ tiles stay crisp and
            # aligned; the vector data reprojects on the fly. Without a basemap,
            # keep the legacy data-CRS behavior so existing figures are byte-stable.
            if tile_bm is not None:
                out_crs = QgsCoordinateReferenceSystem("EPSG:3857")
                extent_rect = self._reproject_extent_to_3857(extent_rect, mem.crs())
                ms.setDestinationCrs(out_crs)
            else:
                out_crs = mem.crs()
                ms.setDestinationCrs(out_crs)
            ms.setExtent(extent_rect)
            color = QColor(background)
            if not color.isValid():
                color = QColor(255, 255, 255)
            ms.setBackgroundColor(color)

            job = QgsMapRendererParallelJob(ms)
            job.start()
            self._wait_for_render(job)
            img = job.renderedImage()
            attr = basemap_spec.get("attribution") if basemap_spec else None
            legend_items = []
            if legend:
                for rng in ranges:
                    lab = "%s - %s" % (
                        self._fmt_legend_num(rng.lowerValue()),
                        self._fmt_legend_num(rng.upperValue()),
                    )
                    try:
                        col = rng.symbol().color()
                    except Exception:
                        col = QColor(180, 180, 180)
                    legend_items.append((lab, col))
            save_kwargs = dict(kwargs)
            save_kwargs["title"] = title
            save_kwargs["legend_items"] = legend_items
            self._save_map_image(img, output_png, ms, save_kwargs, attr)

            result = {
                "output_path": output_png,
                "width": int(width),
                "height": int(height),
                "dpi": int(dpi),
                "extent": [
                    extent_rect.xMinimum(), extent_rect.yMinimum(),
                    extent_rect.xMaximum(), extent_rect.yMaximum(),
                ],
                "crs": out_crs.authid(),
                "n_layers": len(ordered_layers),
                "field": value_field,
                "n_classes": len(ranges),
                "breaks": breaks,
                "mode": mode,
                "min_value": min_value,
                "max_value": max_value,
                "n_features": len(values_only),
                "n_matched": n_matched,
                "n_unmatched": n_unmatched,
                "diverging": diverging,
                "center": center,
                "diverging_one_sided": diverging_one_sided,
                "basemap_attribution": basemap_spec.get("attribution") if basemap_spec else None,
                "basemap_source": basemap_source,
            }
            applied = self._figure_style_applied(
                outline_color=outline_color, outline_width_mm=outline_width_mm,
                fill_opacity=fill_opacity, breaks=explicit_breaks,
                label_size_pt=label_size_pt, label_font=label_font,
                label_color=label_color, label_halo_mm=label_halo_mm,
                label_halo_color=label_halo_color,
            )
            if applied:
                result["style_applied"] = applied
            if n_outside_breaks is not None:
                result["n_outside_breaks"] = n_outside_breaks
            if label_font is not None:
                result["fonts_missing"] = fonts_missing
            return result
        finally:
            for tid in transient_ids:
                try:
                    project.removeMapLayer(tid)
                except Exception:
                    pass

    # -----------------------------------------------------------------------
    # v0.5 workflow handlers — trajectory + OD flows
    # -----------------------------------------------------------------------

    def render_trajectory(
        self,
        output_png,
        render_mode="lines",
        features=None,
        input_path=None,
        basemap_paths=None,
        basemap_spec=None,
        extent=None,
        width=1600,
        height=1200,
        dpi=150,
        mode_col=None,
        used_movingpandas=False,
        speed_field=None,
        background="white",
        outline_color=None,
        outline_width_mm=None,
        fill_opacity=None,
        label_field=None,
        label_size_pt=None,
        label_font=None,
        label_color=None,
        label_halo_mm=None,
        label_halo_color=None,
        **kwargs,
    ):
        """Render trajectories from a parsed feature list (CSV path) or a GPX file.

        ``features`` is a list of dicts ``{trip_id, lon, lat, datetime, mode?, speed_kmh?}``
        already sampled / clipped by the MCP layer. ``input_path`` is set instead when
        the source was a .gpx file; then we go through OGR directly.

        render_mode ∈ {"lines", "points", "heatmap"}.
        """
        project = QgsProject.instance()
        transient_ids = []

        try:
            if features is not None:
                traj_layer, n_trajectories = self._build_trajectory_layer(
                    features, render_mode, mode_col, speed_field, label_field
                )
            else:
                if not input_path:
                    raise Exception("render_trajectory: features or input_path required")
                traj_layer = QgsVectorLayer(input_path, "_traj_gpx", "ogr")
                if not traj_layer.isValid():
                    raise Exception(f"GPX layer not readable: {input_path}")
                n_trajectories = traj_layer.featureCount()

            project.addMapLayer(traj_layer)
            transient_ids.append(traj_layer.id())

            self._apply_trajectory_renderer(
                traj_layer, render_mode, mode_col, speed_field
            )
            if render_mode != "heatmap":
                self._paint_drawn_symbol(
                    traj_layer, outline_color, outline_width_mm, fill_opacity
                )
            fonts_missing = self._label_layer(
                traj_layer, label_field,
                size=9.0 if label_size_pt is None else float(label_size_pt),
                buffer_mm=1.0 if label_halo_mm is None else float(label_halo_mm),
                along_line=(render_mode == "lines"),
                font_family=label_font, text_color=label_color, halo_color=label_halo_color,
            )

            basemap_layers = self._load_underlay_layers(
                basemap_paths, project, transient_ids
            )

            tile_bm, basemap_source, basemap_spec = self._load_basemap_layer(
                basemap_spec, project, transient_ids
            )
            ordered_layers = [traj_layer, *basemap_layers]
            if tile_bm is not None:
                ordered_layers.append(tile_bm)

            if extent is not None:
                xmin, ymin, xmax, ymax = extent
                extent_rect = QgsRectangle(xmin, ymin, xmax, ymax)
            else:
                extent_rect = QgsRectangle(traj_layer.extent())
                for bm in basemap_layers:
                    extent_rect.combineExtentWith(bm.extent())
                dx = extent_rect.width() * 0.05
                dy = extent_rect.height() * 0.05
                extent_rect = QgsRectangle(
                    extent_rect.xMinimum() - dx, extent_rect.yMinimum() - dy,
                    extent_rect.xMaximum() + dx, extent_rect.yMaximum() + dy,
                )

            ms = QgsMapSettings()
            ms.setLayers(ordered_layers)
            ms.setOutputSize(QSize(int(width), int(height)))
            ms.setOutputDpi(int(dpi))
            if tile_bm is not None:
                out_crs = QgsCoordinateReferenceSystem("EPSG:3857")
                extent_rect = self._reproject_extent_to_3857(extent_rect, traj_layer.crs())
                ms.setDestinationCrs(out_crs)
            else:
                out_crs = traj_layer.crs()
                ms.setDestinationCrs(out_crs)
            ms.setExtent(extent_rect)
            color = QColor(background)
            if not color.isValid():
                color = QColor(255, 255, 255)
            ms.setBackgroundColor(color)

            job = QgsMapRendererParallelJob(ms)
            job.start()
            self._wait_for_render(job)
            img = job.renderedImage()
            attr = basemap_spec.get("attribution") if basemap_spec else None
            self._save_map_image(img, output_png, ms, kwargs, attr)

            n_points_rendered = (
                len(features) if features is not None
                else traj_layer.featureCount()
            )
            modes = sorted({f.get("mode") for f in (features or []) if f.get("mode")}) or None

            response = {
                "output_path": output_png,
                "width": int(width),
                "height": int(height),
                "dpi": int(dpi),
                "extent": [
                    extent_rect.xMinimum(), extent_rect.yMinimum(),
                    extent_rect.xMaximum(), extent_rect.yMaximum(),
                ],
                "crs": out_crs.authid() or "EPSG:4326",
                "n_layers": len(ordered_layers),
                "n_trajectories": int(n_trajectories),
                "n_points_total": int(n_points_rendered),
                "n_points_rendered": int(n_points_rendered),
                "downsampled": False,
                "time_range": None,
                "modes": modes,
                "used_movingpandas": bool(used_movingpandas),
                "basemap_attribution": basemap_spec.get("attribution") if basemap_spec else None,
                "basemap_source": basemap_source,
            }
            return self._attach_style(
                response, fonts_missing,
                outline_color=outline_color, outline_width_mm=outline_width_mm,
                fill_opacity=fill_opacity, label_field=label_field,
                label_size_pt=label_size_pt, label_font=label_font,
                label_color=label_color, label_halo_mm=label_halo_mm,
                label_halo_color=label_halo_color,
            )
        finally:
            for tid in transient_ids:
                try:
                    project.removeMapLayer(tid)
                except Exception:
                    pass

    def _build_trajectory_layer(self, features, render_mode, mode_col, speed_field, label_field=None):
        """Build a transient point or line memory layer from the features list.

        For lines mode, groups by trip_id and emits one polyline per trajectory.
        For points/heatmap, emits one point per feature.

        Returns (layer, n_trajectories).
        """
        extra_label = label_field if label_field not in (None, "trip_id", "mode", "speed_kmh") else None
        if render_mode == "lines":
            fields = "field=trip_id:string"
            if speed_field:
                fields += "&field=speed_kmh:double"
            if mode_col:
                fields += "&field=mode:string"
            if extra_label:
                fields += "&field=%s:string" % extra_label
            uri = f"LineString?crs=EPSG:4326&{fields}"
            mem = QgsVectorLayer(uri, "_trajectory", "memory")
            if not mem.isValid():
                raise Exception(f"Failed to create memory layer: {uri}")
            provider = mem.dataProvider()

            # Group features by trip_id, preserving order.
            buckets: dict[str, list[dict]] = {}
            order: list[str] = []
            for f in features:
                tid = str(f["trip_id"])
                if tid not in buckets:
                    buckets[tid] = []
                    order.append(tid)
                buckets[tid].append(f)

            new_features = []
            max_gap = 0.08  # ~8 km; split unrouted teleport legs so they don't blow the extent
            for tid in order:
                pts = buckets[tid]
                chunks = []
                current = []
                prev = None
                for p in pts:
                    xy = QgsPointXY(float(p["lon"]), float(p["lat"]))
                    if prev is not None:
                        dx = xy.x() - prev.x()
                        dy = xy.y() - prev.y()
                        if (dx * dx + dy * dy) ** 0.5 > max_gap:
                            if len(current) >= 2:
                                chunks.append(current)
                            current = []
                    current.append((xy, p))
                    prev = xy
                if len(current) >= 2:
                    chunks.append(current)
                for chunk in chunks:
                    points = [c[0] for c in chunk]
                    feat = QgsFeature(mem.fields())
                    feat.setGeometry(QgsGeometry.fromPolylineXY(points))
                    attrs = [tid]
                    if speed_field:
                        speeds = [float(c[1].get("speed_kmh", 0.0)) for c in chunk]
                        attrs.append(sum(speeds) / max(1, len(speeds)))
                    if mode_col:
                        modes = [c[1].get("mode", "") for c in chunk]
                        attrs.append(max(set(modes), key=modes.count) if modes else "")
                    if extra_label:
                        attrs.append(str(chunk[0][1].get(extra_label, "")))
                    feat.setAttributes(attrs)
                    new_features.append(feat)
            provider.addFeatures(new_features)
            mem.updateExtents()
            return mem, len(order)

        # points / heatmap → one point per feature
        fields = "field=trip_id:string"
        if mode_col:
            fields += "&field=mode:string"
        if extra_label:
            fields += "&field=%s:string" % extra_label
        uri = f"Point?crs=EPSG:4326&{fields}"
        mem = QgsVectorLayer(uri, "_trajectory", "memory")
        if not mem.isValid():
            raise Exception(f"Failed to create memory layer: {uri}")
        provider = mem.dataProvider()
        new_features = []
        seen_trips = set()
        for p in features:
            seen_trips.add(str(p["trip_id"]))
            feat = QgsFeature(mem.fields())
            feat.setGeometry(QgsGeometry.fromPointXY(
                QgsPointXY(float(p["lon"]), float(p["lat"]))
            ))
            attrs = [str(p["trip_id"])]
            if mode_col:
                attrs.append(p.get("mode", ""))
            if extra_label:
                attrs.append(str(p.get(extra_label, "")))
            feat.setAttributes(attrs)
            new_features.append(feat)
        provider.addFeatures(new_features)
        mem.updateExtents()
        return mem, len(seen_trips)

    def _apply_trajectory_renderer(self, layer, render_mode, mode_col, speed_field):
        """Attach a renderer suited to the chosen mode + available fields."""
        if render_mode == "heatmap":
            renderer = QgsHeatmapRenderer()
            renderer.setRadius(15.0)
            renderer.setRadiusUnit(RENDER_PIXELS)
            ramp = QgsStyle.defaultStyle().colorRamp("Spectral")
            if ramp:
                inverted = ramp.clone()
                try:
                    inverted.invert()
                except Exception:
                    pass
                renderer.setColorRamp(inverted)
            layer.setRenderer(renderer)
            return

        if render_mode == "lines":
            if speed_field:
                symbol = QgsLineSymbol.createSimple({"line_color": "#1f78b4", "line_width": "0.6"})
                ramp = QgsStyle.defaultStyle().colorRamp("Spectral")
                if not ramp:
                    ramp = QgsStyle.defaultStyle().colorRamp("Viridis")
                renderer = QgsGraduatedSymbolRenderer("speed_kmh")
                renderer.setSourceSymbol(symbol.clone())
                renderer.setSourceColorRamp(ramp)
                renderer.setClassificationMethod(QgsClassificationQuantile())
                renderer.updateClasses(layer, 5)
                layer.setRenderer(renderer)
                return
            if mode_col:
                self._apply_categorical_by_mode(layer, "mode")
                return
            symbol = QgsLineSymbol.createSimple({"line_color": "#1f78b4", "line_width": "0.6"})
            layer.setRenderer(QgsSingleSymbolRenderer(symbol))
            return

        # points mode
        if mode_col:
            self._apply_categorical_by_mode(layer, "mode")
            return
        symbol = QgsMarkerSymbol.createSimple(
            {"name": "circle", "color": "#1f78b4", "size": "1.5", "outline_style": "no"}
        )
        layer.setRenderer(QgsSingleSymbolRenderer(symbol))

    def _apply_categorical_by_mode(self, layer, field):
        """One colour per unique value of field: Set2 for up to 8 modes, else Spectral.

        The caller names no palette, so the choice is fixed here; left to QGIS,
        each symbol would get a random default colour and no replay would match.
        """
        unique = sorted({str(f.attribute(field)) for f in layer.getFeatures()})
        palette = self._default_category_palette(len(unique))
        colors = self._category_colors(palette, len(unique), "modes")
        categories = []
        for val, color in zip(unique, colors):
            symbol = QgsSymbol.defaultSymbol(layer.geometryType())
            symbol.setColor(color)
            categories.append(QgsRendererCategory(val, symbol, val))
        renderer = QgsCategorizedSymbolRenderer(field, categories)
        layer.setRenderer(renderer)

    def _build_od_arrow_symbol(self, denom, curved=False):
        """Directional arrow line symbol; width + head scale with trip_count.

        ``denom`` is the max flow (linear scaling). ``curved`` bends the arc.
        Degrades to a static arrow if the data-defined / curve API is absent
        (older QGIS), so the render never hard-fails on symbology.
        """
        arrow = QgsArrowSymbolLayer()
        for setter, value in (("setIsCurved", bool(curved)), ("setIsRepeated", False)):
            try:
                getattr(arrow, setter)(value)
            except Exception:
                pass
        fill = QgsFillSymbol.createSimple({"color": "#1f78b4", "outline_style": "no"})
        try:
            fill.setOpacity(0.85)
        except Exception:
            pass
        arrow.setSubSymbol(fill)
        width_expr = f'"trip_count" / {denom} * 3.0 + 0.4'
        head_expr = f'"trip_count" / {denom} * 4.0 + 1.4'
        dd_ok = False
        try:
            arrow.setDataDefinedProperty(
                QgsSymbolLayer.PropertyArrowWidth, QgsProperty.fromExpression(width_expr)
            )
            arrow.setDataDefinedProperty(
                QgsSymbolLayer.PropertyArrowHeadLength, QgsProperty.fromExpression(head_expr)
            )
            arrow.setDataDefinedProperty(
                QgsSymbolLayer.PropertyArrowHeadThickness, QgsProperty.fromExpression(head_expr)
            )
            dd_ok = True
        except Exception:
            pass
        if not dd_ok:
            for setter, value in (
                ("setArrowWidth", 1.2), ("setHeadLength", 3.0), ("setHeadThickness", 3.0)
            ):
                try:
                    getattr(arrow, setter)(value)
                except Exception:
                    pass
        symbol = QgsLineSymbol()
        symbol.changeSymbolLayer(0, arrow)
        return symbol

    def render_od_flows(
        self,
        output_png,
        zones_path,
        zone_id_field="zone_id",
        flows=None,
        arc_style="line",
        basemap_paths=None,
        basemap_spec=None,
        width=1600,
        height=1200,
        dpi=150,
        background="white",
        label_field=None,
        outline_color=None,
        outline_width_mm=None,
        fill_opacity=None,
        label_size_pt=None,
        label_font=None,
        label_color=None,
        label_halo_mm=None,
        label_halo_color=None,
        **kwargs,
    ):
        """Render origin-destination arcs over a polygon zones layer.

        ``flows`` is a list of dicts ``{origin, destination, value}`` already sorted /
        truncated by the MCP layer. Centroid lookup happens here so we don't ship
        polygon geometries over the socket.
        """
        if flows is None:
            raise Exception("render_od_flows: flows list required")

        project = QgsProject.instance()
        transient_ids = []

        try:
            zones = QgsVectorLayer(zones_path, "_od_zones", "ogr")
            if not zones.isValid():
                raise Exception(f"Zones layer not readable: {zones_path}")
            project.addMapLayer(zones)
            transient_ids.append(zones.id())

            zone_field_names = [f.name() for f in zones.fields()]
            if zone_id_field not in zone_field_names:
                raise Exception(
                    f"Field {zone_id_field!r} not found on zones; available: {zone_field_names}"
                )

            centroids: dict[str, QgsPointXY] = {}
            for f in zones.getFeatures():
                key = str(f.attribute(zone_id_field))
                centroid = f.geometry().centroid().asPoint()
                centroids[key] = QgsPointXY(centroid.x(), centroid.y())

            crs_authid = zones.crs().authid() or "EPSG:4326"
            uri = (
                f"LineString?crs={crs_authid}"
                "&field=origin:string&field=destination:string&field=trip_count:double"
            )
            mem = QgsVectorLayer(uri, "_od_flows", "memory")
            if not mem.isValid():
                raise Exception(f"Failed to create memory layer: {uri}")
            project.addMapLayer(mem)
            transient_ids.append(mem.id())

            unmatched_o = 0
            unmatched_d = 0
            rendered_flows = []
            for flow in flows:
                o_key = str(flow["origin"])
                d_key = str(flow["destination"])
                o_pt = centroids.get(o_key)
                d_pt = centroids.get(d_key)
                if o_pt is None:
                    unmatched_o += 1
                    continue
                if d_pt is None:
                    unmatched_d += 1
                    continue
                rendered_flows.append((o_key, d_key, float(flow["value"]), o_pt, d_pt))

            new_features = []
            max_flow = max((f[2] for f in rendered_flows), default=1.0)
            min_flow = min((f[2] for f in rendered_flows), default=0.0)
            for o, d, v, op, dp in rendered_flows:
                feat = QgsFeature(mem.fields())
                feat.setGeometry(QgsGeometry.fromPolylineXY([op, dp]))
                feat.setAttributes([o, d, v])
                new_features.append(feat)
            mem.dataProvider().addFeatures(new_features)
            mem.updateExtents()

            # Symbol: straight line (default) or a directional arrow that can curve.
            denom = max(max_flow, 1e-9)
            if arc_style in ("arrow", "curved"):
                symbol = self._build_od_arrow_symbol(denom, curved=(arc_style == "curved"))
            else:
                symbol = QgsLineSymbol.createSimple({"line_color": "#1f78b4", "line_width": "0.4"})
                width_expr = f'"trip_count" / {denom} * 4.0 + 0.3'
                try:
                    symbol.symbolLayer(0).setDataDefinedProperty(
                        QgsSymbolLayer.PropertyStrokeWidth,
                        QgsProperty.fromExpression(width_expr),
                    )
                except Exception:
                    QgsMessageLog.logMessage(
                        "data-defined stroke width unavailable; using uniform width",
                        self.LOG_TAG, MSG_WARNING,
                    )
            self._apply_od_figure(symbol, outline_color, outline_width_mm, fill_opacity)
            mem.setRenderer(QgsSingleSymbolRenderer(symbol))
            fonts_missing = []
            if label_field:
                names = [f.name() for f in mem.fields()]
                if label_field not in names:
                    raise Exception(
                        f"label_field {label_field!r} not on OD layer; available: {names}"
                    )
                fonts_missing = self._apply_label_halo(
                    mem, label_field,
                    size=8.0 if label_size_pt is None else float(label_size_pt),
                    buffer_mm=1.0 if label_halo_mm is None else float(label_halo_mm),
                    along_line=True,
                    font_family=label_font, text_color=label_color, halo_color=label_halo_color,
                ) or []

            basemap_layers = self._load_underlay_layers(
                basemap_paths, project, transient_ids
            )

            tile_bm, basemap_source, basemap_spec = self._load_basemap_layer(
                basemap_spec, project, transient_ids
            )
            ordered_layers = [mem, zones, *basemap_layers]
            if tile_bm is not None:
                ordered_layers.append(tile_bm)

            extent_rect = QgsRectangle(zones.extent())
            dx = extent_rect.width() * 0.05
            dy = extent_rect.height() * 0.05
            extent_rect = QgsRectangle(
                extent_rect.xMinimum() - dx, extent_rect.yMinimum() - dy,
                extent_rect.xMaximum() + dx, extent_rect.yMaximum() + dy,
            )

            ms = QgsMapSettings()
            ms.setLayers(ordered_layers)
            ms.setOutputSize(QSize(int(width), int(height)))
            ms.setOutputDpi(int(dpi))
            if tile_bm is not None:
                out_crs = QgsCoordinateReferenceSystem("EPSG:3857")
                extent_rect = self._reproject_extent_to_3857(extent_rect, zones.crs())
                ms.setDestinationCrs(out_crs)
            else:
                out_crs = zones.crs()
                ms.setDestinationCrs(out_crs)
            ms.setExtent(extent_rect)
            color = QColor(background)
            if not color.isValid():
                color = QColor(255, 255, 255)
            ms.setBackgroundColor(color)

            job = QgsMapRendererParallelJob(ms)
            job.start()
            self._wait_for_render(job)
            img = job.renderedImage()
            attr = basemap_spec.get("attribution") if basemap_spec else None
            self._save_map_image(img, output_png, ms, kwargs, attr)

            response = {
                "output_path": output_png,
                "width": int(width),
                "height": int(height),
                "dpi": int(dpi),
                "extent": [
                    extent_rect.xMinimum(), extent_rect.yMinimum(),
                    extent_rect.xMaximum(), extent_rect.yMaximum(),
                ],
                "crs": out_crs.authid() or "EPSG:4326",
                "n_layers": len(ordered_layers),
                "basemap_attribution": basemap_spec.get("attribution") if basemap_spec else None,
                "basemap_source": basemap_source,
                "n_flows": len(flows),
                "n_flows_rendered": len(rendered_flows),
                "n_zones": len(centroids),
                "max_flow": float(max_flow) if rendered_flows else 0.0,
                "min_flow_rendered": float(min_flow) if rendered_flows else 0.0,
                "n_unmatched_origins": unmatched_o,
                "n_unmatched_destinations": unmatched_d,
            }
            return self._attach_style(
                response, fonts_missing, label_size_default=8.0,
                outline_color=outline_color, outline_width_mm=outline_width_mm,
                fill_opacity=fill_opacity,
                label_size_pt=label_size_pt, label_font=label_font,
                label_color=label_color, label_halo_mm=label_halo_mm,
                label_halo_color=label_halo_color,
            )
        finally:
            for tid in transient_ids:
                try:
                    project.removeMapLayer(tid)
                except Exception:
                    pass

    def _apply_od_figure(self, symbol, outline_color=None, outline_width_mm=None, fill_opacity=None):
        """Colour, constant width, and opacity on an OD line or arrow.

        A set width clears the data-defined flow width. An omitted width leaves
        that scaling in place. Arrow colour lives on the fill subsymbol.
        """
        if outline_color is None and outline_width_mm is None and fill_opacity is None:
            return
        self._apply_figure_symbol(symbol, outline_color, outline_width_mm, fill_opacity)
        for index in range(symbol.symbolLayerCount()):
            layer = symbol.symbolLayer(index)
            sub = None
            try:
                sub = layer.subSymbol()
            except Exception:
                sub = None
            if sub is not None and (outline_color is not None or fill_opacity is not None):
                cloned = sub.clone()
                if outline_color is not None:
                    try:
                        cloned.setColor(QColor(outline_color))
                    except Exception:
                        pass
                if fill_opacity is not None:
                    try:
                        cloned.setOpacity(1.0)
                    except Exception:
                        pass
                try:
                    layer.setSubSymbol(cloned)
                except Exception:
                    pass
            if outline_width_mm is None:
                continue
            width = float(outline_width_mm)
            for prop_name in ("PropertyStrokeWidth", "PropertyArrowWidth"):
                prop = getattr(QgsSymbolLayer, prop_name, None)
                if prop is None:
                    continue
                try:
                    layer.setDataDefinedProperty(prop, QgsProperty())
                except Exception:
                    pass
            for setter in ("setArrowWidth", "setWidth"):
                if hasattr(layer, setter):
                    try:
                        getattr(layer, setter)(width)
                    except Exception:
                        pass
            if hasattr(layer, "setWidthUnit"):
                try:
                    layer.setWidthUnit(RENDER_MM)
                except Exception:
                    pass

    def render_catchment(
        self,
        points_path,
        output_png,
        method="voronoi",
        extent=None,
        basemap_spec=None,
        width=1600,
        height=1200,
        dpi=150,
        background="white",
        outline_color=None,
        outline_width_mm=None,
        fill_opacity=None,
        label_field=None,
        label_size_pt=None,
        label_font=None,
        label_color=None,
        label_halo_mm=None,
        label_halo_color=None,
        **kwargs,
    ):
        """Render Voronoi service-area catchments around point features. v2 tool.

        Runs native:voronoipolygons on the points, fills each cell semi-
        transparently with outlines, draws the points on top. Buffer rings /
        network isochrones are future methods. Requires QGIS Processing.
        """
        project = QgsProject.instance()
        transient_ids = []
        try:
            pts = QgsVectorLayer(points_path, "_catch_pts", "ogr")
            if not pts.isValid():
                raise Exception(f"Points layer not readable: {points_path}")
            project.addMapLayer(pts)
            transient_ids.append(pts.id())

            # Voronoi via geometry op — no Processing framework dependency.
            pts_xy = [
                feat.geometry().asPoint()
                for feat in pts.getFeatures()
                if feat.geometry() and not feat.geometry().isEmpty()
            ]
            if len(pts_xy) < 3:
                raise Exception(f"render_catchment needs >= 3 points, got {len(pts_xy)}")
            voro_geom = QgsGeometry.fromMultiPointXY(pts_xy).voronoiDiagram()
            if voro_geom.isEmpty():
                raise Exception("Voronoi diagram came out empty")
            crs_authid = pts.crs().authid() or "EPSG:4326"
            voro = QgsVectorLayer(f"Polygon?crs={crs_authid}", "_voronoi", "memory")
            cells = []
            for part in voro_geom.asGeometryCollection():
                nf = QgsFeature()
                nf.setGeometry(part)
                cells.append(nf)
            voro.dataProvider().addFeatures(cells)
            voro.updateExtents()
            project.addMapLayer(voro)
            transient_ids.append(voro.id())

            alpha = 90 if fill_opacity is None else int(round(float(fill_opacity) * 255))
            fill = QgsFillSymbol.createSimple({
                "color": "200,220,240,%d" % alpha,
                "outline_color": "70,90,120",
                "outline_width": "0.3",
            })
            self._apply_figure_symbol(fill, outline_color, outline_width_mm, None)
            voro.setRenderer(QgsSingleSymbolRenderer(fill))
            psym = QgsMarkerSymbol.createSimple({
                "name": "circle", "color": "#b2182b", "size": "1.4", "outline_style": "no",
            })
            self._apply_figure_symbol(psym, outline_color, outline_width_mm, fill_opacity)
            pts.setRenderer(QgsSingleSymbolRenderer(psym))
            fonts_missing = self._label_layer(
                pts, label_field,
                size=9.0 if label_size_pt is None else float(label_size_pt),
                buffer_mm=1.0 if label_halo_mm is None else float(label_halo_mm),
                font_family=label_font, text_color=label_color, halo_color=label_halo_color,
            )

            tile_bm, basemap_source, basemap_spec = self._load_basemap_layer(
                basemap_spec, project, transient_ids
            )
            ordered_layers = [pts, voro]
            if tile_bm is not None:
                ordered_layers.append(tile_bm)

            if extent is not None:
                extent_rect = QgsRectangle(extent[0], extent[1], extent[2], extent[3])
            else:
                extent_rect = QgsRectangle(voro.extent())
                dx, dy = extent_rect.width() * 0.05, extent_rect.height() * 0.05
                extent_rect = QgsRectangle(
                    extent_rect.xMinimum() - dx, extent_rect.yMinimum() - dy,
                    extent_rect.xMaximum() + dx, extent_rect.yMaximum() + dy,
                )

            ms = QgsMapSettings()
            ms.setLayers(ordered_layers)
            ms.setOutputSize(QSize(int(width), int(height)))
            ms.setOutputDpi(int(dpi))
            if tile_bm is not None:
                out_crs = QgsCoordinateReferenceSystem("EPSG:3857")
                extent_rect = self._reproject_extent_to_3857(extent_rect, pts.crs())
                ms.setDestinationCrs(out_crs)
            else:
                out_crs = pts.crs()
                ms.setDestinationCrs(out_crs)
            ms.setExtent(extent_rect)
            color = QColor(background)
            if not color.isValid():
                color = QColor(255, 255, 255)
            ms.setBackgroundColor(color)

            job = QgsMapRendererParallelJob(ms)
            job.start()
            self._wait_for_render(job)
            img = job.renderedImage()
            attr = basemap_spec.get("attribution") if basemap_spec else None
            self._save_map_image(img, output_png, ms, kwargs, attr)

            response = {
                "output_path": output_png,
                "width": int(width), "height": int(height), "dpi": int(dpi),
                "extent": [
                    extent_rect.xMinimum(), extent_rect.yMinimum(),
                    extent_rect.xMaximum(), extent_rect.yMaximum(),
                ],
                "crs": out_crs.authid() or "EPSG:4326",
                "n_layers": len(ordered_layers),
                "method": method,
                "n_points": pts.featureCount(),
                "n_catchments": voro.featureCount(),
                "basemap_attribution": basemap_spec.get("attribution") if basemap_spec else None,
                "basemap_source": basemap_source,
            }
            return self._attach_style(
                response, fonts_missing,
                outline_color=outline_color, outline_width_mm=outline_width_mm,
                fill_opacity=fill_opacity, label_field=label_field,
                label_size_pt=label_size_pt, label_font=label_font,
                label_color=label_color, label_halo_mm=label_halo_mm,
                label_halo_color=label_halo_color,
            )
        finally:
            for tid in transient_ids:
                try:
                    project.removeMapLayer(tid)
                except Exception:
                    pass

    def render_diagram_map(
        self,
        layer_path,
        value_fields,
        output_png,
        diagram_type="pie",
        size=10.0,
        palette="Set2",
        extent=None,
        basemap_spec=None,
        width=1600,
        height=1200,
        dpi=150,
        background="white",
        outline_color=None,
        outline_width_mm=None,
        fill_opacity=None,
        label_field=None,
        label_size_pt=None,
        label_font=None,
        label_color=None,
        label_halo_mm=None,
        label_halo_color=None,
        **kwargs,
    ):
        """Render pie/bar charts on each feature (chart-in-map). v2 workflow tool.

        Loads the layer transiently, applies a QgsDiagramRenderer with one
        pie slice / bar per value_field (colored from ``palette``), over a light
        base fill, and renders to PNG. No surviving project state.
        """
        project = QgsProject.instance()
        transient_ids = []
        try:
            layer = QgsVectorLayer(layer_path, "_diagram", "ogr")
            if not layer.isValid():
                raise Exception(f"Layer not readable: {layer_path}")
            project.addMapLayer(layer)
            transient_ids.append(layer.id())

            field_names = [fld.name() for fld in layer.fields()]
            for vf in value_fields:
                if vf not in field_names:
                    raise Exception(f"Field {vf!r} not found; available: {field_names}")

            base = QgsSymbol.defaultSymbol(layer.geometryType())
            try:
                base.setColor(QColor(236, 236, 236))
            except Exception:
                pass
            self._apply_figure_symbol(base, outline_color, outline_width_mm, fill_opacity)
            layer.setRenderer(QgsSingleSymbolRenderer(base))

            n = len(value_fields)
            colors = self._category_colors(palette, n, "value fields", "chart at most {k} value_fields")

            diagram = QgsPieDiagram() if diagram_type == "pie" else QgsHistogramDiagram()
            ds = QgsDiagramSettings()
            ds.enabled = True
            ds.categoryAttributes = list(value_fields)
            ds.categoryColors = colors
            ds.size = QSizeF(float(size), float(size))
            try:
                ds.sizeType = RENDER_MM
            except Exception:
                pass
            ds.penColor = QColor(outline_color) if outline_color is not None else QColor("white")
            ds.penWidth = 0.2 if outline_width_mm is None else float(outline_width_mm)

            dr = QgsSingleCategoryDiagramRenderer()
            dr.setDiagram(diagram)
            dr.setDiagramSettings(ds)
            layer.setDiagramRenderer(dr)

            dls = QgsDiagramLayerSettings()
            try:
                dls.setPlacement(QgsDiagramLayerSettings.OverPoint)
            except Exception:
                try:
                    dls.placement = QgsDiagramLayerSettings.OverPoint
                except Exception:
                    pass
            layer.setDiagramLayerSettings(dls)
            along_line = False
            try:
                along_line = layer.geometryType() == GEOM_LINE
            except Exception:
                along_line = False
            fonts_missing = self._label_layer(
                layer, label_field,
                size=9.0 if label_size_pt is None else float(label_size_pt),
                buffer_mm=1.0 if label_halo_mm is None else float(label_halo_mm),
                along_line=along_line,
                font_family=label_font, text_color=label_color, halo_color=label_halo_color,
            )

            tile_bm, basemap_source, basemap_spec = self._load_basemap_layer(
                basemap_spec, project, transient_ids
            )
            ordered_layers = [layer]
            if tile_bm is not None:
                ordered_layers.append(tile_bm)

            if extent is not None:
                extent_rect = QgsRectangle(extent[0], extent[1], extent[2], extent[3])
            else:
                extent_rect = QgsRectangle(layer.extent())
                dx, dy = extent_rect.width() * 0.05, extent_rect.height() * 0.05
                extent_rect = QgsRectangle(
                    extent_rect.xMinimum() - dx, extent_rect.yMinimum() - dy,
                    extent_rect.xMaximum() + dx, extent_rect.yMaximum() + dy,
                )

            ms = QgsMapSettings()
            ms.setLayers(ordered_layers)
            ms.setOutputSize(QSize(int(width), int(height)))
            ms.setOutputDpi(int(dpi))
            if tile_bm is not None:
                out_crs = QgsCoordinateReferenceSystem("EPSG:3857")
                extent_rect = self._reproject_extent_to_3857(extent_rect, layer.crs())
                ms.setDestinationCrs(out_crs)
            else:
                out_crs = layer.crs()
                ms.setDestinationCrs(out_crs)
            ms.setExtent(extent_rect)
            color = QColor(background)
            if not color.isValid():
                color = QColor(255, 255, 255)
            ms.setBackgroundColor(color)

            job = QgsMapRendererParallelJob(ms)
            job.start()
            self._wait_for_render(job)
            img = job.renderedImage()
            attr = basemap_spec.get("attribution") if basemap_spec else None
            self._save_map_image(img, output_png, ms, kwargs, attr)

            response = {
                "output_path": output_png,
                "width": int(width), "height": int(height), "dpi": int(dpi),
                "extent": [
                    extent_rect.xMinimum(), extent_rect.yMinimum(),
                    extent_rect.xMaximum(), extent_rect.yMaximum(),
                ],
                "crs": out_crs.authid() or "EPSG:4326",
                "n_layers": len(ordered_layers),
                "diagram_type": diagram_type,
                "value_fields": list(value_fields),
                "n_features": layer.featureCount(),
                "basemap_attribution": basemap_spec.get("attribution") if basemap_spec else None,
                "basemap_source": basemap_source,
            }
            return self._attach_style(
                response, fonts_missing,
                outline_color=outline_color, outline_width_mm=outline_width_mm,
                fill_opacity=fill_opacity, label_field=label_field,
                label_size_pt=label_size_pt, label_font=label_font,
                label_color=label_color, label_halo_mm=label_halo_mm,
                label_halo_color=label_halo_color,
            )
        finally:
            for tid in transient_ids:
                try:
                    project.removeMapLayer(tid)
                except Exception:
                    pass

    def render_link_density(
        self,
        density,
        drm_network_path,
        output_png,
        link_id_col="link_id",
        aggregation="count",
        value_col=None,
        n_classes=5,
        mode="quantile",
        palette="YlOrRd",
        extent=None,
        basemap_paths=None,
        basemap_spec=None,
        width=1600,
        height=1200,
        dpi=150,
        label_field=None,
        outline_color=None,
        outline_width_mm=None,
        fill_opacity=None,
        label_size_pt=None,
        label_font=None,
        label_color=None,
        label_halo_mm=None,
        label_halo_color=None,
        **kwargs,
    ):
        """Render a graduated link-density choropleth from a {link_id → density} dict.

        Loads the DRM GeoPackage line layer, joins the density dict as a transient
        attribute, applies a graduated renderer, renders with optional basemap layers,
        and saves a PNG. The layer is cleaned up (transient_ids) after rendering;
        the caller's project sees no surviving state changes.

        Algorithm:
            1. Load the DRM line layer from drm_network_path.
            2. Add a numeric attribute ``density_field``, populate from the dict via
               link_id_col join.
            3. Filter to features with a non-NULL density value.
            4. Apply graduated renderer using the chosen classification mode.
            5. Render with basemap layers below, DRM links above.
            6. Save PNG and clean up the transient attribute + layer.
        """
        method_cls = self._CLASSIFICATION_METHODS.get(mode)
        if method_cls is None:
            raise Exception(
                f"Unknown mode {mode!r}. Use one of: {list(self._CLASSIFICATION_METHODS)}."
            )
        ramp = self._resolve_color_ramp(palette)  # refuse a bad palette before the join
        self._check_palette_size(palette, ramp, int(n_classes), "classes", "ask for at most {k} classes")

        density_field = "n_points" if aggregation == "count" else f"sum_{value_col}"
        project = QgsProject.instance()
        transient_ids = []

        try:
            # 1. Load the DRM line layer
            drm_layer = QgsVectorLayer(drm_network_path, "_drm_network", "ogr")
            if not drm_layer.isValid():
                raise Exception(f"DRM_LOAD_FAILED: {drm_network_path}")
            project.addMapLayer(drm_layer)
            transient_ids.append(drm_layer.id())

            # 2. Add density attribute and populate via link_id_col join
            drm_layer.startEditing()
            drm_layer.dataProvider().addAttributes([QgsField(density_field, QVariant.Double)])
            drm_layer.updateFields()
            field_idx = drm_layer.fields().indexFromName(density_field)

            n_matched = 0
            fid_to_density = []
            for feat in drm_layer.getFeatures():
                link_id = str(feat[link_id_col])
                if link_id in density:
                    fid_to_density.append((feat.id(), density[link_id]))
                    n_matched += 1

            attr_map = {fid: {field_idx: val} for fid, val in fid_to_density}
            drm_layer.dataProvider().changeAttributeValues(attr_map)
            drm_layer.commitChanges()

            n_unmatched_link_ids = len(density) - n_matched

            # 3. Filter to features with density set (non-NULL)
            drm_layer.setSubsetString(f'"{density_field}" IS NOT NULL')
            n_links_rendered = drm_layer.featureCount()

            if n_links_rendered == 0:
                raise Exception(
                    f"render_link_density: 0 links matched after join on {link_id_col!r}. "
                    f"density dict has {len(density)} keys; layer had no matching {link_id_col!r} values."
                )

            # 4. Graduated renderer (palette resolved and checked before the join)
            symbol = QgsLineSymbol.createSimple({"line_width": "0.6"})
            renderer = QgsGraduatedSymbolRenderer(density_field)
            renderer.setSourceSymbol(symbol.clone())
            renderer.setSourceColorRamp(ramp)
            renderer.setClassificationMethod(method_cls())
            renderer.updateClasses(drm_layer, int(n_classes))
            self._paint_renderer(renderer, outline_color, outline_width_mm, fill_opacity)
            drm_layer.setRenderer(renderer)
            fonts_missing = []
            if label_field:
                halo_field = density_field if label_field in (True, "density", density_field) else label_field
                names = [f.name() for f in drm_layer.fields()]
                if halo_field not in names:
                    halo_field = density_field
                fonts_missing = self._apply_label_halo(
                    drm_layer, halo_field,
                    size=7.0 if label_size_pt is None else float(label_size_pt),
                    buffer_mm=1.0 if label_halo_mm is None else float(label_halo_mm),
                    along_line=True,
                    font_family=label_font, text_color=label_color, halo_color=label_halo_color,
                ) or []

            ranges = list(renderer.ranges())
            breaks: list[float] = []
            if ranges:
                breaks.append(float(ranges[0].lowerValue()))
                for r in ranges:
                    breaks.append(float(r.upperValue()))

            values_with_density = [v for v in density.values() if v is not None]
            min_density = min(values_with_density) if values_with_density else 0.0
            max_density = max(values_with_density) if values_with_density else 0.0

            # 5. Build basemap layers
            basemap_layers = self._load_underlay_layers(
                basemap_paths, project, transient_ids
            )

            tile_bm, basemap_source, basemap_spec = self._load_basemap_layer(
                basemap_spec, project, transient_ids
            )
            # basemaps below, DRM links on top
            ordered_layers = [drm_layer, *basemap_layers]
            if tile_bm is not None:
                ordered_layers.append(tile_bm)

            # Compute extent: explicit bbox or DRM layer extent with 5% padding
            if extent is not None:
                extent_rect = QgsRectangle(extent[0], extent[1], extent[2], extent[3])
            else:
                extent_rect = QgsRectangle(drm_layer.extent())
                dx = extent_rect.width() * 0.05
                dy = extent_rect.height() * 0.05
                extent_rect = QgsRectangle(
                    extent_rect.xMinimum() - dx, extent_rect.yMinimum() - dy,
                    extent_rect.xMaximum() + dx, extent_rect.yMaximum() + dy,
                )

            ms = QgsMapSettings()
            ms.setLayers(ordered_layers)
            ms.setOutputSize(QSize(int(width), int(height)))
            ms.setOutputDpi(int(dpi))
            if tile_bm is not None:
                out_crs = QgsCoordinateReferenceSystem("EPSG:3857")
                extent_rect = self._reproject_extent_to_3857(extent_rect, drm_layer.crs())
                ms.setDestinationCrs(out_crs)
            else:
                out_crs = drm_layer.crs()
                ms.setDestinationCrs(out_crs)
            ms.setExtent(extent_rect)
            ms.setBackgroundColor(QColor("white"))

            job = QgsMapRendererParallelJob(ms)
            job.start()
            self._wait_for_render(job)
            img = job.renderedImage()
            attr = basemap_spec.get("attribution") if basemap_spec else None
            self._save_map_image(img, output_png, ms, kwargs, attr)

            response = {
                "output_path": output_png,
                "width": int(width),
                "height": int(height),
                "dpi": int(dpi),
                "extent": [
                    extent_rect.xMinimum(), extent_rect.yMinimum(),
                    extent_rect.xMaximum(), extent_rect.yMaximum(),
                ],
                "crs": out_crs.authid() or "EPSG:4326",
                "n_layers": len(ordered_layers),
                "basemap_attribution": basemap_spec.get("attribution") if basemap_spec else None,
                "basemap_source": basemap_source,
                "n_links_with_traffic": len(density),
                "n_links_rendered": n_links_rendered,
                "n_unmatched_link_ids": n_unmatched_link_ids,
                "density_field": density_field,
                "breaks": breaks,
                "mode": mode,
                "min_density": float(min_density),
                "max_density": float(max_density),
            }
            return self._attach_style(
                response, fonts_missing, label_size_default=7.0,
                outline_color=outline_color, outline_width_mm=outline_width_mm,
                fill_opacity=fill_opacity,
                label_size_pt=label_size_pt, label_font=label_font,
                label_color=label_color, label_halo_mm=label_halo_mm,
                label_halo_color=label_halo_color,
            )
        finally:
            # Revert subset filter and remove temp attribute before unloading
            try:
                drm_layer.setSubsetString("")
                if drm_layer.isEditable():
                    drm_layer.rollBack()
                drm_layer.startEditing()
                drm_layer.dataProvider().deleteAttributes([field_idx])
                drm_layer.commitChanges()
            except Exception:
                pass
            for tid in transient_ids:
                try:
                    project.removeMapLayer(tid)
                except Exception:
                    pass

    # -----------------------------------------------------------------------
    # Phase 2 new handlers
    # -----------------------------------------------------------------------

    def _get_vector_layer(self, layer_id):
        """Helper: get a vector layer or raise."""
        project = QgsProject.instance()
        if layer_id not in project.mapLayers():
            raise Exception(f"Layer not found: {layer_id}")
        layer = project.mapLayer(layer_id)
        if layer.type() != LAYER_VECTOR:
            raise Exception(f"Not a vector layer: {layer_id}")
        return layer

    def add_features(self, layer_id, features, **kwargs):
        layer = self._get_vector_layer(layer_id)
        dp = layer.dataProvider()
        qgs_features = []
        for feat_data in features:
            f = QgsFeature(layer.fields())
            attrs = feat_data.get("attributes", {})
            for field_name, value in attrs.items():
                idx = layer.fields().indexOf(field_name)
                if idx >= 0:
                    f.setAttribute(idx, value)
            wkt = feat_data.get("geometry_wkt")
            if wkt:
                f.setGeometry(QgsGeometry.fromWkt(wkt))
            qgs_features.append(f)

        ok, added = dp.addFeatures(qgs_features)
        if not ok:
            raise Exception("Failed to add features")
        layer.updateExtents()
        return {"added": len(added)}

    def update_features(self, layer_id, updates, **kwargs):
        layer = self._get_vector_layer(layer_id)
        dp = layer.dataProvider()
        attr_map = {}
        for upd in updates:
            fid = upd["fid"]
            attrs = upd.get("attributes", {})
            field_map = {}
            for field_name, value in attrs.items():
                idx = layer.fields().indexOf(field_name)
                if idx >= 0:
                    field_map[idx] = value
            if field_map:
                attr_map[fid] = field_map

        if attr_map:
            ok = dp.changeAttributeValues(attr_map)
            if not ok:
                raise Exception("Failed to update features")
        return {"updated": len(attr_map)}

    def delete_features(self, layer_id, fids=None, expression=None, **kwargs):
        layer = self._get_vector_layer(layer_id)
        dp = layer.dataProvider()

        if fids is not None:
            target_fids = fids
        elif expression:
            request = QgsFeatureRequest().setFilterExpression(expression)
            request.setNoAttributes()
            target_fids = [f.id() for f in layer.getFeatures(request)]
        else:
            raise Exception("Either fids or expression must be provided")

        ok = dp.deleteFeatures(target_fids)
        if not ok:
            raise Exception("Failed to delete features")
        layer.updateExtents()
        return {"deleted": len(target_fids)}

    def set_layer_style(
        self,
        layer_id,
        style_type,
        field=None,
        classes=5,
        color_ramp="Spectral",
        mode="equal_interval",
        diverging=False,
        center=0.0,
        classes_subset=None,
        outline_color=None,
        outline_width_mm=None,
        fill_opacity=None,
        breaks=None,
        colors=None,
        **kwargs,
    ):
        """Apply categorical / graduated / single-symbol style to a vector layer.

        v0.5 augmentation: returns rich response shapes matching DESIGN.md §4 for
        both `categorized` (n_classes + per-class color + n_features) and
        `graduated` (breaks + mode). `mode` arg honors {quantile, equal_interval,
        natural_breaks, pretty} for graduated style.
        """
        layer = self._get_vector_layer(layer_id)
        explicit_breaks = breaks
        class_colors = colors

        if style_type == "single":
            symbol = QgsSymbol.defaultSymbol(layer.geometryType())
            renderer = QgsSingleSymbolRenderer(symbol)
            layer.setRenderer(renderer)
            response = {"ok": True, "n_classes": 1, "classes": []}

        elif style_type == "categorized":
            if not field:
                raise Exception("field is required for categorized style")
            idx = layer.fields().indexOf(field)
            if idx < 0:
                raise Exception(f"Field not found: {field}")

            unique_values = sorted(
                layer.uniqueValues(idx), key=lambda x: str(x) if x is not None else ""
            )
            # Count features per value in a single pass (cheap for typical N).
            counts: dict = {}
            for f in layer.getFeatures():
                v = f.attribute(field)
                counts[v] = counts.get(v, 0) + 1

            listed = unique_values
            if classes_subset is not None:
                listed = self._order_category_subset(unique_values, classes_subset)

            # No palette asked for (the MCP tool's default): pick one that fits.
            # ``class_colors`` pins one colour per classes entry; the grey catch-all stays grey.
            if class_colors is not None:
                if classes_subset is None or len(class_colors) != len(listed):
                    raise Exception(
                        "colors needs classes of the same length. "
                        "Next: pass classes= with one #RGB or #RRGGBB per value"
                    )
                paint = [QColor(c) for c in class_colors]
            else:
                palette = color_ramp or self._default_category_palette(len(listed))
                paint = self._category_colors(
                    palette, len(listed), "categories",
                    "pass classes=[...] with at most {k} values (the rest share one grey class)",
                )
            categories = []
            class_entries = []
            for value, color in zip(listed, paint):
                symbol = QgsSymbol.defaultSymbol(layer.geometryType())
                symbol.setColor(color)
                label = str(value) if value is not None else "NULL"
                categories.append(QgsRendererCategory(value, symbol, label))
                class_entries.append({
                    "value": label,
                    "color": color.name(),  # hex string
                    "n_features": int(counts.get(value, 0)),
                })

            # A category valued "" is QGIS's "all other values" class: it catches
            # every unlisted value and NULL (checked on 3.40). Skip it when the
            # subset already covers every feature, so the legend has no empty row.
            n_other = 0
            if classes_subset is not None:
                n_other = sum(counts.values()) - sum(int(counts.get(v, 0)) for v in listed)
            if n_other > 0:
                symbol = QgsSymbol.defaultSymbol(layer.geometryType())
                symbol.setColor(QColor(self._OTHER_CATEGORY_COLOR))
                categories.append(
                    QgsRendererCategory("", symbol, self._OTHER_CATEGORY_LABEL)
                )
                class_entries.append({
                    "value": self._OTHER_CATEGORY_LABEL,
                    "color": self._OTHER_CATEGORY_COLOR,
                    "n_features": int(n_other),
                })

            renderer = QgsCategorizedSymbolRenderer(field, categories)
            self._paint_renderer(renderer, outline_color, outline_width_mm, fill_opacity)
            layer.setRenderer(renderer)
            response = {
                "ok": True,
                "n_classes": len(class_entries),
                "classes": class_entries,
            }

        elif style_type == "graduated":
            if not field:
                raise Exception("field is required for graduated style")
            idx = layer.fields().indexOf(field)
            if idx < 0:
                raise Exception(f"Field not found: {field}")

            if explicit_breaks is None:
                method_cls = self._CLASSIFICATION_METHODS.get(mode)
                if method_cls is None:
                    raise Exception(
                        f"Unknown mode {mode!r}. Use one of: {list(self._CLASSIFICATION_METHODS)}."
                    )

            renderer, class_breaks, diverging_one_sided = self._build_graduated_renderer(
                layer, field, n_classes=classes, mode=mode,
                palette=color_ramp, diverging=diverging, center=center,
                breaks=explicit_breaks,
            )
            self._paint_renderer(renderer, outline_color, outline_width_mm, fill_opacity)
            layer.setRenderer(renderer)
            ranges = list(renderer.ranges())
            n_outside_breaks = None
            if explicit_breaks is not None:
                n_outside_breaks = self._refuse_if_breaks_miss_the_data(
                    layer, field, explicit_breaks
                )
                mode = "explicit"

            # Per-range feature counts via in-memory iteration (no QGIS API for this).
            class_entries = []
            for r in ranges:
                lo, hi = r.lowerValue(), r.upperValue()
                n_in = 0
                for f in layer.getFeatures():
                    val = f.attribute(field)
                    try:
                        v = float(val)
                    except (TypeError, ValueError):
                        continue
                    if lo <= v <= hi:
                        n_in += 1
                color = r.symbol().color().name() if r.symbol() else "#000000"
                class_entries.append({
                    "value": f"{lo}-{hi}",
                    "color": color,
                    "n_features": int(n_in),
                })

            response = {
                "ok": True,
                "n_classes": len(class_entries),
                "classes": class_entries,
                "breaks": class_breaks,
                "mode": mode,
                "diverging": diverging,
                "center": center,
                "diverging_one_sided": diverging_one_sided,
            }
            if n_outside_breaks is not None:
                response["n_outside_breaks"] = n_outside_breaks
        else:
            raise Exception(
                f"Unknown style_type: {style_type}. Use 'single', 'categorized', or 'graduated'"
            )

        applied = self._figure_style_applied(
            outline_color=outline_color, outline_width_mm=outline_width_mm,
            fill_opacity=fill_opacity,
            breaks=explicit_breaks if style_type == "graduated" else None,
            colors=class_colors if style_type == "categorized" else None,
        )
        if applied:
            response["style_applied"] = applied

        layer.triggerRepaint()
        try:
            if self.iface is not None and hasattr(self.iface, "layerTreeView"):
                self.iface.layerTreeView().refreshLayerSymbology(layer.id())
        except Exception:
            pass  # headless stub iface — no UI to refresh
        return response

    def select_features(self, layer_id, expression=None, fids=None, **kwargs):
        layer = self._get_vector_layer(layer_id)

        if fids is not None:
            layer.selectByIds(fids)
        elif expression:
            layer.selectByExpression(expression)
        else:
            raise Exception("Either fids or expression must be provided")

        return {"selected": layer.selectedFeatureCount()}

    def get_selection(self, layer_id, **kwargs):
        layer = self._get_vector_layer(layer_id)
        return {
            "fids": list(layer.selectedFeatureIds()),
            "count": layer.selectedFeatureCount(),
        }

    def clear_selection(self, layer_id, **kwargs):
        layer = self._get_vector_layer(layer_id)
        layer.removeSelection()
        return {"ok": True}

    def create_memory_layer(self, name, geometry_type, crs="EPSG:4326", fields=None, **kwargs):
        field_parts = []
        if fields:
            for f in fields:
                field_parts.append(f"field={f['name']}:{f['type']}")

        uri = f"{geometry_type}?crs={crs}"
        if field_parts:
            uri += "&" + "&".join(field_parts)

        layer = QgsVectorLayer(uri, name, "memory")
        if not layer.isValid():
            raise Exception(f"Failed to create memory layer: {uri}")

        QgsProject.instance().addMapLayer(layer)
        return {
            "id": layer.id(),
            "name": layer.name(),
            "type": self._get_layer_type(layer),
            "feature_count": 0,
        }

    def list_processing_algorithms(self, search=None, provider=None, **kwargs):
        registry = QgsApplication.processingRegistry()
        algorithms = []

        for alg in registry.algorithms():
            if provider and alg.provider().id() != provider:
                continue
            if search:
                search_lower = search.lower()
                if (
                    search_lower not in alg.id().lower()
                    and search_lower not in alg.displayName().lower()
                ):
                    continue
            algorithms.append(
                {
                    "id": alg.id(),
                    "name": alg.displayName(),
                    "provider": alg.provider().id(),
                }
            )

        return {"algorithms": algorithms, "count": len(algorithms)}

    def get_algorithm_help(self, algorithm_id, **kwargs):
        registry = QgsApplication.processingRegistry()
        alg = registry.algorithmById(algorithm_id)
        if not alg:
            raise Exception(f"Algorithm not found: {algorithm_id}")

        params = []
        for param in alg.parameterDefinitions():
            param_info = {
                "name": param.name(),
                "description": param.description(),
                "type": param.type(),
                "optional": bool(param.flags() & PROCESSING_OPTIONAL),
            }
            try:
                default = param.defaultValue()
                if default is not None:
                    param_info["default"] = str(default)
            except Exception:
                pass
            params.append(param_info)

        outputs = []
        for out in alg.outputDefinitions():
            outputs.append(
                {
                    "name": out.name(),
                    "description": out.description(),
                    "type": out.type(),
                }
            )

        return {
            "id": alg.id(),
            "name": alg.displayName(),
            "description": alg.shortDescription() or "",
            "provider": alg.provider().id(),
            "parameters": params,
            "outputs": outputs,
        }

    def find_layer(self, name_pattern, **kwargs):
        project = QgsProject.instance()
        matches = []
        pattern_lower = name_pattern.lower()
        for layer_id, layer in project.mapLayers().items():
            name_lower = layer.name().lower()
            if fnmatch.fnmatch(name_lower, pattern_lower) or pattern_lower in name_lower:
                matches.append(
                    {
                        "id": layer_id,
                        "name": layer.name(),
                        "type": self._get_layer_type(layer),
                    }
                )
        return {"layers": matches, "count": len(matches)}

    def list_layouts(self, **kwargs):
        manager = QgsProject.instance().layoutManager()
        layouts = []
        for layout in manager.layouts():
            atlas_on = False
            atlas_count = 0
            try:
                atlas = layout.atlas()
                atlas_on = bool(atlas.enabled())
                if atlas_on:
                    atlas_count = int(atlas.count())
            except Exception:
                pass
            layouts.append(
                {
                    "name": layout.name(),
                    "page_count": layout.pageCollection().pageCount(),
                    "atlas_enabled": atlas_on,
                    "atlas_count": atlas_count,
                }
            )
        return {"layouts": layouts, "count": len(layouts)}

    def compose_layout(
        self,
        layer_paths,
        output_path,
        title=None,
        extent=None,
        page="a4_landscape",
        legend=True,
        scale_bar=True,
        north_arrow=True,
        dpi=300,
        width_mm=None,
        height_mm=None,
        font_family=None,
        title_size_pt=None,
        legend_size_pt=None,
        legend_corner=None,
        **kwargs,
    ):
        """Build a print layout programmatically and export it. v2 workflow tool.

        Loads layer_paths transiently (bottom->top), lays out a single map panel
        with optional title, legend, scale bar and north arrow, exports to
        PNG/PDF/SVG (by output_path extension). The user's project keeps no state.
        """
        project = QgsProject.instance()
        transient_ids = []
        try:
            layers = []
            for p in layer_paths or []:
                lyr = self._new_vector_layer(p, os.path.basename(p))
                if not lyr.isValid():
                    lyr = QgsRasterLayer(p, os.path.basename(p))
                if not lyr.isValid():
                    QgsMessageLog.logMessage(
                        f"compose_layout: skipped invalid layer {p}", self.LOG_TAG, MSG_WARNING
                    )
                    continue
                project.addMapLayer(lyr)
                transient_ids.append(lyr.id())
                layers.append(lyr)
            if not layers:
                raise Exception("compose_layout: no valid layers in layer_paths")

            if extent is not None:
                rect = QgsRectangle(extent[0], extent[1], extent[2], extent[3])
            else:
                rect = QgsRectangle(layers[0].extent())
                for lyr in layers[1:]:
                    rect.combineExtentWith(lyr.extent())
                dx, dy = rect.width() * 0.05, rect.height() * 0.05
                rect = QgsRectangle(
                    rect.xMinimum() - dx, rect.yMinimum() - dy,
                    rect.xMaximum() + dx, rect.yMaximum() + dy,
                )

            pages = {
                "a4_landscape": (297, 210), "a4_portrait": (210, 297),
                "a3_landscape": (420, 297), "square": (250, 250),
            }
            if width_mm is not None and height_mm is not None:
                pw, ph = float(width_mm), float(height_mm)
            elif width_mm is not None or height_mm is not None:
                raise Exception(
                    "compose_layout: width_mm and height_mm are set together. "
                    "Next: pass both, or omit both to keep the page preset"
                )
            else:
                pw, ph = pages.get(page, (297, 210))
            mm = LAYOUT_MM
            missing = []
            family_ok = False
            if font_family:
                if is_offscreen():
                    register_system_fonts()
                if font_family not in font_families():
                    missing = [font_family]
                else:
                    family_ok = True

            layout = QgsPrintLayout(project)
            layout.initializeDefaults()
            layout.pageCollection().page(0).setPageSize(QgsLayoutSize(pw, ph, mm))

            margin = 8.0
            if title and title_size_pt is not None:
                title_h = float(title_size_pt) * self._PT_MM * 1.8
            else:
                title_h = 12.0 if title else 0.0
            map_w = pw - 2 * margin
            map_h = ph - 2 * margin - title_h

            m = QgsLayoutItemMap(layout)
            layout.addLayoutItem(m)
            m.attemptMove(QgsLayoutPoint(margin, margin + title_h, mm))
            m.attemptResize(QgsLayoutSize(map_w, map_h, mm))
            m.setLayers(list(reversed(layers)))  # paths are bottom->top; setLayers wants top first
            m.setCrs(layers[0].crs())
            m.setExtent(rect)
            items = ["map"]

            if title:
                lbl = QgsLayoutItemLabel(layout)
                lbl.setText(str(title))
                try:
                    from qgis.core import QgsTextFormat
                    from qgis.PyQt.QtGui import QFont

                    tf = QgsTextFormat()
                    fnt = QFont()
                    fnt.setBold(True)
                    if family_ok:
                        fnt.setFamily(font_family)
                    tf.setFont(fnt)
                    tf.setSize(float(title_size_pt) if title_size_pt is not None else 18)
                    lbl.setTextFormat(tf)
                except Exception:
                    font = lbl.font()
                    font.setPointSize(int(title_size_pt) if title_size_pt is not None else 18)
                    font.setBold(True)
                    if family_ok:
                        font.setFamily(font_family)
                    lbl.setFont(font)
                layout.addLayoutItem(lbl)
                lbl.attemptMove(QgsLayoutPoint(margin, 3.0, mm))
                lbl.attemptResize(QgsLayoutSize(map_w, title_h, mm))
                items.append("title")

            if legend:
                leg = QgsLayoutItemLegend(layout)
                leg.setLinkedMap(m)
                if font_family or legend_size_pt is not None:
                    for component in LEGEND_TEXT_STYLES:
                        legend_font = leg.styleFont(component)
                        if family_ok:
                            legend_font.setFamily(font_family)
                        if legend_size_pt is not None:
                            legend_font.setPointSizeF(float(legend_size_pt))
                        leg.setStyleFont(component, legend_font)
                layout.addLayoutItem(leg)
                if legend_corner:
                    anchor, x, y = {
                        "top_left": (REF_UPPER_LEFT, margin, margin + title_h + 4),
                        "top_right": (REF_UPPER_RIGHT, pw - margin, margin + title_h + 4),
                        "bottom_left": (REF_LOWER_LEFT, margin, ph - margin),
                        "bottom_right": (REF_LOWER_RIGHT, pw - margin, ph - margin),
                    }[legend_corner]
                    leg.setReferencePoint(anchor)
                    leg.attemptMove(QgsLayoutPoint(x, y, mm))
                else:
                    # v1.23 placement: inset from the top-right, not anchored on the corner.
                    leg.attemptMove(QgsLayoutPoint(pw - margin - 46, margin + title_h + 4, mm))
                items.append("legend")

            if scale_bar:
                sb = QgsLayoutItemScaleBar(layout)
                sb.setLinkedMap(m)
                try:
                    sb.applyDefaultSize()
                except Exception:
                    pass
                if family_ok:
                    bar_font = sb.font()
                    bar_font.setFamily(font_family)
                    sb.setFont(bar_font)
                layout.addLayoutItem(sb)
                sb.attemptMove(QgsLayoutPoint(margin + 2, ph - margin - 14, mm))
                items.append("scalebar")

            if north_arrow:
                svg_path = None
                for base in QgsApplication.svgPaths():
                    cand = os.path.join(base, "arrows", "NorthArrow_02.svg")
                    if os.path.exists(cand):
                        svg_path = cand
                        break
                if svg_path:
                    pic = QgsLayoutItemPicture(layout)
                    pic.setPicturePath(svg_path)
                    layout.addLayoutItem(pic)
                    pic.attemptMove(QgsLayoutPoint(pw - margin - 16, margin + title_h + 4, mm))
                    pic.attemptResize(QgsLayoutSize(12, 12, mm))
                    items.append("north_arrow")

            exporter = QgsLayoutExporter(layout)
            fmt = output_path.rsplit(".", 1)[-1].lower() if "." in output_path else "png"
            if fmt == "pdf":
                settings = QgsLayoutExporter.PdfExportSettings()
                settings.dpi = int(dpi)
                res = exporter.exportToPdf(output_path, settings)
            elif fmt == "svg":
                settings = QgsLayoutExporter.SvgExportSettings()
                settings.dpi = int(dpi)
                res = exporter.exportToSvg(output_path, settings)
            else:
                settings = QgsLayoutExporter.ImageExportSettings()
                settings.dpi = int(dpi)
                res = exporter.exportToImage(output_path, settings)
            if res != LAYOUT_SUCCESS:
                raise Exception(f"compose_layout export failed with code {res}")

            body = {
                "output_path": output_path,
                "format": fmt,
                "n_layers": len(layers),
                "items": items,
                "page_size_mm": [float(pw), float(ph)],
            }
            applied = {}
            if width_mm is not None and height_mm is not None:
                applied["width_mm"] = float(width_mm)
                applied["height_mm"] = float(height_mm)
            if font_family:
                applied["font_family"] = font_family
            if title_size_pt is not None:
                applied["title_size_pt"] = float(title_size_pt)
            if legend_size_pt is not None:
                applied["legend_size_pt"] = float(legend_size_pt)
            if legend_corner:
                applied["legend_corner"] = legend_corner
            if applied:
                body["layout_applied"] = applied
                body["fonts_missing"] = missing
            return body
        finally:
            for tid in transient_ids:
                try:
                    project.removeMapLayer(tid)
                except Exception:
                    pass

    _PANEL_NODATA = "#e0e0e0"
    _PANEL_MIN_MM = 10.0  # smallest panel side worth drawing; below it the layout overlaps
    _BORDERLESS_MIN_MM = 0.1  # self-coloured stroke under outline_color="transparent": hides fill seams
    _PT_MM = 0.3528  # one typographic point in millimetres

    def _panel_layer(self, zones, features, keys, values, ramp, scale, join_field,
                     unmatched, outline_width_mm, outline_color, index):
        """A memory copy of the zones, each coloured for one panel (a `_color` field)."""
        uri = (f"Polygon?crs={zones.crs().authid() or 'EPSG:4326'}"
               f"&field={join_field}:string&field=_value:double&field=_color:string")
        mem = QgsVectorLayer(uri, f"_panel_{index}", "memory")
        mem.setCrs(zones.crs())  # a CRS with no authid (custom .prj) would otherwise read as EPSG:4326
        vmin, vmax = float(scale["vmin"]), float(scale["vmax"])
        new = []
        for feature, key in zip(features, keys):
            value = values.get(key)
            if value is None and unmatched == "hide":
                continue
            if value is None:
                color = self._PANEL_NODATA
            else:
                t = 0.0 if vmax == vmin else min(1.0, max(0.0, (float(value) - vmin) / (vmax - vmin)))
                color = ramp.color(t).name()
            f = QgsFeature(mem.fields())
            f.setGeometry(QgsGeometry(feature.geometry()))
            f.setAttributes([key, value, color])
            new.append(f)
        mem.dataProvider().addFeatures(new)
        mem.updateExtents()
        borderless = str(outline_color).strip().lower() in ("transparent", "none")
        # 0.1 mm is the narrowest self-coloured stroke that left no visible seam on
        # projected 500 m cells at 300 dpi (probe 2026-12-06: worst channel error 3 of 255).
        width = max(float(outline_width_mm), self._BORDERLESS_MIN_MM) if borderless else outline_width_mm
        symbol = QgsFillSymbol.createSimple({
            "color": "#000000", "outline_color": "#000000" if borderless else outline_color,
            "outline_width": str(width), "outline_width_unit": "MM",
        })
        layer = symbol.symbolLayer(0)
        layer.setDataDefinedProperty(PROP_FILL_COLOR, QgsProperty.fromField("_color"))
        if borderless:
            # A stroke in each cell's own colour covers the antialiasing seam two
            # unstroked neighbours leave on their shared edge (TASK-26).
            layer.setDataDefinedProperty(PROP_STROKE_COLOR, QgsProperty.fromField("_color"))
        mem.setRenderer(QgsSingleSymbolRenderer(symbol))
        return mem

    def _panel_label(self, layout, text, family, size_pt, box, rotate=False, halign="center"):
        """A text item in ``box`` (x, y, w, h mm); ``rotate`` turns it to read bottom to top."""
        from qgis.core import QgsTextFormat
        from qgis.PyQt.QtCore import Qt

        mm = LAYOUT_MM
        lbl = QgsLayoutItemLabel(layout)
        lbl.setText(str(text))
        fmt = QgsTextFormat()
        font = fmt.font()
        if family:
            font.setFamily(family)
        fmt.setFont(font)
        fmt.setSize(float(size_pt))
        lbl.setTextFormat(fmt)
        lbl.setHAlign({"center": Qt.AlignmentFlag.AlignHCenter, "left": Qt.AlignmentFlag.AlignLeft,
                       "right": Qt.AlignmentFlag.AlignRight}[halign])
        lbl.setVAlign(Qt.AlignmentFlag.AlignVCenter)
        layout.addLayoutItem(lbl)
        x, y, w, h = box
        if rotate:  # lay it out sideways, then turn it about its centre
            cx, cy = x + w / 2.0, y + h / 2.0
            lbl.attemptResize(QgsLayoutSize(h, w, mm))
            lbl.attemptMove(QgsLayoutPoint(cx - h / 2.0, cy - w / 2.0, mm))
            lbl.setItemRotation(-90, True)
        else:
            lbl.attemptResize(QgsLayoutSize(w, h, mm))
            lbl.attemptMove(QgsLayoutPoint(x, y, mm))
        return lbl

    def _panel_colorbar(self, layout, ramp, box, vertical):
        """A rectangle filled with ``ramp``: bottom to top when vertical, else left to right."""
        from qgis.core import QgsGradientFillSymbolLayer, QgsLayoutItemShape
        from qgis.PyQt.QtCore import QPointF

        mm = LAYOUT_MM
        gradient = QgsGradientFillSymbolLayer()
        gradient.setGradientColorType(GRADIENT_FROM_RAMP)
        gradient.setColorRamp(ramp.clone())
        if vertical:
            gradient.setReferencePoint1(QPointF(0.5, 1.0))
            gradient.setReferencePoint2(QPointF(0.5, 0.0))
        else:
            gradient.setReferencePoint1(QPointF(0.0, 0.5))
            gradient.setReferencePoint2(QPointF(1.0, 0.5))
        symbol = QgsFillSymbol([gradient])
        border = QgsFillSymbol.createSimple({"style": "no", "outline_color": "#666666", "outline_width": "0.1"})
        symbol.appendSymbolLayer(border.symbolLayer(0).clone())
        shape = QgsLayoutItemShape(layout)
        shape.setShapeType(SHAPE_RECTANGLE)
        shape.setSymbol(symbol)
        layout.addLayoutItem(shape)
        shape.attemptResize(QgsLayoutSize(box[2], box[3], mm))
        shape.attemptMove(QgsLayoutPoint(box[0], box[1], mm))
        return shape

    def _open_keyed_layer(self, path, field):
        """The vector layer at ``path``, checked to be valid and to carry ``field``."""
        layer = QgsVectorLayer(path, "_keyed_zones", "ogr")
        if not layer.isValid():
            raise Exception(f"Layer not found or invalid: {path}. Next: check zones_path")
        names = [f.name() for f in layer.fields()]
        if field not in names:
            raise Exception(f"Field {field!r} not found on zones; available: {names}. "
                            "Next: pass join_field as one of those")
        return layer

    def _join_keys(self, features, field):
        """Each feature's ``field`` as join text; NULL (None or a NULL QVariant) reads as "".

        ``compose_panels`` joins on these and ``get_field_values`` reports them, so
        the scales the server builds and the zones the plugin draws use one key set.
        """
        keys = []
        for f in features:
            value = f.attribute(field)
            keys.append("" if self._is_null(value) else str(value))
        return keys

    def get_field_values(self, path, field, **kwargs):
        """The distinct join keys of ``field`` on the layer at ``path``, sorted (TASK-24).

        ``qgis_compose_panels`` drops CSV keys outside this set before it scales.
        """
        layer = self._open_keyed_layer(path, field)
        return {"values": sorted(set(self._join_keys(layer.getFeatures(), field)))}

    def compose_panels(
        self,
        zones_path,
        join_field,
        rows,
        cols,
        panels,
        groups,
        output_path,
        column_titles=None,
        row_labels=None,
        unmatched="hide",
        colorbar=True,
        colorbar_position="right",
        extent=None,
        extents=None,
        width_mm=160.0,
        height_mm=140.0,
        font_family=None,
        title_size_pt=9.0,
        label_size_pt=9.0,
        tick_size_pt=7.0,
        outline_width_mm=0.05,
        outline_color="#cccccc",
        dpi=300,
        boundary_paths=None,
        boundary_width_mm=0.25,
        boundary_color="#333333",
        map_crs=None,
        **kwargs,
    ):
        """A print layout of rows x cols map panels on linked colour scales (TASK-22).

        Panels are row-major; ``panels[i] = {"values": {key: value}, "group": g}``.
        Every scale is decided by the caller (``groups[g]``: palette, vmin, vmax,
        ticks, label); this handler colours, lays out and exports.
        ``boundary_paths`` are drawn as outlines over every panel (TASK-26) and
        echoed as ``n_boundaries``, so a server can tell this plugin knows them.
        ``map_crs`` draws every panel in that CRS; ``extent`` and ``extents`` stay
        in the zones' CRS and are transformed as boxes. It is echoed as ``map_crs``.
        """
        project = QgsProject.instance()
        transient_ids = []
        try:
            zones = self._open_keyed_layer(zones_path, join_field)
            if zones.geometryType() != GEOM_POLYGON:
                raise Exception("compose_panels needs polygon zones. Next: pass a polygon layer as zones_path")
            features = list(zones.getFeatures())
            keys = self._join_keys(features, join_field)
            valued = set()
            for panel in panels:
                valued.update(panel["values"].keys())
            n_matched = sum(1 for k in keys if k in valued)
            if n_matched == 0:
                raise Exception(
                    f"JOIN_NO_MATCH on {join_field}: 0 matches. Sample CSV keys: {sorted(valued)[:5]}; "
                    f"sample layer keys: {keys[:5]}. Next: make the CSV's {join_field} values match the "
                    "layer's (as text: 13101 is not 13101.0)"
                )
            if is_offscreen():
                # Before any label: headless Qt starts with one bundled font, no CJK glyphs.
                register_system_fonts()
            missing = [font_family] if font_family and font_family not in font_families() else []
            ramps = [self._resolve_color_ramp(g["palette"]) for g in groups]
            layers = []
            for i, panel in enumerate(panels):
                g = int(panel["group"])
                layer = self._panel_layer(zones, features, keys, panel["values"], ramps[g], groups[g],
                                          join_field, unmatched, outline_width_mm, outline_color, i)
                project.addMapLayer(layer, False)
                transient_ids.append(layer.id())
                layers.append(layer)
            boundaries = self._boundary_layers(boundary_paths, boundary_width_mm, boundary_color)
            for boundary in boundaries:
                project.addMapLayer(boundary, False)
                transient_ids.append(boundary.id())

            target_crs = self._panel_map_crs(map_crs) if map_crs else zones.crs()
            to_map = QgsCoordinateTransform(zones.crs(), target_crs, project) if map_crs else None

            def framed(box):
                return to_map.transformBoundingBox(box) if to_map is not None else box

            panel_rects = None
            if extents is not None:
                if len(extents) != len(layers):
                    raise Exception(
                        f"compose_panels: extents has {len(extents)} boxes for {len(layers)} panels. "
                        "Next: pass one [xmin, ymin, xmax, ymax] per panel"
                    )
                panel_rects = [
                    framed(QgsRectangle(float(box[0]), float(box[1]), float(box[2]), float(box[3])))
                    for box in extents
                ]
                rect = panel_rects[0]
            elif extent is not None:
                rect = framed(QgsRectangle(extent[0], extent[1], extent[2], extent[3]))
            else:
                # The zones drawn in any panel (hidden ones leave the frame), plus 2%.
                rect = None
                for layer in layers:
                    if layer.featureCount() > 0:
                        if rect is None:
                            rect = QgsRectangle(layer.extent())
                        else:
                            rect.combineExtentWith(layer.extent())
                if rect is None:
                    rect = QgsRectangle(zones.extent())
                rect = framed(rect)  # pad 2% in the map CRS, after the transform
                dx, dy = rect.width() * 0.02, rect.height() * 0.02
                rect = QgsRectangle(rect.xMinimum() - dx, rect.yMinimum() - dy,
                                    rect.xMaximum() + dx, rect.yMaximum() + dy)

            mm = LAYOUT_MM
            layout = QgsPrintLayout(project)
            layout.initializeDefaults()
            layout.pageCollection().page(0).setPageSize(QgsLayoutSize(float(width_mm), float(height_mm), mm))

            margin, gap = 2.0, 2.0
            title_h = float(title_size_pt) * self._PT_MM * 1.8 if column_titles else 0.0
            lines = max((str(t).count("\n") + 1 for t in (row_labels or [])), default=0)
            label_w = float(label_size_pt) * self._PT_MM * 1.5 * lines + 1.0 if row_labels else 0.0
            tick_chars = max((len(str(t[1])) for g in groups for t in g["ticks"]), default=1)
            tick_w = float(tick_size_pt) * self._PT_MM * 0.62 * tick_chars + 1.5
            tick_h = float(tick_size_pt) * self._PT_MM * 1.6
            labelled = any(g.get("label") for g in groups)
            right = 3.5 + 1.0 + tick_w if colorbar and colorbar_position == "right" else 0.0
            bottom = (3.5 + 1.0 + tick_h * (2 if labelled else 1)
                      if colorbar and colorbar_position == "bottom" else 0.0)
            grid_x0, grid_y0 = margin + label_w, margin + title_h
            cell_w = (float(width_mm) - grid_x0 - margin - right - gap * cols) / cols
            cell_h = (float(height_mm) - grid_y0 - margin - bottom - gap * rows) / rows
            if min(cell_w, cell_h) < self._PANEL_MIN_MM:
                raise Exception(
                    f"PAGE_TOO_SMALL: {rows} x {cols} panels get {cell_w:.1f} x {cell_h:.1f} mm on a "
                    f"{float(width_mm):g} x {float(height_mm):g} mm page after titles, labels and colour bars "
                    f"(at least {self._PANEL_MIN_MM:g} mm needed). Next: raise width_mm or height_mm, use "
                    "fewer rows or cols, or smaller font sizes"
                )

            items, boxes = [], []
            for i, layer in enumerate(layers):
                r, c = divmod(i, cols)
                box = [grid_x0 + c * (cell_w + gap), grid_y0 + r * (cell_h + gap), cell_w, cell_h]
                m = QgsLayoutItemMap(layout)
                layout.addLayoutItem(m)
                m.attemptMove(QgsLayoutPoint(box[0], box[1], mm))
                m.attemptResize(QgsLayoutSize(box[2], box[3], mm))
                m.setLayers([*boundaries, layer])  # top first: outlines over the coloured zones
                m.setKeepLayerSet(True)
                m.setCrs(target_crs)
                m.zoomToExtent(panel_rects[i] if panel_rects is not None else rect)
                items.append(f"panel:{i}")
                boxes.append([round(v, 3) for v in box])

            for c, text in enumerate(column_titles or []):
                self._panel_label(layout, text, font_family, title_size_pt,
                                  (grid_x0 + c * (cell_w + gap), margin, cell_w, title_h))
                items.append(f"title:{c}")
            for r, text in enumerate(row_labels or []):
                self._panel_label(layout, text, font_family, label_size_pt,
                                  (margin, grid_y0 + r * (cell_h + gap), label_w, cell_h), rotate=True)
                items.append(f"row_label:{r}")

            bar_boxes = []
            if colorbar:
                for g, group in enumerate(groups):
                    members = [i for i, p in enumerate(panels) if int(p["group"]) == g]
                    member_boxes = [boxes[i] for i in members]
                    # Inset so the end tick labels (and the bar label) never meet a neighbouring bar.
                    if colorbar_position == "bottom":
                        x0 = min(b[0] for b in member_boxes) + tick_w / 2.0
                        x1 = max(b[0] + b[2] for b in member_boxes) - tick_w / 2.0
                        y = max(b[1] + b[3] for b in member_boxes) + gap / 2.0
                        bar = [x0, y, x1 - x0, 3.5]
                    else:
                        top = tick_h / 2.0 + (tick_h + 0.5 if group.get("label") else 0.0)
                        y0 = min(b[1] for b in member_boxes) + top
                        y1 = max(b[1] + b[3] for b in member_boxes) - tick_h / 2.0
                        x = max(b[0] + b[2] for b in member_boxes) + gap / 2.0
                        bar = [x, y0, 3.5, y1 - y0]
                    self._panel_colorbar(layout, ramps[g], bar, colorbar_position != "bottom")
                    items.append(f"colorbar:{g}")
                    bar_boxes.append([round(v, 3) for v in bar])
                    for position, text in group["ticks"]:
                        if colorbar_position == "bottom":
                            tx = bar[0] + float(position) * bar[2]
                            tbox = (tx - tick_w / 2.0, bar[1] + bar[3] + 0.5, tick_w, tick_h)
                            self._panel_label(layout, text, font_family, tick_size_pt, tbox)
                        else:
                            ty = bar[1] + bar[3] - float(position) * bar[3]
                            tbox = (bar[0] + bar[2] + 1.0, ty - tick_h / 2.0, tick_w, tick_h)
                            self._panel_label(layout, text, font_family, tick_size_pt, tbox, halign="left")
                        items.append(f"tick:{g}")
                    if group.get("label"):
                        if colorbar_position == "bottom":
                            lbox = (bar[0], bar[1] + bar[3] + tick_h, bar[2], tick_h)
                            self._panel_label(layout, group["label"], font_family, tick_size_pt, lbox)
                        else:
                            lbox = (bar[0], bar[1] - tick_h - 0.5, bar[2] + 1.0 + tick_w, tick_h)
                            self._panel_label(layout, group["label"], font_family, tick_size_pt, lbox, halign="left")
                        items.append(f"cblabel:{g}")

            out = os.path.abspath(output_path)
            parent = os.path.dirname(out)
            if parent and not os.path.isdir(parent):
                os.makedirs(parent, exist_ok=True)
            fmt = out.rsplit(".", 1)[-1].lower() if "." in out else "png"
            exporter = QgsLayoutExporter(layout)
            if fmt == "pdf":
                settings = QgsLayoutExporter.PdfExportSettings()
                result = exporter.exportToPdf(out, settings)
            elif fmt == "svg":
                settings = QgsLayoutExporter.SvgExportSettings()
                result = exporter.exportToSvg(out, settings)
            else:
                settings = QgsLayoutExporter.ImageExportSettings()
                settings.dpi = int(dpi)
                result = exporter.exportToImage(out, settings)
            if result != LAYOUT_SUCCESS:
                raise Exception(f"compose_panels export failed with code {result}. "
                                "Next: check the folder is writable and the file is not open elsewhere")
            body = {
                "output_path": out,
                "format": fmt,
                "n_panels": len(layers),
                "n_layers": len(layers),
                "items": items,
                "page_size_mm": [float(width_mm), float(height_mm)],
                "fonts_missing": missing,
                "n_matched": n_matched,
                "n_unmatched": len(keys) - n_matched,
                "panel_boxes_mm": boxes,
                "colorbar_boxes_mm": bar_boxes,
            }
            if extents is not None:
                body["extents_applied"] = True
            if boundary_paths is not None:
                body["n_boundaries"] = len(boundaries)
            if map_crs:
                body["map_crs"] = target_crs.authid() or target_crs.toWkt()
            return body
        finally:
            for tid in transient_ids:
                try:
                    project.removeMapLayer(tid)
                except Exception:
                    pass

    def _panel_map_crs(self, text):
        """The CRS ``map_crs`` names (TASK-26), or a MAP_CRS error with a hint.

        Only ``EPSG:n`` / ``ESRI:n`` are read: a PROJ string, WKT or path could
        make PROJ read a grid file or fetch a URL. The server checks this first.
        """
        import re

        code = str(text).strip()
        if re.fullmatch(r"(?i)(EPSG|ESRI):\d{1,7}", code) is None:
            raise Exception(f"MAP_CRS: {code[:60]!r} is not an authority code. "
                            "Next: pass an EPSG code such as EPSG:6677")
        crs = QgsCoordinateReferenceSystem(code.upper())
        if not crs.isValid():
            raise Exception(f"MAP_CRS: {code} is not a valid CRS. Next: pass an EPSG code such as EPSG:6677")
        return crs

    def _boundary_layers(self, boundary_paths, width_mm, color):
        """Outline-only layers for every panel (TASK-26). They never set the frame.

        Polygons draw their rings with no fill; lines draw as lines. A point
        layer is refused: boundaries are lines or polygons.
        """
        layers = []
        for index, path in enumerate(boundary_paths or []):
            layer = QgsVectorLayer(path, f"_boundary_{index}", "ogr")
            if not layer.isValid():
                raise Exception(f"BOUNDARY_UNREADABLE: {path}")
            kind = layer.geometryType()
            if kind == GEOM_POLYGON:
                symbol = QgsFillSymbol.createSimple({
                    "style": "no", "outline_color": color, "outline_width": str(width_mm),
                    "outline_width_unit": "MM",
                })
            elif kind == GEOM_LINE:
                symbol = QgsLineSymbol.createSimple({
                    "line_color": color, "line_width": str(width_mm), "line_width_unit": "MM",
                })
            else:
                raise Exception(
                    f"BOUNDARY_LAYER: {path} is a point layer; boundaries are lines or polygons. "
                    "Next: pass a line or polygon file in boundary_paths"
                )
            layer.setRenderer(QgsSingleSymbolRenderer(symbol))
            layers.append(layer)
        return layers

    def export_layout(
        self,
        layout_name,
        format="pdf",
        dpi=300,
        qgz_path=None,
        output_path=None,
        path=None,
        **kwargs,
    ):
        """Export a print-composer layout. v0.5 signature accepts qgz_path + output_path;
        legacy upstream signature used positional ``path``. We support both for
        backward compatibility with existing callers.
        """
        if qgz_path:
            self._open_project(qgz_path)

        out = output_path or path
        if not out:
            raise Exception("export_layout: output_path required")

        manager = QgsProject.instance().layoutManager()
        layout = manager.layoutByName(layout_name)
        if not layout:
            available = [lo.name() for lo in manager.layouts()]
            raise Exception(
                f"LAYOUT_NOT_FOUND: {layout_name!r}. Available: {available}"
            )

        exporter = QgsLayoutExporter(layout)
        fmt = format.lower()

        if fmt == "pdf":
            settings = QgsLayoutExporter.PdfExportSettings()
            settings.dpi = dpi
            result = exporter.exportToPdf(out, settings)
        elif fmt in ("png", "jpg", "jpeg", "tif", "tiff", "bmp"):
            settings = QgsLayoutExporter.ImageExportSettings()
            settings.dpi = dpi
            result = exporter.exportToImage(out, settings)
        elif fmt == "svg":
            settings = QgsLayoutExporter.SvgExportSettings()
            settings.dpi = dpi
            result = exporter.exportToSvg(out, settings)
        else:
            raise Exception(f"Unsupported format: {format}")

        if result != LAYOUT_SUCCESS:
            raise Exception(f"Export failed with code: {result}")

        n_pages = 1
        try:
            n_pages = layout.pageCollection().pageCount()
        except Exception:
            pass

        return {
            "ok": True,
            "path": out,
            "output_path": out,
            "format": fmt,
            "n_pages": int(n_pages),
            "layout_name": layout_name,
            "unavailable_layers": self._unavailable_layers(),
        }

    @staticmethod
    def _layout_export_status(result):
        """Split a QgsLayoutExporter result into (code, error text).

        The static iterator overloads (``exportToPdf(atlas, ...)``) return
        ``(ExportResult, error)``; the instance methods return the bare code.
        """
        if isinstance(result, tuple):
            return result[0], (result[1] if len(result) > 1 else "")
        return result, ""

    def export_atlas(
        self,
        layout_name,
        output_dir,
        format="png",
        dpi=300,
        qgz_path=None,
        **kwargs,
    ):
        """Export every atlas page from a print layout.

        PNG/JPG: one image per coverage feature. PDF: one multi-page file
        ``atlas.pdf`` in output_dir. Raises ATLAS_DISABLED when the layout
        has no coverage layer (use export_layout / batch_render instead).
        """
        if qgz_path:
            self._open_project(qgz_path)

        if not output_dir:
            raise Exception("export_atlas: output_dir required")
        if not os.path.isdir(output_dir):
            os.makedirs(output_dir)

        manager = QgsProject.instance().layoutManager()
        layout = manager.layoutByName(layout_name)
        if not layout:
            available = [lo.name() for lo in manager.layouts()]
            raise Exception(
                "LAYOUT_NOT_FOUND: %r. Available: %s" % (layout_name, available)
            )

        atlas = layout.atlas()
        if atlas is None or not atlas.enabled():
            raise Exception(
                "ATLAS_DISABLED: layout %r has no atlas coverage layer. "
                "Next: qgis_export_layout for a single page, or qgis_batch_render."
                % layout_name
            )

        fmt = (format or "png").lower()
        if fmt in ("jpg", "jpeg"):
            fmt = "jpg"
        exporter = QgsLayoutExporter(layout)
        files = []

        if fmt == "pdf":
            out = os.path.join(output_dir, "atlas.pdf")
            settings = QgsLayoutExporter.PdfExportSettings()
            settings.dpi = dpi
            # No fallback to the instance exportToPdf: it writes only the current
            # layout page, which would pass off one page as the whole atlas.
            code, error = self._layout_export_status(
                QgsLayoutExporter.exportToPdf(atlas, out, settings)
            )
            if code not in (LAYOUT_SUCCESS, 0):
                raise Exception("Atlas PDF export failed with code %s: %s" % (code, error))
            files.append(out)
            n_pages = atlas.count()
        else:
            # One page at a time rather than the static exportToImage(atlas, ...):
            # we name each file, so the result lists exactly what this run wrote,
            # including files that overwrote a previous run's.
            settings = QgsLayoutExporter.ImageExportSettings()
            settings.dpi = dpi
            if not atlas.beginRender():
                raise Exception("Atlas beginRender failed for layout %r" % layout_name)
            # Compared lower-cased: "Chiyoda" and "chiyoda" are one file on NTFS
            # and on default (case-insensitive) APFS.
            taken = set()
            try:
                more = atlas.first()
                while more:
                    stem = atlas.currentFilename() or ("page_%04d" % len(files))
                    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in stem)
                    path = os.path.join(output_dir, "%s.%s" % (safe, fmt))
                    if path.lower() in taken:  # filename expression not unique per feature
                        path = os.path.join(output_dir, "%s_%04d.%s" % (safe, len(files), fmt))
                    taken.add(path.lower())
                    code, error = self._layout_export_status(exporter.exportToImage(path, settings))
                    if code not in (LAYOUT_SUCCESS, 0):
                        raise Exception(
                            "Atlas page %s export failed with code %s: %s"
                            % (len(files), code, error)
                        )
                    files.append(path)
                    more = atlas.next()
            finally:
                atlas.endRender()

        return {
            "ok": True,
            "output_dir": output_dir,
            "output_path": files[0] if files else output_dir,
            "format": fmt,
            "n_pages": n_pages if fmt == "pdf" else len(files),
            "layout_name": layout_name,
            "unavailable_layers": self._unavailable_layers(),
            "files": files,
            "atlas_enabled": True,
        }

    def _memory_copy(self, layer, name, dest_crs=None):
        """Copy a vector layer into memory, optionally reprojecting geometries."""
        crs = dest_crs if dest_crs is not None else layer.crs()
        wkb = QgsWkbTypes.displayString(layer.wkbType()) or "Point"
        mem = QgsVectorLayer("%s?crs=%s" % (wkb, crs.authid() or "EPSG:4326"), name, "memory")
        dp = mem.dataProvider()
        dp.addAttributes(layer.fields().toList())
        mem.updateFields()
        xform = None
        if dest_crs is not None and dest_crs != layer.crs():
            xform = QgsCoordinateTransform(layer.crs(), dest_crs, QgsProject.instance())
        feats = []
        for feat in layer.getFeatures():
            nf = QgsFeature(mem.fields())
            nf.setAttributes(feat.attributes())
            geom = feat.geometry()
            if geom is not None and not geom.isEmpty():
                geom = QgsGeometry(geom)
                if xform is not None:
                    geom.transform(xform)
                nf.setGeometry(geom)
            feats.append(nf)
        if feats:
            dp.addFeatures(feats)
        mem.updateExtents()
        return mem

    def _write_vector_layer(self, layer, output_path):
        """Write a vector layer to gpkg / geojson / shp. Returns the path written."""
        options = QgsVectorFileWriter.SaveVectorOptions()
        ext = os.path.splitext(output_path)[1].lower()
        if ext in (".geojson", ".json"):
            options.driverName = "GeoJSON"
        elif ext == ".shp":
            options.driverName = "ESRI Shapefile"
        else:
            options.driverName = "GPKG"
            if ext != ".gpkg":
                output_path = output_path + ".gpkg"
        options.fileEncoding = "UTF-8"
        parent = os.path.dirname(output_path)
        if parent and not os.path.isdir(parent):
            os.makedirs(parent)
        if os.path.exists(output_path):
            try:
                os.remove(output_path)
            except OSError:
                pass
        ctx = QgsProject.instance().transformContext()
        err_code = None
        err_msg = ""
        if hasattr(QgsVectorFileWriter, "writeAsVectorFormatV3"):
            result = QgsVectorFileWriter.writeAsVectorFormatV3(
                layer, output_path, ctx, options
            )
            if isinstance(result, tuple):
                err_code = result[0]
                if len(result) > 1:
                    err_msg = result[1] or ""
            else:
                err_code = result
        else:
            err_code = QgsVectorFileWriter.writeAsVectorFormat(
                layer, output_path, "UTF-8", layer.crs(), options.driverName
            )
        no_error = QgsVectorFileWriter.NoError
        if err_code != no_error:
            raise Exception(
                "WRITE_FAILED: could not write %s (%s %s)" % (output_path, err_code, err_msg)
            )
        return output_path

    def _geom_matches(self, predicate, a, b):
        if a is None or b is None or a.isEmpty() or b.isEmpty():
            return False
        if predicate == "intersects":
            return a.intersects(b)
        if predicate == "contains":
            return a.contains(b)
        if predicate == "within":
            return a.within(b)
        if predicate == "touches":
            return a.touches(b)
        if predicate == "overlaps":
            return a.overlaps(b)
        if predicate == "crosses":
            return a.crosses(b)
        if predicate == "equals":
            return a.equals(b)
        raise Exception(
            "SPATIAL_JOIN: unknown predicate %r. "
            "Use intersects, contains, within, touches, overlaps, crosses, equals."
            % predicate
        )

    def spatial_join(
        self,
        target_path,
        join_path,
        output_path,
        predicate="intersects",
        method="one_to_one",
        join_fields=None,
        prefix="",
        keep_unmatched=True,
        **kwargs,
    ):
        """Join attributes by location. Atomic load + join + write; no Processing.

        GitHub analogue: nkarasiak ``spatial_join`` (native:joinattributesbylocation).
        This fork wraps it as one workflow that writes a GeoPackage/GeoJSON.
        """
        pred = (predicate or "intersects").lower()
        meth = (method or "one_to_one").lower().replace("-", "_")
        if meth in ("first", "first_match", "one_to_one"):
            meth = "one_to_one"
        elif meth in ("one_to_many", "many"):
            meth = "one_to_many"
        else:
            raise Exception(
                "SPATIAL_JOIN: unknown method %r. Use one_to_one or one_to_many." % method
            )
        prefix = prefix or ""

        target = QgsVectorLayer(target_path, "_sj_target", "ogr")
        if not target.isValid():
            raise Exception("LAYER_NOT_FOUND: %s" % target_path)
        join_lyr = QgsVectorLayer(join_path, "_sj_join", "ogr")
        if not join_lyr.isValid():
            raise Exception("LAYER_NOT_FOUND: %s" % join_path)
        if hasattr(target, "isSpatial") and not target.isSpatial():
            raise Exception("SPATIAL_JOIN: target layer has no geometry: %s" % target_path)
        if hasattr(join_lyr, "isSpatial") and not join_lyr.isSpatial():
            raise Exception("SPATIAL_JOIN: join layer has no geometry: %s" % join_path)

        join_src = join_lyr
        if join_lyr.crs() != target.crs():
            join_src = self._memory_copy(join_lyr, "_sj_join_reproj", dest_crs=target.crs())

        available = [f.name() for f in join_src.fields()]
        if join_fields:
            missing = [n for n in join_fields if n not in available]
            if missing:
                raise Exception(
                    "FIELD_NOT_FOUND: %s. Available: %s" % (missing[0], available)
                )
            copy_names = list(join_fields)
        else:
            copy_names = list(available)

        out_fields = QgsFields()
        target_names = []
        for f in target.fields():
            out_fields.append(QgsField(f))
            target_names.append(f.name())
        joined_names = []
        for name in copy_names:
            src_field = join_src.fields().field(name)
            out_name = prefix + name
            if out_fields.lookupField(out_name) >= 0:
                out_name = out_name + "_j"
            nf = QgsField(src_field)
            nf.setName(out_name)
            out_fields.append(nf)
            joined_names.append(out_name)

        wkb = QgsWkbTypes.displayString(target.wkbType()) or "Point"
        out = QgsVectorLayer(
            "%s?crs=%s" % (wkb, target.crs().authid() or "EPSG:4326"),
            "joined",
            "memory",
        )
        dp = out.dataProvider()
        dp.addAttributes(out_fields.toList())
        out.updateFields()

        index = QgsSpatialIndex(join_src.getFeatures())
        join_by_id = {}
        for feat in join_src.getFeatures():
            join_by_id[feat.id()] = feat

        n_target = 0
        n_matched = 0
        out_feats = []
        for tfeat in target.getFeatures():
            n_target += 1
            tgeom = tfeat.geometry()
            matches = []
            if tgeom is not None and not tgeom.isEmpty():
                for fid in index.intersects(tgeom.boundingBox()):
                    jfeat = join_by_id.get(fid)
                    if jfeat is None:
                        continue
                    if self._geom_matches(pred, tgeom, jfeat.geometry()):
                        matches.append(jfeat)
                        if meth == "one_to_one":
                            break
            if matches:
                n_matched += 1
                to_emit = matches if meth == "one_to_many" else matches[:1]
            elif keep_unmatched:
                to_emit = [None]
            else:
                to_emit = []
            for jfeat in to_emit:
                nf = QgsFeature(out.fields())
                attrs = list(tfeat.attributes())
                if jfeat is None:
                    attrs.extend([None] * len(copy_names))
                else:
                    for name in copy_names:
                        attrs.append(jfeat[name])
                nf.setAttributes(attrs)
                nf.setGeometry(tgeom)
                out_feats.append(nf)

        if out_feats:
            dp.addFeatures(out_feats)
        out.updateExtents()

        if n_matched == 0:
            raise Exception(
                "SPATIAL_JOIN_EMPTY: predicate %r matched 0 of %s target features "
                "against %s join features."
                % (pred, n_target, join_src.featureCount())
            )

        written = self._write_vector_layer(out, output_path)
        return {
            "output_path": os.path.abspath(written),
            "n_target": n_target,
            "n_join": int(join_lyr.featureCount()),
            "n_matched": n_matched,
            "n_unmatched": n_target - n_matched,
            "n_output_features": out.featureCount(),
            "predicate": pred,
            "method": meth,
            "joined_fields": joined_names,
        }

    def _crs_label(self, layer):
        crs = layer.crs()
        auth = ""
        if crs is not None:
            try:
                auth = crs.authid() or ""
            except Exception:
                auth = ""
        return auth or "unknown"

    def _geom_label(self, layer):
        try:
            geom_type = layer.geometryType()
        except Exception:
            return "no_geom"
        if geom_type == GEOM_POINT:
            return "point"
        if geom_type == GEOM_LINE:
            return "line"
        if geom_type == GEOM_POLYGON:
            return "polygon"
        return "no_geom"

    def _plain_value(self, value):
        if value is None:
            return None
        # qgis.core.NULL is a singleton. Match it by type, same as expressions.
        if type(value).__name__ == "NULL":
            return None
        if isinstance(value, QVariant):
            if value.isNull():
                return None
            return value.value()
        return value

    def aggregate_to_zones(
        self,
        target_path,
        join_path,
        output_path,
        statistic="count",
        value_field=None,
        field_name=None,
    ):
        """Count, sum, or mean points or lines onto polygons.

        Every intersecting feature contributes. This is not a first-match copy.
        The layer is not added to the project, and this handler does not touch iface.
        """
        from .aggregate import (
            collect_groups,
            count_with_value,
            default_field_name,
            empty_detail,
            geometries_ok,
            geometry_detail,
            matched_any,
            normalize_statistic,
            reduce_matches,
            unique_field_name,
        )

        stat = normalize_statistic(statistic)
        if stat is None:
            raise Exception(
                "AGGREGATE_STAT: unknown statistic %r. Use count, sum, or mean." % statistic
            )
        if stat in ("sum", "mean") and not (value_field or "").strip():
            raise Exception("AGGREGATE_STAT: statistic %r requires value_field." % stat)

        target = QgsVectorLayer(target_path, "_agg_target", "ogr")
        if not target.isValid():
            raise Exception("LAYER_NOT_FOUND: %s" % target_path)
        join_lyr = QgsVectorLayer(join_path, "_agg_join", "ogr")
        if not join_lyr.isValid():
            raise Exception("LAYER_NOT_FOUND: %s" % join_path)

        target_geom = self._geom_label(target)
        join_geom = self._geom_label(join_lyr)
        target_crs = self._crs_label(target)
        join_crs = self._crs_label(join_lyr)
        if not geometries_ok(target_geom, join_geom):
            raise Exception(geometry_detail(target_geom, target_crs, join_geom, join_crs))

        join_src = join_lyr
        if join_lyr.crs() != target.crs():
            join_src = self._memory_copy(join_lyr, "_agg_join_reproj", dest_crs=target.crs())

        column = (value_field or "").strip()
        if stat in ("sum", "mean"):
            available = [f.name() for f in join_src.fields()]
            if column not in available:
                raise Exception("FIELD_NOT_FOUND: %s. Available: %s" % (column, available))

        index = QgsSpatialIndex(join_src.getFeatures())
        join_feats = []
        id_to_index = {}
        for feat in join_src.getFeatures():
            id_to_index[feat.id()] = len(join_feats)
            join_feats.append(feat)

        join_values = []
        for feat in join_feats:
            if stat == "count":
                join_values.append(None)
            else:
                join_values.append(self._plain_value(feat[column]))

        target_feats = list(target.getFeatures())
        pairs = []
        for target_i, tfeat in enumerate(target_feats):
            tgeom = tfeat.geometry()
            if tgeom is None or tgeom.isEmpty():
                continue
            for fid in index.intersects(tgeom.boundingBox()):
                join_i = id_to_index.get(fid)
                if join_i is None:
                    continue
                if self._geom_matches("intersects", tgeom, join_feats[join_i].geometry()):
                    pairs.append((target_i, join_i))

        groups = collect_groups(len(target_feats), join_values, pairs)
        if not matched_any(groups):
            raise Exception(
                empty_detail(
                    len(join_feats),
                    join_geom,
                    join_crs,
                    len(target_feats),
                    target_geom,
                    target_crs,
                )
            )

        reduced = []
        for group in groups:
            reduced.append(reduce_matches(group, stat))

        requested = (field_name or "").strip() or default_field_name(stat)
        existing = [f.name() for f in target.fields()]
        out_name = unique_field_name(requested, existing)
        out_fields = QgsFields()
        for field in target.fields():
            out_fields.append(QgsField(field))
        if stat == "count":
            out_fields.append(QgsField(out_name, getattr(QVariant, "LongLong", QVariant.Int)))
        else:
            out_fields.append(QgsField(out_name, QVariant.Double))

        wkb = QgsWkbTypes.displayString(target.wkbType()) or "Polygon"
        out = QgsVectorLayer(
            "%s?crs=%s" % (wkb, target.crs().authid() or "EPSG:4326"),
            "aggregated",
            "memory",
        )
        provider = out.dataProvider()
        provider.addAttributes(out_fields.toList())
        out.updateFields()
        out_feats = []
        for tfeat, value in zip(target_feats, reduced):
            feature = QgsFeature(out.fields())
            attrs = list(tfeat.attributes())
            attrs.append(value)
            feature.setAttributes(attrs)
            feature.setGeometry(tfeat.geometry())
            out_feats.append(feature)
        if out_feats:
            provider.addFeatures(out_feats)
        out.updateExtents()

        written = self._write_vector_layer(out, output_path)
        return {
            "output_path": os.path.abspath(written),
            "n_target": len(target_feats),
            "n_join": len(join_feats),
            "n_with_value": count_with_value(reduced),
            "field_name": out_name,
            "statistic": stat,
        }

    def _load_vector(self, path, name):
        layer = QgsVectorLayer(path, name, "ogr")
        if not layer.isValid():
            raise Exception("LAYER_NOT_FOUND: %s" % path)
        return layer

    def _unit_sources(self):
        sources = []
        try:
            distance = getattr(Qgis, "DistanceUnit", None)
            if distance is not None:
                sources.append(distance)
        except Exception:
            pass
        try:
            from qgis.core import QgsUnitTypes

            sources.append(QgsUnitTypes)
        except Exception:
            pass
        return sources

    def _distance_unit_key(self, crs):
        """Map-unit key for plan_buffer: m, ft, deg, unknown, and the rest."""
        try:
            unit = crs.mapUnits()
        except Exception:
            return "unknown"
        table = (
            (("Meters", "DistanceMeters"), "m"),
            (("Kilometers", "DistanceKilometers"), "km"),
            (("Centimeters", "DistanceCentimeters"), "cm"),
            (("Millimeters", "DistanceMillimeters"), "mm"),
            (("Feet", "DistanceFeet"), "ft"),
            (("Yards", "DistanceYards"), "yd"),
            (("Miles", "DistanceMiles"), "mi"),
            (("NauticalMiles", "DistanceNauticalMiles"), "nmi"),
            (("Degrees", "DistanceDegrees"), "deg"),
            (("FeetUs", "DistanceUSSurveyFeet", "DistanceFeetUs"), "us_ft"),
        )
        sources = self._unit_sources()
        for names, key in table:
            consts = []
            for source in sources:
                for name in names:
                    const = getattr(source, name, None)
                    if const is not None:
                        consts.append(const)
            if unit in consts:
                return key
        return "unknown"

    def _centroid_lonlat(self, layer, crs):
        """Layer-extent centroid in EPSG:4326, or (None, None) when it cannot be transformed."""
        try:
            ext = layer.extent()
            if ext is None or ext.isEmpty():
                return None, None
            cx = (ext.xMinimum() + ext.xMaximum()) / 2.0
            cy = (ext.yMinimum() + ext.yMaximum()) / 2.0
        except Exception:
            return None, None
        dest = QgsCoordinateReferenceSystem("EPSG:4326")
        if not dest.isValid():
            return None, None
        try:
            if crs.authid() == "EPSG:4326":
                return cx, cy
            point = QgsCoordinateTransform(crs, dest, QgsProject.instance()).transform(
                QgsPointXY(cx, cy)
            )
            return point.x(), point.y()
        except Exception:
            try:
                if crs.isGeographic() and abs(cx) <= 180.0 and abs(cy) <= 90.0:
                    return cx, cy
            except Exception:
                pass
            return None, None

    def _union_geometries(self, geoms):
        cleaned = []
        for geom in geoms:
            if geom is None or geom.isEmpty():
                continue
            cleaned.append(QgsGeometry(geom))
        if not cleaned:
            return None
        unary = getattr(QgsGeometry, "unaryUnion", None)
        if unary is not None:
            try:
                merged = unary(cleaned)
                if merged is not None and not merged.isEmpty():
                    return merged
            except Exception:
                pass
        merged = QgsGeometry(cleaned[0])
        for geom in cleaned[1:]:
            try:
                merged = merged.combine(geom)
            except Exception:
                return None
            if merged is None or merged.isEmpty():
                return None
        return merged

    def _multi_wkb(self, layer, fallback):
        try:
            text = QgsWkbTypes.displayString(QgsWkbTypes.multiType(layer.wkbType()))
            if text:
                return text
        except Exception:
            pass
        return fallback

    def _force_multi(self, geom):
        if geom is None or geom.isEmpty():
            return None
        geom = QgsGeometry(geom)
        try:
            if not QgsWkbTypes.isMultiType(geom.wkbType()):
                geom.convertToMultiType()
        except Exception:
            pass
        if geom.isEmpty():
            return None
        return geom

    def _same_type_parts(self, geom, geom_type, drop_other_type=False):
        """Drop collection pieces that are not the input geometry type.

        ``drop_other_type`` also drops a bare geometry of another type.
        Erase sets it, so a line left over from a polygon difference is not
        written. Clip leaves it off, so a shared edge is written as a line.
        """
        from .geometry import keep_single_part

        if geom is None or geom.isEmpty():
            return None
        try:
            flat = QgsWkbTypes.flatType(geom.wkbType())
        except Exception:
            flat = None
        collection = getattr(QgsWkbTypes, "GeometryCollection", None)
        is_collection = collection is not None and flat == collection
        if not is_collection:
            matches = None
            try:
                matches = geom.type() == geom_type
            except Exception:
                matches = None
            if keep_single_part(matches, drop_other_type):
                return geom
            return None
        try:
            pieces = geom.asGeometryCollection()
        except Exception:
            return None
        parts = []
        for part in pieces:
            if part is None or part.isEmpty():
                continue
            try:
                if part.type() != geom_type:
                    continue
            except Exception:
                continue
            parts.append(part)
        if not parts:
            return None
        if len(parts) == 1:
            return parts[0]
        collected = getattr(QgsGeometry, "collectGeometry", None)
        if collected is not None:
            try:
                return collected(parts)
            except Exception:
                pass
        merged = QgsGeometry(parts[0])
        for part in parts[1:]:
            merged = merged.combine(part)
        return merged

    def _geometry_memory(self, layer, name, wkb):
        crs = layer.crs()
        auth = ""
        try:
            auth = crs.authid() or ""
        except Exception:
            auth = ""
        mem = QgsVectorLayer("%s?crs=%s" % (wkb, auth or "EPSG:4326"), name, "memory")
        if not mem.isValid():
            raise Exception("WRITE_FAILED: could not create memory layer %s" % name)
        if crs is not None and crs.isValid():
            try:
                mem.setCrs(crs)
            except Exception:
                pass
        provider = mem.dataProvider()
        provider.addAttributes(layer.fields().toList())
        mem.updateFields()
        return mem

    def _memory_fields(self, source, name, wkb, fields):
        """Memory layer in ``source``'s CRS, including a CRS that has no authid."""
        crs = source.crs()
        auth = ""
        try:
            auth = crs.authid() or ""
        except Exception:
            auth = ""
        out = QgsVectorLayer("%s?crs=%s" % (wkb, auth or "EPSG:4326"), name, "memory")
        if not out.isValid():
            raise Exception("WRITE_FAILED: could not create memory layer %s" % name)
        if crs is not None and crs.isValid():
            try:
                out.setCrs(crs)
            except Exception:
                pass
        provider = out.dataProvider()
        provider.addAttributes(fields.toList())
        out.updateFields()
        return out

    def _write_features(self, layer, features, output_path):
        if features:
            layer.dataProvider().addFeatures(features)
        layer.updateExtents()
        return self._write_vector_layer(layer, output_path)

    def _feature_point(self, geom):
        try:
            if geom.isMultipart():
                points = geom.asMultiPoint()
                if not points:
                    return None
                return points[0]
            return geom.asPoint()
        except Exception:
            return None

    def _load_table(self, path, name):
        """Open a vector layer or a CSV table. Does not add it to the project."""
        from .tableops import delimited_csv_uri

        layer = QgsVectorLayer(path, name, "ogr")
        if layer.isValid() and layer.fields().count() > 0:
            return layer
        ext = os.path.splitext(path)[1].lower()
        if ext != ".csv":
            raise Exception("LAYER_NOT_FOUND: %s" % path)
        uri = delimited_csv_uri(os.path.abspath(path))
        layer = QgsVectorLayer(uri, name, "delimitedtext")
        if not layer.isValid() or layer.fields().count() == 0:
            raise Exception("LAYER_NOT_FOUND: %s" % path)
        return layer

    def _layer_rows(self, layer, field):
        from .tableops import field_missing_detail, join_key

        names = [item.name() for item in layer.fields()]
        if field not in names:
            raise Exception(field_missing_detail(field, names))
        feats = []
        keys = []
        for feat in layer.getFeatures():
            feats.append(feat)
            keys.append(join_key(self._plain_value(feat[field])))
        return feats, keys, names

    def _copy_plan(self, join_layer, join_names, copy_fields, target_names, prefix):
        from .tableops import field_missing_detail, joined_names

        if copy_fields:
            missing = [name for name in copy_fields if name not in join_names]
            if missing:
                raise Exception(field_missing_detail(missing[0], join_names))
            copy_names = list(copy_fields)
        else:
            copy_names = list(join_names)
        return copy_names, joined_names(copy_names, target_names, prefix or "")

    def field_summary(self, path, field):
        """Numeric or distinct summary of one field. Does not touch the project or iface."""
        from .tableops import (
            SUMMARY_LIST_LIMIT,
            SummaryTooMany,
            field_missing_detail,
            field_too_many_detail,
            summarize_numeric,
            summarize_values,
        )

        layer = self._load_table(path, "_field_summary")
        names = [item.name() for item in layer.fields()]
        if field not in names:
            raise Exception(field_missing_detail(field, names))
        numeric = False
        try:
            numeric = bool(layer.fields().field(field).isNumeric())
        except Exception:
            numeric = False
        try:
            n_known = int(layer.featureCount())
        except Exception:
            n_known = -1

        def _values():
            for feat in layer.getFeatures():
                yield self._plain_value(feat[field])

        if numeric:
            summary = summarize_numeric(_values())
        elif n_known > SUMMARY_LIST_LIMIT:
            raise Exception(field_too_many_detail(n_known))
        else:
            # featureCount() is -1 when OGR does not know (typical for CSV).
            # Count while reading and stop at the same cap. Do not load the file.
            try:
                summary = summarize_values(_values())
            except SummaryTooMany as err:
                raise Exception(field_too_many_detail(err.n))
        summary["field"] = field
        summary["geometry_type"] = self._geom_label(layer)
        summary["crs"] = self._crs_label(layer)
        return summary

    def attribute_join(
        self,
        target_path,
        join_path,
        output_path,
        target_field,
        join_field,
        join_fields=None,
        prefix="",
        keep_unmatched=True,
    ):
        """Copy table attributes onto features by a shared key. Does not touch iface.

        The first table row for a key wins. The open project is unchanged.
        """
        from .tableops import attr_join_empty_detail, attr_join_geometry_detail, match_keys, sample_keys, table_index

        target = self._load_vector(target_path, "_attr_target")
        table = self._load_table(join_path, "_attr_join")
        geom_label = self._geom_label(target)
        crs_label = self._crs_label(target)
        if geom_label not in ("point", "line", "polygon"):
            raise Exception(attr_join_geometry_detail(geom_label, crs_label))
        target_feats, target_keys, target_names = self._layer_rows(target, target_field)
        join_feats, join_keys, join_names = self._layer_rows(table, join_field)
        copy_names, out_names = self._copy_plan(table, join_names, join_fields, target_names, prefix)
        index, n_duplicate = table_index(join_keys)
        rows, n_matched = match_keys(target_keys, index)
        n_target = len(target_feats)
        if n_matched == 0:
            raise Exception(
                attr_join_empty_detail(
                    n_target,
                    len(join_feats),
                    target_field,
                    join_field,
                    sample_keys(target_keys),
                    sample_keys(join_keys),
                )
            )
        out_fields = QgsFields()
        for item in target.fields():
            out_fields.append(QgsField(item))
        for src_name, out_name in zip(copy_names, out_names):
            copied = QgsField(table.fields().field(src_name))
            copied.setName(out_name)
            out_fields.append(copied)
        wkb = QgsWkbTypes.displayString(target.wkbType()) or "Point"
        out = self._memory_fields(target, "attribute_join", wkb, out_fields)
        written = []
        for feat, row in zip(target_feats, rows):
            if row is None and not keep_unmatched:
                continue
            feature = QgsFeature(out.fields())
            attrs = list(feat.attributes())
            if row is None:
                attrs.extend([None] * len(copy_names))
            else:
                source = join_feats[row]
                for name in copy_names:
                    attrs.append(source[name])
            feature.setAttributes(attrs)
            geom = feat.geometry()
            if geom is not None and not geom.isEmpty():
                feature.setGeometry(QgsGeometry(geom))
            written.append(feature)
        path_written = self._write_features(out, written, output_path)
        return {
            "output_path": os.path.abspath(path_written),
            "n_target": n_target,
            "n_join": len(join_feats),
            "n_matched": n_matched,
            "n_unmatched": n_target - n_matched,
            "n_output": len(written),
            "n_duplicate_keys": n_duplicate,
            "joined_fields": out_names,
            "target_field": target_field,
            "join_field": join_field,
        }

    def _split_sample(self, sampled):
        if isinstance(sampled, tuple) and len(sampled) >= 2:
            first, second = sampled[0], sampled[1]
            if isinstance(second, bool):
                return first, second
            if isinstance(first, bool):
                return second, first
            return first, True
        if isinstance(sampled, (int, float)) and not isinstance(sampled, bool):
            return sampled, True
        return None, False

    def _raster_sample(self, provider, point, band, nodata, extent=None):
        from .tableops import raster_sample_action

        xy = point if isinstance(point, QgsPointXY) else QgsPointXY(point)
        inside = True
        if extent is not None:
            try:
                inside = bool(extent.contains(xy))
            except Exception:
                inside = False
        value, ok = None, False
        try:
            value, ok = self._split_sample(provider.sample(xy, int(band)))
        except Exception:
            ok = False
        action = raster_sample_action(bool(ok) and value is not None, inside)
        if action == "null":
            return None
        if action == "identify":
            try:
                from qgis.core import QgsRaster

                found = provider.identify(xy, QgsRaster.IdentifyFormatValue)
                if found is not None and found.isValid():
                    results = found.results()
                    raw = None
                    if hasattr(results, "get"):
                        raw = results.get(int(band))
                        if raw is None:
                            raw = results.get(str(int(band)))
                    if raw is not None:
                        value = raw
                        ok = True
            except Exception:
                ok = False
        if not ok or value is None:
            return None
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        if number != number or number == float("inf") or number == float("-inf"):
            return None
        if nodata is not None:
            try:
                if number == float(nodata):
                    return None
            except (TypeError, ValueError):
                pass
        return number

    def sample_raster(self, points_path, raster_path, output_path, band=1, field_name="raster_value"):
        """Write each point with the raster value under it. Does not touch iface.

        Geometries stay in the point layer's CRS. Sampling is done in the raster CRS.
        A multipart point uses its first vertex.
        """
        from .aggregate import unique_field_name
        from .tableops import (
            SAMPLE_LIMIT,
            sample_band_detail,
            sample_empty_detail,
            sample_geometry_detail,
            sample_too_many_detail,
        )

        points = self._load_vector(points_path, "_sample_points")
        geom_label = self._geom_label(points)
        points_crs = self._crs_label(points)
        if geom_label != "point":
            raise Exception(sample_geometry_detail(geom_label, points_crs))
        raster = QgsRasterLayer(raster_path, "_sample_raster")
        if not raster.isValid():
            raise Exception("LAYER_NOT_FOUND: %s" % raster_path)
        raster_crs = self._crs_label(raster)
        try:
            n_bands = int(raster.bandCount())
        except Exception:
            n_bands = 0
        try:
            band_no = int(band)
        except (TypeError, ValueError):
            band_no = 0
        if band_no < 1 or band_no > n_bands:
            raise Exception(sample_band_detail(band, n_bands, raster_crs))
        try:
            n_known = int(points.featureCount())
        except Exception:
            n_known = -1
        if n_known > SAMPLE_LIMIT:
            raise Exception(sample_too_many_detail(n_known))
        provider = raster.dataProvider()
        nodata = None
        try:
            if provider.sourceHasNoDataValue(band_no):
                nodata = provider.sourceNoDataValue(band_no)
        except Exception:
            nodata = None
        xform = None
        try:
            same = points.crs() == raster.crs()
        except Exception:
            same = False
        if not same:
            xform = QgsCoordinateTransform(points.crs(), raster.crs(), QgsProject.instance())
        names = [item.name() for item in points.fields()]
        out_name = unique_field_name(field_name or "raster_value", names)
        out = self._geometry_memory(points, "sampled", self._multi_wkb(points, "MultiPoint"))
        out.dataProvider().addAttributes([QgsField(out_name, QVariant.Double)])
        out.updateFields()
        written = []
        n_with = 0
        n_input = 0
        for feat in points.getFeatures():
            n_input += 1
            if n_input > SAMPLE_LIMIT:
                raise Exception(sample_too_many_detail(n_input))
            value = None
            xy = None
            geom = feat.geometry()
            if geom is not None and not geom.isEmpty():
                raw = self._feature_point(geom)
                if raw is not None:
                    xy = QgsPointXY(raw)
                    if xform is not None:
                        try:
                            xy = xform.transform(xy)
                        except Exception:
                            xy = None
            if xy is not None:
                value = self._raster_sample(provider, xy, band_no, nodata, raster.extent())
            if value is not None:
                n_with += 1
            feature = QgsFeature(out.fields())
            attrs = list(feat.attributes())
            attrs.append(value)
            feature.setAttributes(attrs)
            if geom is not None and not geom.isEmpty():
                feature.setGeometry(self._force_multi(QgsGeometry(geom)))
            written.append(feature)
        if n_with == 0:
            raise Exception(sample_empty_detail(n_input, points_crs, raster_crs, band_no))
        path_written = self._write_features(out, written, output_path)
        return {
            "output_path": os.path.abspath(path_written),
            "n_input": n_input,
            "n_with_value": n_with,
            "n_nodata": n_input - n_with,
            "field_name": out_name,
            "band": band_no,
            "points_crs": points_crs,
            "raster_crs": raster_crs,
        }

    def _measure_plan(self, layer):
        from .geometry import plan_buffer

        crs_label = self._crs_label(layer)
        crs = layer.crs()
        geographic = False
        unit = "unknown"
        lon, lat = None, None
        if crs is not None and crs.isValid():
            try:
                geographic = bool(crs.isGeographic())
            except Exception:
                geographic = False
            unit = self._distance_unit_key(crs)
            lon, lat = self._centroid_lonlat(layer, crs)
        return plan_buffer(crs_label, geographic, unit, lon, lat), crs_label

    def _to_measure(self, geom, xform):
        if geom is None or geom.isEmpty():
            return None
        moved = QgsGeometry(geom)
        if xform is not None:
            try:
                moved.transform(xform)
            except Exception:
                return None
        if moved.isEmpty():
            return None
        return moved

    def nearest(
        self,
        target_path,
        join_path,
        output_path,
        max_distance_m=None,
        join_fields=None,
        prefix="",
        keep_unmatched=True,
        distance_field="distance_m",
    ):
        """Copy the nearest join feature onto each target. Distance is metres.

        Does not touch iface. Ties keep the earliest join feature. Lines and
        polygons use geometry distance, which is 0 when they intersect.
        """
        from .aggregate import unique_field_name
        from .tableops import (
            nearest_crs_detail,
            nearest_empty_detail,
            nearest_geometry_detail,
            nearest_too_many_detail,
            nearest_transform_detail,
            pairs_exceed,
            pick_nearest,
        )

        target = self._load_vector(target_path, "_near_target")
        join = self._load_vector(join_path, "_near_join")
        t_geom = self._geom_label(target)
        j_geom = self._geom_label(join)
        t_crs = self._crs_label(target)
        j_crs = self._crs_label(join)
        if t_geom not in ("point", "line", "polygon") or j_geom not in ("point", "line", "polygon"):
            raise Exception(nearest_geometry_detail(t_geom, t_crs, j_geom, j_crs))
        plan, _crs = self._measure_plan(target)
        if plan is None:
            raise Exception(nearest_crs_detail(t_crs))
        measure_crs, metres_per_unit, _reproject = plan
        measure = QgsCoordinateReferenceSystem(measure_crs)
        if not measure.isValid():
            raise Exception(nearest_crs_detail(t_crs))

        def _xform(layer):
            try:
                if layer.crs() == measure:
                    return None
            except Exception:
                pass
            return QgsCoordinateTransform(layer.crs(), measure, QgsProject.instance())

        join_feats = []
        join_geoms = []
        n_join = 0
        n_unmeasured = 0
        j_xform = _xform(join)
        for feat in join.getFeatures():
            n_join += 1
            geom = feat.geometry()
            if geom is None or geom.isEmpty():
                continue
            moved = self._to_measure(geom, j_xform)
            if moved is None:
                n_unmeasured += 1
                continue
            join_feats.append(feat)
            join_geoms.append(moved)
        try:
            n_target_known = int(target.featureCount())
        except Exception:
            n_target_known = -1
        cap = None if max_distance_m is None or max_distance_m == "" else float(max_distance_m)
        if n_unmeasured and not join_geoms:
            raise Exception(nearest_transform_detail(n_unmeasured, j_crs, measure_crs))
        if not join_geoms:
            if n_target_known < 0:
                n_target_known = sum(1 for _ in target.getFeatures())
            raise Exception(nearest_empty_detail(n_target_known, n_join, t_crs, j_crs, cap))
        if n_target_known >= 0 and pairs_exceed(n_target_known, len(join_geoms)):
            raise Exception(nearest_too_many_detail(n_target_known, len(join_geoms)))
        join_names = [item.name() for item in join.fields()]
        target_names = [item.name() for item in target.fields()]
        copy_names, out_names = self._copy_plan(join, join_names, join_fields, target_names, prefix)
        dist_name = unique_field_name(distance_field or "distance_m", list(target_names) + list(out_names))
        out_fields = QgsFields()
        for item in target.fields():
            out_fields.append(QgsField(item))
        for src_name, out_name in zip(copy_names, out_names):
            copied = QgsField(join.fields().field(src_name))
            copied.setName(out_name)
            out_fields.append(copied)
        out_fields.append(QgsField(dist_name, QVariant.Double))
        wkb = QgsWkbTypes.displayString(target.wkbType()) or "Point"
        out = self._memory_fields(target, "nearest", wkb, out_fields)
        t_xform = _xform(target)
        factor = float(metres_per_unit)
        written = []
        n_matched = 0
        seen = 0
        n_target_geom = 0
        n_target_bad = 0
        n_join_geom = len(join_geoms)
        for feat in target.getFeatures():
            seen += 1
            if pairs_exceed(seen, n_join_geom):
                raise Exception(nearest_too_many_detail(seen, n_join_geom))
            geom = feat.geometry()
            has_geom = geom is not None and not geom.isEmpty()
            if has_geom:
                n_target_geom += 1
            moved = self._to_measure(geom, t_xform)
            if has_geom and moved is None:
                n_target_bad += 1
            dists = []
            if moved is None:
                dists = [None] * len(join_geoms)
            else:
                for other in join_geoms:
                    try:
                        dists.append(float(moved.distance(other)) * factor)
                    except Exception:
                        dists.append(None)
            index, distance = pick_nearest([dists], cap)[0]
            if index is None and not keep_unmatched:
                continue
            if index is not None:
                n_matched += 1
            feature = QgsFeature(out.fields())
            attrs = list(feat.attributes())
            if index is None:
                attrs.extend([None] * len(copy_names))
                attrs.append(None)
            else:
                source = join_feats[index]
                for name in copy_names:
                    attrs.append(source[name])
                attrs.append(distance)
            feature.setAttributes(attrs)
            geom = feat.geometry()
            if geom is not None and not geom.isEmpty():
                feature.setGeometry(QgsGeometry(geom))
            written.append(feature)
        if n_matched == 0:
            if n_target_geom and n_target_bad == n_target_geom:
                raise Exception(nearest_transform_detail(n_target_bad, t_crs, measure_crs))
            raise Exception(nearest_empty_detail(seen, n_join, t_crs, j_crs, cap))
        path_written = self._write_features(out, written, output_path)
        return {
            "output_path": os.path.abspath(path_written),
            "n_target": seen,
            "n_join": n_join,
            "n_matched": n_matched,
            "n_unmatched": seen - n_matched,
            "n_output": len(written),
            "distance_field": dist_name,
            "measure_crs": measure_crs,
            "max_distance_m": cap,
            "joined_fields": out_names,
        }

    def erase(self, path, overlay_path, output_path):
        """Drop the parts of each feature that fall in the overlay polygons.

        A feature that misses the overlay is kept whole. Does not touch iface.
        """
        from .geometry import clip_roles_ok
        from .tableops import (
            erase_crs_detail,
            erase_empty_detail,
            erase_geometry_detail,
            erase_keeps_all,
            erase_mask_detail,
        )

        src = self._load_vector(path, "_erase_in")
        overlay = self._load_vector(overlay_path, "_erase_overlay")
        src_geom = self._geom_label(src)
        over_geom = self._geom_label(overlay)
        src_crs = self._crs_label(src)
        over_crs = self._crs_label(overlay)
        if not clip_roles_ok(src_geom, over_geom):
            raise Exception(erase_geometry_detail(src_geom, src_crs, over_geom, over_crs))
        same_crs = False
        try:
            same_crs = overlay.crs() == src.crs()
        except Exception:
            same_crs = False
        overlay_work = overlay
        if not same_crs:
            try:
                overlay_work = self._memory_copy(overlay, "_erase_overlay_reproj", dest_crs=src.crs())
            except Exception:
                raise Exception(erase_crs_detail(over_crs, src_crs)) from None
        parts = []
        n_overlay = 0
        for feat in overlay_work.getFeatures():
            n_overlay += 1
            geom = feat.geometry()
            if geom is None or geom.isEmpty():
                continue
            parts.append(QgsGeometry(geom))
        mask = self._union_geometries(parts)
        if mask is None and not erase_keeps_all(len(parts)):
            raise Exception(erase_mask_detail(len(parts), over_crs))
        if src_geom == "line":
            fallback = "MultiLineString"
        elif src_geom == "point":
            fallback = "MultiPoint"
        else:
            fallback = "MultiPolygon"
        out = self._geometry_memory(src, "erased", self._multi_wkb(src, fallback))
        written = []
        n_input = 0
        geom_type = src.geometryType()
        for feat in src.getFeatures():
            n_input += 1
            geom = feat.geometry()
            if geom is None or geom.isEmpty():
                continue
            if mask is None:
                cut = QgsGeometry(geom)
            else:
                try:
                    hits = geom.intersects(mask)
                except Exception:
                    hits = False
                if not hits:
                    cut = QgsGeometry(geom)
                else:
                    try:
                        cut = geom.difference(mask)
                    except Exception:
                        continue
            cut = self._same_type_parts(cut, geom_type, drop_other_type=True)
            cut = self._force_multi(cut)
            if cut is None:
                continue
            feature = QgsFeature(out.fields())
            feature.setAttributes(list(feat.attributes()))
            feature.setGeometry(cut)
            written.append(feature)
        if not written:
            raise Exception(erase_empty_detail(n_input, src_geom, src_crs, n_overlay, over_crs))
        path_written = self._write_features(out, written, output_path)
        return {
            "output_path": os.path.abspath(path_written),
            "n_input": n_input,
            "n_overlay": n_overlay,
            "n_output": len(written),
        }

    def _n_features_capped(self, layer, cap):
        """Feature count, stopping once the count passes ``cap``. -1 counts are walked."""
        try:
            counted = int(layer.featureCount())
        except Exception:
            counted = -1
        if counted > cap:
            return counted
        if counted >= 0:
            return counted
        counted = 0
        for _feat in layer.getFeatures():
            counted += 1
            if counted > cap:
                break
        return counted

    def _into_crs(self, layer, authid, name):
        """Copy ``layer`` into ``authid`` when it is not already that CRS."""
        dest = QgsCoordinateReferenceSystem(authid)
        if not dest.isValid():
            raise Exception("crs")
        same = False
        try:
            same = layer.crs() == dest
        except Exception:
            same = False
        if same:
            return layer
        return self._memory_copy(layer, name, dest_crs=dest)

    def trajectory_lines(
        self,
        input_path,
        output_path,
        lon_col="lon",
        lat_col="lat",
        time_col="datetime",
        id_col="trip_id",
        mode_col=None,
        sample_rate=1.0,
        max_points=None,
    ):
        """One line per trip_id from a CSV. Does not touch iface or the project.

        Points stay in file order. The read stops at the point cap.
        """
        import csv

        from .trajectory_lines import (
            MAX_POINTS,
            CapExceeded,
            arg_detail,
            check_max_points,
            check_sample_rate,
            empty_detail,
            encoding_detail,
            stream_lines,
        )

        if not os.path.isfile(input_path):
            raise Exception("LAYER_NOT_FOUND: %s" % input_path)
        if max_points is None:
            max_points = MAX_POINTS
        rate = check_sample_rate(sample_rate)
        cap = check_max_points(max_points)
        if rate is None:
            raise Exception(arg_detail("sample_rate", sample_rate))
        if cap is None:
            raise Exception(arg_detail("max_points", max_points))
        if mode_col is not None and not str(mode_col).strip():
            mode_col = None
        elif isinstance(mode_col, str):
            mode_col = mode_col.strip()
        required = [lon_col, lat_col, time_col, id_col]
        if mode_col:
            required.append(mode_col)
        try:
            with open(input_path, encoding="utf-8-sig", newline="") as handle:
                reader = csv.DictReader(handle)
                names = [name for name in (reader.fieldnames or []) if isinstance(name, str)]
                for column in required:
                    if column not in names:
                        raise Exception("FIELD_NOT_FOUND: %s. Available: %s" % (column, names))
                built = stream_lines(
                    reader,
                    lon_col=lon_col,
                    lat_col=lat_col,
                    time_col=time_col,
                    id_col=id_col,
                    mode_col=mode_col,
                    sample_rate=rate,
                    max_points=cap,
                )
        except CapExceeded as err:
            raise Exception(str(err)) from None
        except UnicodeError:
            raise Exception(encoding_detail(input_path)) from None
        if not built["lines"]:
            raise Exception(
                empty_detail(
                    built["n_rows"], built["n_points"], built["n_short"], built["n_skipped"]
                )
            )
        fields = QgsFields()
        fields.append(QgsField("trip_id", QVariant.String))
        fields.append(QgsField("n_points", QVariant.Int))
        fields.append(QgsField("datetime_start", QVariant.String))
        fields.append(QgsField("datetime_end", QVariant.String))
        if mode_col:
            fields.append(QgsField("mode", QVariant.String))
        mem = QgsVectorLayer("LineString?crs=EPSG:4326", "trajectory_lines", "memory")
        if not mem.isValid():
            raise Exception("WRITE_FAILED: could not create trajectory lines")
        crs = QgsCoordinateReferenceSystem("EPSG:4326")
        if crs.isValid():
            mem.setCrs(crs)
        provider = mem.dataProvider()
        provider.addAttributes(fields.toList())
        mem.updateFields()
        written = []
        for record in built["lines"]:
            points = [QgsPointXY(xy[0], xy[1]) for xy in record["coordinates"]]
            geom = QgsGeometry.fromPolylineXY(points)
            if geom is None or geom.isEmpty():
                continue
            feature = QgsFeature(mem.fields())
            attrs = [
                record["trip_id"],
                int(record["n_points"]),
                record["datetime_start"],
                record["datetime_end"],
            ]
            if mode_col:
                attrs.append(record.get("mode"))
            feature.setAttributes(attrs)
            feature.setGeometry(geom)
            written.append(feature)
        if not written:
            raise Exception(
                empty_detail(
                    built["n_rows"], built["n_points"], built["n_short"], built["n_skipped"]
                )
            )
        path_written = self._write_features(mem, written, output_path)
        return {
            "output_path": os.path.abspath(path_written),
            "n_rows": built["n_rows"],
            "n_points": built["n_points"],
            "n_lines": len(written),
            "n_skipped": built["n_skipped"],
            "n_short": built["n_short"],
            "n_mixed_mode": built["n_mixed_mode"],
            "crs": "EPSG:4326",
            "sample_rate": built["sample_rate"],
            "downsampled": built["downsampled"],
        }

    def length_in_zones(self, zones_path, lines_path, output_path, field_name=None):
        """Metres of line inside each polygon. Polygons are written in their own CRS.

        A geographic line is measured in a projected CRS. A crossing line is
        split and only the inside piece is summed. Does not touch iface.
        """
        from .aggregate import unique_field_name
        from .geometry import (
            MAX_MEASURE_FEATURES,
            length_crs_detail,
            length_empty_detail,
            length_geometry_detail,
            length_roles_ok,
            length_too_many_detail,
            map_length_m,
            plan_buffer,
            sum_zone_length,
        )

        zones = self._load_vector(zones_path, "_length_zones")
        lines = self._load_vector(lines_path, "_length_lines")
        zone_geom = self._geom_label(zones)
        line_geom = self._geom_label(lines)
        zone_crs = self._crs_label(zones)
        line_crs = self._crs_label(lines)
        if not length_roles_ok(zone_geom, line_geom):
            raise Exception(length_geometry_detail(zone_geom, zone_crs, line_geom, line_crs))
        n_zones = self._n_features_capped(zones, MAX_MEASURE_FEATURES)
        n_lines = self._n_features_capped(lines, MAX_MEASURE_FEATURES)
        if n_zones > MAX_MEASURE_FEATURES or n_lines > MAX_MEASURE_FEATURES:
            raise Exception(length_too_many_detail(n_zones, n_lines, MAX_MEASURE_FEATURES))
        crs = lines.crs()
        geographic = False
        unit = "unknown"
        lon, lat = None, None
        if crs is not None and crs.isValid():
            try:
                geographic = bool(crs.isGeographic())
            except Exception:
                geographic = False
            unit = self._distance_unit_key(crs)
            lon, lat = self._centroid_lonlat(lines, crs)
        plan = plan_buffer(line_crs, geographic, unit, lon, lat)
        if plan is None:
            raise Exception(length_crs_detail(line_crs))
        measure_crs, metres_per_unit, reproject = plan
        try:
            if reproject:
                lines_work = self._into_crs(lines, measure_crs, "_length_lines_m")
                zones_work = self._into_crs(zones, measure_crs, "_length_zones_m")
            else:
                lines_work = lines
                zones_work = self._into_crs(zones, measure_crs, "_length_zones_m")
        except Exception:
            raise Exception(length_crs_detail(line_crs)) from None
        index = QgsSpatialIndex(lines_work.getFeatures())
        line_feats = {}
        for feat in lines_work.getFeatures():
            line_feats[feat.id()] = feat
        zone_measured = list(zones_work.getFeatures())
        zone_original = list(zones.getFeatures())
        if len(zone_measured) != len(zone_original):
            raise Exception(length_crs_detail(line_crs))
        n_lines = len(line_feats)
        n_zones = len(zone_original)
        lengths = []
        positive = False
        for measured in zone_measured:
            geom = measured.geometry()
            pieces = []
            if geom is not None and not geom.isEmpty():
                try:
                    hits = index.intersects(geom.boundingBox())
                except Exception:
                    hits = []
                for fid in hits:
                    line_feat = line_feats.get(fid)
                    if line_feat is None:
                        continue
                    line = line_feat.geometry()
                    if line is None or line.isEmpty():
                        continue
                    try:
                        if not geom.intersects(line):
                            continue
                        inter = geom.intersection(line)
                    except Exception:
                        continue
                    if inter is None or inter.isEmpty():
                        continue
                    try:
                        piece = map_length_m(inter.length(), metres_per_unit)
                    except Exception:
                        piece = None
                    pieces.append(piece)
            length = sum_zone_length(pieces)
            if length > 0.0:
                positive = True
            lengths.append(length)
        if not positive:
            raise Exception(
                length_empty_detail(n_lines, line_geom, line_crs, n_zones, zone_geom, zone_crs)
            )
        requested = (field_name or "").strip() or "length_m"
        out_name = unique_field_name(requested, [field.name() for field in zones.fields()])
        out_fields = QgsFields()
        for field in zones.fields():
            out_fields.append(QgsField(field))
        out_fields.append(QgsField(out_name, QVariant.Double))
        wkb = QgsWkbTypes.displayString(zones.wkbType()) or "MultiPolygon"
        out = self._memory_fields(zones, "length_in_zones", wkb, out_fields)
        written = []
        total = 0.0
        n_with = 0
        for original, length in zip(zone_original, lengths):
            if length > 0.0:
                n_with += 1
            total += length
            feature = QgsFeature(out.fields())
            attrs = list(original.attributes())
            attrs.append(length)
            feature.setAttributes(attrs)
            geom = original.geometry()
            if geom is not None and not geom.isEmpty():
                feature.setGeometry(QgsGeometry(geom))
            written.append(feature)
        path_written = self._write_features(out, written, output_path)
        return {
            "output_path": os.path.abspath(path_written),
            "n_zones": n_zones,
            "n_lines": n_lines,
            "n_with_length": n_with,
            "total_length_m": total,
            "field_name": out_name,
            "measure_crs": measure_crs,
            "source_crs": zone_crs,
        }

    def polygon_area(self, path, output_path, field_name=None):
        """Square metres on each polygon, written in the source CRS.

        Measured in a projected CRS. Does not touch iface or the project.
        """
        from .aggregate import unique_field_name
        from .geometry import (
            MAX_MEASURE_FEATURES,
            area_crs_detail,
            area_empty_detail,
            area_geometry_detail,
            area_geometry_ok,
            area_too_many_detail,
            map_area_m2,
            plan_buffer,
        )

        layer = self._load_vector(path, "_area_in")
        geom_label = self._geom_label(layer)
        crs_label = self._crs_label(layer)
        if not area_geometry_ok(geom_label):
            raise Exception(area_geometry_detail(geom_label, crs_label))
        n_input = self._n_features_capped(layer, MAX_MEASURE_FEATURES)
        if n_input > MAX_MEASURE_FEATURES:
            raise Exception(area_too_many_detail(n_input, MAX_MEASURE_FEATURES))
        crs = layer.crs()
        geographic = False
        unit = "unknown"
        lon, lat = None, None
        if crs is not None and crs.isValid():
            try:
                geographic = bool(crs.isGeographic())
            except Exception:
                geographic = False
            unit = self._distance_unit_key(crs)
            lon, lat = self._centroid_lonlat(layer, crs)
        plan = plan_buffer(crs_label, geographic, unit, lon, lat)
        if plan is None:
            raise Exception(area_crs_detail(crs_label))
        measure_crs, metres_per_unit, reproject = plan
        transform = None
        if reproject:
            dest = QgsCoordinateReferenceSystem(measure_crs)
            if not dest.isValid():
                raise Exception(area_crs_detail(crs_label))
            try:
                transform = QgsCoordinateTransform(layer.crs(), dest, QgsProject.instance())
            except Exception:
                raise Exception(area_crs_detail(crs_label)) from None
        requested = (field_name or "").strip() or "area_m2"
        out_name = unique_field_name(requested, [field.name() for field in layer.fields()])
        out_fields = QgsFields()
        for field in layer.fields():
            out_fields.append(QgsField(field))
        out_fields.append(QgsField(out_name, QVariant.Double))
        wkb = QgsWkbTypes.displayString(layer.wkbType()) or "Polygon"
        out = self._memory_fields(layer, "polygon_area", wkb, out_fields)
        written = []
        total = 0.0
        n_with = 0
        for feat in layer.getFeatures():
            geom = feat.geometry()
            area = None
            if geom is not None and not geom.isEmpty():
                work = QgsGeometry(geom)
                if transform is not None:
                    try:
                        work.transform(transform)
                    except Exception:
                        raise Exception(area_crs_detail(crs_label)) from None
                area = map_area_m2(work.area(), metres_per_unit)
            if area is not None:
                n_with += 1
                total += area
            feature = QgsFeature(out.fields())
            attrs = list(feat.attributes())
            attrs.append(area)
            feature.setAttributes(attrs)
            if geom is not None and not geom.isEmpty():
                feature.setGeometry(QgsGeometry(geom))
            written.append(feature)
        if n_with == 0:
            raise Exception(area_empty_detail(len(written), geom_label, crs_label))
        path_written = self._write_features(out, written, output_path)
        return {
            "output_path": os.path.abspath(path_written),
            "n_input": len(written),
            "n_output": len(written),
            "n_with_area": n_with,
            "total_area_m2": total,
            "field_name": out_name,
            "measure_crs": measure_crs,
            "source_crs": crs_label,
        }

    def buffer(self, path, output_path, distance_m):
        """Buffer every feature. Geographic layers are measured in a projected CRS.

        The written file is in the source CRS. This handler does not touch iface
        and does not add the layer to the project.
        """
        from .geometry import (
            BUFFER_SEGMENTS,
            buffer_crs_detail,
            buffer_empty_detail,
            buffer_geometry_detail,
            plan_buffer,
        )

        layer = self._load_vector(path, "_buffer_in")
        geom_label = self._geom_label(layer)
        crs_label = self._crs_label(layer)
        if geom_label not in ("point", "line", "polygon"):
            raise Exception(buffer_geometry_detail(geom_label, crs_label))
        crs = layer.crs()
        geographic = False
        unit = "unknown"
        lon, lat = None, None
        if crs is not None and crs.isValid():
            try:
                geographic = bool(crs.isGeographic())
            except Exception:
                geographic = False
            unit = self._distance_unit_key(crs)
            lon, lat = self._centroid_lonlat(layer, crs)
        plan = plan_buffer(crs_label, geographic, unit, lon, lat)
        if plan is None:
            raise Exception(buffer_crs_detail(crs_label))
        measure_crs, metres_per_unit, reproject = plan
        distance_map = float(distance_m) / float(metres_per_unit)
        work = layer
        back = None
        if reproject:
            measure = QgsCoordinateReferenceSystem(measure_crs)
            if not measure.isValid():
                raise Exception(buffer_crs_detail(crs_label))
            work = self._memory_copy(layer, "_buffer_measure", dest_crs=measure)
            back = QgsCoordinateTransform(measure, crs, QgsProject.instance())
        out = self._geometry_memory(layer, "buffered", "MultiPolygon")
        written = []
        for feat in work.getFeatures():
            geom = feat.geometry()
            if geom is None or geom.isEmpty():
                continue
            buffered = geom.buffer(distance_map, int(BUFFER_SEGMENTS))
            if buffered is None or buffered.isEmpty():
                continue
            if back is not None:
                try:
                    buffered.transform(back)
                except Exception as err:
                    raise Exception(buffer_crs_detail(crs_label)) from err
            buffered = self._force_multi(buffered)
            if buffered is None:
                continue
            feature = QgsFeature(out.fields())
            feature.setAttributes(list(feat.attributes()))
            feature.setGeometry(buffered)
            written.append(feature)
        n_input = int(layer.featureCount())
        if not written:
            raise Exception(buffer_empty_detail(n_input, geom_label, crs_label))
        path_written = self._write_features(out, written, output_path)
        return {
            "output_path": os.path.abspath(path_written),
            "n_input": n_input,
            "n_output": len(written),
            "distance_m": float(distance_m),
            "measure_crs": measure_crs,
            "source_crs": crs_label,
        }

    def dissolve(self, path, output_path, field=None):
        """One feature, or one feature per field value. Does not touch iface."""
        from .geometry import dissolve_empty_detail, dissolve_groups, group_key

        layer = self._load_vector(path, "_dissolve_in")
        geom_label = self._geom_label(layer)
        crs_label = self._crs_label(layer)
        column = (field or "").strip()
        if column:
            names = [item.name() for item in layer.fields()]
            if column not in names:
                raise Exception("FIELD_NOT_FOUND: %s. Available: %s" % (column, names))
        kept = []
        for feat in layer.getFeatures():
            geom = feat.geometry()
            if geom is None or geom.isEmpty():
                continue
            value = None
            if column:
                value = group_key(self._plain_value(feat[column]))
            kept.append((list(feat.attributes()), QgsGeometry(geom), value))
        n_input = int(layer.featureCount())
        if not kept:
            raise Exception(dissolve_empty_detail(n_input, geom_label, crs_label))
        keys = None if not column else [item[2] for item in kept]
        groups = dissolve_groups(len(kept), keys)
        if geom_label == "line":
            fallback = "MultiLineString"
        elif geom_label == "point":
            fallback = "MultiPoint"
        else:
            fallback = "MultiPolygon"
        out = self._geometry_memory(layer, "dissolved", self._multi_wkb(layer, fallback))
        written = []
        for group in groups:
            merged = self._union_geometries([kept[index][1] for index in group])
            merged = self._force_multi(merged)
            if merged is None:
                continue
            feature = QgsFeature(out.fields())
            feature.setAttributes(list(kept[group[0]][0]))
            feature.setGeometry(merged)
            written.append(feature)
        if not written:
            raise Exception(dissolve_empty_detail(n_input, geom_label, crs_label))
        path_written = self._write_features(out, written, output_path)
        return {
            "output_path": os.path.abspath(path_written),
            "n_input": n_input,
            "n_output": len(written),
            "field": column or None,
        }

    def clip(self, path, overlay_path, output_path):
        """Cut features to a polygon study area. Does not touch iface."""
        from .geometry import clip_empty_detail, clip_geometry_detail, clip_roles_ok

        src = self._load_vector(path, "_clip_in")
        overlay = self._load_vector(overlay_path, "_clip_overlay")
        src_geom = self._geom_label(src)
        over_geom = self._geom_label(overlay)
        src_crs = self._crs_label(src)
        over_crs = self._crs_label(overlay)
        if not clip_roles_ok(src_geom, over_geom):
            raise Exception(clip_geometry_detail(src_geom, src_crs, over_geom, over_crs))
        same_crs = False
        try:
            same_crs = overlay.crs() == src.crs()
        except Exception:
            same_crs = False
        overlay_work = overlay
        if not same_crs:
            overlay_work = self._memory_copy(overlay, "_clip_overlay_reproj", dest_crs=src.crs())
        parts = []
        for feat in overlay_work.getFeatures():
            geom = feat.geometry()
            if geom is None or geom.isEmpty():
                continue
            parts.append(QgsGeometry(geom))
        n_input = int(src.featureCount())
        n_overlay = int(overlay.featureCount())
        mask = self._union_geometries(parts)
        if mask is None:
            raise Exception(
                clip_empty_detail(n_input, src_geom, src_crs, n_overlay, over_geom, over_crs)
            )
        if src_geom == "line":
            fallback = "MultiLineString"
        elif src_geom == "point":
            fallback = "MultiPoint"
        else:
            fallback = "MultiPolygon"
        out = self._geometry_memory(src, "clipped", self._multi_wkb(src, fallback))
        written = []
        geom_type = src.geometryType()
        for feat in src.getFeatures():
            geom = feat.geometry()
            if geom is None or geom.isEmpty():
                continue
            try:
                hits = geom.intersects(mask)
            except Exception:
                hits = False
            if not hits:
                continue
            try:
                cut = geom.intersection(mask)
            except Exception:
                continue
            cut = self._same_type_parts(cut, geom_type)
            cut = self._force_multi(cut)
            if cut is None:
                continue
            feature = QgsFeature(out.fields())
            feature.setAttributes(list(feat.attributes()))
            feature.setGeometry(cut)
            written.append(feature)
        if not written:
            raise Exception(
                clip_empty_detail(n_input, src_geom, src_crs, n_overlay, over_geom, over_crs)
            )
        path_written = self._write_features(out, written, output_path)
        return {
            "output_path": os.path.abspath(path_written),
            "n_input": n_input,
            "n_overlay": n_overlay,
            "n_output": len(written),
        }

    def voronoi(self, path, output_path):
        """Write Voronoi polygons. Same QgsGeometry.voronoiDiagram as the catchment PNG.

        Does not touch iface. The output CRS is the source CRS.
        """
        from .geometry import (
            claim_cells,
            voronoi_empty_detail,
            voronoi_geometry_detail,
            voronoi_points_detail,
            voronoi_ready,
        )

        layer = self._load_vector(path, "_voronoi_in")
        geom_label = self._geom_label(layer)
        crs_label = self._crs_label(layer)
        if geom_label != "point":
            raise Exception(voronoi_geometry_detail(geom_label, crs_label))
        sites = []
        for feat in layer.getFeatures():
            geom = feat.geometry()
            if geom is None or geom.isEmpty():
                continue
            point = self._feature_point(geom)
            if point is None:
                continue
            sites.append((point, list(feat.attributes())))
        n_input = len(sites)
        if not voronoi_ready(n_input):
            raise Exception(voronoi_points_detail(n_input, geom_label, crs_label))
        diagram = QgsGeometry.fromMultiPointXY([site[0] for site in sites]).voronoiDiagram()
        if diagram is None or diagram.isEmpty():
            raise Exception(voronoi_empty_detail(crs_label))
        cells = []
        for part in diagram.asGeometryCollection():
            if part is not None and not part.isEmpty():
                cells.append(part)
        if not cells:
            raise Exception(voronoi_empty_detail(crs_label))
        pairs = []
        for point_i, (point, _attrs) in enumerate(sites):
            located = QgsGeometry.fromPointXY(point)
            for cell_i, cell in enumerate(cells):
                try:
                    hit = cell.intersects(located)
                except Exception:
                    hit = False
                if hit:
                    pairs.append((point_i, cell_i))
                    break
        claimed = claim_cells(n_input, pairs)
        matched = set()
        used = set()
        for point_i, cell_i in claimed:
            matched.add(point_i)
            used.add(cell_i)
        # A point that met a cell already claimed by an earlier point shares
        # that cell. Only a point that met no cell at all falls back to the
        # nearest unclaimed cell.
        seen = set()
        for point_i, _cell_i in pairs:
            seen.add(point_i)
        extra = []
        for point_i, (point, _attrs) in enumerate(sites):
            if point_i in matched or point_i in seen:
                continue
            best = None
            best_d = None
            for cell_i, cell in enumerate(cells):
                if cell_i in used:
                    continue
                try:
                    centre = cell.centroid().asPoint()
                    dx = centre.x() - point.x()
                    dy = centre.y() - point.y()
                    dist = dx * dx + dy * dy
                except Exception:
                    continue
                if best_d is None or dist < best_d:
                    best_d = dist
                    best = cell_i
            if best is None:
                continue
            extra.append((point_i, best))
            used.add(best)
        if extra:
            claimed = claim_cells(n_input, pairs + extra)
        out = self._geometry_memory(layer, "voronoi", "MultiPolygon")
        written = []
        for point_i, cell_i in claimed:
            geom = self._force_multi(cells[cell_i])
            if geom is None:
                continue
            feature = QgsFeature(out.fields())
            feature.setAttributes(list(sites[point_i][1]))
            feature.setGeometry(geom)
            written.append(feature)
        if not written:
            raise Exception(voronoi_empty_detail(crs_label))
        path_written = self._write_features(out, written, output_path)
        return {
            "output_path": os.path.abspath(path_written),
            "n_input": n_input,
            "n_output": len(written),
        }

    def make_grid(self, extent, output_path, cell_m, crs):
        """Write a metre fishnet. Does not touch iface or the open project.

        Cells are square polygons aligned to the CRS origin. This is not the
        JIS L3 mesh. The caller chooses output_path.
        """
        from .grid import (
            ID_FIELD,
            MAX_CELLS,
            cell_box,
            cell_id,
            grid_crs_detail,
            grid_too_many_detail,
            plan_grid,
        )

        text = crs if isinstance(crs, str) else ""
        text = text.strip()
        crs_obj = QgsCoordinateReferenceSystem(text)
        if not crs_obj.isValid():
            factory = getattr(QgsCoordinateReferenceSystem, "fromUserInput", None)
            if callable(factory):
                try:
                    made = factory(text)
                except Exception:
                    made = None
                if made is not None and made.isValid():
                    crs_obj = made
        if not crs_obj.isValid():
            raise Exception(grid_crs_detail(text or "unknown", "invalid"))
        unit = self._distance_unit_key(crs_obj)
        if unit != "m":
            label = ""
            try:
                label = crs_obj.authid() or ""
            except Exception:
                label = ""
            raise Exception(grid_crs_detail(label or text or "unknown", unit))
        plan = plan_grid(extent, cell_m)
        if plan is None:
            raise Exception(
                "GRID_EXTENT: extent must be four finite numbers "
                "[xmin, ymin, xmax, ymax] with xmin < xmax and ymin < ymax, "
                "and cell_m must be metres greater than 0."
            )
        if plan["n_cells"] > MAX_CELLS:
            raise Exception(grid_too_many_detail(plan))
        auth = ""
        try:
            auth = crs_obj.authid() or ""
        except Exception:
            auth = ""
        label = auth or text
        uri = f"Polygon?crs={auth}" if auth else "Polygon"
        mem = QgsVectorLayer(uri, "grid", "memory")
        if not mem.isValid():
            raise Exception("WRITE_FAILED: could not create the fishnet layer")
        with contextlib.suppress(Exception):
            mem.setCrs(crs_obj)
        long_type = getattr(QVariant, "LongLong", QVariant.Int)
        provider = mem.dataProvider()
        if not provider.addAttributes(
            [
                QgsField(ID_FIELD, QVariant.String),
                QgsField("row", long_type),
                QgsField("col", long_type),
            ]
        ):
            raise Exception("WRITE_FAILED: could not add fishnet fields")
        mem.updateFields()
        fields = mem.fields()
        step = plan["cell_m"]
        features = []
        for row in range(plan["row0"], plan["row1"]):
            for col in range(plan["col0"], plan["col1"]):
                x0, y0, x1, y1 = cell_box(col, row, step)
                ring = [
                    QgsPointXY(x0, y0),
                    QgsPointXY(x1, y0),
                    QgsPointXY(x1, y1),
                    QgsPointXY(x0, y1),
                    QgsPointXY(x0, y0),
                ]
                geom = QgsGeometry.fromPolygonXY([ring])
                if geom is None or geom.isEmpty():
                    raise Exception(f"WRITE_FAILED: could not build fishnet cell {cell_id(col, row)}")
                feature = QgsFeature(fields)
                feature.setAttributes([cell_id(col, row), row, col])
                feature.setGeometry(geom)
                features.append(feature)
        if len(features) != plan["n_cells"]:
            raise Exception(grid_too_many_detail(plan))
        path_written = self._write_features(mem, features, output_path)
        return {
            "output_path": os.path.abspath(path_written),
            "n_output": len(features),
            "n_rows": plan["n_rows"],
            "n_cols": plan["n_cols"],
            "cell_m": step,
            "crs": label,
            "extent": [float(value) for value in plan["extent"]],
            "grid_extent": [float(value) for value in plan["grid_extent"]],
            "id_field": ID_FIELD,
        }

    def mesh_cells(self, codes, output_path, id_field="mesh"):
        """Write one JIS X 0410 cell polygon per code (TASK-26), on JGD2011.

        The server has already refused bad, mixed-level and oversized code
        lists; this re-checks with the same twin decoder so a direct dispatch
        cannot write a wrong grid. Does not touch iface or the open project.
        """
        from .jismesh import MAX_CELLS, MESH_CRS, cell_bounds, check_codes

        checked = check_codes(list(codes or []))
        if checked["n_bad"] or checked["level"] is None:
            raise Exception(
                "MESH_CODE: codes must be level-3 or level-4 JIS mesh codes of one level, as text, "
                f"e.g. not {', '.join(checked['bad'][:3]) or 'a mixed list'}. "
                "Next: call qgis_mesh_cells, which checks the codes first"
            )
        if len(checked["codes"]) > MAX_CELLS:
            raise Exception(f"MESH_TOO_MANY: {len(checked['codes'])} cells; at most {MAX_CELLS}. "
                            "Next: split the codes into smaller lists")
        mem = QgsVectorLayer(f"Polygon?crs={MESH_CRS}", "mesh_cells", "memory")
        if not mem.isValid():
            raise Exception("WRITE_FAILED: could not create the mesh layer")
        with contextlib.suppress(Exception):
            mem.setCrs(QgsCoordinateReferenceSystem(MESH_CRS))
        provider = mem.dataProvider()
        if not provider.addAttributes([QgsField(str(id_field), QVariant.String), QgsField("level", QVariant.Int)]):
            raise Exception("WRITE_FAILED: could not add mesh fields")
        mem.updateFields()
        fields = mem.fields()
        level = checked["level"]
        features = []
        boxes = []
        for code in checked["codes"]:
            x0, y0, x1, y1 = cell_bounds(code)
            boxes.append((x0, y0, x1, y1))
            ring = [QgsPointXY(x0, y0), QgsPointXY(x1, y0), QgsPointXY(x1, y1), QgsPointXY(x0, y1),
                    QgsPointXY(x0, y0)]
            feature = QgsFeature(fields)
            feature.setAttributes([code, level])
            feature.setGeometry(QgsGeometry.fromPolygonXY([ring]))
            features.append(feature)
        path_written = self._write_features(mem, features, output_path)
        return {
            "output_path": os.path.abspath(path_written),
            "n_output": len(features),
            "level": level,
            "extent": [min(b[0] for b in boxes), min(b[1] for b in boxes),
                       max(b[2] for b in boxes), max(b[3] for b in boxes)],
            "crs": MESH_CRS,
        }

    def run_recipe(self, recipe, layer_path, output_path, crs=None, lon_field=None, lat_field=None):
        """Write one named recipe. Does not touch the canvas or the open project.

        The caller passes a recipe name. This method does not execute user Python.
        """
        name = recipe if isinstance(recipe, str) else ""
        if name == "reproject":
            return self._recipe_reproject(layer_path, output_path, crs)
        if name == "centroids":
            return self._recipe_centroids(layer_path, output_path)
        if name == "explode":
            return self._recipe_explode(layer_path, output_path)
        if name == "points_from_xy":
            return self._recipe_points(layer_path, output_path, crs, lon_field, lat_field)
        if name == "extent":
            return self._recipe_extent(layer_path, output_path)
        raise Exception("RECIPE_UNKNOWN: %s" % name)

    def _recipe_result(self, path, recipe, n_input, n_output, crs, source_crs, extent):
        return {
            "output_path": os.path.abspath(path),
            "n_input": int(n_input),
            "n_output": int(n_output),
            "recipe": recipe,
            "crs": crs,
            "source_crs": source_crs,
            "extent": extent,
        }

    def _recipe_count(self, layer):
        try:
            count = int(layer.featureCount())
        except Exception:
            count = -1
        if count >= 0:
            return count
        return sum(1 for _feat in layer.getFeatures())

    def _recipe_crs(self, text):
        from .recipes import crs_detail

        crs = QgsCoordinateReferenceSystem(text)
        if not crs.isValid():
            factory = getattr(QgsCoordinateReferenceSystem, "fromUserInput", None)
            made = None
            if callable(factory):
                try:
                    made = factory(text)
                except Exception:
                    made = None
            if made is not None and made.isValid():
                crs = made
        if not crs.isValid():
            raise Exception(crs_detail(text or "unknown"))
        return crs

    def _recipe_auth(self, crs_obj, fallback):
        try:
            return crs_obj.authid() or fallback
        except Exception:
            return fallback

    def _recipe_parts(self, geometry):
        if geometry is None or geometry.isEmpty():
            return []
        try:
            multi = bool(geometry.isMultipart())
        except Exception:
            multi = False
        if not multi:
            return [QgsGeometry(geometry)]
        try:
            parts = geometry.asGeometryCollection()
        except Exception:
            parts = None
        if not parts:
            return [QgsGeometry(geometry)]
        kept = []
        for part in parts:
            if part is None or part.isEmpty():
                continue
            kept.append(QgsGeometry(part))
        return kept or [QgsGeometry(geometry)]

    def _recipe_layer(self, wkb, crs_obj, name, fields):
        auth = self._recipe_auth(crs_obj, "EPSG:4326")
        mem = QgsVectorLayer("%s?crs=%s" % (wkb, auth), name, "memory")
        if not mem.isValid():
            raise Exception("WRITE_FAILED: could not create memory layer %s" % name)
        try:
            mem.setCrs(crs_obj)
        except Exception:
            pass
        if fields is not None:
            provider = mem.dataProvider()
            provider.addAttributes(fields.toList())
            mem.updateFields()
        return mem

    def _recipe_box(self, rect):
        if rect is None:
            return None
        try:
            empty = rect.isEmpty()
        except Exception:
            return None
        if empty:
            return None
        box = [rect.xMinimum(), rect.yMinimum(), rect.xMaximum(), rect.yMaximum()]
        if any(not isinstance(value, (int, float)) or value != value for value in box):
            return None
        if box[0] >= box[2] or box[1] >= box[3]:
            return None
        return [float(value) for value in box]

    def _recipe_polygon(self, rect, box):
        factory = getattr(QgsGeometry, "fromRect", None)
        poly = factory(rect) if callable(factory) else None
        if poly is None or poly.isEmpty():
            ring = [
                QgsPointXY(box[0], box[1]),
                QgsPointXY(box[2], box[1]),
                QgsPointXY(box[2], box[3]),
                QgsPointXY(box[0], box[3]),
                QgsPointXY(box[0], box[1]),
            ]
            poly = QgsGeometry.fromPolygonXY([ring])
        return poly

    def _recipe_reproject(self, layer_path, output_path, crs):
        from .recipes import empty_detail, geometry_detail

        layer = self._load_vector(layer_path, "_recipe_in")
        geom = self._geom_label(layer)
        source = self._crs_label(layer)
        if geom not in ("point", "line", "polygon"):
            raise Exception(geometry_detail(geom, source))
        text = (crs or "").strip()
        dest = self._recipe_crs(text)
        n_input = self._recipe_count(layer)
        if n_input == 0:
            raise Exception(empty_detail("reproject", n_input, source))
        try:
            work = self._memory_copy(layer, "_recipe_reproject", dest_crs=dest)
        except Exception as err:
            from .recipes import crs_detail

            raise Exception(crs_detail(text)) from err
        written = self._write_vector_layer(work, output_path)
        return self._recipe_result(
            written, "reproject", n_input, self._recipe_count(work), self._recipe_auth(dest, text), source, None
        )

    def _recipe_centroids(self, layer_path, output_path):
        from .recipes import empty_detail, geometry_detail

        layer = self._load_vector(layer_path, "_recipe_in")
        geom = self._geom_label(layer)
        source = self._crs_label(layer)
        if geom not in ("point", "line", "polygon"):
            raise Exception(geometry_detail(geom, source))
        out = self._geometry_memory(layer, "centroids", "Point")
        written = []
        n_input = 0
        for feat in layer.getFeatures():
            n_input += 1
            geometry = feat.geometry()
            if geometry is None or geometry.isEmpty():
                continue
            try:
                point = geometry.centroid()
            except Exception:
                point = None
            if point is None or point.isEmpty():
                continue
            feature = QgsFeature(out.fields())
            feature.setAttributes(list(feat.attributes()))
            feature.setGeometry(point)
            written.append(feature)
        if not written:
            raise Exception(empty_detail("centroids", n_input, source))
        path = self._write_features(out, written, output_path)
        return self._recipe_result(path, "centroids", n_input, len(written), source, source, None)

    def _recipe_explode(self, layer_path, output_path):
        from .recipes import empty_detail, geometry_detail

        layer = self._load_vector(layer_path, "_recipe_in")
        geom = self._geom_label(layer)
        source = self._crs_label(layer)
        wkb = {"point": "Point", "line": "LineString", "polygon": "Polygon"}.get(geom)
        if wkb is None:
            raise Exception(geometry_detail(geom, source))
        out = self._geometry_memory(layer, "explode", wkb)
        written = []
        n_input = 0
        for feat in layer.getFeatures():
            n_input += 1
            for part in self._recipe_parts(feat.geometry()):
                feature = QgsFeature(out.fields())
                feature.setAttributes(list(feat.attributes()))
                feature.setGeometry(part)
                written.append(feature)
        if not written:
            raise Exception(empty_detail("explode", n_input, source))
        path = self._write_features(out, written, output_path)
        return self._recipe_result(path, "explode", n_input, len(written), source, source, None)

    def _recipe_points(self, layer_path, output_path, crs, lon_field, lat_field):
        from .recipes import empty_detail, fields_detail, finite_number

        layer = self._load_vector(layer_path, "_recipe_in")
        names = [field.name() for field in layer.fields()]
        missing = [name for name in (lon_field, lat_field) if name not in names]
        if missing:
            raise Exception(fields_detail(missing[0], names))
        text = (crs or "EPSG:4326").strip()
        dest = self._recipe_crs(text)
        dest_label = self._recipe_auth(dest, text)
        mem = self._recipe_layer("Point", dest, "points_from_xy", layer.fields())
        written = []
        n_input = 0
        for feat in layer.getFeatures():
            n_input += 1
            lon = finite_number(self._plain_value(feat[lon_field]))
            lat = finite_number(self._plain_value(feat[lat_field]))
            if lon is None or lat is None:
                continue
            feature = QgsFeature(mem.fields())
            feature.setAttributes(list(feat.attributes()))
            feature.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(lon, lat)))
            written.append(feature)
        if not written:
            raise Exception(empty_detail("points_from_xy", n_input, dest_label))
        path = self._write_features(mem, written, output_path)
        return self._recipe_result(
            path, "points_from_xy", n_input, len(written), dest_label, self._crs_label(layer), None
        )

    def _recipe_extent(self, layer_path, output_path):
        from .recipes import empty_detail, geometry_detail

        layer = self._load_vector(layer_path, "_recipe_in")
        geom = self._geom_label(layer)
        source = self._crs_label(layer)
        if geom not in ("point", "line", "polygon"):
            raise Exception(geometry_detail(geom, source))
        n_input = self._recipe_count(layer)
        rect = layer.extent()
        box = self._recipe_box(rect)
        if box is None:
            raise Exception(empty_detail("extent", n_input, source))
        poly = self._recipe_polygon(rect, box)
        if poly is None or poly.isEmpty():
            raise Exception(empty_detail("extent", n_input, source))
        out = self._recipe_layer("Polygon", layer.crs(), "extent", None)
        feature = QgsFeature(out.fields())
        feature.setGeometry(poly)
        path = self._write_features(out, [feature], output_path)
        return self._recipe_result(path, "extent", n_input, 1, source, source, box)

    def _expression_context(self, layer):
        """Fields, geometry, and this layer. Does not load python/expressions.

        Profile Python expression functions register through the QGIS startup
        loader. This context never asks for that loader. The safety check then
        keeps the call to QgsExpression built-ins.
        """
        context = QgsExpressionContext()
        context.appendScope(QgsExpressionContextUtils.layerScope(layer))
        context.setFields(layer.fields())
        if hasattr(context, "setDistanceArea"):
            with contextlib.suppress(Exception):
                area = QgsDistanceArea()
                crs = layer.crs()
                if crs.isValid():
                    area.setSourceCrs(crs, QgsProject.instance().transformContext())
                context.setDistanceArea(area)
        return context

    def _unwrap_expression_value(self, value):
        if value is None:
            return None
        # qgis.core.NULL is a singleton. Match it by type so plugin import
        # does not depend on that name being exported.
        if type(value).__name__ == "NULL":
            return None
        if isinstance(value, QVariant) and value.isNull():
            return None
        if isinstance(value, QVariant):
            return value.value()
        return value

    def _expression_is_true(self, value):
        value = self._unwrap_expression_value(value)
        if value is None:
            return False
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return value != 0
        if isinstance(value, str):
            return value not in ("", "0")
        return bool(value)

    def _expression_field_variant(self, values):
        kinds = set()
        for value in values:
            value = self._unwrap_expression_value(value)
            if value is None:
                continue
            if isinstance(value, bool):
                kinds.add("bool")
            elif isinstance(value, int):
                kinds.add("int")
            elif isinstance(value, float):
                kinds.add("float")
            else:
                kinds.add("other")
        if "other" in kinds or ("bool" in kinds and len(kinds) > 1):
            return QVariant.String
        if kinds == {"bool"}:
            return QVariant.Bool
        if kinds == {"int"}:
            return QVariant.LongLong
        return QVariant.Double

    def _expression_stored_value(self, value, qtype):
        value = self._unwrap_expression_value(value)
        if value is None:
            return None
        if qtype == QVariant.String and not isinstance(value, str):
            return "%s" % (value,)
        return value

    def _prepare_safe_expression(self, text, context, field_names):
        """Parse and refuse env and any function outside QgsExpression's built-ins.

        Called before a feature is written and before the expression is evaluated.
        """
        expr = QgsExpression(text)
        shown = ", ".join(field_names) if field_names else "(none)"
        if not expr.isValid():
            raise Exception(
                "EXPRESSION_PARSE: %s. field names: %s" % (expr.parserErrorString(), shown)
            )
        builtins = set()
        for name in QgsExpression.builtinFunctions():
            builtins.add(name)
        blocked = []
        for name in expr.referencedFunctions():
            if name.lower() == "env" or name not in builtins:
                blocked.append(name)
        if blocked:
            blocked.sort()
            raise Exception("EXPRESSION_UNSAFE: %s" % ", ".join(blocked))
        for column in expr.referencedColumns():
            if column not in field_names:
                raise Exception(
                    "EXPRESSION_PARSE: unknown field %s. field names: %s" % (column, shown)
                )
        if not expr.prepare(context):
            detail = expr.parserErrorString() or expr.evalErrorString()
            raise Exception("EXPRESSION_PARSE: %s. field names: %s" % (detail, shown))
        return expr

    def _expression_memory(self, source, features, name, extra_field=None, extra_values=None):
        """In-memory copy. Not added to the open project."""
        wkb_type = source.wkbType()
        no_geom = wkb_type in (
            getattr(QgsWkbTypes, "NoGeometry", None),
            getattr(QgsWkbTypes, "Unknown", None),
        )
        if no_geom:
            uri = "None"
        else:
            wkb = QgsWkbTypes.displayString(wkb_type) or "Point"
            crs = source.crs().authid() or "EPSG:4326"
            uri = "%s?crs=%s" % (wkb, crs)
        mem = QgsVectorLayer(uri, name, "memory")
        if not mem.isValid():
            raise Exception("WRITE_FAILED: could not build a memory copy of the layer")
        fields = QgsFields()
        for field in source.fields():
            fields.append(QgsField(field))
        if extra_field is not None:
            fields.append(extra_field)
        provider = mem.dataProvider()
        provider.addAttributes(fields.toList())
        mem.updateFields()
        out_feats = []
        for index, feat in enumerate(features):
            new_feat = QgsFeature(mem.fields())
            attrs = list(feat.attributes())
            if extra_values is not None:
                attrs.append(extra_values[index])
            new_feat.setAttributes(attrs)
            geom = feat.geometry()
            if geom is not None and not geom.isEmpty():
                new_feat.setGeometry(QgsGeometry(geom))
            out_feats.append(new_feat)
        if out_feats:
            provider.addFeatures(out_feats)
        mem.updateExtents()
        return mem

    def _expression_eval_error(self, expr, field_names):
        shown = ", ".join(field_names) if field_names else "(none)"
        raise Exception(
            "EXPRESSION_EVAL: %s. field names: %s" % (expr.evalErrorString(), shown)
        )

    def apply_expression(
        self,
        layer_path,
        output_path,
        expression=None,
        field_name=None,
        filter=None,
        **kwargs,
    ):
        """Copy a layer with a calculated column, a filter, or both.

        The filter runs first. The column is then computed on the kept
        features, so an aggregate such as sum() sees that set. Nothing is
        added to the open project.
        """
        expr_text = (expression or "").strip()
        filter_text = (filter or "").strip()
        added_name = (field_name or "").strip()
        if not expr_text and not filter_text:
            raise Exception("EXPRESSION_ARGS: pass expression and field_name, or filter")
        if expr_text and not added_name:
            raise Exception("EXPRESSION_ARGS: expression requires field_name")
        ext = os.path.splitext(output_path)[1].lower()
        if ext not in (".gpkg", ".geojson", ".json"):
            raise Exception("EXPRESSION_ARGS: output_path must end in .gpkg or .geojson")

        layer = QgsVectorLayer(layer_path, "_expr_src", "ogr")
        if not layer.isValid():
            raise Exception("LAYER_NOT_FOUND: %s" % layer_path)
        field_names = [field.name() for field in layer.fields()]
        if expr_text and added_name in field_names:
            raise Exception(
                "FIELD_EXISTS: %s. Available: %s" % (added_name, ", ".join(field_names))
            )

        source_ctx = self._expression_context(layer)
        filter_expr = None
        if filter_text:
            filter_expr = self._prepare_safe_expression(filter_text, source_ctx, field_names)
        if expr_text:
            # Validate before the copy. Evaluated later on the kept features.
            self._prepare_safe_expression(expr_text, source_ctx, field_names)

        kept = []
        n_input = 0
        for feat in layer.getFeatures():
            n_input += 1
            if filter_expr is not None:
                source_ctx.setFeature(feat)
                value = filter_expr.evaluate(source_ctx)
                if filter_expr.hasEvalError():
                    self._expression_eval_error(filter_expr, field_names)
                if not self._expression_is_true(value):
                    continue
            kept.append(feat)

        if filter_text and not kept:
            raise Exception("EXPRESSION_EMPTY: filter kept 0 of %s features." % n_input)

        if expr_text:
            work = self._expression_memory(layer, kept, "_expr_kept")
            work_ctx = self._expression_context(work)
            calc_expr = self._prepare_safe_expression(expr_text, work_ctx, field_names)
            values = []
            for feat in work.getFeatures():
                work_ctx.setFeature(feat)
                value = calc_expr.evaluate(work_ctx)
                if calc_expr.hasEvalError():
                    self._expression_eval_error(calc_expr, field_names)
                values.append(self._unwrap_expression_value(value))
            qtype = self._expression_field_variant(values)
            stored = [self._expression_stored_value(value, qtype) for value in values]
            out = self._expression_memory(
                layer, kept, "expression", QgsField(added_name, qtype), stored
            )
        else:
            out = self._expression_memory(layer, kept, "expression")

        written = self._write_vector_layer(out, output_path)
        return {
            "output_path": os.path.abspath(written),
            "n_input": n_input,
            "n_output": len(kept),
            "field_added": added_name if expr_text else None,
        }

    def _zonal_stat_flags(self, stat_names):
        from qgis.analysis import QgsZonalStatistics

        inner = getattr(QgsZonalStatistics, "Statistic", QgsZonalStatistics)
        mapping = {
            "count": inner.Count,
            "sum": inner.Sum,
            "mean": inner.Mean,
            "median": inner.Median,
            "stdev": inner.StDev,
            "min": inner.Min,
            "max": inner.Max,
            "majority": inner.Majority,
        }
        flags = 0
        for name in stat_names:
            key = str(name).lower()
            if key not in mapping:
                raise Exception(
                    "ZONAL_FAILED: unknown stat %r. Available: %s"
                    % (name, ", ".join(sorted(mapping)))
                )
            flags |= mapping[key]
        return flags

    def _histogram_center_inside(self, geom, engine, x, y):
        point = QgsGeometry.fromPointXY(QgsPointXY(x, y))
        if engine is not None:
            try:
                return bool(engine.contains(point.constGet()))
            except Exception:
                pass
        return bool(geom.contains(point))

    def _histogram_window(self, bbox, extent, xres, yres, ncols, nrows):
        """Native cell window covering ``bbox``, padded by one cell and clamped."""
        import math

        c0 = int(math.floor((bbox.xMinimum() - extent.xMinimum()) / xres)) - 1
        c1 = int(math.floor((bbox.xMaximum() - extent.xMinimum()) / xres)) + 1
        r0 = int(math.floor((extent.yMaximum() - bbox.yMaximum()) / yres)) - 1
        r1 = int(math.floor((extent.yMaximum() - bbox.yMinimum()) / yres)) + 1
        if c0 < 0:
            c0 = 0
        if r0 < 0:
            r0 = 0
        if c1 >= ncols:
            c1 = ncols - 1
        if r1 >= nrows:
            r1 = nrows - 1
        if c1 < c0 or r1 < r0:
            return None
        return c0, r0, c1, r1

    def _histogram_cell_counts(
        self, block, width, height, block_xmin, block_ymax, xres, yres, geom, engine, has_nodata, nodata, precise
    ):
        """Count non-nodata cell values inside ``geom``.

        ``precise`` is False for a cell-center test. It is True when no center
        fell in the polygon: a cell then counts if its rectangle intersects.
        """
        counts = {}
        saw_data = False
        for row in range(height):
            for col in range(width):
                if block.isNoData(row, col):
                    continue
                value = block.value(row, col)
                if has_nodata and nodata is not None and value == float(nodata):
                    continue
                saw_data = True
                if precise:
                    cell = QgsRectangle(
                        block_xmin + col * xres,
                        block_ymax - (row + 1) * yres,
                        block_xmin + (col + 1) * xres,
                        block_ymax - row * yres,
                    )
                    if not geom.intersects(QgsGeometry.fromRect(cell)):
                        continue
                else:
                    cx = block_xmin + (col + 0.5) * xres
                    cy = block_ymax - (row + 0.5) * yres
                    if not self._histogram_center_inside(geom, engine, cx, cy):
                        continue
                counts[value] = counts.get(value, 0) + 1
        return counts, saw_data

    def _zone_class_counts(self, zones_layer, raster_layer, band):
        """Per-zone ``{cell value: count}`` for cells inside each polygon.

        Zones are already in the raster CRS. A class that occurs only outside
        these polygons is absent from every dict, so it gets no column.
        """
        provider = raster_layer.dataProvider()
        if provider is None:
            raise Exception("ZONAL_FAILED: raster has no data provider")
        band_count = int(raster_layer.bandCount() or 0)
        if band < 1 or band > band_count:
            raise Exception("ZONAL_FAILED: raster_band %s is outside 1..%s" % (band, band_count))
        has_nodata = False
        nodata = None
        try:
            has_nodata = bool(provider.sourceHasNoDataValue(band))
        except Exception:
            has_nodata = False
        if has_nodata:
            nodata = provider.sourceNoDataValue(band)
        extent = raster_layer.extent()
        ncols = int(provider.xSize() or 0)
        nrows = int(provider.ySize() or 0)
        if ncols <= 0 or nrows <= 0 or extent.isEmpty():
            raise Exception("ZONAL_FAILED: raster has no cells to summarize")
        xres = extent.width() / float(ncols)
        yres = extent.height() / float(nrows)
        if xres <= 0 or yres <= 0:
            raise Exception("ZONAL_FAILED: raster has a zero cell size")

        fids = []
        zone_counts = []
        for feat in zones_layer.getFeatures():
            fids.append(feat.id())
            geom = feat.geometry()
            if geom is None or geom.isEmpty():
                zone_counts.append({})
                continue
            bbox = geom.boundingBox().intersect(extent)
            if bbox.isEmpty():
                zone_counts.append({})
                continue
            window = self._histogram_window(bbox, extent, xres, yres, ncols, nrows)
            if window is None:
                zone_counts.append({})
                continue
            c0, r0, c1, r1 = window
            width = c1 - c0 + 1
            height = r1 - r0 + 1
            block_xmin = extent.xMinimum() + c0 * xres
            block_ymax = extent.yMaximum() - r0 * yres
            block_extent = QgsRectangle(
                block_xmin,
                extent.yMaximum() - (r1 + 1) * yres,
                extent.xMinimum() + (c1 + 1) * xres,
                block_ymax,
            )
            block = provider.block(band, block_extent, width, height)
            if block is None or not block.isValid():
                raise Exception("ZONAL_FAILED: could not read raster band %s" % band)
            engine = None
            try:
                engine = QgsGeometry.createGeometryEngine(geom.constGet())
                engine.prepareGeometry()
            except Exception:
                engine = None
            counts, saw_data = self._histogram_cell_counts(
                block, width, height, block_xmin, block_ymax, xres, yres, geom, engine, has_nodata, nodata, False
            )
            # A polygon smaller than a cell contains no center. Count the cell
            # when its rectangle intersects the polygon. Skip huge windows: a
            # ward that contains centers never reaches this, and an all-nodata
            # window has saw_data False.
            if not counts and saw_data and width * height <= 100000:
                counts, _ = self._histogram_cell_counts(
                    block, width, height, block_xmin, block_ymax, xres, yres, geom, engine, has_nodata, nodata, True
                )
            zone_counts.append(counts)
        return fids, zone_counts, nodata, has_nodata

    def _write_histogram_fields(self, layer, fids, names, rows):
        if not names:
            return
        existing = [field.name().lower() for field in layer.fields()]
        for name in names:
            if name.lower() in existing:
                raise Exception(
                    "ZONAL_FAILED: histogram field %r already exists. Pass a different prefix." % (name,)
                )
        qtype = getattr(QVariant, "LongLong", QVariant.Int)
        provider = layer.dataProvider()
        if not provider.addAttributes([QgsField(name, qtype) for name in names]):
            raise Exception("ZONAL_FAILED: could not add histogram fields %s" % ", ".join(names))
        layer.updateFields()
        indexes = []
        for name in names:
            index = layer.fields().indexFromName(name)
            if index < 0:
                raise Exception("ZONAL_FAILED: histogram field %r was not added" % (name,))
            indexes.append(index)
        changes = {}
        for fid, row in zip(fids, rows):
            changes[fid] = {}
            for index, value in zip(indexes, row):
                changes[fid][index] = int(value)
        if changes and not provider.changeAttributeValues(changes):
            raise Exception("ZONAL_FAILED: could not write histogram counts")

    def zonal_stats(
        self,
        zones_path,
        raster_path,
        output_path,
        stats=None,
        prefix="",
        raster_band=1,
        **kwargs,
    ):
        """Raster statistics per polygon. Atomic load + stats + write; no Processing.

        GitHub analogue: nkarasiak ``zonal_statistics``. Uses ``QgsZonalStatistics``
        from qgis.analysis (core), so it works headless. ``mean`` stays the numeric
        mean. ``majority`` is the most frequent cell value. ``histogram`` adds one
        integer column per class id that occurs inside the zones. Typical PFLOW
        use: JAXA LULC raster summarized onto MFS / prefecture polygons.
        """
        from qgis.analysis import QgsZonalStatistics

        from .zonal_histogram import histogram_columns, normalize_stats

        try:
            stats = normalize_stats(stats)
        except ValueError as err:
            raise Exception("ZONAL_FAILED: %s" % err)
        prefix = prefix or ""
        band = int(raster_band or 1)
        numeric_stats = [name for name in stats if name != "histogram"]
        want_histogram = "histogram" in stats

        zones = QgsVectorLayer(zones_path, "_zs_zones", "ogr")
        if not zones.isValid():
            raise Exception("LAYER_NOT_FOUND: %s" % zones_path)
        if zones.geometryType() != GEOM_POLYGON:
            raise Exception(
                "ZONAL_FAILED: zones layer must be polygon, got geometryType=%s"
                % zones.geometryType()
            )
        raster = QgsRasterLayer(raster_path, "_zs_raster")
        if not raster.isValid():
            raise Exception("LAYER_NOT_FOUND: %s" % raster_path)

        dest_crs = raster.crs() if raster.crs().isValid() else zones.crs()
        zones_mem = self._memory_copy(zones, "_zs_zones_mem", dest_crs=dest_crs)
        before = [f.name() for f in zones_mem.fields()]

        project = QgsProject.instance()
        transient_ids = []
        try:
            project.addMapLayer(zones_mem, False)
            transient_ids.append(zones_mem.id())
            project.addMapLayer(raster, False)
            transient_ids.append(raster.id())
            if numeric_stats:
                flags = self._zonal_stat_flags(numeric_stats)
                zs = QgsZonalStatistics(zones_mem, raster, prefix, band, flags)
                result = zs.calculateStatistics(None)
                success = getattr(QgsZonalStatistics, "Success", 0)
                if result not in (success, 0, None):
                    raise Exception("ZONAL_FAILED: QgsZonalStatistics returned %s" % result)
            if want_histogram:
                fids, zone_counts, nodata, has_nodata = self._zone_class_counts(zones_mem, raster, band)
                try:
                    names, rows = histogram_columns(
                        zone_counts, prefix, nodata=nodata, has_nodata=has_nodata
                    )
                except ValueError as err:
                    raise Exception("ZONAL_FAILED: %s" % err)
                self._write_histogram_fields(zones_mem, fids, names, rows)
        finally:
            for tid in transient_ids:
                try:
                    project.removeMapLayer(tid)
                except Exception:
                    pass

        after = [f.name() for f in zones_mem.fields()]
        fields_added = [n for n in after if n not in before]
        written = os.path.abspath(output_path)
        ext = os.path.splitext(written)[1].lower()
        if ext == ".csv":
            parent = os.path.dirname(written)
            if parent and not os.path.isdir(parent):
                os.makedirs(parent)
            import csv as csv_mod

            with open(written, "w", newline="") as fh:
                writer = csv_mod.writer(fh)
                writer.writerow(after)
                for feat in zones_mem.getFeatures():
                    row = []
                    for name in after:
                        val = feat[name]
                        row.append("" if val is None else val)
                    writer.writerow(row)
        else:
            written = os.path.abspath(self._write_vector_layer(zones_mem, written))

        n_with_value = 0
        if fields_added:
            probe = fields_added[0]
            for feat in zones_mem.getFeatures():
                if feat[probe] is not None:
                    n_with_value += 1

        return {
            "output_path": written,
            "n_zones": int(zones.featureCount()),
            "n_with_value": n_with_value,
            "stats": [str(s).lower() for s in stats],
            "fields_added": fields_added,
            "raster_band": band,
            "prefix": prefix,
        }

    def _open_project(self, path, force=False):
        """Make ``path`` the current project; return the layers QGIS could not load.

        Reads only when another project is open (or ``force``). In Desktop, a layer
        whose source is missing makes ``read()`` open the modal "Handle Unavailable
        Layers" dialog and wait for a click, which blocks the socket until the
        client times out. A timer rejects the dialog from inside its own event loop
        (upstream 44ae681), which keeps those layers as unavailable; they are
        returned so every caller can report them.
        """
        project = QgsProject.instance()
        # Compare as files, not strings: QGIS reports fileName() with forward
        # slashes, the server sends Windows paths with backslashes.
        current = project.fileName()
        same = bool(current) and os.path.normcase(os.path.abspath(current)) == os.path.normcase(os.path.abspath(path))
        if force or not same:
            project.clear()
            # Only a widget application can show the dialog (headless runs an
            # offscreen QApplication, where the timer simply never finds one).
            timer = None
            if isinstance(QCoreApplication.instance(), QApplication):
                timer = QTimer()
                timer.timeout.connect(self._dismiss_unavailable_layers_dialog)
                timer.start(50)
            try:
                ok = project.read(path)
            finally:
                if timer is not None:
                    timer.stop()
            if not ok:
                raise Exception(f"Failed to load project from {path}: {project.error()}")
        return self._unavailable_layers()

    @staticmethod
    def _unavailable_layers():
        layers = QgsProject.instance().mapLayers().values()
        return sorted(layer.name() for layer in layers if not layer.isValid())

    @staticmethod
    def _dismiss_unavailable_layers_dialog():
        dialog = QApplication.activeModalWidget()
        if dialog is not None and dialog.metaObject().className() == "QgsHandleBadLayers":
            dialog.reject()

    def project_load(self, qgz_path, **kwargs):
        """Load a saved .qgz/.qgs and return its layers + layouts in one call.

        Stateful — leaves the project loaded so subsequent export_layout or
        batch_render see the same project state.
        """
        unavailable = self._open_project(qgz_path, force=True)
        project = QgsProject.instance()

        try:
            if self.iface is not None and hasattr(self.iface, "mapCanvas"):
                self.iface.mapCanvas().refresh()
        except Exception:
            pass

        layers_info = []
        layer_tree = project.layerTreeRoot()
        for layer_id, layer in project.mapLayers().items():
            geom_type = self._get_layer_type(layer)
            visible = True
            try:
                node = layer_tree.findLayer(layer_id)
                if node is not None:
                    visible = bool(node.isVisible())
            except Exception:
                pass
            # Translate plugin's "vector_{0,1,2}" → DESIGN-doc geometry enum.
            if geom_type == "raster":
                geom_out = "raster"
            elif geom_type.startswith("vector_"):
                idx = geom_type.split("_", 1)[1]
                geom_out = {"0": "point", "1": "line", "2": "polygon"}.get(idx, "no_geom")
            else:
                geom_out = "no_geom"
            layers_info.append(
                {
                    "layer_id": layer_id,
                    "name": layer.name(),
                    "geometry_type": geom_out,
                    "visible": visible,
                }
            )

        layouts = [{"name": lo.name()} for lo in project.layoutManager().layouts()]

        extent = QgsRectangle()
        layers = list(project.mapLayers().values())
        if layers:
            extent = QgsRectangle(layers[0].extent())
            for la in layers[1:]:
                extent.combineExtentWith(la.extent())

        return {
            "project_path": qgz_path,
            "crs": project.crs().authid() or "EPSG:4326",
            "extent": [
                extent.xMinimum(), extent.yMinimum(),
                extent.xMaximum(), extent.yMaximum(),
            ],
            "layers": layers_info,
            "layouts": layouts,
            "unavailable_layers": unavailable,
        }

    def batch_render(
        self,
        template_qgz,
        attribute,
        values,
        output_dir,
        layout_name=None,
        filename_template="{value}.png",
        width=1600,
        height=1200,
        dpi=150,
        background="white",
        layer=None,
        **kwargs,
    ):
        """Fan-out: open template_qgz, filter one layer per value, render each to
        output_dir. Returns a manifest + errors list.

        The filtered layer is ``layer`` (name or id) if given, else the top-most
        visible vector layer in the layer tree. QGIS does not save the active
        layer in a project, so the former "saved active layer" step never applied
        and the fallback took registry order, which sorts layer ids by name.
        """
        unavailable = self._open_project(template_qgz)
        project = QgsProject.instance()
        target = self._batch_target(project, layer)

        field_names = [f.name() for f in target.fields()]
        if attribute not in field_names:
            raise Exception(
                f"FIELD_NOT_FOUND: {attribute!r}. Available: {field_names}"
            )

        try:
            os.makedirs(output_dir, exist_ok=True)
        except Exception as err:
            raise Exception(f"Failed to create output_dir: {err}") from err

        manifest = []
        errors = []
        # A template may carry its own filter; it is replaced while rendering and
        # put back afterwards (it used to be cleared for the rest of the session).
        original_subset = target.subsetString()
        column = QgsExpression.quotedColumnRef(attribute)
        render_layers = self._visible_layers(project, target)

        try:
            values = list(values)
            for index, value in enumerate(values):
                # SQL-style literal: OGR subset strings are SQL, where
                # quotedValue's expression escaping (doubled backslashes) breaks.
                literal = "'" + str(value).replace("'", "''") + "'"
                expr = f"{column} = {literal}"
                try:
                    if not target.setSubsetString(expr):
                        # An ignored False left the previous filter in place, so
                        # the wrong features were saved under this value's name.
                        errors.append({"value": str(value), "error": f"QGIS refused the filter {expr}"})
                        continue
                    if target.featureCount() == 0:
                        errors.append({"value": str(value), "error": "No features match filter"})
                        continue

                    # The value names a file inside output_dir, never a path:
                    # "ko\to" or "../x" must not reach another folder.
                    safe_name = "".join("_" if c in '\\/:*?"<>|' else c for c in str(value))
                    filename = filename_template.format(value=safe_name)
                    out_path = os.path.join(output_dir, filename)

                    extent_rect = QgsRectangle(target.extent())
                    dx = extent_rect.width() * 0.05
                    dy = extent_rect.height() * 0.05
                    extent_rect = QgsRectangle(
                        extent_rect.xMinimum() - dx, extent_rect.yMinimum() - dy,
                        extent_rect.xMaximum() + dx, extent_rect.yMaximum() + dy,
                    )

                    if layout_name:
                        layout = project.layoutManager().layoutByName(layout_name)
                        if not layout:
                            available = [lo.name() for lo in project.layoutManager().layouts()]
                            raise Exception(
                                f"LAYOUT_NOT_FOUND: {layout_name!r}. Available: {available}"
                            )
                        exporter = QgsLayoutExporter(layout)
                        settings = QgsLayoutExporter.ImageExportSettings()
                        settings.dpi = dpi
                        result = exporter.exportToImage(out_path, settings)
                        if result != LAYOUT_SUCCESS:
                            errors.append({"value": str(value), "error": f"Export code {result}"})
                            continue
                    else:
                        ms = QgsMapSettings()
                        ms.setLayers(render_layers)
                        ms.setExtent(extent_rect)
                        ms.setOutputSize(QSize(int(width), int(height)))
                        ms.setOutputDpi(int(dpi))
                        ms.setDestinationCrs(target.crs())
                        color = QColor(background)
                        if not color.isValid():
                            color = QColor(255, 255, 255)
                        ms.setBackgroundColor(color)

                        job = QgsMapRendererParallelJob(ms)
                        job.start()
                        self._wait_for_render(job)
                        img = job.renderedImage()
                        if not img.save(out_path):
                            errors.append({"value": str(value), "error": "Image save failed"})
                            continue

                    manifest.append(
                        {
                            "value": str(value),
                            "output_path": out_path,
                            "extent": [
                                extent_rect.xMinimum(), extent_rect.yMinimum(),
                                extent_rect.xMaximum(), extent_rect.yMaximum(),
                            ],
                        }
                    )
                except RenderDeadlineError as err:
                    # TASK-34: the call's time is spent. Report what was drawn
                    # and every value left, instead of failing each in turn.
                    errors.append({"value": str(value), "error": str(err)})
                    for rest in values[index + 1:]:
                        errors.append({"value": str(rest), "error": "Not rendered: the call's time ran out."})
                    break
                except Exception as err:
                    errors.append({"value": str(value), "error": str(err)})
        finally:
            if not target.setSubsetString(original_subset):
                QgsMessageLog.logMessage(
                    f"batch_render: could not restore the filter {original_subset!r} on {target.name()}",
                    self.LOG_TAG, MSG_WARNING,
                )

        return {
            "output_dir": output_dir,
            "n_rendered": len(manifest),
            "manifest": manifest,
            "errors": errors,
            "target_layer": target.name(),
            "unavailable_layers": unavailable,
        }

    @staticmethod
    def _layer_order(project):
        """(layers top first, each once; ids of layers whose tree node is visible).

        Order is the custom layer order if the project sets one, else the layer
        tree. A layer placed in two groups has two tree nodes but appears once.
        """
        root = project.layerTreeRoot()
        nodes = [n for n in root.findLayers() if n.layer() is not None]
        visible = {n.layer().id() for n in nodes if n.isVisible()}
        if root.hasCustomLayerOrder():
            ordered = list(root.customLayerOrder())
        else:
            ordered = [n.layer() for n in nodes]
        seen = set()
        unique = []
        for la in ordered:
            if la is not None and la.id() not in seen:
                seen.add(la.id())
                unique.append(la)
        return unique, visible

    @classmethod
    def _batch_target(cls, project, layer):
        """The vector layer batch_render filters: ``layer`` by id or name, else the
        top-most visible vector layer (same order as the drawing)."""
        ordered, visible = cls._layer_order(project)
        vectors = [la for la in ordered if la.type() == LAYER_VECTOR]
        valid = [la for la in vectors if la.isValid()]
        if layer:
            matches = [la for la in valid if layer in (la.id(), la.name())]
            if len(matches) != 1:
                if matches:
                    reason = "LAYER_AMBIGUOUS (pass the id)"
                elif any(layer in (la.id(), la.name()) for la in vectors):
                    reason = "LAYER_UNAVAILABLE (its data source is missing)"
                else:
                    reason = "LAYER_NOT_FOUND"
                names = [f"{la.name()} ({la.id()})" for la in valid]
                raise Exception(f"{reason}: {layer!r}. Vector layers: {names}")
            return matches[0]
        for la in vectors:
            if la.id() not in visible:
                continue
            if not la.isValid():
                # Skipping it would quietly filter the next layer down instead,
                # e.g. when the zones file sits under another machine's Dropbox.
                raise Exception(
                    f"LAYER_UNAVAILABLE: the top-most visible vector layer {la.name()!r} has a "
                    "missing data source; pass layer= to name the layer to filter"
                )
            return la
        raise Exception(
            "batch_render: no visible vector layer in the template; pass layer= to name one"
        )

    @classmethod
    def _visible_layers(cls, project, target):
        """Layers to draw, top first: what the template shows, plus the target.

        Drawing every registry layer put hidden ones (an opaque aerial, say) on
        top of the figure, in an order unrelated to the layer tree.
        """
        ordered, visible = cls._layer_order(project)
        layers = [la for la in ordered if la.id() in visible and la.isValid()]
        if target.id() not in {la.id() for la in layers}:
            layers.insert(0, target)
        return layers

    # -----------------------------------------------------------------------
    # Phase 3 — Plugin development & system management handlers
    # -----------------------------------------------------------------------

    _LEVEL_MAP: ClassVar[dict[int, str]] = {0: "info", 1: "warning", 2: "critical", 3: "success"}

    def _capture_message(self, message, tag, level, *_extra):
        """Capture a message log entry into the deque."""
        self._message_log.append(
            {
                "tag": tag,
                "message": message,
                "level": self._LEVEL_MAP.get(level, str(level)),
                "timestamp": datetime.now(tz=timezone.utc).isoformat(),
            }
        )

    def get_message_log(self, level=None, tag=None, limit=100, **kwargs):
        entries = list(self._message_log)
        entries.reverse()  # newest first
        if level:
            entries = [e for e in entries if e["level"] == level]
        if tag:
            entries = [e for e in entries if e["tag"] == tag]
        entries = entries[:limit]
        return {"messages": entries, "count": len(entries)}

    def list_plugins(self, enabled_only=False, **kwargs):
        result = []
        names = list(active_plugins) if enabled_only else list(available_plugins)
        for name in sorted(names):
            result.append(
                {
                    "name": name,
                    "enabled": name in active_plugins,
                    "version": pluginMetadata(name, "version") or "",
                    "path": pluginMetadata(name, "path") or "",
                }
            )
        return {"plugins": result, "count": len(result)}

    def get_plugin_info(self, plugin_name, **kwargs):
        if plugin_name not in available_plugins and plugin_name not in active_plugins:
            raise Exception(f"Plugin not found: {plugin_name}")
        return {
            "name": plugin_name,
            "enabled": plugin_name in active_plugins,
            "version": pluginMetadata(plugin_name, "version") or "",
            "description": pluginMetadata(plugin_name, "description") or "",
            "author": pluginMetadata(plugin_name, "author") or "",
            "path": pluginMetadata(plugin_name, "path") or "",
        }

    def reload_plugin(self, plugin_name, **kwargs):
        if plugin_name == "qgis_mcp_plugin":
            raise Exception("Cannot reload MCP plugin (would break the connection)")
        if plugin_name not in active_plugins:
            raise Exception(f"Plugin not active: {plugin_name}")
        reloadPlugin(plugin_name)
        return {"reloaded": plugin_name, "ok": True}

    def _layer_tree_node(self, node):
        """Recursively build a dict for a layer tree node."""
        if isinstance(node, QgsLayerTreeGroup):
            children = [self._layer_tree_node(c) for c in node.children()]
            result = {
                "type": "group",
                "name": node.name(),
                "visible": node.isVisible(),
                "children": children,
            }
            return result
        elif isinstance(node, QgsLayerTreeLayer):
            layer = node.layer()
            result = {
                "type": "layer",
                "name": node.name(),
                "visible": node.isVisible(),
            }
            if layer:
                result["layer_id"] = layer.id()
                result["layer_type"] = self._get_layer_type(layer)
            return result
        return {"type": "unknown", "name": str(node)}

    def get_layer_tree(self, **kwargs):
        root = QgsProject.instance().layerTreeRoot()
        children = [self._layer_tree_node(c) for c in root.children()]
        return {"children": children}

    def create_layer_group(self, name, parent=None, **kwargs):
        root = QgsProject.instance().layerTreeRoot()
        if parent:
            target = root.findGroup(parent)
            if target is None:
                raise Exception(f"Parent group not found: {parent}")
        else:
            target = root
        target.addGroup(name)
        return {"name": name, "ok": True}

    def move_layer_to_group(self, layer_id, group_name, **kwargs):
        project = QgsProject.instance()
        root = project.layerTreeRoot()

        node = root.findLayer(layer_id)
        if node is None:
            raise Exception(f"Layer not found in tree: {layer_id}")

        target = root.findGroup(group_name)
        if target is None:
            raise Exception(f"Group not found: {group_name}")

        clone = node.clone()
        target.addChildNode(clone)
        node.parent().removeChildNode(node)
        return {"ok": True}

    def set_layer_property(self, layer_id, property, value, **kwargs):
        project = QgsProject.instance()
        if layer_id not in project.mapLayers():
            raise Exception(f"Layer not found: {layer_id}")

        layer = project.mapLayer(layer_id)

        if property == "opacity":
            layer.setOpacity(float(value))
        elif property == "name":
            layer.setName(str(value))
        elif property == "scale_visibility":
            layer.setScaleBasedVisibility(bool(value))
        elif property == "min_scale":
            layer.setMinimumScale(float(value))
        elif property == "max_scale":
            layer.setMaximumScale(float(value))
        else:
            raise Exception(
                f"Unknown property: {property}. "
                "Supported: opacity, name, min_scale, max_scale, scale_visibility"
            )

        self.iface.mapCanvas().refresh()
        return {"ok": True, "property": property, "value": value}

    def get_layer_extent(self, layer_id, **kwargs):
        project = QgsProject.instance()
        if layer_id not in project.mapLayers():
            raise Exception(f"Layer not found: {layer_id}")

        layer = project.mapLayer(layer_id)
        extent = layer.extent()
        return {
            "xmin": extent.xMinimum(),
            "ymin": extent.yMinimum(),
            "xmax": extent.xMaximum(),
            "ymax": extent.yMaximum(),
            "crs": layer.crs().authid(),
        }

    @staticmethod
    def _to_json_safe(val):
        """Convert a QVariant / Qt value to a JSON-serializable Python type."""
        if isinstance(val, QVariant):
            if val.isNull():
                return None
            val = val.value()
        # Qt date/time types → ISO string
        if hasattr(val, "toString"):
            try:
                return val.toString(1)  # Qt.ISODate == 1
            except Exception:
                return str(val)
        if isinstance(val, (str, int, float, bool, type(None))):
            return val
        return str(val)

    def get_project_variables(self, **kwargs):
        scope = QgsExpressionContextUtils.projectScope(QgsProject.instance())
        variables = {}
        for name in scope.variableNames():
            variables[name] = self._to_json_safe(scope.variable(name))
        return {"variables": variables}

    def set_project_variable(self, key, value, **kwargs):
        QgsExpressionContextUtils.setProjectVariable(QgsProject.instance(), key, value)
        return {"ok": True, "key": key, "value": value}

    def validate_expression(self, expression, layer_id=None, **kwargs):
        expr = QgsExpression(expression)
        result = {
            "valid": not expr.hasParserError(),
            "referenced_columns": list(expr.referencedColumns()),
        }
        if expr.hasParserError():
            result["error"] = expr.parserErrorString()

        if layer_id:
            project = QgsProject.instance()
            if layer_id in project.mapLayers():
                layer = project.mapLayer(layer_id)
                if layer.type() == LAYER_VECTOR:
                    context = QgsExpressionContext()
                    context.appendScope(QgsExpressionContextUtils.layerScope(layer))
                    expr.prepare(context)
                    if expr.hasEvalError():
                        result["eval_error"] = expr.evalErrorString()

        return result

    def get_setting(self, key, **kwargs):
        settings = QgsSettings()
        value = settings.value(key)
        return {
            "key": key,
            "value": value,
            "exists": settings.contains(key),
        }

    def set_setting(self, key, value, **kwargs):
        settings = QgsSettings()
        settings.setValue(key, value)
        return {"ok": True, "key": key}

    # -----------------------------------------------------------------------
    # Phase 4 — MCP modernization handlers
    # -----------------------------------------------------------------------

    def get_canvas_screenshot(self, **kwargs):
        """Grab the current map canvas as a fast screenshot (no re-render)."""
        canvas = self.iface.mapCanvas()
        pixmap = canvas.grab()
        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(IODEVICE_WRITEONLY)
        pixmap.save(buf, "PNG")
        buf.close()
        b64 = base64.b64encode(ba.data()).decode("ascii")
        return {
            "base64_data": b64,
            "mime_type": "image/png",
            "width": pixmap.width(),
            "height": pixmap.height(),
        }

    def transform_coordinates(
        self, source_crs, target_crs, point=None, points=None, bbox=None, **kwargs
    ):
        """Transform coordinates between coordinate reference systems."""
        src = QgsCoordinateReferenceSystem(source_crs)
        dst = QgsCoordinateReferenceSystem(target_crs)
        if not src.isValid():
            raise Exception(f"Invalid source CRS: {source_crs}")
        if not dst.isValid():
            raise Exception(f"Invalid target CRS: {target_crs}")

        xform = QgsCoordinateTransform(src, dst, QgsProject.instance())
        result = {"source_crs": source_crs, "target_crs": target_crs}

        if point:
            pt = xform.transform(QgsPointXY(point["x"], point["y"]))
            result["point"] = {"x": pt.x(), "y": pt.y()}

        if points:
            transformed = []
            for p in points:
                pt = xform.transform(QgsPointXY(p["x"], p["y"]))
                transformed.append({"x": pt.x(), "y": pt.y()})
            result["points"] = transformed

        if bbox:
            rect = QgsRectangle(bbox["xmin"], bbox["ymin"], bbox["xmax"], bbox["ymax"])
            transformed_rect = xform.transformBoundingBox(rect)
            result["bbox"] = {
                "xmin": transformed_rect.xMinimum(),
                "ymin": transformed_rect.yMinimum(),
                "xmax": transformed_rect.xMaximum(),
                "ymax": transformed_rect.yMaximum(),
            }

        return result

    # -----------------------------------------------------------------------
    # Phase 5 — High-value capability handlers
    # -----------------------------------------------------------------------

    def get_active_layer(self, **kwargs):
        """Get the currently active (selected) layer in the layer panel."""
        layer = self.iface.activeLayer()
        if not layer:
            return {"active": False, "layer_id": None, "name": None, "type": None}
        return {
            "active": True,
            "layer_id": layer.id(),
            "name": layer.name(),
            "type": self._get_layer_type(layer),
        }

    def set_active_layer(self, layer_id, **kwargs):
        """Set the active layer by ID."""
        project = QgsProject.instance()
        layer = project.mapLayer(layer_id)
        if not layer:
            raise ValueError(f"Layer not found: {layer_id}")
        self.iface.setActiveLayer(layer)
        return {"ok": True, "layer_id": layer_id, "name": layer.name()}

    def get_canvas_scale(self, **kwargs):
        """Get map canvas scale, rotation, and magnification."""
        canvas = self.iface.mapCanvas()
        return {
            "scale": canvas.scale(),
            "rotation": canvas.rotation(),
            "magnification": canvas.magnificationFactor(),
        }

    def set_canvas_scale(self, scale=None, rotation=None, **kwargs):
        """Set map canvas scale and/or rotation."""
        canvas = self.iface.mapCanvas()
        if scale is not None:
            canvas.zoomScale(scale)
        if rotation is not None:
            canvas.setRotation(rotation)
        canvas.refresh()
        return {
            "ok": True,
            "scale": canvas.scale(),
            "rotation": canvas.rotation(),
        }

    def get_layer_labeling(self, layer_id, **kwargs):
        """Get labeling configuration for a vector layer."""
        layer = self._get_vector_layer(layer_id)
        result = {
            "layer_id": layer_id,
            "enabled": layer.labelsEnabled(),
        }
        labeling = layer.labeling()
        if labeling:
            settings = labeling.settings()
            result["field_name"] = settings.fieldName
            result["is_expression"] = settings.isExpression
            result["font_size"] = settings.format().size()
            result["color"] = settings.format().color().name()
            result["placement"] = str(settings.placement)
        return result

    def set_layer_labeling(self, layer_id, enabled=True, field_name=None, font_size=None, color=None, **kwargs):
        """Configure labeling for a vector layer."""
        from qgis.core import QgsPalLayerSettings, QgsTextFormat, QgsVectorLayerSimpleLabeling

        layer = self._get_vector_layer(layer_id)

        if not enabled:
            layer.setLabelsEnabled(False)
            layer.triggerRepaint()
            return {"ok": True, "layer_id": layer_id, "enabled": False}

        settings = QgsPalLayerSettings()
        if field_name:
            settings.fieldName = field_name
            settings.isExpression = False

        text_format = QgsTextFormat()
        if font_size:
            text_format.setSize(font_size)
        if color:
            text_format.setColor(QColor(color))
        settings.setFormat(text_format)

        labeling = QgsVectorLayerSimpleLabeling(settings)
        layer.setLabeling(labeling)
        layer.setLabelsEnabled(True)
        layer.triggerRepaint()
        return {"ok": True, "layer_id": layer_id, "enabled": True, "field_name": field_name}

    def get_layer_crs(self, layer_id, **kwargs):
        """Get the CRS of a layer."""
        project = QgsProject.instance()
        layer = project.mapLayer(layer_id)
        if not layer:
            raise ValueError(f"Layer not found: {layer_id}")
        crs = layer.crs()
        return {
            "layer_id": layer_id,
            "authid": crs.authid(),
            "description": crs.description(),
            "is_geographic": crs.isGeographic(),
            "proj4": crs.toProj4(),
        }

    def set_layer_crs(self, layer_id, crs, **kwargs):
        """Set the CRS of a layer."""
        project = QgsProject.instance()
        layer = project.mapLayer(layer_id)
        if not layer:
            raise ValueError(f"Layer not found: {layer_id}")
        new_crs = QgsCoordinateReferenceSystem(crs)
        if not new_crs.isValid():
            raise ValueError(f"Invalid CRS: {crs}")
        layer.setCrs(new_crs)
        return {"ok": True, "layer_id": layer_id, "crs": new_crs.authid()}

    def get_bookmarks(self, **kwargs):
        """Get spatial bookmarks from the project."""
        bm = QgsProject.instance().bookmarkManager()
        bookmarks = []
        for b in bm.bookmarks():
            extent = b.extent()
            bookmarks.append({
                "id": b.id(),
                "name": b.name(),
                "group": b.group(),
                "extent": {
                    "xmin": extent.xMinimum(),
                    "ymin": extent.yMinimum(),
                    "xmax": extent.xMaximum(),
                    "ymax": extent.yMaximum(),
                },
                "crs": extent.crs().authid() if extent.crs().isValid() else None,
            })
        return {"bookmarks": bookmarks, "count": len(bookmarks)}

    def add_bookmark(self, name, xmin, ymin, xmax, ymax, crs="EPSG:4326", group="", **kwargs):
        """Add a spatial bookmark to the project."""
        from qgis.core import QgsBookmark, QgsReferencedRectangle

        crs_obj = QgsCoordinateReferenceSystem(crs)
        if not crs_obj.isValid():
            raise ValueError(f"Invalid CRS: {crs}")
        extent = QgsReferencedRectangle(QgsRectangle(xmin, ymin, xmax, ymax), crs_obj)
        bookmark = QgsBookmark()
        bookmark.setName(name)
        bookmark.setGroup(group)
        bookmark.setExtent(extent)
        result = QgsProject.instance().bookmarkManager().addBookmark(bookmark)
        # addBookmark returns (id, success) tuple in QGIS 3.x+
        bookmark_id = result[0] if isinstance(result, (list, tuple)) else result
        return {"ok": True, "id": bookmark_id, "name": name}

    def remove_bookmark(self, bookmark_id, **kwargs):
        """Remove a spatial bookmark by ID."""
        bm = QgsProject.instance().bookmarkManager()
        bm.removeBookmark(bookmark_id)
        return {"ok": True, "id": bookmark_id}

    def get_map_themes(self, **kwargs):
        """Get map themes (visibility presets)."""
        collection = QgsProject.instance().mapThemeCollection()
        themes = collection.mapThemes()
        result = []
        for name in themes:
            layer_ids = collection.mapThemeVisibleLayerIds(name)
            result.append({
                "name": name,
                "visible_layer_count": len(layer_ids),
                "visible_layer_ids": layer_ids,
            })
        return {"themes": result, "count": len(result)}

    def add_map_theme(self, name, **kwargs):
        """Create a map theme from the current layer visibility state."""
        from qgis.core import QgsMapThemeCollection

        collection = QgsProject.instance().mapThemeCollection()
        root = QgsProject.instance().layerTreeRoot()
        model = self.iface.layerTreeView().layerTreeModel()
        record = QgsMapThemeCollection.createThemeFromCurrentState(root, model)
        if collection.hasMapTheme(name):
            collection.update(name, record)
            return {"ok": True, "name": name, "action": "updated"}
        else:
            collection.insert(name, record)
            return {"ok": True, "name": name, "action": "created"}

    def remove_map_theme(self, name, **kwargs):
        """Remove a map theme."""
        collection = QgsProject.instance().mapThemeCollection()
        if not collection.hasMapTheme(name):
            raise ValueError(f"Map theme not found: {name}")
        collection.removeMapTheme(name)
        return {"ok": True, "name": name}

    def apply_map_theme(self, name, **kwargs):
        """Apply a map theme (restore its layer visibility state)."""
        collection = QgsProject.instance().mapThemeCollection()
        if not collection.hasMapTheme(name):
            raise ValueError(f"Map theme not found: {name}")
        root = QgsProject.instance().layerTreeRoot()
        model = self.iface.layerTreeView().layerTreeModel()
        collection.applyTheme(name, root, model)
        self.iface.mapCanvas().refresh()
        return {"ok": True, "name": name}

    def set_project_crs(self, crs, **kwargs):
        """Set the project CRS."""
        new_crs = QgsCoordinateReferenceSystem(crs)
        if not new_crs.isValid():
            raise ValueError(f"Invalid CRS: {crs}")
        QgsProject.instance().setCrs(new_crs)
        return {"ok": True, "crs": new_crs.authid(), "description": new_crs.description()}


class QgisMCPPlugin:
    """Main plugin class for QGIS MCP"""

    REPO_URL = "https://github.com/wattwong103/qgis-mcp-workflows"

    SETTINGS_PREFIX = "qgis_mcp"

    def __init__(self, iface):
        self.iface = iface
        self.server = None
        self.action = None
        self.help_action = None
        self.tool_button = None
        self._toolbar_action = None  # the action wrapping the tool button

    def _logo_icon(self):
        """Load the MCP logo from the plugin directory."""
        icon_path = os.path.join(os.path.dirname(__file__), "icons", "icon.png")
        return QIcon(icon_path)

    def initGui(self):
        toolbar = self.iface.pluginToolBar()

        # Main action (used for menu entry + click handler)
        self.action = QAction(self._logo_icon(), "Run MCP", self.iface.mainWindow())
        self.action.setCheckable(True)
        self.action.setToolTip(f"Start MCP server on port {_DEFAULT_PORT}")
        self.action.triggered.connect(self.toggle_server)

        # Port config in dropdown menu
        self.port_spin = QSpinBox()
        self.port_spin.setRange(1024, 65535)
        self.port_spin.setValue(_DEFAULT_PORT)
        self.port_spin.setPrefix("Port: ")
        self.port_spin.valueChanged.connect(self._save_port)

        port_widget = QWidget()
        port_layout = QHBoxLayout()
        port_layout.setContentsMargins(6, 4, 6, 4)
        port_layout.addWidget(self.port_spin)
        port_widget.setLayout(port_layout)

        port_wa = QWidgetAction(self.iface.mainWindow())
        port_wa.setDefaultWidget(port_widget)

        # Auto-start checkbox
        self.autostart_cb = QCheckBox("Auto-start on startup")
        settings = QgsSettings()
        self.autostart_cb.setChecked(
            settings.value(f"{self.SETTINGS_PREFIX}/autostart", False, type=bool)
        )
        self.autostart_cb.toggled.connect(self._save_autostart)

        autostart_widget = QWidget()
        autostart_layout = QHBoxLayout()
        autostart_layout.setContentsMargins(6, 4, 6, 4)
        autostart_layout.addWidget(self.autostart_cb)
        autostart_widget.setLayout(autostart_layout)

        autostart_wa = QWidgetAction(self.iface.mainWindow())
        autostart_wa.setDefaultWidget(autostart_widget)

        menu = QMenu()
        menu.addAction(port_wa)
        menu.addAction(autostart_wa)

        # Tool button with dropdown (like Plugin Reloader)
        self.tool_button = QToolButton()
        self.tool_button.setDefaultAction(self.action)
        self.tool_button.setMenu(menu)
        self.tool_button.setPopupMode(TOOLBUTTON_MENU_POPUP)
        self.tool_button.setToolButtonStyle(TOOLBUTTON_ICON_ONLY)
        self._toolbar_action = toolbar.addWidget(self.tool_button)

        self.help_action = QAction("Help / Install MCP Server", self.iface.mainWindow())
        self.help_action.triggered.connect(self._show_help)

        self.iface.addPluginToMenu("QGIS MCP", self.action)
        self.iface.addPluginToMenu("QGIS MCP", self.help_action)

        # Restore saved port
        saved_port = settings.value(f"{self.SETTINGS_PREFIX}/port", _DEFAULT_PORT, type=int)
        self.port_spin.setValue(saved_port)

        # Auto-start if enabled
        if self.autostart_cb.isChecked():
            self.action.setChecked(True)
            self.toggle_server(True)

    def _save_autostart(self, checked):
        """Persist auto-start preference."""
        QgsSettings().setValue(f"{self.SETTINGS_PREFIX}/autostart", checked)

    def _save_port(self, port):
        """Persist port preference."""
        QgsSettings().setValue(f"{self.SETTINGS_PREFIX}/port", port)

    def _green_logo_icon(self):
        """Load the green MCP logo for active state."""
        icon_path = os.path.join(os.path.dirname(__file__), "icons", "icon_active.png")
        return QIcon(icon_path)

    def _show_help(self):
        """Show help dialog with MCP server installation instructions."""
        dlg = QDialog(self.iface.mainWindow())
        dlg.setWindowTitle("QGIS MCP — Setup Guide")
        dlg.setMinimumWidth(520)

        layout = QVBoxLayout()
        label = QLabel(
            "<p>This plugin is the QGIS side of <b>qgis-mcp-workflows</b>. "
            "It listens on <b>localhost:9877</b> so an MCP client can draw figures.</p>"
            "<p><b>Run it:</b> click <b>Run MCP</b> on the toolbar "
            "(Plugins menu → <b>QGIS MCP</b>). The icon turns green while the socket is up. "
            "Open that button's menu and tick <b>Auto-start on startup</b> to skip the click "
            "after QGIS restarts. Auto-start stays off until you tick it.</p>"
            "<p>Install the MCP server with <code>python install.py</code> from the "
            "repository. After an upgrade, call <code>qgis_diagnose</code> and restart "
            "QGIS if the plugin version does not match the server.</p>"
            "<p>Instructions: "
            f'<a href="{self.REPO_URL}">qgis-mcp-workflows</a>.</p>'
        )
        label.setWordWrap(True)
        label.setOpenExternalLinks(True)
        layout.addWidget(label)

        btn_layout = QHBoxLayout()
        github_btn = QToolButton()
        github_btn.setText("Open GitHub")
        github_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self.REPO_URL)))
        btn_layout.addWidget(github_btn)
        btn_layout.addStretch()
        ok_btn = QToolButton()
        ok_btn.setText("OK")
        ok_btn.setMinimumWidth(80)
        ok_btn.clicked.connect(dlg.accept)
        btn_layout.addWidget(ok_btn)
        layout.addLayout(btn_layout)

        dlg.setLayout(layout)
        dlg.exec()

    def toggle_server(self, checked):
        if checked:
            port = self.port_spin.value()
            self.server = QgisMCPServer(port=port, iface=self.iface)
            if self.server.start():
                self.action.setIcon(self._green_logo_icon())
                self.action.setText(f"MCP :{port}")
                self.action.setToolTip(f"MCP server running on :{port} — click to stop")
                self.port_spin.setEnabled(False)
            else:
                self.server = None
                self.action.setChecked(False)
        else:
            if self.server:
                self.server.stop()
                self.server = None
            self.action.setIcon(self._logo_icon())
            self.action.setText("Run MCP")
            self.action.setToolTip("Start MCP server")
            self.port_spin.setEnabled(True)

    def unload(self):
        if self.server:
            self.server.stop()
            self.server = None
        if self.action:
            self.action.triggered.disconnect(self.toggle_server)
            self.iface.removePluginMenu("QGIS MCP", self.action)
            self.action = None
        if self.help_action:
            self.help_action.triggered.disconnect(self._show_help)
            self.iface.removePluginMenu("QGIS MCP", self.help_action)
            self.help_action = None
        if self._toolbar_action:
            self.iface.pluginToolBar().removeAction(self._toolbar_action)
            self._toolbar_action = None
        if hasattr(self, "port_spin"):
            self.port_spin.valueChanged.disconnect(self._save_port)
        if hasattr(self, "autostart_cb"):
            self.autostart_cb.toggled.disconnect(self._save_autostart)


# Plugin entry point
def classFactory(iface):
    return QgisMCPPlugin(iface)
