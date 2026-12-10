# Green Map para QGIS — complemento

Complemento de QGIS (Python + PyQt) que conecta QGIS con los proyectos de Green Map: inicio de sesión desde el navegador, lista de proyectos y capas del servicio OGC API Features de `green_map_saas_api` con sus formularios. Detalle en `README.md`.

## Estructura

```
green_map/          # el paquete que se instala en QGIS (lo que va en el ZIP)
├── metadata.txt    # versión, QGIS mínimo (3.34), descripción
├── plugin.py       # botón y menú «Web» → panel
├── dock.py         # panel: sesión, proyecto, capas, actualización
├── auth.py         # inicio de sesión por 127.0.0.1 y almacén de QGIS
├── api.py          # peticiones (QgsBlockingNetworkRequest + authcfg)
├── layers.py       # capas OAPIF (creadas en paralelo), formularios (ValueMap), mapa base, reconexión, acción web
├── refresh.py      # recarga solo de las capas que cambian (huellas de /revisions)
├── conflicts.py    # avisos de conflicto (gm_version) mientras editas y al guardar
├── offline.py      # sin conexión: GeoPackage con QgsOfflineEditing y subida con la API
├── history.py      # ventana «Historial» de un elemento (acción de la capa)
├── styles.py       # simbología y etiquetas desde /style
├── importer.py     # importar una capa: exportar, mapeo recordado, informe
├── import_dialog.py # diálogo «Importar datos»
├── errors.py       # errores de guardado legibles (preprocesador de respuestas)
├── form_helper.py  # bocadillos del campo «Árbol» y ocultar el formulario al elegir en el mapa
├── form_spec.py    # formulario avanzado (riesgos): controles, grupos con visibilidad, listas y valores por defecto
├── ui.py           # aspecto del panel: acento verde, estado de sesión, iconos de capa
├── settings.py     # QgsSettings «green_map/»
└── i18n.py         # textos es/en/va (QGIS llama «ca» al valenciano)
tests/run_tests.py  # tests sin interfaz con el Python de QGIS
build.py            # green_map.zip + plugins.xml (descarga con ?v=<versión>)
```

## Comandos

| Tarea | Comando |
|---|---|
| Tests | `& "C:\Program Files\QGIS 3.44.8\bin\python-qgis-ltr.bat" tests\run_tests.py` (añade `--api <url>/api/v1` para probar contra un servicio de pruebas) |
| Empaquetar | `python build.py --base-url https://<web>/qgis-plugin --out dist` |

## Convenciones y restricciones

- Compatible con QGIS ≥ 3.34 (enums de Qt con nombre completo: `Qt.ItemFlag.ItemIsEnabled`, válidos en Qt5 y Qt6).
- Textos visibles siempre con `tr()` de `i18n.py`, en los tres idiomas. Las etiquetas de los formularios no van aquí: las da la API (`/collections/{capa}/form?lang=`).
- El token solo se guarda en el almacén cifrado de QGIS (`QgsAuthManager`), nunca en `QgsSettings` ni en el proyecto.
- El contrato con la API (`/api/v1/ogc/…`) y con la web (`/qgis/authorize`, POST a `127.0.0.1:<puerto>/callback`) debe mantenerse coherente con `green_map_saas_api` y `green_map_saas_front`.
- No pruebes contra la API de producción ni contra `localhost:8000` del usuario.
- Git: commits en español con prefijo `NUEVO - `, `FIX - `, `CAMBIOS - `… Solo cuando lo pidan.
