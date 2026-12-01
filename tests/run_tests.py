"""Tests del complemento con el Python de QGIS, sin interfaz:

    "C:\\Program Files\\QGIS 3.44.8\\bin\\python-qgis-ltr.bat" tests\\run_tests.py

Opcional: `--api http://127.0.0.1:8765/api/v1` prueba también contra un
servicio OGC de Green Map (lista de proyectos, capas OAPIF y formularios). No
uses la API de producción: los tests solo leen, pero cargan todas las capas.
"""

from __future__ import annotations

import os
import sys
import tempfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Perfil temporal: los tests no tocan los ajustes ni el almacén de
# contraseñas del QGIS del usuario.
_PROFILE = tempfile.mkdtemp(prefix="green_map_tests_")
os.environ["QGIS_CUSTOM_CONFIG_PATH"] = _PROFILE
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from qgis.core import QgsApplication, QgsProject, QgsVectorLayer  # noqa: E402

APP = QgsApplication([], False, _PROFILE)
APP.initQgis()

from qgis.gui import QgsGui  # noqa: E402

QgsGui.editorWidgetRegistry().initEditors()

from qgis.PyQt.QtCore import QCoreApplication, QEventLoop, QTimer  # noqa: E402
from qgis.PyQt.QtNetwork import QTcpSocket  # noqa: E402

from green_map import auth, layers  # noqa: E402

API = sys.argv[sys.argv.index("--api") + 1] if "--api" in sys.argv else None


def _wait(predicate, timeout_ms=5000):
    loop = QEventLoop()
    timer = QTimer()
    timer.timeout.connect(lambda: loop.quit() if predicate() else None)
    timer.start(20)
    QTimer.singleShot(timeout_ms, loop.quit)
    loop.exec()
    timer.stop()
    return predicate()


def _post(port: int, body: str, path: str = "/callback") -> str:
    socket = QTcpSocket()
    socket.connectToHost("127.0.0.1", port)
    assert socket.waitForConnected(2000)
    data = body.encode()
    socket.write(
        f"POST {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/x-www-form-urlencoded\r\n"
        f"Content-Length: {len(data)}\r\n\r\n".encode() + data
    )
    socket.flush()
    response = b""
    _wait(lambda: socket.bytesAvailable() > 0 or socket.state() == QTcpSocket.SocketState.UnconnectedState, 3000)
    for _ in range(20):
        response += bytes(socket.readAll())
        if b"</html>" in response:
            break
        socket.waitForReadyRead(100)
    return response.decode("utf-8", "replace")


# --- inicio de sesión desde el navegador ----------------------------------------
def test_parse_http_request_waits_for_the_whole_body():
    head = b"POST /callback HTTP/1.1\r\nContent-Length: 11\r\n\r\n"
    assert auth.parse_http_request(head + b"state=a") is None
    assert auth.parse_http_request(head + b"state=a&x=1") == ("POST", "/callback", {"state": "a", "x": "1"})
    assert auth.parse_http_request(b"GET /x?a=b HTTP/1.1\r\n") is None
    assert auth.parse_http_request(b"GET /x?a=b HTTP/1.1\r\n\r\n") == ("GET", "/x", {"a": "b"})


def test_browser_login_receives_the_token():
    flow = auth.BrowserLogin()
    got = {}
    flow.succeeded.connect(lambda fields: got.update(fields))
    url = flow.start("https://app.example.test/", open_browser=False)
    assert url.startswith(f"https://app.example.test/qgis/authorize?port={flow.port}&state=")
    assert "client=QGIS+3." in url
    # Otro estado (otra página): se rechaza y se sigue esperando.
    page = _post(flow.port, "state=wrong&token=gm_x&api_url=https://api.example.test/api/v1")
    assert "400 Bad Request" in page and not got
    page = _post(flow.port, f"state={flow.state}&token=gm_abc&api_url=https://api.example.test/api/v1"
                            "&email=ana%40example.test&expires_at=2027-02-25T10:00:00Z")
    assert "200 OK" in page and "QGIS" in page
    assert _wait(lambda: bool(got))
    assert got["token"] == "gm_abc" and got["email"] == "ana@example.test"
    # Después ya no escucha.
    assert not flow.server.isListening()


