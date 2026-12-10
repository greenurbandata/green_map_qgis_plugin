"""Carga de las capas de un proyecto (proveedor OAPIF de QGIS) con su
formulario y actualización automática.

- Fuente: `url='<portada OGC del proyecto>' typename='<capa>' authcfg=<id>`,
  lo mismo que crea a mano «Añadir capa WFS / OGC API - Features».
- Formulario: `GET …/collections/{capa}/form?lang=…` (API, ogc_form_service.py):
  nombres visibles, campos de solo lectura y desplegables («Mapa de valores»)
  con el valor que guarda la web.
- Pestañas: si el formulario trae `groups` (riesgos: más de 200 campos), se
  monta en pestañas («Arrastrar y soltar»), con las secciones de la web.
- Formulario avanzado (riesgos: el QML EVRA del cliente): si trae `layout` y
  `widget`/`default` en los campos, form_spec.py pone pestañas y grupos que se
  muestran según otro campo, casillas, números, fechas, selección múltiple,
  valores por defecto y campos calculados.
- Riesgos: con el arbolado y los riesgos del mismo proyecto cargados, una
  relación árbol → evaluaciones (`id` ↔ `id_tree`): la ficha del árbol
  enseña sus evaluaciones y el árbol de una evaluación se elige en el mapa.
- Actualización: cada N minutos QGIS vuelve a pedir los datos
  (Qgis.AutoRefreshMode.ReloadData, QGIS ≥ 3.34), así lo que se borra o cambia
  en la web aparece sin pulsar F5.

Cada capa lleva las propiedades `green_map/project` y `green_map/collection`
para reconocerla después (no duplicarla, actualizar su formulario).

Filtro por zona (2026-12-03): la capa se carga desde
`…/projects/{id}/in/{zona}` (api.scoped_url) y solo baja lo que toca la zona;
`green_map/scope` guarda el nombre de la zona.

Sin conexión (offline.py): QGIS pasa las capas a un GeoPackage y les deja la
propiedad `isOfflineEditable`; no se reconectan ni se recargan mientras tanto.
"""

from __future__ import annotations

from qgis.core import (
    Qgis,
    QgsAttributeEditorContainer,
    QgsAttributeEditorField,
    QgsDataSourceUri,
    QgsEditFormConfig,
    QgsEditorWidgetSetup,
    QgsProject,
    QgsRelation,
    QgsValueMapFieldFormatter,
    QgsVectorLayer,
    QgsWkbTypes,
)

from . import form_spec

PROP_PROJECT = "green_map/project"
PROP_COLLECTION = "green_map/collection"
# Huella de `/revisions` que sigue la capa (las zonas que son puntos, la de `zones`).
PROP_REVISION = "green_map/revision"
# Zona por la que se filtró la capa al cargarla (su nombre), si se filtró.
PROP_SCOPE = "green_map/scope"
# Propiedades que deja QGIS en las capas que pasa a sin conexión.
PROP_OFFLINE = "isOfflineEditable"
PROP_REMOTE_SOURCE = "remoteSource"
PROVIDER = "OAPIF"
# Orden en el panel de capas: puntos arriba, polígonos abajo.
_GEOMETRY_ORDER = {
    QgsWkbTypes.GeometryType.PointGeometry: 0,
    QgsWkbTypes.GeometryType.LineGeometry: 1,
    QgsWkbTypes.GeometryType.PolygonGeometry: 2,
}


def layer_uri(project_url: str, collection_id: str, authcfg: str) -> str:
    uri = QgsDataSourceUri()
    uri.setParam("url", project_url)
    uri.setParam("typename", collection_id)
    uri.setParam("restrictToRequestBBOX", "1")
    if authcfg:
        uri.setAuthConfigId(authcfg)
    return uri.uri(False)


