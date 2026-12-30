"""Rutas web del punto de venta."""
from __future__ import annotations

import io
import json as jsonlib
import os
import re
import secrets
import socket
import time
import urllib.request
from datetime import date, datetime, timedelta
from functools import wraps
from pathlib import Path
from urllib.parse import urlparse

from flask import (
    Blueprint, abort, current_app, flash, g, make_response, redirect, render_template,
    request, send_file, session, url_for,
)
from markupsafe import Markup

from . import centro, db, tienda

bp = Blueprint("pos", __name__)

MAX_INTENTOS = 8
VENTANA_INTENTOS = 600  # segundos
_intentos: dict[str, list[float]] = {}


# --------------------------------------------------------------------------- #
# Utilidades de autenticación, CSRF y contexto
# --------------------------------------------------------------------------- #
def csrf_token() -> str:
    if not session.get("csrf_token"):
        session["csrf_token"] = secrets.token_urlsafe(32)
    return session["csrf_token"]


def _ip_cliente() -> str:
    reenviada = request.headers.get("X-Forwarded-For", "")
    if reenviada:
        return reenviada.split(",")[0].strip()
    return request.remote_addr or "desconocida"


def _es_local_directo() -> bool:
    """True solo si la petición llega directo a http://127.0.0.1/localhost (no por túnel ni por IP de la red)."""
    if request.headers.get("X-Forwarded-For") or request.headers.get("X-Forwarded-Host") or request.headers.get("X-Forwarded-Proto"):
        return False
    host = (request.host or "").rsplit(":", 1)[0].strip("[]").lower()
    return host in ("127.0.0.1", "localhost", "::1") and (request.remote_addr or "") in ("127.0.0.1", "::1")


def _login_bloqueado(ip: str) -> bool:
    ahora = time.time()
    intentos = [t for t in _intentos.get(ip, []) if ahora - t < VENTANA_INTENTOS]
    _intentos[ip] = intentos
    return len(intentos) >= MAX_INTENTOS


def _registrar_intento(ip: str) -> None:
    _intentos.setdefault(ip, []).append(time.time())


def _siguiente_seguro(destino: str | None, default: str) -> str:
    if destino and destino.startswith("/") and not destino.startswith("//") and "\\" not in destino:
        return destino
    return default


@bp.before_app_request
def _antes_de_cada_peticion():
    g.usuario = None
    uid = session.get("usuario_id")
    if uid:
        try:
            usuario = db.obtener_usuario(db.get_db(), int(uid))
        except Exception:
            usuario = None
        if usuario and usuario["activo"]:
            g.usuario = usuario
        else:
            session.pop("usuario_id", None)
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        enviado = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token") or ""
        esperado = session.get("csrf_token") or ""
        if not esperado or not secrets.compare_digest(enviado, esperado):
            abort(400, description="Token de seguridad inválido o sesión expirada. Recarga la página e inténtalo de nuevo.")