def test_browser_login_cancelled_on_the_web():
    flow = auth.BrowserLogin()
    reasons = []
    flow.failed.connect(reasons.append)
    flow.start("https://app.example.test", open_browser=False)
    assert "200 OK" in _post(flow.port, f"state={flow.state}&error=access_denied")
    assert _wait(lambda: reasons == ["denied"])


def test_browser_login_only_accepts_the_callback_post():
    flow = auth.BrowserLogin()
    flow.start("https://app.example.test", open_browser=False)
    assert "404 Not Found" in _post(flow.port, f"state={flow.state}&token=gm_a&api_url=http://x", path="/other")
    flow.cancel()
    assert not flow.server.isListening()


def test_credentials_go_to_the_qgis_auth_store():
    manager = QgsApplication.authManager()
    if not manager.masterPasswordIsSet():
        manager.setMasterPassword("tests-master-password", True)
    config_id = auth.save_credentials("ana@example.test", "gm_first")
    from qgis.core import QgsAuthMethodConfig

    stored = QgsAuthMethodConfig()
    manager.loadAuthenticationConfig(config_id, stored, True)
    assert stored.method() == "Basic" and stored.config("password") == "gm_first"
    # Volver a iniciar sesión reutiliza la misma configuración.
    assert auth.save_credentials("ana@example.test", "gm_second", config_id) == config_id
    manager.loadAuthenticationConfig(config_id, stored, True)
    assert stored.config("password") == "gm_second"
    auth.remove_credentials(config_id)
    assert config_id not in manager.configIds()


# --- capas y formularios ------------------------------------------------------
FORM = {
    "null_label": "(sin valor)",
    "fields": [
        {"name": "id", "alias": "ID", "read_only": True, "options": None, "allow_null": True},
        {"name": "type", "alias": "Tipo de elemento", "read_only": False, "allow_null": False,
         "options": [{"value": "Árbol", "label": "Árbol"}, {"value": "Palmera", "label": "Palmera"}]},
        {"name": "status", "alias": "Estado", "read_only": False, "allow_null": True,
         "options": [{"value": "good", "label": "Bueno"}, {"value": "bad", "label": "Bueno"}]},
        {"name": "id_zone", "alias": "Zona", "read_only": False, "allow_null": True,
         "options": [{"value": "5", "label": "Norte"}]},
        {"name": "tree_code", "alias": "Código del árbol", "read_only": True, "options": None},
        {"name": "missing", "alias": "No está en la capa", "read_only": False, "options": None},
    ],
}


def _memory_layer():
    return QgsVectorLayer(
        "Point?crs=EPSG:4326&field=id:integer&field=type:string&field=status:string"
        "&field=id_zone:integer&field=tree_code:string", "veg", "memory")


def test_apply_form_sets_aliases_dropdowns_and_read_only_fields():
    layer = _memory_layer()
    assert layers.apply_form(layer, FORM) == 5
    fields = layer.fields()
    assert fields.field("type").alias() == "Tipo de elemento"
    setup = layer.editorWidgetSetup(fields.indexOf("type"))
    assert setup.type() == "ValueMap"
    assert setup.config()["map"] == [{"Árbol": "Árbol"}, {"Palmera": "Palmera"}]
    status = layer.editorWidgetSetup(fields.indexOf("status")).config()["map"]
    from qgis.core import QgsValueMapFieldFormatter

    assert status[0] == {"(sin valor)": QgsValueMapFieldFormatter.NULL_VALUE}
    assert status[1:] == [{"Bueno": "good"}, {"Bueno (bad)": "bad"}]
    config = layer.editFormConfig()
    assert config.readOnly(fields.indexOf("id")) and config.readOnly(fields.indexOf("tree_code"))
    assert not config.readOnly(fields.indexOf("type"))
    # Sin opciones la segunda vez: vuelve a texto libre.
    layers.apply_form(layer, {"fields": [{"name": "id_zone", "alias": "Zona", "options": []}]})
    assert layer.editorWidgetSetup(fields.indexOf("id_zone")).type() != "ValueMap"