def apply_form(layer: QgsVectorLayer, form: dict) -> int:
    """Aplica el formulario de la API a la capa. Devuelve cuántos campos ha
    configurado."""
    fields = layer.fields()
    config = layer.editFormConfig()
    null_label = form.get("null_label") or "—"
    done = 0
    for field in form.get("fields", []):
        index = fields.indexOf(field["name"])
        if index < 0:
            continue
        layer.setFieldAlias(index, field.get("alias") or field["name"])
        config.setReadOnly(index, bool(field.get("read_only")))
        options = field.get("options") or []
        if field.get("hidden"):
            # Huella del elemento (avisos de conflicto): no se enseña.
            layer.setEditorWidgetSetup(index, QgsEditorWidgetSetup("Hidden", {}))
        elif field.get("widget") and field["widget"].get("widget") != "select":
            pass  # lo pone form_spec.apply_widgets
        elif options:
            entries = []
            if field.get("allow_null", True):
                entries.append({null_label: QgsValueMapFieldFormatter.NULL_VALUE})
            seen = {null_label} if entries else set()
            for option in options:
                label = str(option["label"])
                if label in seen:  # QGIS identifica la opción por su etiqueta
                    label = f"{label} ({option['value']})"
                seen.add(label)
                entries.append({label: str(option["value"])})
            layer.setEditorWidgetSetup(index, QgsEditorWidgetSetup("ValueMap", {"map": entries}))
        elif field.get("suggest"):
            # Texto libre con valores ya usados: «Valores únicos» editable (sugiere
            # los de la capa y deja escribir uno nuevo), como en la web.
            layer.setEditorWidgetSetup(index, QgsEditorWidgetSetup("UniqueValues", {"Editable": True}))
        elif layer.editorWidgetSetup(index).type() in ("ValueMap", "UniqueValues"):
            # Antes tenía desplegable o sugerencias y ahora no: texto libre.
            layer.setEditorWidgetSetup(index, QgsEditorWidgetSetup())
        done += 1
    if form.get("layout"):
        form_spec.apply_layout(config, fields, form["layout"])
    elif form.get("groups"):
        _apply_tabs(config, fields, form["groups"])
    layer.setEditFormConfig(config)
    if any(f.get("widget") for f in form.get("fields", [])):
        form_spec.apply_widgets(layer, form["fields"])
        form_spec.apply_defaults(layer, form["fields"])
        trees = _collection_layer(layer.customProperty(PROP_PROJECT, ""), "vegetation")
        if trees is not None:
            form_spec.resolve_tree_defaults(layer, trees)
    return done


def _apply_tabs(config: QgsEditFormConfig, fields, groups: list[dict]) -> None:
    """Formulario en pestañas («Arrastrar y soltar»), una por grupo de la API,
    con sus campos en orden. Los campos que no están en la capa se saltan."""
    config.clearTabs()
    root = config.invisibleRootContainer()
    for group in groups:
        names = [name for name in group.get("fields", []) if fields.indexOf(name) >= 0]
        if not names:
            continue
        tab = QgsAttributeEditorContainer(str(group.get("name") or ""), root)
        tab.setType(Qgis.AttributeEditorContainerType.Tab)
        for name in names:
            tab.addChildElement(QgsAttributeEditorField(name, fields.indexOf(name), tab))
        config.addTab(tab)
    config.setLayout(Qgis.AttributeFormLayout.DragAndDrop)


def _collection_layer(id_project: int, collection_id: str) -> QgsVectorLayer | None:
    return next(
        (layer for layer in loaded_layers(id_project)
         if layer.customProperty(PROP_COLLECTION, "") == collection_id),
        None,
    )


def risk_relation_id(id_project: int) -> str:
    return f"green_map_{id_project}_tree_risks"


def link_risks_to_trees(id_project: int, name: str) -> QgsRelation | None:
    """Relación arbolado → evaluaciones de riesgo del proyecto (si las dos capas
    están cargadas): la ficha del árbol lista sus evaluaciones y, en la capa de
    riesgos, «Árbol» se elige del arbolado (widget «Referencia a relación»).
    Si ya existe con las mismas capas, no hace nada."""
    trees = _collection_layer(id_project, "vegetation")
    risks = _collection_layer(id_project, "risks")
    if trees is None or risks is None:
        return None
    manager = QgsProject.instance().relationManager()
    rel_id = risk_relation_id(id_project)
    current = manager.relation(rel_id)
    same_layers = current.referencingLayerId() == risks.id() and current.referencedLayerId() == trees.id()
    # Código y especie del árbol vinculado como valor por defecto (form_spec).
    form_spec.resolve_tree_defaults(risks, trees)
    if current.isValid() and same_layers:
        return current
    if current.isValid() or rel_id in manager.relations():
        manager.removeRelation(rel_id)
    relation = QgsRelation()
    relation.setId(rel_id)
    relation.setName(name)
    relation.setReferencingLayer(risks.id())
    relation.setReferencedLayer(trees.id())
    relation.addFieldPair("id_tree", "id")
    if not relation.isValid():
        return None
    manager.addRelation(relation)
    index = risks.fields().indexOf("id_tree")
    if index >= 0:
        risks.setEditorWidgetSetup(index, QgsEditorWidgetSetup("RelationReference", {
            "Relation": rel_id, "AllowNULL": True, "ShowForm": False, "ShowOpenFormButton": True,
            "MapIdentification": True, "ReadOnly": False, "OrderByValue": True,
        }))
    return relation


def set_auto_refresh(layer: QgsVectorLayer, minutes: int) -> None:
    """`minutes` = 0: sin actualización automática (F5 a mano)."""
    if minutes <= 0:
        layer.setAutoRefreshMode(Qgis.AutoRefreshMode.Disabled)
        return
    layer.setAutoRefreshInterval(minutes * 60 * 1000)
    layer.setAutoRefreshMode(Qgis.AutoRefreshMode.ReloadData)


