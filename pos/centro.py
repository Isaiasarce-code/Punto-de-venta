"""Sincronización del punto de venta con el Centro de Operaciones.

- Ventas completadas -> `centro/negocio/admin/ventas.csv` (filas con folio POS-000001-01, canal "Punto de venta").
- Inventario -> `centro/negocio/admin/inventario-pos.csv` (foto para que admin-negocio lo consulte).
- Las ventas canceladas se eliminan de `ventas.csv` (siguen en la base del POS).
"""
from __future__ import annotations

import csv
import io
import os
from pathlib import Path

from . import db

VENTAS_HEADER = [
    "fecha", "folio", "cliente", "producto", "cantidad", "precio_unitario",
    "costo_unitario", "total", "canal", "estado", "notas",
]
INVENTARIO_HEADER = [
    "codigo", "descripcion", "categoria", "precio", "diaoferta", "costo", "cantidad",
    "stock_minimo", "unidad", "estado", "actualizado_en",
]


def ruta_centro(centro_dir=None) -> Path:
    if centro_dir:
        return Path(centro_dir)
    env = os.environ.get("CENTRO_DIR")
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[2] / "centro"


def filas_ventas_pos(con) -> list[dict]:
    """Genera una fila por línea de venta para las ventas completadas (no canceladas)."""
    filas = []
    ventas = con.execute("SELECT * FROM ventas WHERE estado = 'completada' ORDER BY id").fetchall()
    for v in ventas:
        detalles = con.execute("SELECT * FROM venta_detalle WHERE venta_id = ? ORDER BY id", (v["id"],)).fetchall()
        for i, d in enumerate(detalles, start=1):
            notas = [f"Venta {v['folio']}", f"Pago: {v['metodo_pago']}"]
            if v["cliente"]:
                notas.append(f"Cliente: {v['cliente']}")
            if v["notas"]:
                notas.append(v["notas"])
            filas.append({
                "fecha": v["fecha"],
                "folio": f"{v['folio']}-{i:02d}",
                "cliente": v["cliente"] or "Público general",
                "producto": d["descripcion"],
                "cantidad": d["cantidad"],
                "precio_unitario": f"{float(d['precio_unitario']):.2f}",
                "costo_unitario": f"{float(d['costo_unitario']):.2f}",
                "total": f"{float(d['subtotal']):.2f}",
                "canal": "Punto de venta",
                "estado": "Entregado",
                "notas": " | ".join(notas),
            })
    return filas


def filas_inventario(con) -> list[list]:
    filas = []
    for p in con.execute("SELECT * FROM productos ORDER BY activo DESC, categoria, descripcion").fetchall():
        if p["cantidad"] <= 0:
            estado = "Agotado"
        elif p["cantidad"] <= p["stock_minimo"]:
            estado = "Bajo"
        else:
            estado = "OK"
        filas.append([
            p["codigo"], p["descripcion"], p["categoria"], f"{float(p['precio']):.2f}",
            "" if p["diaoferta"] is None else f"{float(p['diaoferta']):.2f}", f"{float(p['costo']):.2f}",
            p["cantidad"], p["stock_minimo"], p["unidad"], estado if p["activo"] else "Inactivo",
            p["actualizado_en"],
        ])
    return filas


def sincronizar_centro(con, centro_dir=None) -> dict:
    """Reescribe las filas POS- en ventas.csv y actualiza inventario-pos.csv. Es idempotente."""
    centro = ruta_centro(centro_dir)
    admin = centro / "negocio" / "admin"
    if not admin.exists():
        return {"ok": False, "motivo": f"No se encontró la carpeta del Centro de Operaciones: {admin}"}

    ventas_csv = admin / "ventas.csv"
    ajenas = []
    if ventas_csv.exists():
        try:
            with open(ventas_csv, "r", newline="", encoding="utf-8-sig") as f:
                lector = csv.DictReader(f)
                for row in lector:
                    folio = (row.get("folio") or "").strip()
                    if not folio.startswith("POS-"):
                        ajenas.append({k: (row.get(k) or "") for k in VENTAS_HEADER})
        except Exception as exc:  # archivo corrupto: no lo pisamos
            return {"ok": False, "motivo": f"No se pudo leer ventas.csv: {exc}"}

    filas_pos = filas_ventas_pos(con)
    temporal = ventas_csv.with_suffix(".csv.tmp")
    try:
        with open(temporal, "w", newline="", encoding="utf-8") as f:
            escritor = csv.DictWriter(f, fieldnames=VENTAS_HEADER, extrasaction="ignore")
            escritor.writeheader()
            for row in ajenas + filas_pos:
                escritor.writerow(row)
        os.replace(temporal, ventas_csv)
    except Exception as exc:
        return {"ok": False, "motivo": f"No se pudo escribir ventas.csv: {exc}"}

    inventario_csv = admin / "inventario-pos.csv"
    with open(inventario_csv, "w", newline="", encoding="utf-8") as f:
        escritor = csv.writer(f)
        escritor.writerow(INVENTARIO_HEADER)
        escritor.writerows(filas_inventario(con))

    ahora = db.ahora_local().strftime("%Y-%m-%d %H:%M:%S")
    db.set_config(con, "ultima_sync", ahora)
    con.execute("UPDATE ventas SET sincronizado = 1, sincronizado_en = ? WHERE estado = 'completada'", (ahora,))
    con.commit()

    total_ventas = con.execute("SELECT COUNT(*) FROM ventas WHERE estado = 'completada'").fetchone()[0]
    resumen = f"Última sincronización POS: {ahora} | ventas activas: {total_ventas} | filas generadas: {len(filas_pos)}\n"
    try:
        (admin / "pos-ultima-sincronizacion.txt").write_text(resumen, encoding="utf-8")
    except Exception:
        pass
    return {"ok": True, "ventas": total_ventas, "filas": len(filas_pos), "ruta": str(ventas_csv), "hora": ahora}