@bp.after_app_request
def _cabeceras(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    if request.path.startswith(("/salud", "/static/")):
        return resp
    resp.headers.setdefault("Cache-Control", "no-store")
    return resp


@bp.app_context_processor
def _contexto():
    con = db.get_db()
    cfg = db.all_config(con)
    usuario = g.get("usuario")
    faltantes_count = len(db.stock_bajo(con)) if usuario and usuario["rol"] == "admin" else 0
    return {
        "csrf_token": csrf_token,
        "usuario": usuario,
        "cfg": cfg,
        "dias_semana": db.DIAS_SEMANA,
        "dias_oferta": db.dias_de_oferta(con),
        "es_oferta_hoy": db.es_dia_de_oferta(con),
        "anio": db.ahora_local().year,
        "faltantes_count": faltantes_count,
    }


def login_requerido(f):
    @wraps(f)
    def envoltura(*args, **kwargs):
        if g.get("usuario") is None:
            flash("Inicia sesión para continuar.", "info")
            siguiente = request.full_path.rstrip("?") if request.method == "GET" else None
            return redirect(url_for("pos.login", next=siguiente))
        return f(*args, **kwargs)
    return envoltura


def admin_requerido(f):
    @wraps(f)
    def envoltura(*args, **kwargs):
        if g.get("usuario") is None:
            flash("Inicia sesión para continuar.", "info")
            return redirect(url_for("pos.login"))
        if g.usuario["rol"] != "admin":
            abort(403, description="Esta sección es solo para administradores.")
        return f(*args, **kwargs)
    return envoltura


def _sincronizar_silencioso(con) -> dict | None:
    if db.get_config(con, "sincronizar_auto", "1") != "1":
        return None
    try:
        return centro.sincronizar_centro(con)
    except Exception as exc:
        return {"ok": False, "motivo": str(exc)}


def _sincronizar_tienda_silenciosa(con) -> dict | None:
    """Publica el catálogo en Google Sheets si hay hoja configurada y la sincronización automática está activa."""
    if db.get_config(con, "tienda_sync_auto", "1") != "1":
        return None
    if not db.get_config(con, "google_sheet_id", ""):
        return None
    try:
        return tienda.sincronizar_catalogo_google(con)
    except Exception as exc:
        return {"ok": False, "motivo": str(exc)}


# --------------------------------------------------------------------------- #
# Salud, primera vez, login
# --------------------------------------------------------------------------- #
@bp.route("/salud")
def salud():
    return {"ok": True, "app": "punto-de-venta"}


WEB_DIR = Path(__file__).resolve().parents[2] / "punta-arena-web"


@bp.route("/web/")
@bp.route("/web/<path:archivo>")
def sitio_web(archivo: str = "index.html"):
    """Vista previa pública de la tienda web estática (mientras GitHub Pages termina de publicar)."""
    base = WEB_DIR.resolve()
    if not base.exists():
        abort(404)
    destino = (base / archivo).resolve()
    if destino != base and base not in destino.parents:
        abort(404)
    if destino.is_dir():
        destino = destino / "index.html"
    if not destino.is_file():
        abort(404)
    return send_file(destino)


@bp.route("/setup", methods=["GET", "POST"])
def setup():
    con = db.get_db()
    if db.contar_usuarios(con) > 0:
        return redirect(url_for("pos.login"))
    if not _es_local_directo():
        abort(403, description="Por seguridad, la cuenta inicial solo se puede crear desde la PC donde corre el punto de venta (abre http://127.0.0.1:5000/setup en esa PC).")
    datos = {"usuario": "", "nombre": ""}
    if request.method == "POST":
        datos["usuario"] = request.form.get("usuario", "").strip()
        datos["nombre"] = request.form.get("nombre", "").strip()
        password = request.form.get("password", "")
        password2 = request.form.get("password2", "")
        if len(password) < 8:
            flash("La contraseña debe tener al menos 8 caracteres.", "danger")
        elif password != password2:
            flash("Las contraseñas no coinciden.", "danger")
        else:
            try:
                uid = db.crear_usuario(con, datos["usuario"], datos["nombre"], password, rol="admin")
                session.clear()
                session["usuario_id"] = uid
                session["csrf_token"] = secrets.token_urlsafe(32)
                flash("¡Cuenta de administrador creada! Ya puedes empezar a vender.", "success")
                return redirect(url_for("pos.punto_venta"))
            except ValueError as exc:
                flash(str(exc), "danger")
    return render_template("setup.html", datos=datos)


@bp.route("/login", methods=["GET", "POST"])
def login():
    con = db.get_db()
    if g.get("usuario") is not None:
        return redirect(url_for("pos.punto_venta"))
    if db.contar_usuarios(con) == 0:
        if _es_local_directo():
            return redirect(url_for("pos.setup"))
        abort(403, description="El punto de venta aún no tiene cuenta de administrador. Créala desde la PC donde corre el POS (abre http://127.0.0.1:5000/setup en esa PC).")
    siguiente = _siguiente_seguro(request.values.get("next"), url_for("pos.punto_venta"))
    if request.method == "POST":
        ip = _ip_cliente()
        if _login_bloqueado(ip):
            flash("Demasiados intentos fallidos. Espera unos minutos e inténtalo de nuevo.", "danger")
            return render_template("login.html", siguiente=siguiente, usuario=""), 429
        usuario_txt = request.form.get("usuario", "").strip()
        usuario = db.autenticar(con, usuario_txt, request.form.get("password", ""))
        if usuario:
            _intentos.pop(ip, None)
            session.clear()
            session["usuario_id"] = usuario["id"]
            session["csrf_token"] = secrets.token_urlsafe(32)
            flash(f"¡Hola, {usuario['nombre'] or usuario['usuario']}!", "success")
            return redirect(siguiente)
        _registrar_intento(ip)
        flash("Usuario o contraseña incorrectos.", "danger")
        return render_template("login.html", siguiente=siguiente, usuario=usuario_txt)
    return render_template("login.html", siguiente=siguiente, usuario="")


@bp.route("/logout", methods=["POST"])
@login_requerido
def logout():
    session.clear()
    flash("Sesión cerrada.", "info")
    return redirect(url_for("pos.login"))


# --------------------------------------------------------------------------- #
# Punto de venta y carrito
# --------------------------------------------------------------------------- #
@bp.route("/")
@login_requerido
def punto_venta():
    con = db.get_db()
    q = (request.args.get("q") or "").strip()
    productos = db.listar_productos(con, q)
    if len(productos) > 80:
        productos = productos[:80]
        flash("Hay muchos resultados; escribe más letras para refinar la búsqueda.", "info")
    carrito = db.armar_carrito(con, session.get("carrito", []))
    return render_template("pos.html", productos=productos, q=q, carrito=carrito)


@bp.route("/carrito/agregar", methods=["POST"])
@login_requerido
def carrito_agregar():
    con = db.get_db()
    q = (request.form.get("q") or "").strip()
    try:
        pid = int(request.form.get("producto_id"))
        cantidad = int(request.form.get("cantidad") or 1)
    except (TypeError, ValueError):
        flash("Producto o cantidad inválidos.", "danger")
        return redirect(url_for("pos.punto_venta", q=q or None))
    if cantidad <= 0:
        flash("La cantidad debe ser mayor a cero.", "danger")
        return redirect(url_for("pos.punto_venta", q=q or None))
    producto = db.obtener_producto(con, pid)
    if not producto or not producto["activo"]:
        flash("Ese producto ya no está disponible.", "danger")
        return redirect(url_for("pos.punto_venta", q=q or None))
    carrito = db.normalizar_carrito(session.get("carrito", []))
    actual = next((i for i in carrito if i["producto_id"] == pid), None)
    nuevo_total = (actual["cantidad"] if actual else 0) + cantidad
    if nuevo_total > int(producto["cantidad"]):
        disponible = int(producto["cantidad"])
        if actual:
            flash(f"En el carrito ya tienes {actual['cantidad']} de «{producto['descripcion']}» y solo hay {disponible} en existencia.", "warning")
        else:
            flash(f"Solo hay {disponible} unidades de «{producto['descripcion']}».", "warning")
        return redirect(url_for("pos.punto_venta", q=q or None))
    if actual:
        actual["cantidad"] = nuevo_total
    else:
        carrito.append({"producto_id": pid, "cantidad": cantidad})
    session["carrito"] = carrito
    session.modified = True
    flash(f"«{producto['descripcion']}» agregado al carrito.", "success")
    return redirect(url_for("pos.punto_venta", q=q or None))


@bp.route("/carrito/cantidad", methods=["POST"])
@login_requerido
def carrito_cantidad():
    con = db.get_db()
    q = (request.form.get("q") or "").strip()
    try:
        pid = int(request.form.get("producto_id"))
        cantidad = int(request.form.get("cantidad") or 0)
    except (TypeError, ValueError):
        flash("Cantidad inválida.", "danger")
        return redirect(url_for("pos.punto_venta", q=q or None))
    carrito = db.normalizar_carrito(session.get("carrito", []))
    if cantidad <= 0:
        carrito = [i for i in carrito if i["producto_id"] != pid]
    else:
        producto = db.obtener_producto(con, pid)
        if not producto or not producto["activo"]:
            flash("Ese producto ya no está disponible; se quitó del carrito.", "warning")
            carrito = [i for i in carrito if i["producto_id"] != pid]
        elif cantidad > int(producto["cantidad"]):
            flash(f"Solo hay {producto['cantidad']} unidades de «{producto['descripcion']}».", "warning")
        else:
            encontrado = False
            for item in carrito:
                if item["producto_id"] == pid:
                    item["cantidad"] = cantidad
                    encontrado = True
            if not encontrado:
                carrito.append({"producto_id": pid, "cantidad": cantidad})
    session["carrito"] = carrito
    session.modified = True
    return redirect(url_for("pos.punto_venta", q=q or None))


@bp.route("/carrito/eliminar", methods=["POST"])
@login_requerido
def carrito_eliminar():
    try:
        pid = int(request.form.get("producto_id"))
    except (TypeError, ValueError):
        pid = None
    carrito = [i for i in db.normalizar_carrito(session.get("carrito", [])) if i["producto_id"] != pid]
    session["carrito"] = carrito
    session.modified = True
    flash("Producto eliminado del carrito.", "info")
    return redirect(url_for("pos.punto_venta", q=(request.form.get("q") or None)))


@bp.route("/carrito/vaciar", methods=["POST"])
@login_requerido
def carrito_vaciar():
    session["carrito"] = []
    session.modified = True
    flash("Carrito vaciado.", "info")
    return redirect(url_for("pos.punto_venta"))


# --------------------------------------------------------------------------- #
# Cobro y ticket
# --------------------------------------------------------------------------- #
@bp.route("/cobrar")
@login_requerido
def cobrar():
    con = db.get_db()
    carrito = db.armar_carrito(con, session.get("carrito", []))
    if not carrito["lineas"]:
        flash("El carrito está vacío.", "info")
        return redirect(url_for("pos.punto_venta"))
    if carrito["problemas"]:
        for problema in carrito["problemas"]:
            flash(problema, "warning")
        return redirect(url_for("pos.punto_venta"))
    return render_template("cobrar.html", carrito=carrito, metodos_pago=db.METODOS_PAGO)


@bp.route("/vender", methods=["POST"])
@login_requerido
def vender():
    con = db.get_db()
    carrito = db.normalizar_carrito(session.get("carrito", []))
    if not carrito:
        flash("El carrito está vacío.", "info")
        return redirect(url_for("pos.punto_venta"))
    try:
        venta = db.crear_venta(
            con, carrito, g.usuario,
            metodo_pago=request.form.get("metodo_pago", "Efectivo"),
            recibido=request.form.get("recibido"),
            cliente=request.form.get("cliente", ""),
            notas=request.form.get("notas", ""),
        )
    except db.VentaError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("pos.cobrar"))
    session["carrito"] = []
    session.modified = True
    sync = _sincronizar_silencioso(con)
    mensaje = f"Venta {venta['folio']} registrada por ${float(venta['total']):.2f}."
    if venta["metodo_pago"] == "Efectivo" and venta["cambio"] is not None:
        mensaje += f" Cambio: ${float(venta['cambio']):.2f}."
    flash(mensaje, "success")
    if sync is not None and not sync.get("ok"):
        flash(f"La venta se guardó, pero no se sincronizó con el Centro de Operaciones: {sync.get('motivo')}", "warning")
    return redirect(url_for("pos.ticket", folio=venta["folio"]))