def test_form_groups_become_tabs():
    from qgis.core import Qgis

    layer = _memory_layer()
    form = {"fields": FORM["fields"], "groups": [
        {"name": "Árbol y vinculación", "fields": ["id", "tree_code", "missing"]},
        {"name": "Datos generales", "fields": ["type", "status"]},
        {"name": "Vacía", "fields": ["missing"]},
    ]}
    layers.apply_form(layer, form)
    config = layer.editFormConfig()
    assert config.layout() == Qgis.AttributeFormLayout.DragAndDrop
    tabs = config.tabs()
    assert [tab.name() for tab in tabs] == ["Árbol y vinculación", "Datos generales"]
    assert [child.name() for child in tabs[0].children()] == ["id", "tree_code"]
    assert [child.name() for child in tabs[1].children()] == ["type", "status"]
    # Otra vez: no se duplican.
    layers.apply_form(layer, form)
    assert len(layer.editFormConfig().tabs()) == 2


def test_risks_are_related_to_their_trees():
    project = QgsProject.instance()
    project.clear()
    trees = QgsVectorLayer("Point?crs=EPSG:4326&field=id:integer&field=tree_code:string", "arbolado", "memory")
    risks = QgsVectorLayer("Point?crs=EPSG:4326&field=id:integer&field=id_tree:integer", "riesgos", "memory")
    assert layers.link_risks_to_trees(3, "Evaluaciones de riesgo") is None
    for layer, cid in ((trees, "vegetation"), (risks, "risks")):
        layer.setCustomProperty(layers.PROP_PROJECT, "3")
        layer.setCustomProperty(layers.PROP_COLLECTION, cid)
    layers.add_to_project([trees], "Alzira")
    assert layers.link_risks_to_trees(3, "Evaluaciones de riesgo") is None  # sin riesgos
    layers.add_to_project([risks], "Alzira")
    relation = layers.link_risks_to_trees(3, "Evaluaciones de riesgo")
    assert relation is not None and relation.isValid()
    assert relation.referencedLayerId() == trees.id() and relation.referencingLayerId() == risks.id()
    assert relation.fieldPairs() == {"id_tree": "id"}
    setup = risks.editorWidgetSetup(risks.fields().indexOf("id_tree"))
    assert setup.type() == "RelationReference" and setup.config()["Relation"] == relation.id()
    # Otra vez: la misma relación, sin duplicar.
    layers.link_risks_to_trees(3, "Evaluaciones de riesgo")
    assert list(project.relationManager().relations()) == [layers.risk_relation_id(3)]
    project.clear()


def test_auto_refresh_reloads_the_data():
    from qgis.core import Qgis

    layer = _memory_layer()
    layers.set_auto_refresh(layer, 5)
    assert layer.autoRefreshInterval() == 300000
    assert layer.autoRefreshMode() == Qgis.AutoRefreshMode.ReloadData
    layers.set_auto_refresh(layer, 0)
    assert layer.autoRefreshMode() == Qgis.AutoRefreshMode.Disabled


def test_layer_uri_is_the_oapif_connection():
    uri = layers.layer_uri("https://api.example.test/api/v1/ogc/projects/3", "vegetation", "abc1234")
    from qgis.core import QgsDataSourceUri

    parsed = QgsDataSourceUri(uri)
    assert parsed.param("url") == "https://api.example.test/api/v1/ogc/projects/3", uri
    assert parsed.param("typename") == "vegetation"
    assert parsed.authConfigId() == "abc1234"


