"""Base de datos SQLite y lógica de negocio del punto de venta."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import current_app, g
from werkzeug.security import check_password_hash, generate_password_hash

TZ = ZoneInfo("America/Mexico_City")

DIAS_SEMANA = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"]
METODOS_PAGO = ["Efectivo", "Transferencia", "Tarjeta", "Otro"]

CONFIG_DEFAULTS = {
    "nombre_negocio": "Garnituras y Carne Seca",
    "mensaje_ticket": "¡Gracias por su compra!",
    "telefono_negocio": "",
    "direccion_negocio": "",
    "dias_oferta": "0,3",  # 0 = lunes ... 6 = domingo
    "sincronizar_auto": "1",
    "catalogo_ejemplo": "1",
    "ultima_sync": "",
    # Tienda web (Google Sheets -> sitio estático en GitHub Pages)
    "google_sheet_id": "",
    "google_sheet_url": "",
    "tienda_web_url": "https://isaiasarce-code.github.io/Punta-Arena-Web/",
    "tienda_sync_auto": "1",
    "ultima_sync_tienda": "",
}


class VentaError(Exception):
    """Error de negocio al registrar o cancelar una venta."""


# --------------------------------------------------------------------------- #
# Conexión y configuración
# --------------------------------------------------------------------------- #
def ahora_local() -> datetime:
    return datetime.now(TZ)


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = connect(current_app.config["DATABASE"])
    return g.db


def close_db(_exc=None) -> None:
    db = g.pop("db", None)
    if db is not None:
        db.close()


def connect(path) -> sqlite3.Connection:
    db_path = Path(path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    # DELETE evita archivos -wal/-shm que a OneDrive le cuesta sincronizar.
    con.execute("PRAGMA journal_mode = DELETE")
    return con


SCHEMA = """
CREATE TABLE IF NOT EXISTS usuarios (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    usuario TEXT NOT NULL UNIQUE COLLATE NOCASE,
    nombre TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL,
    rol TEXT NOT NULL DEFAULT 'vendedor',
    activo INTEGER NOT NULL DEFAULT 1,
    creado_en TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS productos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    codigo TEXT NOT NULL UNIQUE COLLATE NOCASE,
    descripcion TEXT NOT NULL,
    categoria TEXT NOT NULL DEFAULT 'General',
    precio REAL NOT NULL CHECK (precio >= 0),
    diaoferta REAL CHECK (diaoferta IS NULL OR diaoferta >= 0),
    costo REAL NOT NULL DEFAULT 0 CHECK (costo >= 0),
    cantidad INTEGER NOT NULL DEFAULT 0,
    stock_minimo INTEGER NOT NULL DEFAULT 0,
    unidad TEXT NOT NULL DEFAULT 'pieza',
    activo INTEGER NOT NULL DEFAULT 1,
    creado_en TEXT NOT NULL,
    actualizado_en TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ventas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    folio TEXT NOT NULL UNIQUE,
    fecha_hora TEXT NOT NULL,
    fecha TEXT NOT NULL,
    usuario_id INTEGER REFERENCES usuarios(id),
    usuario_nombre TEXT NOT NULL DEFAULT '',
    cliente TEXT NOT NULL DEFAULT '',
    subtotal REAL NOT NULL DEFAULT 0,
    descuento REAL NOT NULL DEFAULT 0,
    total REAL NOT NULL DEFAULT 0,
    costo_total REAL NOT NULL DEFAULT 0,
    metodo_pago TEXT NOT NULL DEFAULT 'Efectivo',
    recibido REAL,
    cambio REAL,
    estado TEXT NOT NULL DEFAULT 'completada',
    notas TEXT NOT NULL DEFAULT '',
    sincronizado INTEGER NOT NULL DEFAULT 0,
    sincronizado_en TEXT,
    cancelada_en TEXT,
    cancelada_por TEXT
);

