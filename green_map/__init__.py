"""Complemento «Green Map» para QGIS: conecta QGIS con los proyectos de Green
Map (servicio OGC API Features de green_map_saas_api)."""


def classFactory(iface):  # noqa: N802 (nombre que exige QGIS)
    from .plugin import GreenMapPlugin

    return GreenMapPlugin(iface)