def test_layers_are_grouped_points_on_top():
    project = QgsProject.instance()
    project.clear()
    polygon = QgsVectorLayer("Polygon?crs=EPSG:4326", "zonas", "memory")
    point = QgsVectorLayer("Point?crs=EPSG:4326", "arbolado", "memory")
    for layer, cid in ((polygon, "green_zones"), (point, "vegetation")):
        layer.setCustomProperty(layers.PROP_PROJECT, "3")
        layer.setCustomProperty(layers.PROP_COLLECTION, cid)
    layers.add_to_project([polygon, point], "Alzira")
    group = project.layerTreeRoot().findGroup("Alzira")
    assert [node.name() for node in group.children()] == ["arbolado", "zonas"]
    assert {lyr.name() for lyr in layers.loaded_layers(3)} == {"arbolado", "zonas"}
    assert layers.loaded_layers(4) == []
    project.clear()


def test_build_makes_the_zip_and_the_repository():
    import zipfile

    import build

    out = Path(tempfile.mkdtemp(prefix="green_map_build_"))
    archive = build.build_zip(out)
    names = zipfile.ZipFile(archive).namelist()
    assert "green_map/metadata.txt" in names and "green_map/__init__.py" in names
    assert not [n for n in names if "__pycache__" in n]
    xml = build.build_repository(out, "https://app.example.test/qgis-plugin/").read_text(encoding="utf-8")
    version = build.metadata()["version"]
    # El nombre fija el identificador en QGIS (antes del primer punto = carpeta del paquete);
    # la versión va en la URL para que QGIS no reutilice un ZIP viejo de su caché.
    assert "<file_name>green_map.zip</file_name>" in xml
    assert f"<download_url>https://app.example.test/qgis-plugin/green_map.zip?v={version}</download_url>" in xml
    assert '<pyqgis_plugin name="Green Map"' in xml


# --- simbología, etiquetas y acciones (0.2.0) -----------------------------------
SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
       '<circle cx="12" cy="12" r="5" fill="#18ff00" stroke="#232323"/></svg>')
PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="


def test_categorized_style_with_svg_and_image_markers():
    from qgis.core import QgsCategorizedSymbolRenderer, QgsRasterMarkerSymbolLayer, QgsSvgMarkerSymbolLayer

    from green_map import styles

    layer = _memory_layer()
    doc = {"renderer": "categorized", "field": "type", "label_field": "tree_code",
           "default": {"type": "svg", "svg": SVG, "size": 24},
           "categories": [
               {"value": "Árbol", "label": "Árbol", "symbol": {"type": "svg", "svg": SVG, "size": 24}},
               {"value": "Palmera", "label": "Palmera", "symbol": {"type": "image", "png": PNG, "size": 30}},
           ]}
    assert styles.apply_style(layer, doc)
    renderer = layer.renderer()
    assert isinstance(renderer, QgsCategorizedSymbolRenderer) and renderer.classAttribute() == "type"
    cats = renderer.categories()
    assert [c.value() for c in cats] == ["Árbol", "Palmera", ""]  # el último: resto de valores
    svg_layer = cats[0].symbol().symbolLayer(0)
    assert isinstance(svg_layer, QgsSvgMarkerSymbolLayer) and svg_layer.path().startswith("base64:")
    assert svg_layer.size() == 24
    raster = cats[1].symbol().symbolLayer(0)
    assert isinstance(raster, QgsRasterMarkerSymbolLayer) and raster.size() == 30
    image = QgsApplication.svgCache().svgAsImage(svg_layer.path(), 24, svg_layer.fillColor(),
                                                 svg_layer.strokeColor(), 1, 1)[0]
    assert not image.isNull()