@bp.route("/ticket/<folio>")
@login_requerido
def ticket(folio):
    con = db.get_db()
    venta = db.obtener_venta_por_folio(con, folio)
    if not venta:
        abort(404, description="Ticket no encontrado.")
    if g.usuario["rol"] != "admin":
        hoy_str = db.ahora_local().strftime("%Y-%m-%d")
        if venta["usuario_id"] != g.usuario["id"] or venta["fecha"] != hoy_str:
            abort(403, description="Solo puedes consultar tus propios tickets de hoy. El historial completo lo consulta el gerente o encargado.")
    detalles = db.detalle_venta(con, venta["id"])
    return render_template("ticket.html", venta=venta, detalles=detalles)


# --------------------------------------------------------------------------- #
# Historial de ventas
# --------------------------------------------------------------------------- #
def _fecha_valida(texto: str | None, default: str) -> str:
    if texto and re.fullmatch(r"\d{4}-\d{2}-\d{2}", texto):
        try:
            datetime.strptime(texto, "%Y-%m-%d")
            return texto
        except ValueError:
            pass
    return default


@bp.route("/ventas")
@login_requerido
def ventas():
    """Gerente: historial completo con filtros por fecha y empleado + cortes por empleado.
    Empleado: solo su propio corte del día de hoy (sin costos, sin fechas distintas, sin ventas ajenas)."""
    con = db.get_db()
    hoy = db.ahora_local().date()
    es_admin = g.usuario["rol"] == "admin"
    if es_admin:
        fecha = _fecha_valida(request.args.get("fecha"), hoy.strftime("%Y-%m-%d"))
        empleado_param = (request.args.get("empleado") or "").strip()
        empleado_id = int(empleado_param) if empleado_param.isdigit() else None
        usuarios = db.listar_usuarios(con)
    else:
        # El empleado siempre ve únicamente sus ventas de hoy; se ignora cualquier fecha que intente pedir.
        fecha = hoy.strftime("%Y-%m-%d")
        empleado_id = g.usuario["id"]
        usuarios = []
    dia = datetime.strptime(fecha, "%Y-%m-%d").date()
    lista = db.ventas_por_fecha(con, fecha, usuario_id=empleado_id, solo_completadas=not es_admin)
    resumen = db.resumen_dia(con, fecha, usuario_id=empleado_id)
    metodos = db.ventas_por_metodo(con, fecha, usuario_id=empleado_id)
    cortes = db.cortes_por_empleado(con, fecha) if es_admin else []
    return render_template(
        "ventas.html", ventas=lista, resumen=resumen, metodos=metodos, fecha=fecha, dia=dia,
        dia_semana=db.DIAS_SEMANA[dia.weekday()], ayer=(dia - timedelta(days=1)).strftime("%Y-%m-%d"),
        manana=(dia + timedelta(days=1)).strftime("%Y-%m-%d"), es_hoy=(dia == hoy),
        es_admin=es_admin, usuarios=usuarios, empleado_id=empleado_id if es_admin else "", cortes=cortes,
    )