CREATE TABLE IF NOT EXISTS venta_detalle (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    venta_id INTEGER NOT NULL REFERENCES ventas(id) ON DELETE CASCADE,
    producto_id INTEGER REFERENCES productos(id),
    codigo TEXT NOT NULL,
    descripcion TEXT NOT NULL,
    categoria TEXT NOT NULL DEFAULT '',
    cantidad INTEGER NOT NULL,
    precio_normal REAL NOT NULL,
    precio_unitario REAL NOT NULL,
    costo_unitario REAL NOT NULL DEFAULT 0,
    subtotal REAL NOT NULL,
    ahorro REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS movimientos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    producto_id INTEGER NOT NULL REFERENCES productos(id),
    tipo TEXT NOT NULL,
    cantidad INTEGER NOT NULL,
    motivo TEXT NOT NULL DEFAULT '',
    venta_id INTEGER REFERENCES ventas(id),
    usuario_id INTEGER,
    fecha_hora TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS config (
    clave TEXT PRIMARY KEY,
    valor TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS contadores (
    nombre TEXT PRIMARY KEY,
    valor INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ventas_fecha ON ventas (fecha);
CREATE INDEX IF NOT EXISTS idx_ventas_usuario_fecha ON ventas (usuario_id, fecha);
CREATE INDEX IF NOT EXISTS idx_detalle_venta ON venta_detalle (venta_id);
CREATE INDEX IF NOT EXISTS idx_mov_producto ON movimientos (producto_id);
"""


COLUMNAS_WEB = {
    "presentacion": "TEXT NOT NULL DEFAULT ''",
    "descripcion_larga": "TEXT NOT NULL DEFAULT ''",
    "imagen": "TEXT NOT NULL DEFAULT ''",
    "grupo_web": "TEXT NOT NULL DEFAULT ''",
    "destacado": "INTEGER NOT NULL DEFAULT 0",
    "publicar_web": "INTEGER NOT NULL DEFAULT 1",
}


def _migrar_columnas_web(con: sqlite3.Connection) -> None:
    """Agrega las columnas de la ficha web a bases ya existentes (idempotente)."""
    existentes = {row["name"] for row in con.execute("PRAGMA table_info(productos)").fetchall()}
    for columna, tipo in COLUMNAS_WEB.items():
        if columna not in existentes:
            con.execute(f"ALTER TABLE productos ADD COLUMN {columna} {tipo}")


def init_db(con: sqlite3.Connection, seed_ejemplos: bool = True) -> None:
    con.executescript(SCHEMA)
    _migrar_columnas_web(con)
    for clave, valor in CONFIG_DEFAULTS.items():
        con.execute("INSERT OR IGNORE INTO config (clave, valor) VALUES (?, ?)", (clave, valor))
    con.commit()
    if seed_ejemplos and con.execute("SELECT COUNT(*) FROM productos").fetchone()[0] == 0:
        sembrar_ejemplos(con)


def get_config(con: sqlite3.Connection, clave: str, default: str = "") -> str:
    row = con.execute("SELECT valor FROM config WHERE clave = ?", (clave,)).fetchone()
    return row["valor"] if row else CONFIG_DEFAULTS.get(clave, default)


def set_config(con: sqlite3.Connection, clave: str, valor: str) -> None:
    con.execute(
        "INSERT INTO config (clave, valor) VALUES (?, ?) ON CONFLICT(clave) DO UPDATE SET valor = excluded.valor",
        (clave, str(valor)),
    )


def all_config(con: sqlite3.Connection) -> dict:
    datos = dict(CONFIG_DEFAULTS)
    for row in con.execute("SELECT clave, valor FROM config").fetchall():
        datos[row["clave"]] = row["valor"]
    return datos


# --------------------------------------------------------------------------- #
# Usuarios
# --------------------------------------------------------------------------- #
def contar_usuarios(con: sqlite3.Connection) -> int:
    return con.execute("SELECT COUNT(*) FROM usuarios").fetchone()[0]


def crear_usuario(con: sqlite3.Connection, usuario: str, nombre: str, password: str, rol: str = "vendedor") -> int:
    usuario = (usuario or "").strip()
    if len(usuario) < 3:
        raise ValueError("El usuario debe tener al menos 3 caracteres.")
    if len(password or "") < 6:
        raise ValueError("La contraseña debe tener al menos 6 caracteres.")
    if rol not in ("admin", "vendedor"):
        raise ValueError("Rol no válido.")
    existe = con.execute("SELECT 1 FROM usuarios WHERE usuario = ?", (usuario,)).fetchone()
    if existe:
        raise ValueError("Ese usuario ya existe.")
    cur = con.execute(
        "INSERT INTO usuarios (usuario, nombre, password_hash, rol, activo, creado_en) VALUES (?, ?, ?, ?, 1, ?)",
        (usuario, (nombre or usuario).strip(), generate_password_hash(password), rol, ahora_local().strftime("%Y-%m-%d %H:%M:%S")),
    )
    con.commit()
    return cur.lastrowid


def autenticar(con: sqlite3.Connection, usuario: str, password: str):
    row = con.execute("SELECT * FROM usuarios WHERE usuario = ?", ((usuario or "").strip(),)).fetchone()
    if row and row["activo"] and check_password_hash(row["password_hash"], password or ""):
        return row
    return None


def obtener_usuario(con: sqlite3.Connection, usuario_id: int):
    return con.execute("SELECT * FROM usuarios WHERE id = ?", (usuario_id,)).fetchone()


def listar_usuarios(con: sqlite3.Connection) -> list:
    return con.execute("SELECT * FROM usuarios ORDER BY id").fetchall()


def cambiar_password(con: sqlite3.Connection, usuario_id: int, actual: str, nueva: str) -> None:
    row = obtener_usuario(con, usuario_id)
    if not row or not check_password_hash(row["password_hash"], actual or ""):
        raise ValueError("La contraseña actual no es correcta.")
    if len(nueva or "") < 6:
        raise ValueError("La nueva contraseña debe tener al menos 6 caracteres.")
    con.execute("UPDATE usuarios SET password_hash = ? WHERE id = ?", (generate_password_hash(nueva), usuario_id))
    con.commit()


def alternar_usuario(con: sqlite3.Connection, usuario_id: int) -> None:
    con.execute("UPDATE usuarios SET activo = CASE activo WHEN 1 THEN 0 ELSE 1 END WHERE id = ?", (usuario_id,))
    con.commit()


# --------------------------------------------------------------------------- #
# Productos e inventario
# --------------------------------------------------------------------------- #
def listar_productos(con: sqlite3.Connection, texto: str = "", incluir_inactivos: bool = False) -> list:
    sql = "SELECT * FROM productos"
    where, params = [], []
    if not incluir_inactivos:
        where.append("activo = 1")
    texto = (texto or "").strip()
    if texto:
        like = f"%{texto}%"
        where.append("(codigo LIKE ? OR descripcion LIKE ? OR categoria LIKE ?)")
        params += [like, like, like]
    if where:
        sql += " WHERE " + " AND ".join(where)
    if texto:
        sql += " ORDER BY (codigo = ?) DESC, categoria, descripcion"
        params.append(texto)
    else:
        sql += " ORDER BY activo DESC, categoria, descripcion"
    return con.execute(sql, params).fetchall()


def obtener_producto(con: sqlite3.Connection, producto_id: int):
    return con.execute("SELECT * FROM productos WHERE id = ?", (producto_id,)).fetchone()


def obtener_producto_por_codigo(con: sqlite3.Connection, codigo: str):
    codigo = (codigo or "").strip()
    if not codigo:
        return None
    return con.execute("SELECT * FROM productos WHERE codigo = ?", (codigo,)).fetchone()


def dias_de_oferta(con: sqlite3.Connection) -> set:
    raw = get_config(con, "dias_oferta", "0,3")
    dias = set()
    for parte in raw.split(","):
        parte = parte.strip()
        if parte.isdigit() and 0 <= int(parte) <= 6:
            dias.add(int(parte))
    return dias


def es_dia_de_oferta(con: sqlite3.Connection, fecha: datetime | None = None) -> bool:
    fecha = fecha or ahora_local()
    return fecha.weekday() in dias_de_oferta(con)


def info_precio(producto, en_oferta: bool) -> dict:
    normal = round(float(producto["precio"]), 2)
    oferta = producto["diaoferta"]
    if en_oferta and oferta is not None and float(oferta) > 0 and float(oferta) < normal:
        unitario = round(float(oferta), 2)
        return {"normal": normal, "unitario": unitario, "ahorro": round(normal - unitario, 2), "en_oferta": True}
    return {"normal": normal, "unitario": normal, "ahorro": 0.0, "en_oferta": False}


def _validar_datos_producto(con: sqlite3.Connection, datos: dict, existente_id: int | None = None) -> dict:
    codigo = (datos.get("codigo") or "").strip().upper()
    descripcion = (datos.get("descripcion") or "").strip()
    categoria = (datos.get("categoria") or "General").strip() or "General"
    unidad = (datos.get("unidad") or "pieza").strip() or "pieza"
    if not codigo:
        raise ValueError("El código es obligatorio.")
    if not descripcion:
        raise ValueError("La descripción es obligatoria.")
    try:
        precio = round(float(datos.get("precio")), 2)
    except (TypeError, ValueError):
        raise ValueError("El precio debe ser un número.")
    if precio <= 0:
        raise ValueError("El precio debe ser mayor a cero.")
    diaoferta = datos.get("diaoferta")
    if diaoferta is not None and str(diaoferta).strip() != "":
        try:
            diaoferta = round(float(diaoferta), 2)
        except (TypeError, ValueError):
            raise ValueError("El precio de oferta debe ser un número.")
        if diaoferta <= 0:
            diaoferta = None
        elif diaoferta >= precio:
            raise ValueError("El precio de oferta debe ser menor al precio normal.")
    else:
        diaoferta = None
    try:
        costo = round(float(datos.get("costo") or 0), 2)
        cantidad = int(datos.get("cantidad") or 0)
        stock_minimo = int(datos.get("stock_minimo") or 0)
    except (TypeError, ValueError):
        raise ValueError("Costo y cantidades deben ser números enteros/validos.")
    if costo < 0:
        raise ValueError("El costo no puede ser negativo.")
    if cantidad < 0:
        raise ValueError("La cantidad no puede ser negativa.")
    if stock_minimo < 0:
        raise ValueError("El stock mínimo no puede ser negativo.")
    dup = con.execute("SELECT id FROM productos WHERE codigo = ?", (codigo,)).fetchone()
    if dup and dup["id"] != existente_id:
        raise ValueError(f"Ya existe un producto con el código {codigo}.")
    presentacion = (datos.get("presentacion") or "").strip()[:40]
    descripcion_larga = (datos.get("descripcion_larga") or "").strip()[:2000]
    imagen = (datos.get("imagen") or "").strip()[:300]
    grupo_web = (datos.get("grupo_web") or "").strip()[:40]
    destacado = 1 if str(datos.get("destacado", "0")).strip().lower() in ("1", "true", "on", "si", "sí") else 0
    publicar_web = 0 if str(datos.get("publicar_web", "1")).strip().lower() in ("0", "false", "off", "no") else 1
    return {
        "codigo": codigo, "descripcion": descripcion, "categoria": categoria, "precio": precio,
        "diaoferta": diaoferta, "costo": costo, "cantidad": cantidad, "stock_minimo": stock_minimo,
        "unidad": unidad, "presentacion": presentacion, "descripcion_larga": descripcion_larga,
        "imagen": imagen, "grupo_web": grupo_web, "destacado": destacado, "publicar_web": publicar_web,
    }


def crear_producto(con: sqlite3.Connection, datos: dict) -> int:
    d = _validar_datos_producto(con, datos)
    ts = ahora_local().strftime("%Y-%m-%d %H:%M:%S")
    cur = con.execute(
        """INSERT INTO productos (codigo, descripcion, categoria, precio, diaoferta, costo, cantidad,
                                  stock_minimo, unidad, activo, creado_en, actualizado_en,
                                  presentacion, descripcion_larga, imagen, grupo_web, destacado, publicar_web)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (d["codigo"], d["descripcion"], d["categoria"], d["precio"], d["diaoferta"], d["costo"],
         d["cantidad"], d["stock_minimo"], d["unidad"], ts, ts, d["presentacion"], d["descripcion_larga"],
         d["imagen"], d["grupo_web"], d["destacado"], d["publicar_web"]),
    )
    if d["cantidad"] > 0:
        con.execute(
            "INSERT INTO movimientos (producto_id, tipo, cantidad, motivo, usuario_id, fecha_hora) VALUES (?, 'entrada', ?, ?, ?, ?)",
            (cur.lastrowid, d["cantidad"], "Stock inicial", datos.get("usuario_id"), ts),
        )
    con.commit()
    return cur.lastrowid


def actualizar_producto(con: sqlite3.Connection, producto_id: int, datos: dict) -> None:
    anterior = obtener_producto(con, producto_id)
    if not anterior:
        raise ValueError("Producto no encontrado.")
    # Si quien llama no envía los campos web (p. ej. código antiguo), conserva lo que ya estaba.
    datos = dict(datos)
    for campo in ("presentacion", "descripcion_larga", "imagen", "grupo_web", "destacado", "publicar_web"):
        if campo not in datos:
            datos[campo] = anterior[campo]
    d = _validar_datos_producto(con, datos, existente_id=producto_id)
    ts = ahora_local().strftime("%Y-%m-%d %H:%M:%S")
    con.execute(
        """UPDATE productos SET codigo=?, descripcion=?, categoria=?, precio=?, diaoferta=?, costo=?,
               cantidad=?, stock_minimo=?, unidad=?, actualizado_en=?,
               presentacion=?, descripcion_larga=?, imagen=?, grupo_web=?, destacado=?, publicar_web=? WHERE id=?""",
        (d["codigo"], d["descripcion"], d["categoria"], d["precio"], d["diaoferta"], d["costo"],
         d["cantidad"], d["stock_minimo"], d["unidad"], ts, d["presentacion"], d["descripcion_larga"],
         d["imagen"], d["grupo_web"], d["destacado"], d["publicar_web"], producto_id),
    )
    diferencia = d["cantidad"] - int(anterior["cantidad"])
    if diferencia != 0:
        con.execute(
            "INSERT INTO movimientos (producto_id, tipo, cantidad, motivo, usuario_id, fecha_hora) VALUES (?, 'ajuste', ?, ?, ?, ?)",
            (producto_id, diferencia, "Edición de producto", datos.get("usuario_id"), ts),
        )
    con.commit()


def alternar_producto(con: sqlite3.Connection, producto_id: int) -> None:
    con.execute("UPDATE productos SET activo = CASE activo WHEN 1 THEN 0 ELSE 1 END, actualizado_en = ? WHERE id = ?",
                (ahora_local().strftime("%Y-%m-%d %H:%M:%S"), producto_id))
    con.commit()


def stock_bajo(con: sqlite3.Connection) -> list:
    return con.execute("SELECT * FROM productos WHERE activo = 1 AND cantidad <= stock_minimo ORDER BY cantidad, descripcion").fetchall()


def faltantes(con: sqlite3.Connection) -> list:
    """Productos activos con stock en o por debajo del mínimo.

    `faltante` = cantidad a pedir para que el stock quede por encima del mínimo y salga de la alerta
    (stock_minimo - cantidad + 1). Incluye el mínimo mismo porque la alerta se dispara con stock <= mínimo.
    """
    return con.execute(
        """SELECT *, MAX(stock_minimo - cantidad + 1, 0) AS faltante,
                  MAX(stock_minimo - cantidad + 1, 0) * costo AS costo_estimado
           FROM productos
           WHERE activo = 1 AND cantidad <= stock_minimo
           ORDER BY (cantidad <= 0) DESC, categoria, descripcion"""
    ).fetchall()


def registrar_entrada(con: sqlite3.Connection, producto_id: int, cantidad, nota: str = "", usuario_id=None):
    """Registra llegada de mercancía: suma stock y deja movimiento 'entrada'. No toca precios ni costos."""
    try:
        cantidad = int(str(cantidad).strip())
    except (TypeError, ValueError):
        raise ValueError("La cantidad debe ser un número entero.")
    if cantidad <= 0:
        raise ValueError("La cantidad que llegó debe ser mayor a cero.")
    if cantidad > 1_000_000:
        raise ValueError("La cantidad es demasiado grande; revisa el número.")
    producto = obtener_producto(con, producto_id)
    if not producto:
        raise ValueError("Producto no encontrado.")
    if not producto["activo"]:
        raise ValueError(f"El producto «{producto['descripcion']}» está inactivo; pide al gerente que lo reactive.")
    nota = (nota or "").strip()[:160]
    motivo = "Llegada de mercancía" + (f": {nota}" if nota else "")
    ts = ahora_local().strftime("%Y-%m-%d %H:%M:%S")
    try:
        con.execute("BEGIN IMMEDIATE")
        con.execute(
            "UPDATE productos SET cantidad = cantidad + ?, actualizado_en = ? WHERE id = ?",
            (cantidad, ts, producto_id),
        )
        con.execute(
            "INSERT INTO movimientos (producto_id, tipo, cantidad, motivo, usuario_id, fecha_hora) VALUES (?, 'entrada', ?, ?, ?, ?)",
            (producto_id, cantidad, motivo, usuario_id, ts),
        )
        con.commit()
    except Exception:
        con.rollback()
        raise
    return obtener_producto(con, producto_id)


def ultimas_entradas(con: sqlite3.Connection, limite: int = 15) -> list:
    return con.execute(
        """SELECT m.id, m.fecha_hora, m.cantidad, m.motivo, p.codigo, p.descripcion, p.unidad,
                  COALESCE(NULLIF(u.nombre, ''), u.usuario, '—') AS empleado
           FROM movimientos m
           JOIN productos p ON p.id = m.producto_id
           LEFT JOIN usuarios u ON u.id = m.usuario_id
           WHERE m.tipo = 'entrada'
           ORDER BY m.id DESC LIMIT ?""",
        (limite,),
    ).fetchall()


# --------------------------------------------------------------------------- #
# Carrito (solo guarda producto_id y cantidad en la sesión)
# --------------------------------------------------------------------------- #
def normalizar_carrito(carrito) -> list:
    resultado = []
    for item in carrito or []:
        try:
            pid = int(item.get("producto_id"))
            cant = int(item.get("cantidad", 0))
        except (TypeError, ValueError, AttributeError):
            continue
        if cant > 0:
            resultado.append({"producto_id": pid, "cantidad": cant})
    return resultado


def armar_carrito(con: sqlite3.Connection, carrito, fecha: datetime | None = None) -> dict:
    """Devuelve las líneas con precios vigentes, totales y problemas detectados."""
    en_oferta = es_dia_de_oferta(con, fecha)
    lineas, problemas = [], []
    subtotal = total = 0.0
    for item in normalizar_carrito(carrito):
        p = obtener_producto(con, item["producto_id"])
        if not p or not p["activo"]:
            problemas.append("Un producto del carrito ya no está disponible; elimínalo.")
            continue
        info = info_precio(p, en_oferta)
        cant = item["cantidad"]
        sub_normal = round(info["normal"] * cant, 2)
        sub = round(info["unitario"] * cant, 2)
        if cant > int(p["cantidad"]):
            problemas.append(f"Solo hay {p['cantidad']} de «{p['descripcion']}»; ajusta la cantidad.")
        lineas.append({
            "producto_id": p["id"], "codigo": p["codigo"], "descripcion": p["descripcion"],
            "cantidad": cant, "disponible": int(p["cantidad"]),
            "precio_normal": info["normal"], "precio_unitario": info["unitario"],
            "en_oferta": info["en_oferta"], "subtotal": sub, "subtotal_normal": sub_normal,
            "ahorro": round(sub_normal - sub, 2),
        })
        subtotal += sub_normal
        total += sub
    return {
        "lineas": lineas, "problemas": problemas, "en_oferta": en_oferta,
        "subtotal": round(subtotal, 2), "total": round(total, 2),
        "descuento": round(subtotal - total, 2),
        "piezas": sum(l["cantidad"] for l in lineas),
    }


# --------------------------------------------------------------------------- #
# Ventas
# --------------------------------------------------------------------------- #
def crear_venta(con: sqlite3.Connection, items, usuario, metodo_pago: str = "Efectivo",
                recibido=None, cliente: str = "", notas: str = "", ahora: datetime | None = None):
    carrito = normalizar_carrito(items)
    if not carrito:
        raise VentaError("El carrito está vacío.")
    if metodo_pago not in METODOS_PAGO:
        raise VentaError("Método de pago no válido.")
    consolidado: dict[int, int] = {}
    for it in carrito:
        consolidado[it["producto_id"]] = consolidado.get(it["producto_id"], 0) + it["cantidad"]

    ahora = ahora or ahora_local()
    fecha_hora = ahora.strftime("%Y-%m-%d %H:%M:%S")
    fecha = ahora.strftime("%Y-%m-%d")
    en_oferta = es_dia_de_oferta(con, ahora)
    usuario_nombre = (usuario["nombre"] or usuario["usuario"]) if usuario else ""
    usuario_id = usuario["id"] if usuario else None

    try:
        con.execute("BEGIN IMMEDIATE")
        lineas, subtotal, total, costo_total = [], 0.0, 0.0, 0.0
        for pid, cant in consolidado.items():
            p = con.execute("SELECT * FROM productos WHERE id = ?", (pid,)).fetchone()
            if p is None or not p["activo"]:
                raise VentaError(f"El producto con id {pid} ya no está disponible.")
            if cant > int(p["cantidad"]):
                raise VentaError(f"No hay stock suficiente de «{p['descripcion']}» (disponible: {p['cantidad']}).")
            info = info_precio(p, en_oferta)
            sub_normal = round(info["normal"] * cant, 2)
            sub = round(info["unitario"] * cant, 2)
            costo = round(float(p["costo"]) * cant, 2)
            lineas.append({
                "producto_id": p["id"], "codigo": p["codigo"], "descripcion": p["descripcion"],
                "categoria": p["categoria"], "cantidad": cant, "precio_normal": info["normal"],
                "precio_unitario": info["unitario"], "costo_unitario": round(float(p["costo"]), 2),
                "subtotal": sub, "ahorro": round(sub_normal - sub, 2),
            })
            subtotal += sub_normal
            total += sub
            costo_total += costo

        subtotal, total, costo_total = round(subtotal, 2), round(total, 2), round(costo_total, 2)
        descuento = round(subtotal - total, 2)
        recibido_f = None
        cambio = None
        if metodo_pago == "Efectivo":
            if recibido is None or str(recibido).strip() == "":
                recibido_f = total
            else:
                try:
                    recibido_f = round(float(recibido), 2)
                except (TypeError, ValueError):
                    raise VentaError("El efectivo recibido debe ser un número.")
            if recibido_f + 0.0001 < total:
                raise VentaError(f"El efectivo recibido (${recibido_f:.2f}) es menor al total (${total:.2f}).")
            cambio = round(recibido_f - total, 2)
        else:
            recibido_f = total
            cambio = 0.0

        fila = con.execute("SELECT valor FROM contadores WHERE nombre = 'venta'").fetchone()
        consecutivo = (int(fila["valor"]) if fila else 0) + 1
        con.execute(
            "INSERT INTO contadores (nombre, valor) VALUES ('venta', ?) ON CONFLICT(nombre) DO UPDATE SET valor = excluded.valor",
            (consecutivo,),
        )
        folio = f"POS-{consecutivo:06d}"
        cur = con.execute(
            """INSERT INTO ventas (folio, fecha_hora, fecha, usuario_id, usuario_nombre, cliente, subtotal,
                                   descuento, total, costo_total, metodo_pago, recibido, cambio, notas, estado)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'completada')""",
            (folio, fecha_hora, fecha, usuario_id, usuario_nombre, (cliente or "").strip(), subtotal,
             descuento, total, costo_total, metodo_pago, recibido_f, cambio, (notas or "").strip()),
        )
        venta_id = cur.lastrowid
        for ln in lineas:
            con.execute(
                """INSERT INTO venta_detalle (venta_id, producto_id, codigo, descripcion, categoria, cantidad,
                                              precio_normal, precio_unitario, costo_unitario, subtotal, ahorro)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (venta_id, ln["producto_id"], ln["codigo"], ln["descripcion"], ln["categoria"], ln["cantidad"],
                 ln["precio_normal"], ln["precio_unitario"], ln["costo_unitario"], ln["subtotal"], ln["ahorro"]),
            )
            con.execute(
                "UPDATE productos SET cantidad = cantidad - ?, actualizado_en = ? WHERE id = ?",
                (ln["cantidad"], fecha_hora, ln["producto_id"]),
            )
            con.execute(
                """INSERT INTO movimientos (producto_id, tipo, cantidad, motivo, venta_id, usuario_id, fecha_hora)
                   VALUES (?, 'venta', ?, ?, ?, ?, ?)""",
                (ln["producto_id"], -ln["cantidad"], f"Venta {folio}", venta_id, usuario_id, fecha_hora),
            )
        con.commit()
    except VentaError:
        con.rollback()
        raise
    except Exception:
        con.rollback()
        raise
    return con.execute("SELECT * FROM ventas WHERE id = ?", (venta_id,)).fetchone()


def cancelar_venta(con: sqlite3.Connection, venta_id: int, usuario) -> None:
    ts = ahora_local().strftime("%Y-%m-%d %H:%M:%S")
    try:
        con.execute("BEGIN IMMEDIATE")
        venta = con.execute("SELECT * FROM ventas WHERE id = ?", (venta_id,)).fetchone()
        if not venta:
            raise VentaError("Venta no encontrada.")
        if venta["estado"] != "completada":
            raise VentaError("Esta venta ya fue cancelada.")
        detalles = con.execute("SELECT * FROM venta_detalle WHERE venta_id = ?", (venta_id,)).fetchall()
        for d in detalles:
            if d["producto_id"]:
                con.execute("UPDATE productos SET cantidad = cantidad + ?, actualizado_en = ? WHERE id = ?",
                            (d["cantidad"], ts, d["producto_id"]))
                con.execute(
                    """INSERT INTO movimientos (producto_id, tipo, cantidad, motivo, venta_id, usuario_id, fecha_hora)
                       VALUES (?, 'cancelacion', ?, ?, ?, ?, ?)""",
                    (d["producto_id"], d["cantidad"], f"Cancelación de venta {venta['folio']}", venta_id,
                     usuario["id"] if usuario else None, ts),
                )
        con.execute("UPDATE ventas SET estado = 'cancelada', cancelada_en = ?, cancelada_por = ? WHERE id = ?",
                    (ts, (usuario["usuario"] if usuario else ""), venta_id))
        con.commit()
    except VentaError:
        con.rollback()
        raise
    except Exception:
        con.rollback()
        raise


def obtener_venta_por_folio(con: sqlite3.Connection, folio: str):
    return con.execute("SELECT * FROM ventas WHERE folio = ?", (folio,)).fetchone()


def obtener_venta(con: sqlite3.Connection, venta_id: int):
    return con.execute("SELECT * FROM ventas WHERE id = ?", (venta_id,)).fetchone()


def detalle_venta(con: sqlite3.Connection, venta_id: int) -> list:
    return con.execute("SELECT * FROM venta_detalle WHERE venta_id = ? ORDER BY id", (venta_id,)).fetchall()


def ventas_por_fecha(con: sqlite3.Connection, fecha: str, usuario_id: int | None = None,
                     solo_completadas: bool = False) -> list:
    sql = "SELECT * FROM ventas WHERE fecha = ?"
    params: list = [fecha]
    if usuario_id is not None:
        sql += " AND usuario_id = ?"
        params.append(usuario_id)
    if solo_completadas:
        sql += " AND estado = 'completada'"
    sql += " ORDER BY id DESC"
    return con.execute(sql, params).fetchall()


def resumen_dia(con: sqlite3.Connection, fecha: str, usuario_id: int | None = None) -> dict:
    sql = """SELECT COUNT(*) AS tickets, COALESCE(SUM(total), 0) AS total, COALESCE(SUM(descuento), 0) AS descuento,
                    COALESCE(SUM(costo_total), 0) AS costo, COALESCE(SUM(total - costo_total), 0) AS ganancia
             FROM ventas WHERE fecha = ? AND estado = 'completada'"""
    params: list = [fecha]
    sql_canceladas = "SELECT COUNT(*) FROM ventas WHERE fecha = ? AND estado = 'cancelada'"
    if usuario_id is not None:
        sql += " AND usuario_id = ?"
        sql_canceladas += " AND usuario_id = ?"
        params.append(usuario_id)
    row = con.execute(sql, params).fetchone()
    tickets = int(row["tickets"] or 0)
    return {
        "tickets": tickets, "total": round(float(row["total"] or 0), 2),
        "descuento": round(float(row["descuento"] or 0), 2), "costo": round(float(row["costo"] or 0), 2),
        "ganancia": round(float(row["ganancia"] or 0), 2),
        "ticket_promedio": round(float(row["total"] or 0) / tickets, 2) if tickets else 0.0,
        "canceladas": con.execute(sql_canceladas, params).fetchone()[0],
    }


def ventas_por_metodo(con: sqlite3.Connection, fecha: str, usuario_id: int | None = None) -> list:
    sql = """SELECT metodo_pago, COUNT(*) AS tickets, COALESCE(SUM(total), 0) AS total
             FROM ventas WHERE fecha = ? AND estado = 'completada'"""
    params: list = [fecha]
    if usuario_id is not None:
        sql += " AND usuario_id = ?"
        params.append(usuario_id)
    sql += " GROUP BY metodo_pago ORDER BY total DESC"
    return con.execute(sql, params).fetchall()


def cortes_por_empleado(con: sqlite3.Connection, fecha: str) -> list:
    """Resumen del día por empleado (solo ventas completadas): para el corte de caja del gerente."""
    return con.execute(
        """SELECT usuario_id,
                  COALESCE(NULLIF(usuario_nombre, ''), 'Sin nombre') AS empleado,
                  COUNT(*) AS tickets, COALESCE(SUM(total), 0) AS total,
                  COALESCE(SUM(CASE WHEN metodo_pago = 'Efectivo' THEN total ELSE 0 END), 0) AS efectivo,
                  COALESCE(SUM(CASE WHEN metodo_pago = 'Transferencia' THEN total ELSE 0 END), 0) AS transferencia,
                  COALESCE(SUM(CASE WHEN metodo_pago = 'Tarjeta' THEN total ELSE 0 END), 0) AS tarjeta,
                  COALESCE(SUM(CASE WHEN metodo_pago NOT IN ('Efectivo', 'Transferencia', 'Tarjeta') THEN total ELSE 0 END), 0) AS otro,
                  COALESCE(SUM(descuento), 0) AS descuento,
                  COALESCE(SUM(total - costo_total), 0) AS ganancia
           FROM ventas
           WHERE fecha = ? AND estado = 'completada'
           GROUP BY usuario_id, usuario_nombre
           ORDER BY empleado""",
        (fecha,),
    ).fetchall()


def resumen_ultimos_dias(con: sqlite3.Connection, hoy: datetime | None = None, dias: int = 7) -> list:
    hoy = hoy or ahora_local()
    fechas = [(hoy - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(dias - 1, -1, -1)]
    filas = {r["fecha"]: r for r in con.execute(
        """SELECT fecha, COUNT(*) AS tickets, COALESCE(SUM(total), 0) AS total, COALESCE(SUM(total - costo_total), 0) AS ganancia
           FROM ventas WHERE estado = 'completada' AND fecha >= ? GROUP BY fecha""",
        (fechas[0],),
    ).fetchall()}
    resultado = []
    for f in fechas:
        r = filas.get(f)
        resultado.append({
            "fecha": f, "tickets": int(r["tickets"]) if r else 0,
            "total": round(float(r["total"]), 2) if r else 0.0,
            "ganancia": round(float(r["ganancia"]), 2) if r else 0.0,
        })
    return resultado


def top_productos(con: sqlite3.Connection, desde: str, hasta: str, limite: int = 5) -> list:
    return con.execute(
        """SELECT d.codigo, d.descripcion, SUM(d.cantidad) AS piezas, COALESCE(SUM(d.subtotal), 0) AS total
           FROM venta_detalle d JOIN ventas v ON v.id = d.venta_id
           WHERE v.estado = 'completada' AND v.fecha BETWEEN ? AND ?
           GROUP BY d.codigo, d.descripcion ORDER BY piezas DESC, total DESC LIMIT ?""",
        (desde, hasta, limite),
    ).fetchall()


# --------------------------------------------------------------------------- #
# Catálogo de ejemplo (se carga solo la primera vez; editable desde Inventario)
# --------------------------------------------------------------------------- #
PRODUCTOS_EJEMPLO = [
    # codigo, descripcion, categoria, precio, diaoferta, costo, cantidad, stock_minimo, unidad
    ("G001", "Garnituras clásicas (bolsa chica)", "Garnituras", 35.0, 28.0, 18.0, 24, 5, "bolsa"),
    ("G002", "Garnituras preparadas (bolsa grande)", "Garnituras", 60.0, 48.0, 32.0, 15, 4, "bolsa"),
    ("G003", "Garnituras con cueritos", "Garnituras", 55.0, 44.0, 30.0, 12, 3, "bolsa"),
    ("G004", "Garnituras mixtas para compartir", "Garnituras", 90.0, 72.0, 48.0, 8, 2, "charola"),
    ("C001", "Carne seca natural 100 g", "Carne seca", 85.0, 68.0, 52.0, 12, 3, "bolsa"),
    ("C002", "Carne seca con chile 100 g", "Carne seca", 85.0, 68.0, 52.0, 10, 3, "bolsa"),
    ("C003", "Carne seca 250 g", "Carne seca", 190.0, 152.0, 115.0, 6, 2, "bolsa"),
    ("C004", "Carne seca para compartir 500 g", "Carne seca", 360.0, 288.0, 220.0, 4, 1, "bolsa"),
    ("E001", "Salsa extra 50 ml", "Extras", 10.0, None, 4.0, 30, 10, "vaso"),
    ("E002", "Limón y chile (extra)", "Extras", 5.0, None, 2.0, 40, 10, "porción"),
]


def sembrar_ejemplos(con: sqlite3.Connection) -> None:
    ts = ahora_local().strftime("%Y-%m-%d %H:%M:%S")
    for codigo, descripcion, categoria, precio, diaoferta, costo, cantidad, stock_minimo, unidad in PRODUCTOS_EJEMPLO:
        cur = con.execute(
            """INSERT INTO productos (codigo, descripcion, categoria, precio, diaoferta, costo, cantidad,
                                      stock_minimo, unidad, activo, creado_en, actualizado_en)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
            (codigo, descripcion, categoria, precio, diaoferta, costo, cantidad, stock_minimo, unidad, ts, ts),
        )
        if cantidad > 0:
            con.execute(
                "INSERT INTO movimientos (producto_id, tipo, cantidad, motivo, fecha_hora) VALUES (?, 'entrada', ?, ?, ?)",
                (cur.lastrowid, cantidad, "Stock inicial (producto de ejemplo)", ts),
            )
    set_config(con, "catalogo_ejemplo", "1")
    con.commit()