def test_fill_and_line_styles():
    from qgis.core import QgsSingleSymbolRenderer, QgsSymbolLayer

    from green_map import styles

    polygon = QgsVectorLayer("Polygon?crs=EPSG:4326&field=name:string", "zv", "memory")
    assert styles.apply_style(polygon, {"renderer": "single", "label_field": "name", "default": {
        "type": "fill", "fill": "#6af4ac", "fill_opacity": 0.16, "stroke": "#00c38f",
        "stroke_opacity": 0.95, "stroke_width_px": 1.5}})
    fill = polygon.renderer().symbol().symbolLayer(0)
    assert isinstance(polygon.renderer(), QgsSingleSymbolRenderer)
    assert fill.color().name() == "#6af4ac" and abs(fill.color().alphaF() - 0.16) < 0.01
    line = QgsVectorLayer("LineString?crs=EPSG:4326&field=diameter_mm:double", "tub", "memory")
    assert styles.apply_style(line, {"renderer": "single", "default": {
        "type": "line", "color": "#1e3a8a", "opacity": 0.9, "width_px": 3,
        "width_expression": 'CASE WHEN "diameter_mm" <= 16 THEN 2 ELSE 7 END'}})
    stroke = line.renderer().symbol().symbolLayer(0)
    assert stroke.dataDefinedProperties().isActive(QgsSymbolLayer.Property.StrokeWidth)
    # Un símbolo de puntos no vale para una capa de líneas: se queda el de QGIS.
    assert not styles.apply_style(line, {"renderer": "single", "default": {"type": "svg", "svg": SVG}})


def test_labels_follow_the_label_field():
    from green_map import styles

    layer = _memory_layer()
    styles.apply_style(layer, {"renderer": "single", "label_field": "tree_code",
                               "default": {"type": "marker", "fill": "#000000", "stroke": "#ffffff", "size": 8}})
    assert styles.set_labels(layer, True) and layer.labelsEnabled()
    assert layer.labeling().settings().fieldName == "tree_code"
    styles.set_labels(layer, False)
    assert not layer.labelsEnabled()
    assert not styles.set_labels(_memory_layer(), True)


def test_open_in_web_action():
    layer = _memory_layer()
    layer.setCustomProperty(layers.PROP_PROJECT, "3")
    layer.setCustomProperty(layers.PROP_COLLECTION, "vegetation")
    layers.add_web_action(layer, "https://app.example.test/", "Abrir en Green Map")
    layers.add_web_action(layer, "https://app.example.test/", "Abrir en Green Map")  # sin duplicar
    actions = layer.actions().actions()
    assert len(actions) == 1
    assert actions[0].command() == ('https://app.example.test/?gm_project=3&gm_layer=vegetation'
                                    '&gm_id=[% "id" %]')
    assert "Feature" in actions[0].actionScopes()


def test_reconnect_changes_only_the_authentication():
    from qgis.core import QgsDataSourceUri

    uri = layers.layer_uri("http://127.0.0.1:9/api/v1/ogc/projects/3", "vegetation", "old1234")
    layer = QgsVectorLayer(uri, "Arbolado", "OAPIF")  # no válida: no hay servidor
    layer.setCustomProperty(layers.PROP_PROJECT, "3")
    assert layers.needs_reconnect(layer, "new5678")
    layers.reconnect(layer, "new5678")
    parsed = QgsDataSourceUri(layer.source())
    assert parsed.authConfigId() == "new5678" and parsed.param("typename") == "vegetation"
    # Con su dirección se vuelve a pedir el formulario tras iniciar sesión.
    assert layers.project_url(layer) == "http://127.0.0.1:9/api/v1/ogc/projects/3"


def test_basemap_goes_to_the_bottom():
    project = QgsProject.instance()
    project.clear()
    project.addMapLayer(QgsVectorLayer("Point?crs=EPSG:4326", "arbolado", "memory"))
    base = layers.add_basemap("osm")
    assert base is not None and base.isValid()
    assert project.layerTreeRoot().children()[-1].name() == "OpenStreetMap"
    assert layers.add_basemap("osm") is base  # no se duplica
    assert layers.add_basemap("nope") is None
    project.clear()


def test_save_error_messages():
    from green_map.errors import save_error_message

    body = b'{"detail": "x", "code": "ogc_read_only_field", "params": {"field": "tree_code"}}'
    assert "tree_code" in save_error_message(400, body)
    assert "status" in save_error_message(400, b'{"code": "invalid_value", "params": {"field": "status"}}')
    assert save_error_message(400, b'{"detail": "Algo concreto"}') == "Algo concreto"
    assert "500" in save_error_message(500, b"<html>")


