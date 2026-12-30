"""Importa el catálogo del repo `Catalogo` (productos.csv + imágenes) al POS como SKUs por presentación.

- Crea 5 SKUs por producto (50 g, 125 g, 250 g, 500 g, 1 kg) con código PA01-050 ... PA25-1000.
- Usa los precios del CSV (precio50/precio125/precio250/precio500/precio1000).
- Deja los productos anteriores (catálogo de ejemplo) inactivos y fuera de la tienda web, sin borrar historial.
- Stock inicial provisional: 10 por SKU, mínimo 3 (ajústalo en Inventario o con Recibir mercancía).
- Costo queda en 0 (captura tus costos reales para ver ganancias).

Uso: uv run python scripts/importar_catalogo.py [--csv ruta\\productos.csv]
"""
from __future__ import annotations

import argparse
import csv
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pos import db  # noqa: E402

SIZES = [
    ("50 g", "precio50", "050"),
    ("125 g", "precio125", "125"),
    ("250 g", "precio250", "250"),
    ("500 g", "precio500", "500"),
    ("1 kg", "precio1000", "1000"),
]
DESTACADOS = {1, 2, 4, 7, 8, 11, 12, 15, 16, 18}
STOCK_INICIAL = 10
STOCK_MINIMO = 3


def limpiar_nombre(texto: str) -> str:
    t = re.sub(r"\s+", " ", (texto or "")).strip()
    t = re.sub(r"^[^0-9A-Za-zÁÉÍÓÚÜÑáéíóúüñ]+", "", t).strip()
    return re.sub(r"\s+", " ", t)


def limpiar_descripcion(texto: str) -> str:
    lineas = [re.sub(r"\s+", " ", l).strip() for l in (texto or "").replace("\r", "\n").split("\n")]
    return "\n".join(l for l in lineas if l)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", default=str(ROOT.parent / "catalogo-base" / "productos.csv"))
    ap.add_argument("--db", default=None)
    args = ap.parse_args()

    datos = Path(os.environ.get("POS_DATA_DIR") or (ROOT / "datos"))
    db_path = Path(args.db) if args.db else (datos / "pos.db")
    con = db.connect(db_path)
    db.init_db(con, seed_ejemplos=False)

    csv_path = Path(args.csv)
    if not csv_path.exists():
        print(f"No existe el CSV: {csv_path}")
        return 1

    with open(csv_path, newline="", encoding="utf-8-sig") as f:
        lector = csv.DictReader(f)
        filas = []
        for row in lector:
            norm = {}
            for k, v in row.items():
                if k is None:
                    continue
                norm[k.strip().lstrip("\ufeff").lower()] = (v or "").strip()
            if norm.get("id") and norm.get("nombre"):
                filas.append(norm)

    ts = db.ahora_local().strftime("%Y-%m-%d %H:%M:%S")
    codigos_importados = set()
    creados = actualizados = 0
    for row in filas:
        try:
            base_id = int(float(row["id"]))
        except (KeyError, ValueError):
            continue
        nombre = limpiar_nombre(row.get("nombre", ""))
        if not nombre:
            continue
        descripcion = limpiar_descripcion(row.get("descripción") or row.get("descripcion") or "")
        categoria = "Carne seca" if "carne" in nombre.lower() else "Frutas deshidratadas"
        grupo = f"PA{base_id:02d}"
        imagen = f"images/product{base_id}.jpg"
        destacado = 1 if base_id in DESTACADOS else 0
        for etiqueta, columna, sufijo in SIZES:
            crudo = (row.get(columna) or "").replace("$", "").replace(",", "").strip()
            if not crudo:
                continue
            try:
                precio = round(float(crudo), 2)
            except ValueError:
                continue
            codigo = f"{grupo}-{sufijo}"
            descripcion_sku = f"{nombre} {etiqueta}".strip()
            codigos_importados.add(codigo)
            existente = con.execute("SELECT id FROM productos WHERE codigo = ?", (codigo,)).fetchone()
            if existente:
                con.execute(
                    """UPDATE productos SET descripcion=?, categoria=?, precio=?, diaoferta=NULL, unidad='bolsa',
                           activo=1, presentacion=?, descripcion_larga=?, imagen=?, grupo_web=?, destacado=?,
                           publicar_web=1, actualizado_en=? WHERE id=?""",
                    (descripcion_sku, categoria, precio, etiqueta, descripcion, imagen, grupo, destacado, ts, existente["id"]),
                )
                actualizados += 1
            else:
                cur = con.execute(
                    """INSERT INTO productos (codigo, descripcion, categoria, precio, diaoferta, costo, cantidad,
                           stock_minimo, unidad, activo, creado_en, actualizado_en,
                           presentacion, descripcion_larga, imagen, grupo_web, destacado, publicar_web)
                       VALUES (?, ?, ?, ?, NULL, 0, ?, ?, 'bolsa', 1, ?, ?, ?, ?, ?, ?, ?, 1)""",
                    (codigo, descripcion_sku, categoria, precio, STOCK_INICIAL, STOCK_MINIMO, ts, ts,
                     etiqueta, descripcion, imagen, grupo, destacado),
                )
                con.execute(
                    "INSERT INTO movimientos (producto_id, tipo, cantidad, motivo, fecha_hora) VALUES (?, 'entrada', ?, ?, ?)",
                    (cur.lastrowid, STOCK_INICIAL, "Carga inicial catálogo web (stock provisional)", ts),
                )
                creados += 1

    # Los productos anteriores (catálogo de ejemplo) se desactivan y salen de la tienda; el historial no se toca.
    desactivados = 0
    for p in con.execute("SELECT id, codigo, activo FROM productos WHERE activo = 1").fetchall():
        if p["codigo"] not in codigos_importados:
            con.execute("UPDATE productos SET activo = 0, publicar_web = 0, actualizado_en = ? WHERE id = ?", (ts, p["id"]))
            desactivados += 1

    db.set_config(con, "catalogo_ejemplo", "0")
    con.commit()
    print(f"Catálogo importado: {creados} SKUs creados, {actualizados} actualizados, {desactivados} productos anteriores desactivados.")
    print(f"Total SKUs del catálogo: {len(codigos_importados)}")
    con.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