@bp.route("/ventas/<int:venta_id>/cancelar", methods=["POST"])
@admin_requerido
def venta_cancelar(venta_id):
    con = db.get_db()
    venta = db.obtener_venta(con, venta_id)
    if not venta:
        abort(404, description="Venta no encontrada.")
    try:
        db.cancelar_venta(con, venta_id, g.usuario)
    except db.VentaError as exc:
        flash(str(exc), "danger")
    else:
        sync = _sincronizar_silencioso(con)
        flash(f"Venta {venta['folio']} cancelada. El inventario se restauró.", "success")
        if sync is not None and not sync.get("ok"):
            flash(f"No se pudo actualizar el Centro de Operaciones: {sync.get('motivo')}", "warning")
    return redirect(url_for("pos.ventas", fecha=venta["fecha"]))


# --------------------------------------------------------------------------- #
# Inventario (admin)
# --------------------------------------------------------------------------- #
@bp.route("/inventario")
@admin_requerido
def inventario():
    con = db.get_db()
    q = (request.args.get("q") or "").strip()
    productos = db.listar_productos(con, q, incluir_inactivos=True)
    return render_template("inventario.html", productos=productos, q=q, bajos=db.stock_bajo(con))


def _datos_form_producto() -> dict:
    return {
        "codigo": request.form.get("codigo", "").strip(),
        "descripcion": request.form.get("descripcion", "").strip(),
        "categoria": request.form.get("categoria", "").strip(),
        "precio": request.form.get("precio", "").strip(),
        "diaoferta": request.form.get("diaoferta", "").strip(),
        "costo": request.form.get("costo", "").strip(),
        "cantidad": request.form.get("cantidad", "").strip(),
        "stock_minimo": request.form.get("stock_minimo", "").strip(),
        "unidad": request.form.get("unidad", "").strip(),
        "presentacion": request.form.get("presentacion", "").strip(),
        "descripcion_larga": request.form.get("descripcion_larga", "").strip(),
        "imagen": request.form.get("imagen", "").strip(),
        "grupo_web": request.form.get("grupo_web", "").strip(),
        "destacado": request.form.get("destacado", "0"),
        "publicar_web": request.form.get("publicar_web", "1"),
    }


