# Green Map para QGIS

Complemento de QGIS que conecta con los proyectos de Green Map en pocos clics:

1. **Iniciar sesión** desde el navegador. La web de Green Map pide autorizar QGIS y entrega un token personal al complemento; QGIS nunca ve la contraseña, funciona con las cuentas de Google y no cierra la sesión de la web.
2. **Elegir el proyecto** entre los de la cuenta.
3. **Cargar las capas**. Llegan del servicio OGC API Features de Green Map, agrupadas, con los mismos desplegables que la web (zonas verdes, especies, materiales…), los nombres de campo en el idioma de QGIS y los campos calculados de solo lectura. Las capas se crean a la vez (en paralelo) y sus formularios y estilos llegan en una sola petición. Cada minuto (configurable) el plugin pregunta qué capas han cambiado y recarga solo esas, así lo que se cambia en la web aparece sin pulsar F5 y sin volver a descargarlo todo. La capa de riesgos lleva el formulario en pestañas (las secciones de la ficha EVRA de la web) y, si también está cargado el arbolado, una relación árbol → evaluaciones: la ficha del árbol enseña sus evaluaciones y el árbol de una evaluación se elige en el mapa (el formulario se oculta mientras lo eliges, y sus botones explican qué hacen al pasar el ratón). En los proyectos con Mergin, los riesgos son de solo lectura (solo llegan desde Mergin).

Además:
- **Cargar solo una zona**: en «Cargar», una zona verde, un distrito o una zona de actuación. Solo se descarga lo que toca esa zona (la capa sale como «Arbolado · Parque del Pla», en su propio grupo). Útil en proyectos grandes y para salir al campo.
- **Trabajar sin conexión**: el botón «Sin conexión» guarda las capas cargadas del proyecto en un GeoPackage y las cambia por las locales; se editan igual, sin red. Guarda el proyecto de QGIS para seguir otro día. Al volver, «Sincronizar» sube a Green Map lo cambiado (altas, cambios y borrados) y vuelve a conectar las capas. Si algo no se puede subir, sigues sin conexión con lo que falta.
- **Avisos de conflicto**: si otra persona cambia en Green Map un elemento que estás editando, se avisa en la barra de mensajes; al guardar eliges «Guardar los míos» o «Quedarme con los suyos». Al sincronizar lo editado sin conexión, igual: o subes los tuyos o no se sube nada.
- **Historial de un elemento**: con «Identificar», clic derecho en el elemento ▸ «Historial» (o en el formulario, «Acciones»). Enseña quién lo cambió, cuándo, desde dónde (web, QGIS o Mergin) y qué campos, con su valor de antes y el de después. Empieza el día que se activa en Green Map (`sql/2026-12-03_historial_cambios.sql` en la API).
- **Iconos y colores de la web**, con los estilos propios del proyecto («Iconos y colores del mapa»). Se pueden desactivar para conservar una simbología propia.
- **Etiquetas** (código del árbol, nombre de la zona…) con una casilla.
- **Mapa base** (OpenStreetMap u ortofoto PNOA) al cargar en un proyecto de QGIS vacío, o con «+».
- **Errores de guardado legibles**: si Green Map rechaza un cambio, el motivo sale en la barra de mensajes de QGIS.
- **«Abrir en Green Map»**: acción sobre un elemento (Identificar, formulario) que abre su ficha en la web.
- **Proyectos de QGIS guardados**: al abrirlos, las capas se reconectan con la sesión actual o se pide iniciarla.
- **Cerrar sesión revoca el token** en Green Map.
- **Importar datos**: sube una capa de tu propio proyecto de QGIS (shapefile, GeoPackage, PostGIS, CSV…) a un inventario de Green Map, eligiendo qué campo va a cada sitio. Es la importación de la web: mismas comprobaciones e informe por fila. El mapeo de cada capa se recuerda.

Los roles que editan el inventario en la web (técnico de la empresa, cliente y admin) también editan desde QGIS si autorizan con «Lectura y edición»: los cambios pasan por las mismas reglas que la web.

La conexión manual (crear un token en «Conexión con QGIS» y añadir la capa WFS / OGC API - Features a mano) sigue funcionando igual.

**Requisitos:** QGIS 3.34 o posterior, una cuenta de Green Map.

## Instalación

- **Desde el repositorio de Green Map (recomendado):** en QGIS, «Complementos ▸ Administrar e instalar complementos… ▸ Configuración ▸ Añadir…» y la URL `https://<web de Green Map>/qgis-plugin/plugins.xml`. Después, en «Todos», buscar «Green Map». QGIS avisa de las versiones nuevas.
- **ZIP:** «Complementos ▸ Administrar e instalar complementos… ▸ Instalar a partir de ZIP» con `green_map.zip`.

