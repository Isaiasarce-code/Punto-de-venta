"""Genera el catálogo de respaldo (JSON) para la página web a partir de la base del POS.

La web lee primero la hoja de Google en vivo; este JSON es el respaldo si la hoja no está disponible
o si se abre la web sin internet. Ejecútalo cuando quieras actualizar el respaldo (el POS también lo
hace solo si la carpeta hermana `punta-arena-web` existe).

Uso: uv run python scripts/exportar_catalogo_web.py [--salida ..\\punta-arena-web\\data\\catalogo.json]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pos import db, tienda  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--salida", default=str(ROOT.parent / "punta-arena-web" / "data" / "catalogo.json"))
    args = ap.parse_args()
    datos = Path(os.environ.get("POS_DATA_DIR") or (ROOT / "datos"))
    con = db.connect(datos / "pos.db")
    db.init_db(con, seed_ejemplos=False)
    filas = tienda.filas_catalogo(con)
    registros = [dict(zip(tienda.HEADER, fila)) for fila in filas]
    salida = Path(args.salida)
    salida.parent.mkdir(parents=True, exist_ok=True)
    salida.write_text(json.dumps(registros, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Catálogo de respaldo escrito: {salida} ({len(registros)} filas)")
    con.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