@bp.route("/inventario/nuevo", methods=["GET", "POST"])
@admin_requerido
def inventario_nuevo():
    con = db.get_db()
    datos = {
        "unidad": "pieza", "categoria": "Frutas deshidratadas", "stock_minimo": "3", "cantidad": "0", "costo": "0",
        "presentacion": "", "descripcion_larga": "", "imagen": "", "grupo_web": "", "destacado": "0", "publicar_web": "1",
    }
    if request.method == "POST":
        datos = _datos_form_producto()
        try:
            db.crear_producto(con, {**datos, "usuario_id": g.usuario["id"]})
        except ValueError as exc:
            flash(str(exc), "danger")
        else:
            sync = _sincronizar_silencioso(con)
            flash(f"Producto «{datos['descripcion']}» creado.", "success")
            if sync is not None and not sync.get("ok"):
                flash(f"No se pudo actualizar el Centro de Operaciones: {sync.get('motivo')}", "warning")
            web = _sincronizar_tienda_silenciosa(con)
            if web is not None and not web.get("ok"):
                flash(f"No se pudo publicar en la tienda web: {web.get('motivo')}", "warning")
            return redirect(url_for("pos.inventario"))
    return render_template("producto_form.html", producto=datos, es_nuevo=True)


@bp.route("/inventario/<int:producto_id>/editar", methods=["GET", "POST"])
@admin_requerido
def inventario_editar(producto_id):
    con = db.get_db()
    producto = db.obtener_producto(con, producto_id)
    if not producto:
        abort(404, description="Producto no encontrado.")
    datos = dict(producto)
    datos["diaoferta"] = "" if producto["diaoferta"] is None else producto["diaoferta"]
    if request.method == "POST":
        datos = _datos_form_producto()
        try:
            db.actualizar_producto(con, producto_id, {**datos, "usuario_id": g.usuario["id"]})
        except ValueError as exc:
            flash(str(exc), "danger")
        else:
            sync = _sincronizar_silencioso(con)
            flash(f"Producto «{datos['descripcion']}» actualizado.", "success")
            if sync is not None and not sync.get("ok"):
                flash(f"No se pudo actualizar el Centro de Operaciones: {sync.get('motivo')}", "warning")
            web = _sincronizar_tienda_silenciosa(con)
            if web is not None and not web.get("ok"):
                flash(f"No se pudo publicar en la tienda web: {web.get('motivo')}", "warning")
            return redirect(url_for("pos.inventario"))
    return render_template("producto_form.html", producto=datos, es_nuevo=False, producto_id=producto_id)


@bp.route("/inventario/<int:producto_id>/alternar", methods=["POST"])
@admin_requerido
def inventario_alternar(producto_id):
    con = db.get_db()
    producto = db.obtener_producto(con, producto_id)
    if not producto:
        abort(404, description="Producto no encontrado.")
    db.alternar_producto(con, producto_id)
    flash("Producto " + ("desactivado." if producto["activo"] else "reactivado."), "info")
    _sincronizar_silencioso(con)
    _sincronizar_tienda_silenciosa(con)
    return redirect(url_for("pos.inventario", q=(request.form.get("q") or None)))


@bp.route("/faltantes")
@admin_requerido
def faltantes():
    """Lista de pedido: productos activos con stock en o por debajo del mínimo y cuánto falta exactamente."""
    con = db.get_db()
    filas = db.faltantes(con)
    resumen = {
        "productos": len(filas),
        "agotados": sum(1 for f in filas if f["cantidad"] <= 0),
        "bajos": sum(1 for f in filas if f["cantidad"] > 0),
        "piezas": sum(int(f["faltante"]) for f in filas),
        "costo_estimado": round(sum(float(f["costo_estimado"]) for f in filas), 2),
    }
    return render_template("faltantes.html", filas=filas, resumen=resumen, generado=db.ahora_local())


@bp.route("/exportar/faltantes.csv")
@admin_requerido
def exportar_faltantes():
    con = db.get_db()
    nombre = f"faltantes-por-pedir-{db.ahora_local().strftime('%Y%m%d-%H%M')}.csv"
    return _respuesta_csv(centro.exportar_faltantes_csv(con), nombre)


