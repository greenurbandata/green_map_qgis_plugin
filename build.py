"""Empaqueta el complemento: `green_map.zip` y el repositorio `plugins.xml`.

    python build.py --base-url https://<web de Green Map>/qgis-plugin [--out dist]

`--base-url` es la dirección pública donde se van a servir los dos ficheros
(QGIS necesita la URL absoluta del ZIP en plugins.xml). Con la web de Green Map
se publican en `green_map_saas_front/public/qgis-plugin/`, que es lo que enseña
la ventana «Conexión con QGIS» (`<web>/qgis-plugin/plugins.xml`). Cada entorno
(producción, pruebas) necesita su plugins.xml.
"""

from __future__ import annotations

import argparse
import configparser
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parent
PACKAGE = ROOT / "green_map"
# Nombre estable (el botón «Descargar ZIP» de la web) y, para plugins.xml, uno
# por versión: QGIS guarda las descargas en su caché de red y, con el mismo
# nombre, instalaba el ZIP de una versión anterior.
ZIP_NAME = "green_map.zip"


def versioned_zip_name() -> str:
    return f"green_map-{metadata()['version']}.zip"
_SKIP = {"__pycache__", ".pytest_cache"}


def metadata() -> configparser.SectionProxy:
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(PACKAGE / "metadata.txt", encoding="utf-8")
    return parser["general"]


def build_zip(out: Path) -> Path:
    """green_map.zip y su copia green_map-<versión>.zip (la de plugins.xml)."""
    target = out / ZIP_NAME
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(PACKAGE.rglob("*")):
            rel = path.relative_to(ROOT)
            if path.is_dir() or _SKIP & set(rel.parts) or path.suffix in {".pyc", ".pyo"}:
                continue
            archive.write(path, rel.as_posix())
    (out / versioned_zip_name()).write_bytes(target.read_bytes())
    return target


def build_repository(out: Path, base_url: str) -> Path:
    meta = metadata()
    fields = {
        "description": meta.get("description", ""),
        "about": meta.get("about", ""),
        "version": meta["version"],
        "qgis_minimum_version": meta["qgisMinimumVersion"],
        "homepage": meta.get("homepage", ""),
        "file_name": versioned_zip_name(),
        "author_name": meta.get("author", ""),
        "download_url": f"{base_url.rstrip('/')}/{versioned_zip_name()}",
        "tracker": meta.get("tracker", ""),
        "repository": meta.get("repository", ""),
        "tags": meta.get("tags", ""),
        "experimental": meta.get("experimental", "False"),
        "deprecated": meta.get("deprecated", "False"),
    }
    rows = "\n".join(f"    <{k}>{escape(v)}</{k}>" for k, v in fields.items())
    xml = (
        "<?xml version='1.0' encoding='UTF-8'?>\n<plugins>\n"
        f'  <pyqgis_plugin name="{escape(meta["name"])}" version="{escape(meta["version"])}">\n'
        f"{rows}\n  </pyqgis_plugin>\n</plugins>\n"
    )
    target = out / "plugins.xml"
    target.write_text(xml, encoding="utf-8")
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-url", required=True, help="Dirección pública de la carpeta con el ZIP y plugins.xml")
    parser.add_argument("--out", default=str(ROOT / "dist"), help="Carpeta de salida (por defecto dist/)")
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    print(build_zip(out))
    print(out / versioned_zip_name())
    print(build_repository(out, args.base_url))


if __name__ == "__main__":
    main()
