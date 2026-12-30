"""Sincronización del catálogo del POS con la tienda web mediante Google Sheets.

Flujo:  POS (SQLite, fuente de verdad)  ->  Google Sheets (hoja pública de solo lectura)  ->  página web estática.

La hoja se crea y actualiza con una cuenta de servicio de Google (archivo JSON en `datos/google-sheets-key.json`).
La página web lee la hoja en vivo, así que cualquier cambio de precio/nombre/imagen/descripción hecho en el POS
se refleja en la tienda en cuanto se sincroniza (automático al guardar productos, o con el botón "Publicar catálogo").
"""
from __future__ import annotations

import os
from pathlib import Path

from . import db

SHEET_TAB = "Catalogo"
SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]
HEADER = [
    "grupo", "codigo", "nombre", "presentacion", "categoria", "descripcion", "descripcion_larga",
    "precio", "precio_oferta", "en_oferta", "precio_antes", "imagen", "destacado", "stock",
    "unidad", "activo", "orden",
]


def ruta_llave(llave_path=None) -> Path:
    if llave_path:
        return Path(llave_path)
    env = os.environ.get("POS_GOOGLE_KEY")
    if env:
        return Path(env)
    return Path(__file__).resolve().parent.parent / "datos" / "google-sheets-key.json"


def _servicios(llave_path=None):
    from google.oauth2 import service_account
    from googleapiclient.discovery import build

    ruta = ruta_llave(llave_path)
    if not ruta.exists():
        raise FileNotFoundError(f"No se encontró la llave de Google Sheets: {ruta}")
    credenciales = service_account.Credentials.from_service_account_file(str(ruta), scopes=SCOPES)
    sheets = build("sheets", "v4", credentials=credenciales, cache_discovery=False)
    drive = build("drive", "v3", credentials=credenciales, cache_discovery=False)
    return sheets, drive


def filas_catalogo(con) -> list[list]:
    """Genera las filas de la hoja a partir de los productos activos y publicados en la web."""
    en_oferta = db.es_dia_de_oferta(con)
    filas = []
    productos = con.execute(
        "SELECT * FROM productos WHERE activo = 1 AND publicar_web = 1 ORDER BY categoria, grupo_web, codigo"
    ).fetchall()
    for indice, p in enumerate(productos, start=1):
        info = db.info_precio(p, en_oferta)
        presentacion = (p["presentacion"] or "").strip()
        nombre = (p["descripcion"] or "").strip()
        sufijo = f" {presentacion}"
        if presentacion and nombre.endswith(sufijo):
            nombre = nombre[: -len(sufijo)].strip()
        filas.append([
            p["grupo_web"] or p["codigo"], p["codigo"], nombre, presentacion, p["categoria"],
            p["descripcion"] or "", p["descripcion_larga"] or "",
            f"{info['normal']:.2f}",
            "" if p["diaoferta"] is None else f"{float(p['diaoferta']):.2f}",
            "1" if info["en_oferta"] else "0",
            f"{info['normal']:.2f}" if info["en_oferta"] else "",
            p["imagen"] or "", "1" if p["destacado"] else "0", p["cantidad"], p["unidad"], "1", indice,
        ])
    return filas


def crear_hoja(con, titulo: str = "Punta Arena — Catálogo Web", compartir_con: str = "isaiasarce321@gmail.com",
               llave_path=None) -> dict:
    """Crea una hoja de cálculo nueva, la comparte (lectura pública para la web + escritura para el usuario) y la guarda en config."""
    try:
        sheets, drive = _servicios(llave_path)
        cuerpo = {
            "properties": {"title": titulo, "locale": "es_MX", "timeZone": "America/Mexico_City"},
            "sheets": [{"properties": {"title": SHEET_TAB}}],
        }
        hoja = sheets.spreadsheets().create(body=cuerpo, fields="spreadsheetId,spreadsheetUrl").execute()
        sid, url = hoja["spreadsheetId"], hoja["spreadsheetUrl"]
        if compartir_con:
            try:
                drive.permissions().create(
                    fileId=sid,
                    body={"type": "user", "role": "writer", "emailAddress": compartir_con},
                    sendNotificationEmail=False, fields="id",
                ).execute()
            except Exception:
                pass  # la hoja sigue siendo del servicio y pública para lectura
        drive.permissions().create(fileId=sid, body={"type": "anyone", "role": "reader"}, fields="id").execute()
        db.set_config(con, "google_sheet_id", sid)
        db.set_config(con, "google_sheet_url", url)
        con.commit()
        return {"ok": True, "id": sid, "url": url}
    except Exception as exc:
        return {"ok": False, "motivo": str(exc)}


def _asegurar_pestana(sheets, sid: str) -> int | None:
    meta = sheets.spreadsheets().get(spreadsheetId=sid, fields="sheets.properties").execute()
    for s in meta.get("sheets", []):
        props = s.get("properties", {})
        if props.get("title") == SHEET_TAB:
            return props.get("sheetId")
    resp = sheets.spreadsheets().batchUpdate(
        spreadsheetId=sid, body={"requests": [{"addSheet": {"properties": {"title": SHEET_TAB}}}]}
    ).execute()
    return resp.get("replies", [{}])[0].get("addSheet", {}).get("properties", {}).get("sheetId")


def sincronizar_catalogo_google(con, llave_path=None, sheet_id: str | None = None) -> dict:
    """Escribe el catálogo completo (encabezados + filas) en la pestaña 'Catalogo' de la hoja configurada."""
    sid = sheet_id or db.get_config(con, "google_sheet_id", "")
    if not sid:
        return {"ok": False, "motivo": "Todavía no hay una hoja de Google creada. Usa 'Crear hoja de catálogo' en Tienda web."}
    try:
        sheets, _ = _servicios(llave_path)
        gid = _asegurar_pestana(sheets, sid)
        valores = [HEADER] + filas_catalogo(con)
        sheets.spreadsheets().values().clear(spreadsheetId=sid, range=f"'{SHEET_TAB}'!A:Z").execute()
        sheets.spreadsheets().values().update(
            spreadsheetId=sid, range=f"'{SHEET_TAB}'!A1", valueInputOption="RAW",
            body={"majorDimension": "ROWS", "values": valores},
        ).execute()
        ahora = db.ahora_local().strftime("%Y-%m-%d %H:%M:%S")
        db.set_config(con, "ultima_sync_tienda", ahora)
        if gid is not None:
            db.set_config(con, "google_sheet_gid", str(gid))
        con.commit()
        url = db.get_config(con, "google_sheet_url", "")
        return {"ok": True, "filas": len(valores) - 1, "hora": ahora, "sheet_id": sid, "gid": gid, "url": url}
    except Exception as exc:
        return {"ok": False, "motivo": str(exc)}