@bp.route("/inventario/catalogo-real", methods=["POST"])
@admin_requerido
def inventario_catalogo_real():
    con = db.get_db()
    db.set_config(con, "catalogo_ejemplo", "0")
    con.commit()
    flash("Listo: el catálogo ya no se marcará como de ejemplo.", "success")
    return redirect(url_for("pos.inventario"))


# --------------------------------------------------------------------------- #
# Reportes, sincronización y exportaciones
# --------------------------------------------------------------------------- #
@bp.route("/reportes")
@admin_requerido
def reportes():
    con = db.get_db()
    hoy = db.ahora_local()
    fecha_hoy = hoy.strftime("%Y-%m-%d")
    resumen = db.resumen_dia(con, fecha_hoy)
    metodos = db.ventas_por_metodo(con, fecha_hoy)
    ultimos = db.resumen_ultimos_dias(con, hoy, 7)
    desde = (hoy - timedelta(days=6)).strftime("%Y-%m-%d")
    top = db.top_productos(con, desde, fecha_hoy, 5)
    datos = {
        "resumen": resumen, "metodos": metodos, "ultimos": ultimos, "top": top,
        "bajos": db.stock_bajo(con), "total_productos": con.execute("SELECT COUNT(*) FROM productos WHERE activo = 1").fetchone()[0],
        "total_ventas": con.execute("SELECT COUNT(*) FROM ventas WHERE estado = 'completada'").fetchone()[0],
        "ultima_sync": db.get_config(con, "ultima_sync", ""),
    }
    return render_template("reportes.html", **datos)


@bp.route("/sincronizar", methods=["POST"])
@admin_requerido
def sincronizar():
    con = db.get_db()
    resultado = centro.sincronizar_centro(con)
    if resultado.get("ok"):
        flash(f"Centro de Operaciones actualizado: {resultado['ventas']} ventas activas y {resultado['filas']} filas en ventas.csv.", "success")
    else:
        flash(f"No se pudo sincronizar: {resultado.get('motivo')}", "danger")
    return redirect(_siguiente_seguro(request.form.get("next"), url_for("pos.reportes")))


def _respuesta_csv(contenido: str, nombre: str):
    datos = ("\ufeff" + contenido).encode("utf-8")
    resp = make_response(datos)
    resp.headers["Content-Type"] = "text/csv; charset=utf-8"
    resp.headers["Content-Disposition"] = f"attachment; filename={nombre}"
    return resp


@bp.route("/exportar/ventas.csv")
@admin_requerido
def exportar_ventas():
    con = db.get_db()
    incluir = request.args.get("todas") == "1"
    nombre = f"ventas-pos-{db.ahora_local().strftime('%Y%m%d-%H%M')}.csv"
    return _respuesta_csv(centro.exportar_ventas_csv(con, incluir_canceladas=incluir), nombre)


@bp.route("/exportar/inventario.csv")
@admin_requerido
def exportar_inventario():
    con = db.get_db()
    nombre = f"inventario-pos-{db.ahora_local().strftime('%Y%m%d-%H%M')}.csv"
    return _respuesta_csv(centro.exportar_inventario_csv(con), nombre)


# --------------------------------------------------------------------------- #
# Recepción de mercancía (entradas de inventario) — disponible para empleados y gerente
# --------------------------------------------------------------------------- #
@bp.route("/entradas")
@login_requerido
def entradas():
    con = db.get_db()
    q = (request.args.get("q") or "").strip()
    productos = db.listar_productos(con, q)
    if len(productos) > 80:
        productos = productos[:80]
        flash("Hay muchos resultados; escribe más letras o el código exacto para refinar.", "info")
    return render_template("entradas.html", productos=productos, q=q, ultimas=db.ultimas_entradas(con, 15))


@bp.route("/entradas/registrar", methods=["POST"])
@login_requerido
def entrada_registrar():
    con = db.get_db()
    q = (request.form.get("q") or "").strip()
    nota = (request.form.get("nota") or "").strip()[:160]
    cantidad = request.form.get("cantidad", "").strip()

    producto = None
    if request.form.get("producto_id"):
        try:
            producto = db.obtener_producto(con, int(request.form.get("producto_id")))
        except (TypeError, ValueError):
            producto = None
    elif (request.form.get("codigo") or "").strip():
        producto = db.obtener_producto_por_codigo(con, request.form.get("codigo"))
    if not producto:
        flash("No se encontró el producto. Revisa el código de barras o número de producto.", "danger")
        return redirect(url_for("pos.entradas", q=q or None))
    try:
        actualizado = db.registrar_entrada(con, producto["id"], cantidad, nota, g.usuario["id"])
    except ValueError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("pos.entradas", q=q or None))

    sync = _sincronizar_silencioso(con)
    flash(
        f"Entrada registrada: +{int(cantidad)} a «{actualizado['descripcion']}». "
        f"Stock actual: {actualizado['cantidad']} {actualizado['unidad']}(s).",
        "success",
    )
    if sync is not None and not sync.get("ok"):
        flash(f"El inventario se actualizó, pero no se sincronizó con el Centro de Operaciones: {sync.get('motivo')}", "warning")
    return redirect(url_for("pos.entradas", q=q or None))


