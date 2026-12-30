"""Pruebas del punto de venta: ventas, ofertas, inventario, permisos y sincronización."""
from __future__ import annotations

import csv
import re
from datetime import timedelta

import pytest

from pos import create_app, tienda
from pos import db as dbm


# --------------------------------------------------------------------------- #
# Utilidades de prueba
# --------------------------------------------------------------------------- #
@pytest.fixture
def entorno(tmp_path, monkeypatch):
    monkeypatch.setenv("POS_DATA_DIR", str(tmp_path / "datos"))
    centro = tmp_path / "centro"
    admin = centro / "negocio" / "admin"
    admin.mkdir(parents=True)
    (admin / "ventas.csv").write_text(
        "fecha,folio,cliente,producto,cantidad,precio_unitario,costo_unitario,total,canal,estado,notas\n"
        "2026-12-01,V-001,Cliente manual,Garnitura manual,1,35.00,18.00,35.00,WhatsApp,Entregado,registro previo\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("CENTRO_DIR", str(centro))
    app = create_app({
        "TESTING": True,
        "DATABASE": str(tmp_path / "test.db"),
        "SECRET_KEY": "secreto-de-prueba",
        "SEED_EJEMPLOS": True,
        "BACKUP_DIR": str(tmp_path / "respaldos"),
    })
    return {"app": app, "centro": centro, "admin": admin, "db": tmp_path / "test.db", "tmp": tmp_path}


@pytest.fixture
def client(entorno):
    return entorno["app"].test_client()


def token(client) -> str:
    with client.session_transaction() as sess:
        return sess.get("csrf_token", "")


def crear_admin(client) -> None:
    r = client.get("/setup")
    assert r.status_code == 200
    r = client.post("/setup", data={
        "csrf_token": token(client), "usuario": "admin", "nombre": "Isaias",
        "password": "admin12345", "password2": "admin12345",
    })
    assert r.status_code == 302
    assert r.headers["Location"].endswith("/")


def login(client, usuario="admin", password="admin12345") -> None:
    client.get("/login")
    r = client.post("/login", data={"csrf_token": token(client), "usuario": usuario, "password": password})
    assert r.status_code == 302, r.get_data(as_text=True)[:500]


def con_db(entorno):
    return dbm.connect(entorno["db"])


def producto_por_codigo(entorno, codigo):
    con = con_db(entorno)
    try:
        return con.execute("SELECT * FROM productos WHERE codigo = ?", (codigo,)).fetchone()
    finally:
        con.close()


def agregar(client, producto_id, cantidad=1):
    return client.post("/carrito/agregar", data={
        "csrf_token": token(client), "producto_id": producto_id, "cantidad": cantidad,
    })


def leer_ventas_csv(admin):
    with open(admin / "ventas.csv", newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def sin_ofertas(entorno):
    con = con_db(entorno)
    try:
        dbm.set_config(con, "dias_oferta", "")
        con.commit()
    finally:
        con.close()


# --------------------------------------------------------------------------- #
# Pruebas
# --------------------------------------------------------------------------- #
def test_setup_login_y_proteccion_basica(client, entorno):
    # Sin usuarios: / redirige a login y login redirige a setup.
    r = client.get("/")
    assert r.status_code == 302 and "/login" in r.headers["Location"]
    r = client.get("/login")
    assert r.status_code == 302 and "/setup" in r.headers["Location"]

    # Setup no permitido a través de proxy (ngrok) ni con Host público.
    r = client.get("/setup")
    assert r.status_code == 200
    r = client.post("/setup", data={
        "csrf_token": token(client), "usuario": "admin", "nombre": "X",
        "password": "admin12345", "password2": "admin12345",
    }, headers={"X-Forwarded-For": "8.8.8.8", "X-Forwarded-Proto": "https"})
    assert r.status_code == 403
    assert "solo se puede crear desde la PC" in r.get_data(as_text=True)
    # ngrok no siempre agrega X-Forwarded-*: el Host público también debe bloquear /setup y /login.
    cliente_publico = entorno["app"].test_client()
    r = cliente_publico.get("/setup", headers={"Host": "exposure-glitch-poser.ngrok-free.dev"})
    assert r.status_code == 403
    r = cliente_publico.get("/login", headers={"Host": "exposure-glitch-poser.ngrok-free.dev"})
    assert r.status_code == 403
    assert "no tiene cuenta de administrador" in r.get_data(as_text=True)

    # Setup local correcto.
    crear_admin(client)
    r = client.get("/")
    assert r.status_code == 200
    assert "catálogo de ejemplo" in r.get_data(as_text=True)

    # POST sin token CSRF -> 400.
    r = client.post("/carrito/vaciar", data={})
    assert r.status_code == 400

    # Logout y login incorrecto/correcto.
    r = client.post("/logout", data={"csrf_token": token(client)})
    assert r.status_code == 302
    client.get("/login")
    r = client.post("/login", data={"csrf_token": token(client), "usuario": "admin", "password": "mala"})
    assert r.status_code == 200 and "incorrectos" in r.get_data(as_text=True)
    login(client)
    assert client.get("/").status_code == 200


def test_flujo_de_venta_y_sincronizacion(client, entorno):
    crear_admin(client)
    sin_ofertas(entorno)
    g1 = producto_por_codigo(entorno, "G001")
    assert g1["cantidad"] == 24 and float(g1["precio"]) == 35.0

    r = agregar(client, g1["id"], 2)
    assert r.status_code == 302
    r = client.get("/cobrar")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "$70.00" in html

    r = client.post("/vender", data={
        "csrf_token": token(client), "metodo_pago": "Efectivo", "recibido": "100",
        "cliente": "Juan Pérez", "notas": "para llevar",
    })
    assert r.status_code == 302 and "/ticket/POS-000001" in r.headers["Location"]
    ticket = client.get(r.headers["Location"]).get_data(as_text=True)
    assert "POS-000001" in ticket and "$70.00" in ticket and "$30.00" in ticket and "Juan Pérez" in ticket

    con = con_db(entorno)
    try:
        venta = con.execute("SELECT * FROM ventas WHERE folio = 'POS-000001'").fetchone()
        assert venta["estado"] == "completada" and float(venta["total"]) == 70.0 and float(venta["descuento"]) == 0.0
        assert float(venta["cambio"]) == 30.0 and float(venta["recibido"]) == 100.0
        detalle = con.execute("SELECT * FROM venta_detalle WHERE venta_id = ?", (venta["id"],)).fetchall()
        assert len(detalle) == 1 and detalle[0]["cantidad"] == 2 and float(detalle[0]["precio_unitario"]) == 35.0
        assert con.execute("SELECT cantidad FROM productos WHERE id = ?", (g1["id"],)).fetchone()[0] == 22
        mov = con.execute("SELECT * FROM movimientos WHERE tipo = 'venta'").fetchall()
        assert len(mov) == 1 and mov[0]["cantidad"] == -2 and mov[0]["venta_id"] == venta["id"]
    finally:
        con.close()

    # Sincronización con el Centro de Operaciones: conserva filas ajenas y agrega las del POS.
    filas = leer_ventas_csv(entorno["admin"])
    assert [f["folio"] for f in filas if f["folio"].startswith("POS-")] == ["POS-000001-01"]
    assert any(f["folio"] == "V-001" for f in filas)
    pos_row = next(f for f in filas if f["folio"] == "POS-000001-01")
    assert pos_row["fecha"] == dbm.ahora_local().strftime("%Y-%m-%d")
    assert pos_row["cliente"] == "Juan Pérez" and pos_row["producto"] == "Garnituras clásicas (bolsa chica)"
    assert pos_row["cantidad"] == "2" and pos_row["precio_unitario"] == "35.00" and pos_row["total"] == "70.00"
    assert pos_row["costo_unitario"] == "18.00" and pos_row["canal"] == "Punto de venta" and pos_row["estado"] == "Entregado"
    assert "POS-000001" in pos_row["notas"] and "Efectivo" in pos_row["notas"] and "para llevar" in pos_row["notas"]
    inventario = (entorno["admin"] / "inventario-pos.csv").read_text(encoding="utf-8")
    assert "G001" in inventario and "Garnituras clásicas (bolsa chica)" in inventario
    with open(entorno["admin"] / "inventario-pos.csv", newline="", encoding="utf-8") as f:
        inv = {r["codigo"]: r for r in csv.DictReader(f)}
    assert inv["G001"]["cantidad"] == "22" and inv["G001"]["estado"] == "OK"

    # Re-sincronizar es idempotente (no duplica filas).
    r = client.post("/sincronizar", data={"csrf_token": token(client)})
    assert r.status_code == 302
    filas = leer_ventas_csv(entorno["admin"])
    assert len([f for f in filas if f["folio"].startswith("POS-")]) == 1
    assert len([f for f in filas if f["folio"] == "V-001"]) == 1

    # Segunda venta con transferencia (sin cambio ni recibido).
    g2 = producto_por_codigo(entorno, "G002")
    agregar(client, g2["id"], 1)
    r = client.post("/vender", data={"csrf_token": token(client), "metodo_pago": "Transferencia"})
    assert r.status_code == 302 and "/ticket/POS-000002" in r.headers["Location"]
    filas = leer_ventas_csv(entorno["admin"])
    assert [f["folio"] for f in filas if f["folio"].startswith("POS-")] == ["POS-000001-01", "POS-000002-01"]


def test_precio_no_se_puede_manipular_y_validaciones(client, entorno):
    crear_admin(client)
    sin_ofertas(entorno)
    g1 = producto_por_codigo(entorno, "G001")

    # El formulario de venta no acepta precio/total del cliente.
    agregar(client, g1["id"], 1)
    r = client.post("/vender", data={
        "csrf_token": token(client), "metodo_pago": "Efectivo", "recibido": "35",
        "precio": "1", "total": "1", "precio_unitario": "1",
    })
    assert r.status_code == 302 and "/ticket/POS-000001" in r.headers["Location"]
    con = con_db(entorno)
    try:
        v = con.execute("SELECT * FROM ventas WHERE folio = 'POS-000001'").fetchone()
        assert float(v["total"]) == 35.0
    finally:
        con.close()

    # No se puede agregar más que el stock disponible.
    r = agregar(client, g1["id"], 999)
    assert r.status_code == 302
    with client.session_transaction() as sess:
        assert sess.get("carrito", []) == []
    r = client.post("/vender", data={"csrf_token": token(client), "metodo_pago": "Efectivo"}, follow_redirects=True)
    assert "vacío" in r.get_data(as_text=True)

    # Efectivo insuficiente: no se registra la venta.
    agregar(client, g1["id"], 1)
    r = client.post("/vender", data={"csrf_token": token(client), "metodo_pago": "Efectivo", "recibido": "20"})
    assert r.status_code == 302 and r.headers["Location"].endswith("/cobrar")
    r = client.get("/cobrar")
    assert r.status_code == 200 and "menor al total" in r.get_data(as_text=True)
    con = con_db(entorno)
    try:
        assert con.execute("SELECT COUNT(*) FROM ventas WHERE estado = 'completada'").fetchone()[0] == 1
        assert con.execute("SELECT cantidad FROM productos WHERE id = ?", (g1["id"],)).fetchone()[0] == 23
    finally:
        con.close()

    # Stock cambia entre agregar y cobrar: el cobro falla y no deja stock negativo.
    con = con_db(entorno)
    try:
        con.execute("UPDATE productos SET cantidad = 0 WHERE id = ?", (g1["id"],))
        con.commit()
    finally:
        con.close()
    r = client.post("/vender", data={"csrf_token": token(client), "metodo_pago": "Efectivo", "recibido": "50"})
    assert r.status_code == 302 and r.headers["Location"].endswith("/cobrar")
    r = client.get("/cobrar", follow_redirects=True)
    assert "No hay stock suficiente" in r.get_data(as_text=True)
    con = con_db(entorno)
    try:
        assert con.execute("SELECT COUNT(*) FROM ventas").fetchone()[0] == 1
        assert con.execute("SELECT cantidad FROM productos WHERE id = ?", (g1["id"],)).fetchone()[0] == 0
    finally:
        con.close()

    # Con stock suficiente, el pago exacto funciona y devuelve cambio correcto.
    con = con_db(entorno)
    try:
        con.execute("UPDATE productos SET cantidad = 5 WHERE id = ?", (g1["id"],))
        con.commit()
    finally:
        con.close()
    client.post("/carrito/vaciar", data={"csrf_token": token(client)})
    agregar(client, g1["id"], 1)
    r = client.post("/vender", data={"csrf_token": token(client), "metodo_pago": "Efectivo", "recibido": "50"})
    assert r.status_code == 302 and "/ticket/POS-000002" in r.headers["Location"]
    ticket = client.get(r.headers["Location"]).get_data(as_text=True)
    assert "$15.00" in ticket  # cambio


def test_ofertas_por_dia(client, entorno):
    crear_admin(client)
    hoy = dbm.ahora_local().weekday()
    con = con_db(entorno)
    try:
        dbm.set_config(con, "dias_oferta", str(hoy))
        con.commit()
    finally:
        con.close()
    g1 = producto_por_codigo(entorno, "G001")
    agregar(client, g1["id"], 1)
    html = client.get("/cobrar").get_data(as_text=True)
    assert "$28.00" in html and "Oferta" in html
    r = client.post("/vender", data={"csrf_token": token(client), "metodo_pago": "Efectivo", "recibido": "28"})
    assert r.status_code == 302
    con = con_db(entorno)
    try:
        v = con.execute("SELECT * FROM ventas WHERE folio = 'POS-000001'").fetchone()
        assert float(v["total"]) == 28.0 and float(v["descuento"]) == 7.0 and float(v["subtotal"]) == 35.0
        d = con.execute("SELECT * FROM venta_detalle WHERE venta_id = ?", (v["id"],)).fetchone()
        assert float(d["precio_normal"]) == 35.0 and float(d["precio_unitario"]) == 28.0 and float(d["ahorro"]) == 7.0
    finally:
        con.close()
    assert "Ahorro por oferta" in client.get(r.headers["Location"]).get_data(as_text=True)
    # El precio de oferta quedó registrado en el Centro con el precio real cobrado.
    fila = next(f for f in leer_ventas_csv(entorno["admin"]) if f["folio"] == "POS-000001-01")
    assert fila["precio_unitario"] == "28.00" and fila["total"] == "28.00"

    # Otro día sin oferta: se cobra el precio normal.
    con = con_db(entorno)
    try:
        dbm.set_config(con, "dias_oferta", str((hoy + 1) % 7))
        con.commit()
    finally:
        con.close()
    c1 = producto_por_codigo(entorno, "C001")
    agregar(client, c1["id"], 1)
    r = client.post("/vender", data={"csrf_token": token(client), "metodo_pago": "Efectivo", "recibido": "85"})
    assert r.status_code == 302 and "/ticket/POS-000002" in r.headers["Location"]
    con = con_db(entorno)
    try:
        v = con.execute("SELECT * FROM ventas WHERE folio = 'POS-000002'").fetchone()
        assert float(v["total"]) == 85.0 and float(v["descuento"]) == 0.0
    finally:
        con.close()


def test_cancelar_venta_y_permisos_de_vendedor(client, entorno):
    crear_admin(client)
    sin_ofertas(entorno)
    con = con_db(entorno)
    try:
        dbm.crear_usuario(con, "vendedor1", "Vendedor Uno", "clave123", rol="vendedor")
    finally:
        con.close()
    g1 = producto_por_codigo(entorno, "G001")
    agregar(client, g1["id"], 3)
    r = client.post("/vender", data={"csrf_token": token(client), "metodo_pago": "Efectivo"})
    assert r.status_code == 302
    assert producto_por_codigo(entorno, "G001")["cantidad"] == 21
    assert len([f for f in leer_ventas_csv(entorno["admin"]) if f["folio"].startswith("POS-")]) == 1

    # Vendedor: puede vender y ver ventas, pero no inventario/reportes/ajustes ni cancelar.
    client.post("/logout", data={"csrf_token": token(client)})
    login(client, "vendedor1", "clave123")
    for ruta in ("/inventario", "/reportes", "/ajustes", "/inventario/nuevo"):
        assert client.get(ruta).status_code == 403, ruta
    assert client.get("/").status_code == 200
    assert client.get("/ventas").status_code == 200
    con = con_db(entorno)
    try:
        venta_id = con.execute("SELECT id FROM ventas WHERE folio = 'POS-000001'").fetchone()["id"]
    finally:
        con.close()
    r = client.post(f"/ventas/{venta_id}/cancelar", data={"csrf_token": token(client)})
    assert r.status_code == 403
    assert producto_por_codigo(entorno, "G001")["cantidad"] == 21

    # Admin cancela: restaura stock y quita las filas POS del Centro (conserva las manuales).
    client.post("/logout", data={"csrf_token": token(client)})
    login(client)
    r = client.post(f"/ventas/{venta_id}/cancelar", data={"csrf_token": token(client)})
    assert r.status_code == 302
    assert producto_por_codigo(entorno, "G001")["cantidad"] == 24
    con = con_db(entorno)
    try:
        assert con.execute("SELECT estado FROM ventas WHERE id = ?", (venta_id,)).fetchone()["estado"] == "cancelada"
        movs = con.execute("SELECT * FROM movimientos WHERE tipo = 'cancelacion'").fetchall()
        assert len(movs) == 1 and movs[0]["cantidad"] == 3
    finally:
        con.close()
    filas = leer_ventas_csv(entorno["admin"])
    assert not [f for f in filas if f["folio"].startswith("POS-")]
    assert any(f["folio"] == "V-001" for f in filas)
    # Cancelar de nuevo no truena.
    r = client.post(f"/ventas/{venta_id}/cancelar", data={"csrf_token": token(client)}, follow_redirects=True)
    assert "ya fue cancelada" in r.get_data(as_text=True)
    assert producto_por_codigo(entorno, "G001")["cantidad"] == 24


def test_inventario_crud_y_ajustes(client, entorno):
    crear_admin(client)
    base = {"csrf_token": token(client)}
    # Crear producto válido.
    r = client.post("/inventario/nuevo", data={
        **base, "codigo": "T001", "descripcion": "Producto de prueba", "categoria": "Extras",
        "precio": "12.50", "diaoferta": "", "costo": "5", "cantidad": "10", "stock_minimo": "2", "unidad": "pieza",
    })
    assert r.status_code == 302
    p = producto_por_codigo(entorno, "T001")
    assert p and p["cantidad"] == 10 and float(p["precio"]) == 12.5 and p["diaoferta"] is None

    # Duplicado y oferta inválida se rechazan.
    r = client.post("/inventario/nuevo", data={
        **base, "codigo": "T001", "descripcion": "Otro", "categoria": "Extras",
        "precio": "10", "diaoferta": "", "costo": "1", "cantidad": "1", "stock_minimo": "0", "unidad": "pieza",
    })
    assert r.status_code == 200 and "Ya existe un producto" in r.get_data(as_text=True)
    r = client.post(f"/inventario/{p['id']}/editar", data={
        **base, "codigo": "T001", "descripcion": "Producto de prueba", "categoria": "Extras",
        "precio": "10", "diaoferta": "12", "costo": "5", "cantidad": "10", "stock_minimo": "2", "unidad": "pieza",
    })
    assert r.status_code == 200 and "menor al precio normal" in r.get_data(as_text=True)

    # Editar precio y stock (genera ajuste de inventario).
    r = client.post(f"/inventario/{p['id']}/editar", data={
        **base, "codigo": "T001", "descripcion": "Producto de prueba", "categoria": "Extras",
        "precio": "15", "diaoferta": "12", "costo": "5", "cantidad": "7", "stock_minimo": "2", "unidad": "pieza",
    })
    assert r.status_code == 302
    p2 = producto_por_codigo(entorno, "T001")
    assert float(p2["precio"]) == 15.0 and float(p2["diaoferta"]) == 12.0 and p2["cantidad"] == 7
    con = con_db(entorno)
    try:
        ajuste = con.execute("SELECT * FROM movimientos WHERE tipo = 'ajuste' AND producto_id = ?", (p["id"],)).fetchone()
        assert ajuste["cantidad"] == -3
    finally:
        con.close()

    # Desactivar: desaparece de la búsqueda del POS.
    r = client.post(f"/inventario/{p['id']}/alternar", data=base)
    assert r.status_code == 302
    assert producto_por_codigo(entorno, "T001")["activo"] == 0
    client.get("/inventario")  # consume el mensaje flash de la redirección anterior
    html_busqueda = client.get("/?q=T001").get_data(as_text=True)
    assert "No se encontraron productos" in html_busqueda and "Producto de prueba" not in html_busqueda

    # Marcar catálogo como real.
    r = client.post("/inventario/catalogo-real", data=base)
    assert r.status_code == 302
    con = con_db(entorno)
    try:
        assert dbm.get_config(con, "catalogo_ejemplo") == "0"
    finally:
        con.close()

    # Ajustes del negocio: nombre, mensaje y días de oferta.
    r = client.post("/ajustes", data={
        **base, "accion": "negocio", "nombre_negocio": "Mi Negocio", "mensaje_ticket": "Vuelve pronto",
        "telefono_negocio": "5512345678", "direccion_negocio": "CDMX", "dias_oferta": ["1", "4"],
        "sincronizar_auto": "on",
    })
    assert r.status_code == 302
    con = con_db(entorno)
    try:
        assert dbm.get_config(con, "nombre_negocio") == "Mi Negocio"
        assert dbm.get_config(con, "dias_oferta") == "1,4"
        assert dbm.dias_de_oferta(con) == {1, 4}
    finally:
        con.close()
    assert "Mi Negocio" in client.get("/").get_data(as_text=True)


def test_reportes_y_exportaciones(client, entorno):
    crear_admin(client)
    sin_ofertas(entorno)
    g1 = producto_por_codigo(entorno, "G001")
    agregar(client, g1["id"], 2)
    client.post("/vender", data={"csrf_token": token(client), "metodo_pago": "Efectivo", "recibido": "70"})
    r = client.get("/reportes")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "$70.00" in html and "Efectivo" in html and "Garnituras clásicas (bolsa chica)" in html
    r = client.get("/exportar/ventas.csv")
    assert r.status_code == 200 and "text/csv" in r.headers["Content-Type"]
    texto = r.get_data().decode("utf-8-sig")
    assert "POS-000001" in texto and "Garnituras clásicas (bolsa chica)" in texto
    r = client.get("/exportar/inventario.csv")
    assert r.status_code == 200 and "G001" in r.get_data().decode("utf-8-sig")
    r = client.get("/conexion")
    assert r.status_code == 200 and "celular" in r.get_data(as_text=True).lower()


def test_corte_empleado_solo_su_dia_sin_costos_y_gerente_ve_todo(client, entorno):
    crear_admin(client)
    sin_ofertas(entorno)
    con = con_db(entorno)
    try:
        dbm.crear_usuario(con, "vendedor1", "Ana Vendedora", "clave123", rol="vendedor")
        dbm.crear_usuario(con, "vendedor2", "Beto Vendedor", "clave123", rol="vendedor")
        u1 = con.execute("SELECT * FROM usuarios WHERE usuario = 'vendedor1'").fetchone()
        u2 = con.execute("SELECT * FROM usuarios WHERE usuario = 'vendedor2'").fetchone()
        g1 = con.execute("SELECT * FROM productos WHERE codigo = 'G001'").fetchone()
        c1 = con.execute("SELECT * FROM productos WHERE codigo = 'C001'").fetchone()
        ayer = dbm.ahora_local() - timedelta(days=1)
        v_ayer = dbm.crear_venta(con, [{"producto_id": g1["id"], "cantidad": 1}], u1, metodo_pago="Efectivo", recibido=35, ahora=ayer)
        v_hoy1 = dbm.crear_venta(con, [{"producto_id": g1["id"], "cantidad": 2}], u1, metodo_pago="Efectivo", recibido=100)
        v_hoy2 = dbm.crear_venta(con, [{"producto_id": c1["id"], "cantidad": 1}], u2, metodo_pago="Transferencia")
        registrada = con.execute("SELECT * FROM ventas WHERE id = ?", (v_ayer["id"],)).fetchone()
        assert registrada["usuario_nombre"] == "Ana Vendedora"
        assert registrada["fecha_hora"].startswith(ayer.strftime("%Y-%m-%d"))
        assert registrada["fecha"] == ayer.strftime("%Y-%m-%d")
    finally:
        con.close()

    # Empleada: solo su corte de HOY, sin costos ni ganancias.
    client.post("/logout", data={"csrf_token": token(client)})
    login(client, "vendedor1", "clave123")
    html = client.get("/ventas").get_data(as_text=True)
    assert "Mi corte de hoy" in html
    assert v_hoy1["folio"] in html and "$70.00" in html and "Efectivo" in html
    assert v_ayer["folio"] not in html and v_hoy2["folio"] not in html
    assert "Ganancia estimada" not in html and "Costo" not in html and "18.00" not in html

    # Aunque pida otra fecha u otro empleado, sigue viendo solo su día y sus ventas.
    html_ayer = client.get(f"/ventas?fecha={ayer.strftime('%Y-%m-%d')}").get_data(as_text=True)
    assert "Mi corte de hoy" in html_ayer and v_hoy1["folio"] in html_ayer and v_ayer["folio"] not in html_ayer
    html_otro = client.get(f"/ventas?empleado={u2['id']}").get_data(as_text=True)
    assert v_hoy1["folio"] in html_otro and v_hoy2["folio"] not in html_otro

    # Tickets: solo los propios de hoy.
    assert client.get(f"/ticket/{v_hoy1['folio']}").status_code == 200
    assert client.get(f"/ticket/{v_hoy2['folio']}").status_code == 403
    assert client.get(f"/ticket/{v_ayer['folio']}").status_code == 403

    # Gerente: ve todo el historial, cortes por empleado, filtros y costos/ganancias.
    client.post("/logout", data={"csrf_token": token(client)})
    login(client)
    html_admin = client.get("/ventas").get_data(as_text=True)
    assert "Ventas y cortes" in html_admin and "Corte por empleado" in html_admin
    assert "Ganancia estimada" in html_admin and "Ana Vendedora" in html_admin and "Beto Vendedor" in html_admin
    assert v_hoy1["folio"] in html_admin and v_hoy2["folio"] in html_admin and v_ayer["folio"] not in html_admin
    # Totales por empleado del día: Ana $70 en efectivo; Beto $85 por transferencia.
    assert "$70.00" in html_admin and "$85.00" in html_admin

    html_filtrado = client.get(f"/ventas?empleado={u1['id']}").get_data(as_text=True)
    assert v_hoy1["folio"] in html_filtrado and v_hoy2["folio"] not in html_filtrado and "Filtrado por empleado" in html_filtrado

    html_ayer_admin = client.get(f"/ventas?fecha={ayer.strftime('%Y-%m-%d')}").get_data(as_text=True)
    assert v_ayer["folio"] in html_ayer_admin and "Ana Vendedora" in html_ayer_admin and v_hoy1["folio"] not in html_ayer_admin

    # El gerente puede abrir cualquier ticket (de cualquier empleado y de cualquier día).
    assert client.get(f"/ticket/{v_ayer['folio']}").status_code == 200
    assert client.get(f"/ticket/{v_hoy2['folio']}").status_code == 200


def test_entradas_mercancia_y_precios_protegidos(client, entorno):
    crear_admin(client)
    sin_ofertas(entorno)
    con = con_db(entorno)
    try:
        dbm.crear_usuario(con, "vendedor1", "Ana Vendedora", "clave123", rol="vendedor")
        u1 = con.execute("SELECT * FROM usuarios WHERE usuario = 'vendedor1'").fetchone()
        p = con.execute("SELECT * FROM productos WHERE codigo = 'G001'").fetchone()
        precio_antes, costo_antes, stock_antes = float(p["precio"]), float(p["costo"]), int(p["cantidad"])
        p_inactivo = con.execute("SELECT * FROM productos WHERE codigo = 'G003'").fetchone()
        con.execute("UPDATE productos SET activo = 0 WHERE id = ?", (p_inactivo["id"],))
        con.commit()
    finally:
        con.close()

    # Empleado: puede recibir mercancía por código o por producto, sin ver costos.
    client.post("/logout", data={"csrf_token": token(client)})
    login(client, "vendedor1", "clave123")
    r = client.get("/entradas")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "Recibir mercancía" in html and "Costo" not in html

    r = client.post("/entradas/registrar", data={
        "csrf_token": token(client), "codigo": "g001", "cantidad": "5", "nota": "Proveedor La Carne",
    })
    assert r.status_code == 302
    p2 = producto_por_codigo(entorno, "G001")
    assert p2["cantidad"] == stock_antes + 5
    assert float(p2["precio"]) == precio_antes and float(p2["costo"]) == costo_antes  # el precio/costo no se tocan

    r = client.post("/entradas/registrar", data={
        "csrf_token": token(client), "producto_id": p["id"], "cantidad": "3", "nota": "",
    })
    assert r.status_code == 302
    assert producto_por_codigo(entorno, "G001")["cantidad"] == stock_antes + 8

    con = con_db(entorno)
    try:
        movs = con.execute(
            "SELECT * FROM movimientos WHERE tipo = 'entrada' AND producto_id = ? AND motivo LIKE 'Llegada de mercanc%' ORDER BY id",
            (p["id"],),
        ).fetchall()
        assert len(movs) == 2 and movs[0]["cantidad"] == 5 and movs[1]["cantidad"] == 3
        assert movs[0]["usuario_id"] == u1["id"] and "Proveedor La Carne" in movs[0]["motivo"]
    finally:
        con.close()

    # Sincroniza el inventario con el Centro de Operaciones.
    with open(entorno["admin"] / "inventario-pos.csv", newline="", encoding="utf-8") as f:
        inv = {row["codigo"]: row for row in csv.DictReader(f)}
    assert inv["G001"]["cantidad"] == str(stock_antes + 8)

    # Entradas inválidas: cantidad 0, negativa, texto, código inexistente, producto inactivo.
    for datos in (
        {"codigo": "G001", "cantidad": "0"}, {"codigo": "G001", "cantidad": "-4"},
        {"codigo": "G001", "cantidad": "abc"}, {"codigo": "NOEXISTE", "cantidad": "2"},
        {"codigo": p_inactivo["codigo"], "cantidad": "2"},
    ):
        r = client.post("/entradas/registrar", data={"csrf_token": token(client), **datos}, follow_redirects=True)
        assert r.status_code == 200
    assert producto_por_codigo(entorno, "G001")["cantidad"] == stock_antes + 8
    assert producto_por_codigo(entorno, p_inactivo["codigo"])["cantidad"] == int(p_inactivo["cantidad"])

    html = client.get("/entradas").get_data(as_text=True)
    assert "Proveedor La Carne" in html and "Ana Vendedora" in html and "Costo" not in html

    # El empleado no puede crear/editar productos, cambiar precios ni entrar a secciones del gerente.
    for ruta in (
        f"/inventario/{p['id']}/editar", "/inventario", "/inventario/nuevo",
        "/reportes", "/ajustes", "/conexion", "/exportar/ventas.csv", "/exportar/inventario.csv",
    ):
        assert client.get(ruta).status_code == 403, ruta
    assert client.post("/inventario/catalogo-real", data={"csrf_token": token(client)}).status_code == 403
    r = client.post("/inventario/nuevo", data={
        "csrf_token": token(client), "codigo": "X999", "descripcion": "No permitido", "categoria": "Extras",
        "precio": "1", "diaoferta": "", "costo": "1", "cantidad": "1", "stock_minimo": "0", "unidad": "pieza",
    })
    assert r.status_code == 403
    r = client.post(f"/inventario/{p['id']}/editar", data={
        "csrf_token": token(client), "codigo": "G001", "descripcion": "Precio hackeado", "categoria": "Garnituras",
        "precio": "1", "diaoferta": "0.5", "costo": "0.5", "cantidad": "999", "stock_minimo": "1", "unidad": "bolsa",
    })
    assert r.status_code == 403
    r = client.post(f"/inventario/{p['id']}/alternar", data={"csrf_token": token(client)})
    assert r.status_code == 403
    r = client.post("/ajustes", data={"csrf_token": token(client), "accion": "negocio", "nombre_negocio": "Hackeado"})
    assert r.status_code == 403
    p3 = producto_por_codigo(entorno, "G001")
    assert float(p3["precio"]) == precio_antes and float(p3["costo"]) == costo_antes
    assert p3["descripcion"] == p["descripcion"] and p3["cantidad"] == stock_antes + 8

    # El gerente sí ve costos, puede recibir mercancía y modificar precios.
    client.post("/logout", data={"csrf_token": token(client)})
    login(client)
    assert "Costo" in client.get("/entradas").get_data(as_text=True)
    r = client.post(f"/inventario/{p['id']}/editar", data={
        "csrf_token": token(client), "codigo": "G001", "descripcion": p["descripcion"], "categoria": "Garnituras",
        "precio": "40", "diaoferta": "28", "costo": "18", "cantidad": str(stock_antes + 8), "stock_minimo": "5", "unidad": "bolsa",
    })
    assert r.status_code == 302
    assert float(producto_por_codigo(entorno, "G001")["precio"]) == 40.0
    r = client.post("/entradas/registrar", data={"csrf_token": token(client), "codigo": "G001", "cantidad": "2"})
    assert r.status_code == 302
    assert producto_por_codigo(entorno, "G001")["cantidad"] == stock_antes + 10


def test_faltantes_lista_de_pedido_y_permisos(client, entorno):
    crear_admin(client)
    con = con_db(entorno)
    try:
        dbm.crear_usuario(con, "vendedor1", "Ana Vendedora", "clave123", rol="vendedor")
        # Catálogo de ejemplo recién sembrado: todo está por encima del mínimo.
        vendedor_id = con.execute("SELECT id FROM usuarios WHERE usuario = 'vendedor1'").fetchone()["id"]
    finally:
        con.close()
    html_vacio = client.get("/faltantes").get_data(as_text=True)
    assert "No hay nada que pedir por ahora" in html_vacio

    con = con_db(entorno)
    try:
        g1 = con.execute("SELECT * FROM productos WHERE codigo = 'G001'").fetchone()  # costo 18
        c1 = con.execute("SELECT * FROM productos WHERE codigo = 'C001'").fetchone()  # costo 52
        e2 = con.execute("SELECT * FROM productos WHERE codigo = 'E002'").fetchone()  # costo 2, porción
        g2 = con.execute("SELECT * FROM productos WHERE codigo = 'G002'").fetchone()
        con.execute("UPDATE productos SET cantidad = 3, stock_minimo = 5 WHERE id = ?", (g1["id"],))   # falta 3
        con.execute("UPDATE productos SET cantidad = 0, stock_minimo = 3 WHERE id = ?", (c1["id"],))   # agotado, falta 4
        con.execute("UPDATE productos SET cantidad = 0, stock_minimo = 0 WHERE id = ?", (e2["id"],))   # agotado, falta 1
        con.execute("UPDATE productos SET cantidad = 0, stock_minimo = 5, activo = 0 WHERE id = ?", (g2["id"],))  # inactivo
        con.commit()
    finally:
        con.close()

    r = client.get("/faltantes")
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    assert "Faltantes" in html and "lista de pedido" in html.lower()
    assert "Garnituras clásicas (bolsa chica)" in html and "Carne seca natural 100 g" in html and "Limón y chile (extra)" in html
    assert "Garnituras preparadas (bolsa grande)" not in html  # inactivo: no aparece
    assert "+3 bolsa(s)" in html and "+4 bolsa(s)" in html and "+1 porción(s)" in html
    assert "2 agotado(s) · 1 con stock bajo" in html
    assert "8" in html and "$54.00" in html and "$208.00" in html and "$2.00" in html and "$264.00" in html
    assert '+{{' not in html  # sanity
    assert 'Faltantes <span class="badge badge-baja">3</span>' in html  # badge en la navegación

    # Exportación CSV de la lista de pedido.
    r = client.get("/exportar/faltantes.csv")
    assert r.status_code == 200 and "text/csv" in r.headers["Content-Type"]
    texto = r.get_data().decode("utf-8-sig")
    lineas = {l.split(",")[0]: l.split(",") for l in texto.strip().splitlines()[1:]}
    assert set(lineas) == {"G001", "C001", "E002"}
    assert lineas["G001"][2] == "Garnituras" and lineas["G001"][3] == "3" and lineas["G001"][4] == "5" and lineas["G001"][5] == "3" and lineas["G001"][7] == "18.00" and lineas["G001"][8] == "54.00" and lineas["G001"][9] == "Bajo"
    assert lineas["C001"][5] == "4" and lineas["C001"][8] == "208.00" and lineas["C001"][9] == "Agotado"
    assert lineas["E002"][5] == "1" and lineas["E002"][8] == "2.00"

    # El empleado no puede ver faltantes ni exportarlos (es sección de gerente).
    client.post("/logout", data={"csrf_token": token(client)})
    login(client, "vendedor1", "clave123")
    assert client.get("/faltantes").status_code == 403
    assert client.get("/exportar/faltantes.csv").status_code == 403
    assert "Faltantes" not in client.get("/").get_data(as_text=True)  # ni siquiera aparece en su navegación

    # Recibir mercancía actualiza la lista: G001 (3+3=6 > mín 5) sale; C001 (0+2=2 <= 3) queda con falta 2.
    client.post("/logout", data={"csrf_token": token(client)})
    login(client)
    r = client.post("/entradas/registrar", data={"csrf_token": token(client), "codigo": "G001", "cantidad": "3"})
    assert r.status_code == 302
    r = client.post("/entradas/registrar", data={"csrf_token": token(client), "codigo": "C001", "cantidad": "2"})
    assert r.status_code == 302
    client.get("/entradas")  # consume los mensajes flash de las entradas
    html = client.get("/faltantes").get_data(as_text=True)
    assert "Garnituras clásicas (bolsa chica)" not in html
    assert "Carne seca natural 100 g" in html and "+2 bolsa(s)" in html and "Limón y chile (extra)" in html
    assert "1 agotado(s) · 1 con stock bajo" in html
    assert "$104.00" in html and "$2.00" in html and "$106.00" in html  # costo 2*52 + 1*2
    assert 'Faltantes <span class="badge badge-baja">2</span>' in html


def test_filas_catalogo_web(client, entorno):
    """La hoja de la tienda recibe precio normal, oferta vigente, nombre base, presentación e imagen."""
    client.get("/setup")  # asegura que la app inicializó la base de prueba
    con = con_db(entorno)
    try:
        dbm.set_config(con, "dias_oferta", str(dbm.ahora_local().weekday()))
        con.commit()
        pid = dbm.crear_producto(con, {
            "codigo": "WEB-250", "descripcion": "Mango deshidratado 250 g", "categoria": "Frutas deshidratadas",
            "precio": "100", "diaoferta": "80", "costo": "40", "cantidad": "7", "stock_minimo": "2",
            "unidad": "bolsa", "presentacion": "250 g", "grupo_web": "PAW", "imagen": "images/product8.jpg",
            "descripcion_larga": "Mango dulce.", "destacado": "1", "publicar_web": "1",
        })
        filas = {f[1]: f for f in tienda.filas_catalogo(con)}
        fila = filas["WEB-250"]
        cabecera = tienda.HEADER
        reg = dict(zip(cabecera, fila))
        assert reg["grupo"] == "PAW" and reg["nombre"] == "Mango deshidratado" and reg["presentacion"] == "250 g"
        assert reg["precio"] == "100.00" and reg["precio_oferta"] == "80.00" and reg["en_oferta"] == "1"
        assert reg["precio_antes"] == "100.00" and reg["imagen"] == "images/product8.jpg" and reg["destacado"] == "1"
        assert reg["descripcion_larga"] == "Mango dulce." and reg["stock"] == 7
        # Un producto que no se publica en la web no aparece en la hoja.
        dbm.crear_producto(con, {
            "codigo": "PRIV-050", "descripcion": "Privado 50 g", "categoria": "Frutas deshidratadas",
            "precio": "10", "diaoferta": "", "costo": "0", "cantidad": "1", "stock_minimo": "0",
            "unidad": "bolsa", "presentacion": "50 g", "publicar_web": "0",
        })
        assert "PRIV-050" not in {f[1] for f in tienda.filas_catalogo(con)}
        # Si no es día de oferta, se publica el precio normal y en_oferta = 0.
        dbm.set_config(con, "dias_oferta", str((dbm.ahora_local().weekday() + 1) % 7))
        con.commit()
        reg2 = dict(zip(tienda.HEADER, {f[1]: f for f in tienda.filas_catalogo(con)}["WEB-250"]))
        assert reg2["en_oferta"] == "0" and reg2["precio_antes"] == "" and reg2["precio_oferta"] == "80.00"
        assert pid > 0
    finally:
        con.close()


def test_centro_sync_sin_carpeta(client, entorno, monkeypatch, tmp_path):
    crear_admin(client)
    sin_ofertas(entorno)
    monkeypatch.setenv("CENTRO_DIR", str(tmp_path / "no-existe"))
    g1 = producto_por_codigo(entorno, "G001")
    agregar(client, g1["id"], 1)
    # La venta debe completarse aunque falle la sincronización; solo avisa.
    r = client.post("/vender", data={"csrf_token": token(client), "metodo_pago": "Efectivo", "recibido": "35"}, follow_redirects=True)
    assert r.status_code == 200 and "POS-000001" in r.get_data(as_text=True)
    assert "no se sincronizó" in r.get_data(as_text=True)