def loaded_layers(id_project: int) -> list[QgsVectorLayer]:
    return [
        layer for layer in QgsProject.instance().mapLayers().values()
        if isinstance(layer, QgsVectorLayer)
        and str(layer.customProperty(PROP_PROJECT, "")) == str(id_project)
    ]


def project_group(name: str):
    root = QgsProject.instance().layerTreeRoot()
    group = root.findGroup(name)
    return group if group is not None else root.insertGroup(0, name)


def _mark(layer: QgsVectorLayer, id_project: int, collection: dict) -> QgsVectorLayer:
    layer.setCustomProperty(PROP_PROJECT, str(id_project))
    layer.setCustomProperty(PROP_COLLECTION, collection["id"])
    revision = (collection.get("x-green-map") or {}).get("revision") or collection["id"]
    layer.setCustomProperty(PROP_REVISION, revision)
    return layer


def create_layer(project_url: str, id_project: int, collection: dict, authcfg: str) -> QgsVectorLayer:
    layer = QgsVectorLayer(
        layer_uri(project_url, collection["id"], authcfg),
        collection.get("title") or collection["id"],
        PROVIDER,
    )
    return _mark(layer, id_project, collection)


LOAD_TIMEOUT_MS = 180_000


def create_layers(project_url: str, id_project: int, collections: list[dict], authcfg: str,
                  scope_label: str = "") -> list:
    """Crea las capas a la vez, una tarea de QGIS por capa, y devuelve
    [(colección, capa)] en el orden pedido. Al crear una capa OAPIF, QGIS hace
    unas siete peticiones seguidas (portada, definición, conformidad, colección,
    primeros elementos y dos OPTIONS): en paralelo, cargar un proyecto pasa de
    sumar todas a tardar poco más que la capa más lenta (2026-12-03).

    La capa se crea en el hilo de la tarea y se pasa al principal antes de
    devolverla. Si una tarea no termina a tiempo, esa capa se crea aquí."""
    from qgis.core import QgsApplication, QgsTask
    from qgis.PyQt.QtCore import QCoreApplication, QElapsedTimer, QEventLoop, QTimer

    results: dict[str, QgsVectorLayer] = {}
    main_thread = QCoreApplication.instance().thread()

    def title(collection) -> str:
        name = collection.get("title") or collection["id"]
        return f"{name} · {scope_label}" if scope_label else name

    def build(task, collection):
        layer = QgsVectorLayer(layer_uri(project_url, collection["id"], authcfg), title(collection), PROVIDER)
        layer.moveToThread(main_thread)
        results[collection["id"]] = layer
        return True

    tasks = []
    for collection in collections:
        task = QgsTask.fromFunction(f"Green Map: {collection.get('title') or collection['id']}",
                                    build, collection=collection, flags=QgsTask.Flag.Silent)
        tasks.append(task)
        QgsApplication.taskManager().addTask(task)

    loop = QEventLoop()
    clock = QElapsedTimer()
    clock.start()
    timer = QTimer()
    timer.timeout.connect(lambda: loop.quit() if (len(results) == len(collections)
                                                  or clock.elapsed() > LOAD_TIMEOUT_MS) else None)
    timer.start(25)
    loop.exec()
    timer.stop()

    out = []
    for collection in collections:
        layer = results.get(collection["id"])
        if layer is None:
            layer = QgsVectorLayer(layer_uri(project_url, collection["id"], authcfg), title(collection), PROVIDER)
        _mark(layer, id_project, collection)
        if scope_label:
            layer.setCustomProperty(PROP_SCOPE, scope_label)
        out.append((collection, layer))
    return out


def add_to_project(layers: list[QgsVectorLayer], group_name: str) -> None:
    """Añade las capas al grupo del proyecto: puntos arriba, polígonos abajo."""
    group = project_group(group_name)
    layers = sorted(layers, key=lambda lyr: _GEOMETRY_ORDER.get(lyr.geometryType(), 3))
    for layer in layers:
        QgsProject.instance().addMapLayer(layer, False)
    for position, layer in enumerate(layers):
        group.insertLayer(position, layer)


# --- reconexión al abrir un proyecto de QGIS ---------------------------------------
def is_offline(layer: QgsVectorLayer) -> bool:
    """Capa pasada a sin conexión (GeoPackage local)."""
    return bool(layer.customProperty(PROP_OFFLINE, False))