# --------------------------------------------------------------------------- #
# Tienda web: publicación del catálogo en Google Sheets (admin)
# --------------------------------------------------------------------------- #
@bp.route("/tienda")
@admin_requerido
def tienda_web():
    con = db.get_db()
    cfg = db.all_config(con)
    publicados = con.execute("SELECT COUNT(*) FROM productos WHERE activo = 1 AND publicar_web = 1").fetchone()[0]
    total = con.execute("SELECT COUNT(*) FROM productos WHERE activo = 1").fetchone()[0]
    return render_template("tienda.html", cfg=cfg, publicados=publicados, total=total,
                           llave_ok=tienda.ruta_llave().exists())


@bp.route("/tienda/crear-hoja", methods=["POST"])
@admin_requerido
def tienda_crear_hoja():
    con = db.get_db()
    res = tienda.crear_hoja(con)
    if res.get("ok"):
        flash("Hoja de Google creada y compartida. Publicando el catálogo…", "success")
        sync = tienda.sincronizar_catalogo_google(con)
        if sync.get("ok"):
            flash(f"Catálogo publicado: {sync['filas']} SKUs en la hoja de Google.", "success")
        else:
            flash(f"La hoja se creó, pero no se pudo publicar el catálogo: {sync.get('motivo')}", "warning")
    else:
        flash(f"No se pudo crear la hoja: {res.get('motivo')}", "danger")
    return redirect(url_for("pos.tienda_web"))


@bp.route("/tienda/sincronizar", methods=["POST"])
@admin_requerido
def tienda_sincronizar():
    con = db.get_db()
    res = tienda.sincronizar_catalogo_google(con)
    if res.get("ok"):
        flash(f"Catálogo publicado en Google Sheets: {res['filas']} SKUs ({res['hora']}). La tienda web ya muestra los cambios.", "success")
    else:
        flash(f"No se pudo publicar en la tienda web: {res.get('motivo')}", "danger")
    return redirect(url_for("pos.tienda_web"))


@bp.route("/tienda/ajustes", methods=["POST"])
@admin_requerido
def tienda_ajustes():
    con = db.get_db()
    db.set_config(con, "tienda_web_url", (request.form.get("tienda_web_url") or "").strip())
    db.set_config(con, "tienda_sync_auto", "1" if request.form.get("tienda_sync_auto") else "0")
    con.commit()
    flash("Ajustes de la tienda guardados.", "success")
    return redirect(url_for("pos.tienda_web"))


# --------------------------------------------------------------------------- #
# Ajustes y usuarios (admin)
# --------------------------------------------------------------------------- #
@bp.route("/ajustes", methods=["GET", "POST"])
@admin_requerido
def ajustes():
    con = db.get_db()
    if request.method == "POST":
        accion = request.form.get("accion", "")
        if accion == "negocio":
            nombre = request.form.get("nombre_negocio", "").strip() or "Garnituras y Carne Seca"
            db.set_config(con, "nombre_negocio", nombre)
            db.set_config(con, "mensaje_ticket", request.form.get("mensaje_ticket", "").strip() or "¡Gracias por su compra!")
            db.set_config(con, "telefono_negocio", request.form.get("telefono_negocio", "").strip())
            db.set_config(con, "direccion_negocio", request.form.get("direccion_negocio", "").strip())
            dias = sorted({int(d) for d in request.form.getlist("dias_oferta") if d.isdigit() and 0 <= int(d) <= 6})
            db.set_config(con, "dias_oferta", ",".join(str(d) for d in dias))
            db.set_config(con, "sincronizar_auto", "1" if request.form.get("sincronizar_auto") else "0")
            con.commit()
            _sincronizar_silencioso(con)
            web = _sincronizar_tienda_silenciosa(con)
            flash("Ajustes del negocio guardados.", "success")
            if web is not None and not web.get("ok"):
                flash(f"No se pudo publicar en la tienda web: {web.get('motivo')}", "warning")
        elif accion == "password":
            nueva = request.form.get("nueva", "")
            if nueva != request.form.get("confirmar", ""):
                flash("La nueva contraseña y su confirmación no coinciden.", "danger")
            else:
                try:
                    db.cambiar_password(con, g.usuario["id"], request.form.get("actual", ""), nueva)
                except ValueError as exc:
                    flash(str(exc), "danger")
                else:
                    flash("Contraseña actualizada.", "success")
        elif accion == "usuario_nuevo":
            try:
                db.crear_usuario(con, request.form.get("usuario", ""), request.form.get("nombre", ""),
                                 request.form.get("password", ""), rol="vendedor")
            except ValueError as exc:
                flash(str(exc), "danger")
            else:
                flash("Usuario vendedor creado.", "success")
        elif accion == "usuario_alternar":
            try:
                uid = int(request.form.get("usuario_id"))
            except (TypeError, ValueError):
                uid = None
            objetivo = db.obtener_usuario(con, uid) if uid else None
            if not objetivo:
                flash("Usuario no encontrado.", "danger")
            elif objetivo["id"] == g.usuario["id"]:
                flash("No puedes desactivar tu propia cuenta.", "danger")
            elif objetivo["rol"] == "admin" and objetivo["activo"]:
                admins_activos = con.execute("SELECT COUNT(*) FROM usuarios WHERE rol = 'admin' AND activo = 1").fetchone()[0]
                if admins_activos <= 1:
                    flash("Debe quedar al menos un administrador activo.", "danger")
                    return redirect(url_for("pos.ajustes"))
                db.alternar_usuario(con, objetivo["id"])
                flash("Usuario actualizado.", "info")
            else:
                db.alternar_usuario(con, objetivo["id"])
                flash("Usuario actualizado.", "info")
        return redirect(url_for("pos.ajustes"))
    return render_template("ajustes.html", usuarios=db.listar_usuarios(con))