# --------------------------------------------------------------------------- #
# Exportaciones CSV (para descargar desde la app)
# --------------------------------------------------------------------------- #
def exportar_ventas_csv(con, incluir_canceladas: bool = False) -> str:
    buffer = io.StringIO()
    campos = [
        "folio", "fecha", "hora", "usuario", "cliente", "metodo_pago", "estado",
        "codigo", "producto", "categoria", "cantidad", "precio_normal", "precio_unitario",
        "costo_unitario", "subtotal", "ahorro", "total_venta", "recibido", "cambio", "notas",
    ]
    escritor = csv.DictWriter(buffer, fieldnames=campos)
    escritor.writeheader()
    filtro = "" if incluir_canceladas else "WHERE v.estado = 'completada'"
    filas = con.execute(
        f"""SELECT v.*, d.codigo, d.descripcion AS producto, d.categoria, d.cantidad, d.precio_normal,
                   d.precio_unitario, d.costo_unitario, d.subtotal, d.ahorro
            FROM ventas v JOIN venta_detalle d ON d.venta_id = v.id {filtro} ORDER BY v.id, d.id"""
    ).fetchall()
    for r in filas:
        escritor.writerow({
            "folio": r["folio"], "fecha": r["fecha"], "hora": r["fecha_hora"][11:], "usuario": r["usuario_nombre"],
            "cliente": r["cliente"], "metodo_pago": r["metodo_pago"], "estado": r["estado"], "codigo": r["codigo"],
            "producto": r["producto"], "categoria": r["categoria"], "cantidad": r["cantidad"],
            "precio_normal": f"{float(r['precio_normal']):.2f}", "precio_unitario": f"{float(r['precio_unitario']):.2f}",
            "costo_unitario": f"{float(r['costo_unitario']):.2f}", "subtotal": f"{float(r['subtotal']):.2f}",
            "ahorro": f"{float(r['ahorro']):.2f}", "total_venta": f"{float(r['total']):.2f}",
            "recibido": "" if r["recibido"] is None else f"{float(r['recibido']):.2f}",
            "cambio": "" if r["cambio"] is None else f"{float(r['cambio']):.2f}", "notas": r["notas"],
        })
    return buffer.getvalue()


def exportar_inventario_csv(con) -> str:
    buffer = io.StringIO()
    escritor = csv.writer(buffer)
    escritor.writerow(INVENTARIO_HEADER)
    escritor.writerows(filas_inventario(con))
    return buffer.getvalue()


def exportar_faltantes_csv(con) -> str:
    """Lista de pedido: productos activos con stock <= mínimo, con lo que falta y su costo estimado."""
    buffer = io.StringIO()
    escritor = csv.writer(buffer)
    escritor.writerow(["codigo", "descripcion", "categoria", "stock_actual", "stock_minimo", "faltante",
                       "unidad", "costo_unitario", "costo_estimado", "estado"])
    for p in db.faltantes(con):
        escritor.writerow([
            p["codigo"], p["descripcion"], p["categoria"], p["cantidad"], p["stock_minimo"], int(p["faltante"]),
            p["unidad"], f"{float(p['costo']):.2f}", f"{float(p['costo_estimado']):.2f}",
            "Agotado" if p["cantidad"] <= 0 else "Bajo",
        ])
    return buffer.getvalue()