La web de Green Map enseña los dos enlaces en «Conexión con QGIS».

## Cómo funciona

| Pieza | Dónde |
|---|---|
| Inicio de sesión (RFC 8252: el complemento escucha en `127.0.0.1` y la web le manda el token con un POST) | `green_map/auth.py` · front: `features/qgis-connection/components/QgisAuthorizePage.jsx` |
| Token guardado en el almacén cifrado de QGIS (configuración «Básica»: correo + token) | `green_map/auth.py` |
| Lista de proyectos: `GET /api/v1/ogc/projects` | `green_map/api.py` |
| Capas OAPIF, formularios (`GET …/collections/{capa}/form?lang=`), actualización automática, mapa base, reconexión, acción web | `green_map/layers.py` |
| Simbología y etiquetas (`GET …/collections/{capa}/style?lang=`) | `green_map/styles.py` |
| Errores de guardado legibles (`QgsNetworkAccessManager.setReplyPreprocessor`) | `green_map/errors.py` |
| Cerrar sesión: `DELETE /api/v1/ogc/token` | `green_map/api.py` |
| Importar una capa (GeoPackage temporal en EPSG:4326 → `/ogc/projects/{id}/imports/…`) | `green_map/importer.py`, `green_map/import_dialog.py` |
| Panel (icono y candado de cada capa con `x-green-map` de `/collections`) | `green_map/dock.py`, `green_map/ui.py` |
| Cargar solo una zona (`GET …/scopes`, capas desde `…/projects/{id}/in/{zona}`) | `green_map/api.py`, `green_map/dock.py` |
| Avisos de conflicto (`gm_version` de cada elemento y `GET …/collections/{capa}/versions?ids=`) | `green_map/conflicts.py` |
| Historial de un elemento (`GET …/collections/{capa}/items/{id}/history`; acción de Python de la capa) | `green_map/history.py`, `green_map/layers.py` |
| Sin conexión (`QgsOfflineEditing` para el GeoPackage; la subida la hace el complemento con la API) | `green_map/offline.py` |
| Ayudas del formulario: bocadillos del campo «Árbol» y ocultarlo al elegir en el mapa | `green_map/form_helper.py` |
| Formulario avanzado (riesgos, QML EVRA): controles, grupos con visibilidad, selección múltiple y valores por defecto (`layout`, `widget`, `default` del formulario de la API) | `green_map/form_spec.py` |

El contrato de la API está en `green_map_saas_api/docs/ARCHITECTURE.md` (§ Conexión con QGIS) y las decisiones en `docs/DECISIONS.md` de la API y del front (2026-11-27).

## Desarrollo

```powershell
# Tests sin interfaz con el Python de QGIS
& "C:\Program Files\QGIS 3.44.8\bin\python-qgis-ltr.bat" tests\run_tests.py

# También contra un servicio OGC de Green Map de pruebas (no producción)
& "C:\Program Files\QGIS 3.44.8\bin\python-qgis-ltr.bat" tests\run_tests.py --api http://127.0.0.1:8765/api/v1
```

Para probarlo en QGIS de escritorio, copia (o enlaza) la carpeta `green_map/` en la carpeta de complementos del perfil (`%APPDATA%\QGIS\QGIS3\profiles\default\python\plugins\`) y actívalo en el administrador de complementos. Con la web en local, la dirección de Green Map del panel es `http://localhost:5173`.

## Publicar una versión

1. Sube `version` (y `changelog`) en `green_map/metadata.txt`.
2. `python build.py --base-url https://<web de Green Map>/qgis-plugin --out <carpeta>`: genera `green_map.zip` y `plugins.xml`, que apunta al ZIP con su URL absoluta y `?v=<versión>` (cada entorno necesita el suyo; la versión en la URL evita que QGIS instale uno viejo de su caché). No cambies el nombre del ZIP: QGIS saca de él el identificador del complemento.
3. Publica los dos ficheros en esa dirección. Con la web de Green Map, en `green_map_saas_front/public/qgis-plugin/` (ignorada por git en el front: se genera al desplegar).

Para el repositorio oficial de QGIS (plugins.qgis.org) hacen falta además `email`, `homepage`, `tracker` y `repository` públicos en `metadata.txt`, y la licencia GPL (ya lo es: `LICENSE`).

## Licencia

GPL-2.0-or-later (como QGIS). Ver `LICENSE`.
