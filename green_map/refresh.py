"""Actualización de las capas de Green Map: solo las que han cambiado.

Antes, cada N minutos QGIS volvía a descargar todas las capas enteras
(Qgis.AutoRefreshMode.ReloadData), aunque no hubiera cambiado nada. Ahora el
plugin pregunta cada N minutos por las huellas de las capas
(`GET …/projects/{id}/revisions`, una petición pequeña por proyecto, sin
bloquear QGIS) y recarga solo las que cambian: lo editado en la web, en otro
QGIS, en una importación o desde Mergin aparece igual y sin descargas de más.

- Una capa en edición (lápiz) no se recarga: perdería lo que no está guardado.
- Con una API anterior (sin `/revisions`), se vuelve al modo de antes en las
  capas de ese proyecto.
"""

from __future__ import annotations

import json
from collections import defaultdict

from qgis.core import QgsApplication, QgsNetworkAccessManager
from qgis.PyQt.QtCore import QObject, QTimer, QUrl
from qgis.PyQt.QtNetwork import QNetworkReply, QNetworkRequest

from . import api, layers, settings


class RevisionWatcher(QObject):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.check)
        self.known: dict[tuple[str, str], str] = {}
        self.legacy: set[str] = set()
        self.pending: set[str] = set()
        self.reloaded = 0  # para los tests y el registro
        self.set_minutes(settings.refresh_minutes())

    def set_minutes(self, minutes: int) -> None:
        self.minutes = max(0, int(minutes))
        if self.minutes:
            self.timer.start(self.minutes * 60 * 1000)
        else:
            self.timer.stop()
        for layer in layers.green_map_layers():
            self.prepare(layer)

    def prepare(self, layer) -> None:
        """Sin la recarga periódica de QGIS (la hace este vigilante), salvo en
        los proyectos con una API anterior."""
        legacy = layers.project_url(layer) in self.legacy
        layers.set_auto_refresh(layer, self.minutes if legacy else 0)

    def stop(self) -> None:
        self.timer.stop()

    def _by_project(self) -> dict[str, list]:
        grouped = defaultdict(list)
        for layer in layers.green_map_layers():
            url = layers.project_url(layer)
            if url:
                grouped[url].append(layer)
        return grouped

    def check(self) -> None:
        for url, project_layers in self._by_project().items():
            if url in self.legacy or url in self.pending:
                continue
            request = QNetworkRequest(QUrl(api.revisions_url(url)))
            request.setRawHeader(b"Accept", b"application/json")
            authcfg = settings.authcfg()
            if authcfg:
                QgsApplication.authManager().updateNetworkRequest(request, authcfg)
            self.pending.add(url)
            reply = QgsNetworkAccessManager.instance().get(request)
            reply.finished.connect(lambda u=url, r=reply: self._finished(u, r))

    def _finished(self, url: str, reply) -> None:
        self.pending.discard(url)
        status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        content = bytes(reply.readAll())
        error = reply.error()
        reply.deleteLater()
        if status == 404:
            # API anterior: se recargan enteras cada N minutos, como antes.
            self.legacy.add(url)
            for layer in self._by_project().get(url, []):
                self.prepare(layer)
            return
        if error != QNetworkReply.NetworkError.NoError or not status or status >= 400:
            return  # sin red o sin sesión: se vuelve a intentar en la siguiente vuelta
        try:
            revisions = json.loads(content.decode("utf-8")).get("revisions", {})
        except (ValueError, UnicodeDecodeError, AttributeError):
            return
        self.apply(url, revisions)

    def apply(self, url: str, revisions: dict) -> list:
        """Recarga las capas del proyecto cuya huella ha cambiado desde la
        última vez. La primera vez solo se apunta. Devuelve las recargadas."""
        reloaded = []
        for layer in self._by_project().get(url, []):
            key = layer.customProperty(layers.PROP_REVISION, "") or layer.customProperty(layers.PROP_COLLECTION, "")
            current = revisions.get(key)
            if current is None:
                continue
            previous = self.known.get((url, key))
            if previous is not None and previous != current and not layer.isEditable():
                layer.dataProvider().reloadData()
                layer.triggerRepaint()
                reloaded.append(layer)
        for key, value in revisions.items():
            self.known[(url, key)] = value
        self.reloaded += len(reloaded)
        return reloaded