# --------------------------------------------------------------------------- #
# Conexión para el celular (URL + QR)
# --------------------------------------------------------------------------- #
def _url_ngrok(puerto: str):
    """Devuelve la URL pública del POS: archivo escrito por iniciar_pos.ps1 o API de ngrok de nuestro puerto."""
    try:
        archivo = Path(__file__).resolve().parent.parent / "datos" / "url_publica.txt"
        if archivo.exists():
            url = archivo.read_text(encoding="utf-8").strip()
            if url.startswith("https://"):
                return url
    except Exception:
        pass
    for api in ("http://127.0.0.1:4041/api/tunnels", "http://127.0.0.1:4040/api/tunnels"):
        try:
            with urllib.request.urlopen(api, timeout=0.8) as resp:
                datos = jsonlib.loads(resp.read().decode("utf-8"))
            for tunel in datos.get("tunnels", []):
                addr = str(tunel.get("config", {}).get("addr", "")).rstrip("/")
                if addr.endswith(f":{puerto}") and str(tunel.get("public_url", "")).startswith("https://"):
                    return tunel["public_url"]
        except Exception:
            continue
    return None


def _ip_local():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return None


def _qr_svg(texto: str):
    try:
        import qrcode
        import qrcode.image.svg
        qr = qrcode.QRCode(border=2, box_size=10)
        qr.add_data(texto)
        qr.make(fit=True)
        imagen = qr.make_image(image_factory=qrcode.image.svg.SvgPathImage)
        buffer = io.BytesIO()
        imagen.save(buffer)
        svg = buffer.getvalue().decode("utf-8")
        svg = re.sub(r"<\?xml[^>]*\?>", "", svg).strip()
        return Markup(svg)
    except Exception:
        return None


@bp.route("/conexion")
@admin_requerido
def conexion():
    puerto = str(os.environ.get("PORT", "5000"))
    publica = _url_ngrok(puerto)
    if not publica:
        reenviado_host = request.headers.get("X-Forwarded-Host")
        if reenviado_host:
            esquema = request.headers.get("X-Forwarded-Proto", "https").split(",")[0].strip()
            publica = f"{esquema}://{reenviado_host}"
        elif request.host and not request.host.startswith(("127.0.0.1", "localhost")):
            publica = request.url_root.rstrip("/")
    local = f"http://127.0.0.1:{puerto}"
    ip = _ip_local()
    lan = f"http://{ip}:{puerto}" if ip else None
    elegida = publica or lan or local
    return render_template(
        "conexion.html", publica=publica, local=local, lan=lan, qr=_qr_svg(elegida),
        url_qr=elegida, ngrok_activo=bool(publica), servidor_local=current_app.config.get("SERVER_NAME") or "",
    )


# --------------------------------------------------------------------------- #
# Errores
# --------------------------------------------------------------------------- #
@bp.app_errorhandler(400)
def error_400(error):
    return render_template("error.html", codigo=400, titulo="Solicitud inválida",
                           mensaje=getattr(error, "description", "La solicitud no es válida.")), 400


@bp.app_errorhandler(403)
def error_403(error):
    return render_template("error.html", codigo=403, titulo="Acceso restringido",
                           mensaje=getattr(error, "description", "No tienes permiso para ver esta sección.")), 403


@bp.app_errorhandler(404)
def error_404(error):
    return render_template("error.html", codigo=404, titulo="No encontrado",
                           mensaje="La página o el recurso que buscas no existe."), 404


@bp.app_errorhandler(429)
def error_429(error):
    return render_template("error.html", codigo=429, titulo="Demasiados intentos",
                           mensaje="Espera unos minutos antes de volver a intentarlo."), 429


@bp.app_errorhandler(500)
def error_500(error):
    return render_template("error.html", codigo=500, titulo="Error del servidor",
                           mensaje="Ocurrió un error inesperado. Inténtalo de nuevo."), 500