def green_map_layers() -> list[QgsVectorLayer]:
    """Capas de Green Map del proyecto de QGIS abierto (de cualquier proyecto),
    conectadas al servicio (no las que están sin conexión)."""
    return [
        layer for layer in QgsProject.instance().mapLayers().values()
        if isinstance(layer, QgsVectorLayer) and layer.customProperty(PROP_PROJECT, "") != ""
        and not is_offline(layer)
    ]


def offline_layers() -> list[QgsVectorLayer]:
    """Capas de Green Map que están sin conexión."""
    return [
        layer for layer in QgsProject.instance().mapLayers().values()
        if isinstance(layer, QgsVectorLayer) and layer.customProperty(PROP_PROJECT, "") != ""
        and is_offline(layer)
    ]


def remote_url(layer: QgsVectorLayer) -> str:
    """Servicio del que viene una capa, también si está sin conexión."""
    if is_offline(layer):
        return QgsDataSourceUri(str(layer.customProperty(PROP_REMOTE_SOURCE, ""))).param("url") or ""
    return project_url(layer)


def needs_reconnect(layer: QgsVectorLayer, authcfg: str) -> bool:
    """La capa usa otra autenticación (sesión anterior o de otro equipo) o no
    se pudo abrir."""
    return QgsDataSourceUri(layer.source()).authConfigId() != authcfg or not layer.isValid()


def project_url(layer: QgsVectorLayer) -> str:
    """Dirección del proyecto en el servicio OGC (`…/ogc/projects/{id}`), la
    misma con la que se creó la capa."""
    return QgsDataSourceUri(layer.source()).param("url") or ""


def reconnect(layer: QgsVectorLayer, authcfg: str) -> None:
    """Misma capa con la autenticación de la sesión actual."""
    uri = QgsDataSourceUri(layer.source())
    uri.setAuthConfigId(authcfg)
    layer.setDataSource(uri.uri(False), layer.name(), PROVIDER)


# --- «Abrir en Green Map» ------------------------------------------------------------
ACTION_NAME = "Green Map"


def add_web_action(layer: QgsVectorLayer, web_url: str, title: str) -> None:
    """Acción sobre un elemento (clic derecho en «Identificar», formulario)
    que abre su ficha en la web: `<web>/?gm_project=…&gm_layer=…&gm_id=…`."""
    from qgis.core import QgsAction

    manager = layer.actions()
    for action in manager.actions():
        if action.shortTitle() == ACTION_NAME:
            manager.removeAction(action.id())
    if not web_url:
        return
    project = layer.customProperty(PROP_PROJECT, "")
    collection = layer.customProperty(PROP_COLLECTION, "")
    command = (f"{web_url.rstrip('/')}/?gm_project={project}&gm_layer={collection}"
               "&gm_id=[% \"id\" %]")
    action = QgsAction(Qgis.AttributeActionType.OpenUrl, title, command, "", False, ACTION_NAME,
                       {"Feature", "Canvas", "Field"})
    manager.addAction(action)



# Se reconoce por la orden (el título va en el idioma de QGIS).
HISTORY_COMMAND = ("from green_map import history; "
                   "history.show_history('[% @layer_id %]', '[% \"id\" %]')")


def add_history_action(layer: QgsVectorLayer, title: str) -> None:
    """Acción «Historial» (history.py): quién cambió el elemento y cuándo.
    Pasa también a la copia sin conexión (QGIS copia las acciones)."""
    from qgis.core import QgsAction

    manager = layer.actions()
    for action in manager.actions():
        if "from green_map import history" in action.command():
            manager.removeAction(action.id())
    action = QgsAction(Qgis.AttributeActionType.GenericPython, title, HISTORY_COMMAND, "", False,
                       title, {"Feature", "Canvas", "Field"})
    manager.addAction(action)

# --- mapas base ---------------------------------------------------------------------
BASEMAPS = {
    "osm": ("OpenStreetMap",
            "type=xyz&url=https://tile.openstreetmap.org/{z}/{x}/{y}.png&zmin=0&zmax=19"),
    "pnoa": ("Ortofoto PNOA (IGN)",
             "type=xyz&url=https://tms-pnoa-ma.idee.es/1.0.0/pnoa-ma/{z}/{x}/{-y}.jpeg&zmin=0&zmax=20"),
}


def add_basemap(kind: str):
    """Añade el mapa base debajo de todo. Devuelve la capa o None."""
    from qgis.core import QgsRasterLayer

    if kind not in BASEMAPS:
        return None
    name, source = BASEMAPS[kind]
    existing = QgsProject.instance().mapLayersByName(name)
    if existing:
        return existing[0]
    layer = QgsRasterLayer(source, name, "wms")
    if not layer.isValid():
        return None
    QgsProject.instance().addMapLayer(layer, False)
    root = QgsProject.instance().layerTreeRoot()
    root.insertLayer(len(root.children()), layer)
    return layer