def test_save_error_watcher_reads_the_api_reply():
    """Servidor local que rechaza un PATCH como la API: el aviso lleva su motivo
    y quien hizo la petición puede seguir leyendo la respuesta."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from qgis.core import QgsNetworkAccessManager
    from qgis.PyQt.QtCore import QByteArray, QUrl
    from qgis.PyQt.QtNetwork import QNetworkRequest

    from green_map.errors import SaveErrorWatcher

    class Handler(BaseHTTPRequestHandler):
        def do_PATCH(self):  # noqa: N802
            body = b'{"detail": "x", "code": "invalid_value", "params": {"field": "height"}}'
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}/api/v1"
    watcher = SaveErrorWatcher()
    watcher.set_api_url(base)
    messages = []
    watcher.failed.connect(messages.append)
    reply = QgsNetworkAccessManager.instance().sendCustomRequest(
        QNetworkRequest(QUrl(f"{base}/ogc/projects/3/collections/vegetation/items/1")),
        QByteArray(b"PATCH"), QByteArray(b"{}"))
    assert _wait(lambda: bool(messages) and reply.isFinished(), 15000), (messages, reply.error())
    assert b"invalid_value" in bytes(reply.readAll())
    assert "height" in messages[0]
    watcher.stop()
    server.shutdown()
    server.server_close()


# --- importar datos (0.3.0) ---------------------------------------------------------
def _furniture_layer(crs="EPSG:25830"):
    from qgis.core import QgsFeature, QgsGeometry, QgsPointXY

    layer = QgsVectorLayer(f"Point?crs={crs}&field=tipo:string&field=mat:string&field=notas:string",
                           "mobiliario_propio", "memory")
    feats = []
    for i, (x, y, tipo) in enumerate([(718000, 4338000, "Banco"), (718050, 4338020, "Papelera")]):
        f = QgsFeature(layer.fields())
        f.setAttributes([tipo, "Madera", f"nota {i}"])
        f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(x, y)))
        feats.append(f)
    layer.dataProvider().addFeatures(feats)
    layer.updateExtents()
    return layer


def test_export_layer_reprojects_to_wgs84_and_respects_the_selection():
    import os

    from green_map import importer

    layer = _furniture_layer()
    path = importer.export_layer(layer)
    exported = QgsVectorLayer(path, "x", "ogr")
    assert exported.featureCount() == 2 and exported.crs().authid() == "EPSG:4326"
    point = next(exported.getFeatures()).geometry().asPoint()
    assert -1.0 < point.x() < 0.0 and 39.0 < point.y() < 40.0, point
    layer.selectByIds([next(layer.getFeatures()).id()])
    path = importer.export_layer(layer, selected_only=True)
    assert QgsVectorLayer(path, "x", "ogr").featureCount() == 1
    layer.removeSelection()
    try:
        importer.export_layer(layer, selected_only=True)
        raise AssertionError("debía fallar sin selección")
    except importer.ExportError as exc:
        assert str(exc) == "no_selection"


def test_geometry_and_mapping_helpers():
    from green_map import importer

    points = _furniture_layer()
    polygons = QgsVectorLayer("Polygon?crs=EPSG:4326", "p", "memory")
    table = QgsVectorLayer("None?field=nombre:string", "t", "memory")
    assert importer.geometry_matches(points, "POINT") and not importer.geometry_matches(points, "MULTIPOLYGON")
    assert importer.geometry_matches(polygons, "MULTIPOLYGON") and importer.geometry_matches(table, None)
    assert not importer.geometry_matches(table, "POINT")
    preview = {"columns": ["tipo", "mat", "notas"], "suggestions": [
        {"field_name": "type", "column": "tipo", "required": True, "label": "Tipo"},
        {"field_name": "material", "column": None, "required": False, "label": "Material"},
        {"field_name": "observations", "column": None, "required": False, "label": "Observaciones"}]}
    # Lo recordado manda, salvo columnas que ya no existen.
    mapping = importer.initial_mapping(preview, {"material": "mat", "observations": "borrada"})
    assert mapping == {"type": "tipo", "material": "mat", "observations": None}
    assert importer.missing_required(preview, {"type": None}) == ["Tipo"]
    importer.save_mapping(points, "furniture", mapping)
    assert importer.saved_mapping(points, "furniture") == mapping
    assert importer.saved_mapping(points, "surfaces") == {}
    text = importer.report({"inserted": 3, "failed": 1, "errors": [{"row": 4, "error": "Tipo vacío"}],
                            "warnings": [{"row": 0, "warning": "Zona por posición"}]}, tr_es)
    assert "3" in text and "Fila 5: Tipo vacío" in text and "Fila 1: Zona por posición" in text


def tr_es(key, **params):
    from green_map.i18n import STRINGS

    return STRINGS[key]["es"].format(**params)


def test_import_against_api():
    if not API:
        print("   (sin --api: se omite)")
        return
    import os
    import urllib.request

    from green_map import api, importer

    project = api.projects(API, "")[0]
    tables = {t["key"]: t for t in api.import_tables(project["url"], "", "es")}
    assert "furniture" in tables and tables["furniture"]["geometry_type"] == "POINT"
    layer = _furniture_layer()
    path = importer.export_layer(layer)
    try:
        preview = api.import_preview(project["url"], "furniture", path, "", "es")
    finally:
        os.remove(path)
    assert preview["row_count"] == 2 and preview["geometry_from_file"] is True
    mapping = importer.initial_mapping(preview, {})
    mapping.update({"type": "tipo", "material": "mat", "observations": "notas"})
    api.import_mapping(project["url"], preview["import_id"], mapping, "")
    result = api.import_confirm(project["url"], preview["import_id"], "", "es")
    assert result["inserted"] == 2 and result["failed"] == 0, result
    root = API.rsplit("/api/v1", 1)[0]
    imported = __import__("json").loads(urllib.request.urlopen(f"{root}/__imported").read())
    rows = [r for r in imported if r["table"] == "furniture"][-2:]
    assert [r["type"] for r in rows] == ["Banco", "Papelera"] and rows[0]["material"] == "Madera"
    geom = rows[0].get("geometry") or rows[0].get("geom")
    lon, lat = geom["coordinates"][:2]
    assert -1.0 < lon < 0.0 and 39.0 < lat < 40.0, geom
    print(f"   importados: {[(r['type'], r['observations']) for r in rows]}, geom={geom['type']}")


# --- contra un servicio de Green Map (opcional) ---------------------------------------
def test_against_api():
    if not API:
        print("   (sin --api: se omite)")
        return
    from green_map import api

    projects = api.projects(API, "")
    assert projects, "la API no devuelve proyectos"
    project = projects[0]
    collections = api.collections(project["url"], "")
    assert collections
    loaded = []
    for collection in collections:
        layer = layers.create_layer(project["url"], project["id"], collection, "")
        assert layer.isValid(), f"capa no válida: {collection['id']}"
        form = api.layer_form(project["url"], collection["id"], "", "es")
        configured = layers.apply_form(layer, form)
        from green_map import styles
        style = api.layer_style(project["url"], collection["id"], "", "es")
        styled = styles.apply_style(layer, style)
        widgets = {f.name(): layer.editorWidgetSetup(i).type() for i, f in enumerate(layer.fields())}
        features = layer.featureCount()
        loaded.append(layer)
        print(f"   {collection['id']}: {features} elementos, {configured} campos, "
              f"desplegables={[n for n, w in widgets.items() if w == 'ValueMap']}, "
              f"estilo={styled} ({style['renderer']}, {len(style['categories'])} categorías)")
    layers.add_to_project(loaded, project["name"])


def main() -> int:
    tests = [(name, fn) for name, fn in globals().items() if name.startswith("test_") and callable(fn)]
    failures = 0
    for name, fn in tests:
        try:
            fn()
            print(f"ok    {name}")
        except Exception:  # noqa: BLE001
            failures += 1
            print(f"FALLO {name}")
            traceback.print_exc()
    print(f"\n{len(tests) - failures} ok, {failures} fallos")
    QCoreApplication.processEvents()
    return 1 if failures else 0


if __name__ == "__main__":
    code = main()
    APP.exitQgis()
    sys.exit(code)



