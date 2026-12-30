# 🛒 Punto de venta — Garnituras y Carne Seca

Aplicación web ligera (**Flask + SQLite**) para vender garnituras y carne seca desde la PC o el celular. Sustituye la versión anterior que usaba Google Sheets ("CRUZVERDE", con inventario y marca de Farmacias Cruz Verde).

## ✨ Qué hace
- **Catálogo e inventario**: productos con código, categoría, precio, precio de oferta, costo, stock y stock mínimo (alertas de stock bajo).
- **Venta rápida**: búsqueda por código/nombre, carrito, cobro en Efectivo / Transferencia / Tarjeta / Otro, cálculo de cambio.
- **Ofertas por día**: se aplica el "precio de oferta" de cada producto en los días que elijas (por defecto lunes y jueves), con ahorro visible en el ticket.
- **Tickets imprimibles** con folio consecutivo (`POS-000001`), datos del negocio y mensaje al pie.
- **Cortes por día y por empleado**: cada empleado tiene su propio corte de caja del día (solo sus ventas de hoy, sin costos); el gerente ve el historial completo por fecha y por empleado, con costos y ganancias. Todo queda registrado históricamente (qué se vendió, quién y cuándo).
- **Roles separados**: gerente/encargado (administrador, ve todo y modifica precios) y empleado (vende, ve solo su corte de hoy y registra mercancía recibida).
- **Recepción de mercancía**: cualquier usuario autenticado puede registrar llegadas de inventario por código de barras / número de producto o por búsqueda, indicando cuánto llegó; **no puede modificar precios ni costos**.
- **Faltantes / lista de pedido** (solo gerente): pestaña con los productos activos cuyo stock está en o por debajo del mínimo, con la **cantidad exacta a pedir** (`stock mínimo − stock actual + 1`), costo estimado del pedido, impresión y exportación CSV; la navegación muestra un badge con el número de productos por pedir.
- **Cancelación de ventas** (solo gerente) que devuelve el stock.
- **Reportes** (solo gerente): ventas del día, ganancia estimada, ticket promedio, métodos de pago, top productos (7 días), últimos 7 días y stock bajo.
- **Acceso desde el celular / internet** mediante túnel HTTPS (ngrok o Cloudflare Quick Tunnel) con página `/conexion` (solo gerente) que muestra la URL y un **código QR**.
- **Respaldo diario** de la base en `datos/respaldos/` y exportaciones CSV.
- **Integración con el Centro de Operaciones**: las ventas se escriben en `centro/negocio/admin/ventas.csv` y el inventario en `inventario-pos.csv`.

## 🚀 Inicio rápido (Windows)
Requisitos: [`uv`](https://docs.astral.sh/uv/) (instalado en esta PC) y, para el túnel, `ngrok` configurado (ya está en esta PC) o `cloudflared` (instalado en `%LOCALAPPDATA%\cloudflared\cloudflared.exe` como alternativa); sin túnel funciona en local/red local.

```powershell
cd "C:\Users\chaia\OneDrive\Documentos\Proyecto predeterminado\punto-de-venta"
powershell -ExecutionPolicy Bypass -File .\iniciar_pos.ps1
```

Esto:
1. Levanta el servidor local en `http://127.0.0.1:5000` (waitress).
2. Inicia el túnel HTTPS público (ngrok si está configurado; si no, Cloudflare Quick Tunnel) y guarda la URL en `datos\url_publica.txt`.
3. Abre el navegador en la PC.

> Hoy la URL pública es **https://exposure-glitch-poser.ngrok-free.dev** (la de tu cuenta de ngrok; suele mantenerse entre reinicios). La primera vez que la abras en un celular, ngrok muestra una pantalla de aviso: pulsa **"Visit Site"** y ya podrás iniciar sesión.

- **Primera vez:** se abre la pantalla de configuración (`/setup`) para crear tu cuenta de administrador. Por seguridad, esta pantalla solo funciona desde la PC (`127.0.0.1`) y desaparece en cuanto existe un usuario.
- **Detener:** `.\detener_pos.ps1` · **Estado y URL actual:** `.\estado_pos.ps1` (también puedes entrar a **📱 Celular** dentro de la app).
- **Catálogo de ejemplo:** la primera vez se cargan 10 productos de ejemplo (garnituras, carne seca y extras) con un aviso visible. Edítalos/elimínalos en **Inventario** y pulsa "Ya cargué mi catálogo real".

## 📱 Usar desde el celular o internet
1. Deja la PC encendida con el POS iniciado (`iniciar_pos.ps1`).
2. En la PC entra a **📱 Celular**: verás la URL pública y el QR. Escanéalo con la cámara del celular o abre la dirección.
3. Inicia sesión con tu usuario y contraseña.
4. En iPhone: Safari → Compartir → **Agregar a pantalla de inicio**. En Android: menú ⋮ → **Agregar a pantalla principal**.

Notas:
- La URL gratuita **puede cambiar** al reiniciar el POS (sobre todo si se usa Cloudflare Quick Tunnel). La URL vigente siempre está en **📱 Celular** o en `datos\url_publica.txt`. Con tu cuenta de ngrok actual suele ser siempre la misma (`https://exposure-glitch-poser.ngrok-free.dev`).
- Para una URL fija hace falta un dominio propio con un túnel con nombre (Cloudflare) o un dominio reservado de ngrok. Se puede configurar después.
- Si el túnel no arranca, el POS sigue funcionando en local y en red local (`http://IP-de-la-PC:5000` en la misma WiFi); revisa `datos\tunel-error.log` o `datos\ngrok-error.log`.

## 👥 Roles y permisos

| Acción | Gerente / Encargado (`admin`) | Empleado (`vendedor`) |
| --- | --- | --- |
| Vender (catálogo, carrito, cobro) | ✅ | ✅ |
| Ver su corte de caja del día | ✅ (cualquier empleado y fecha) | ✅ **solo sus ventas de hoy** |
| Ver ventas de otros empleados u otros días | ✅ | ❌ (no aparece ni por URL) |
| Ver tickets | ✅ todos | ❌ solo los propios de hoy |
| Ver costos y ganancias | ✅ | ❌ (solo precios de venta) |
| Recibir mercancía (entradas de inventario) | ✅ | ✅ (sin tocar precios ni costos) |
| Crear/editar productos, precios, costos, activar/desactivar | ✅ | ❌ |
| Inventario, Reportes, Ajustes, usuarios, Celular/QR, exportar CSV | ✅ | ❌ |
| Cancelar ventas | ✅ | ❌ |

- La cuenta de **gerente** se crea en `/setup` desde la PC. Las cuentas de **empleado** se crean en **Ajustes → Agregar empleado (vendedor)**; cada empleado debe tener la suya para que su corte quede separado.
- Los permisos se validan en el servidor: aunque un empleado escriba otra fecha, otro empleado o el folio de un ticket ajeno en la URL, solo obtiene sus propios datos de hoy o un error 403.

## 🧾 Cortes por día y por empleado

- **Empleado:** entra a **Mi corte**. Ve la fecha de hoy (no puede cambiar de día), sus tickets completados de hoy, el total vendido, el ticket promedio, el desglose por método de pago (efectivo, transferencia, tarjeta, otro) y el ahorro por ofertas; puede pulsar **🖨️ Imprimir corte** para su corte de caja. No ve costos ni ganancias.
- **Gerente:** entra a **Ventas**. Puede elegir cualquier fecha, filtrar por empleado y ve la tabla **Corte por empleado** del día (tickets, total, efectivo, transferencia, tarjeta, otro y ganancia por persona). El botón **Ver ventas** de cada fila filtra el detalle. También puede cancelar ventas completadas.
- **Historial:** todas las ventas quedan guardadas para siempre en la base SQLite con folio, fecha/hora, empleado, cliente, método de pago, productos, precios, costos y estado (`completada`/`cancelada`). Las canceladas no cuentan en los cortes, pero siguen en el historial del gerente.

## 📥 Recibir mercancía (entradas de inventario)

Cualquier usuario que inicie sesión (gerente o empleado) tiene la pestaña **Recibir mercancía** (`/entradas`):
- **Por código:** escribe o escanea el **código de barras / número de producto**, la **cantidad que llegó** y una nota opcional (proveedor, factura, lote) → **Registrar entrada**.
- **Por búsqueda:** busca por código, nombre o categoría y registra la cantidad directamente en la fila del producto.
- Cada entrada **suma stock**, queda en el historial de movimientos con el usuario, fecha y hora, se muestra en "Últimas entradas registradas" y se sincroniza con `inventario-pos.csv` del Centro de Operaciones.
- **No modifica precios, costos ni datos del producto.** Solo la cuenta de gerente puede crear productos o cambiar precios/costos en **Inventario**.

## 📉 Faltantes (lista de pedido)

La pestaña **Faltantes** (solo gerente/encargado, `/faltantes`) muestra todos los productos **activos** con `stock actual ≤ stock mínimo`:
- **Producto**, estado (`Agotado` / `Stock bajo`), **stock actual**, **stock mínimo**, **Falta (a pedir)**, costo unitario y **costo estimado** de reposición.
- **Falta (a pedir) = stock mínimo − stock actual + 1**: es la cantidad exacta para que el stock quede **por encima del mínimo** y el producto salga de la alerta (como la alerta se dispara con `≤`, si solo pidieras la diferencia exacta al mínimo seguiría marcado). Ejemplo: mínimo 5, stock 3 → pide **3** (quedas en 6).
- **Resumen arriba:** productos por pedir, agotados, piezas faltantes y costo estimado total del pedido.
- **Badge en la navegación:** el número de productos en faltantes aparece junto a "Faltantes" (solo lo ve el gerente).
- **🖨️ Imprimir lista** y **⬇️ Exportar CSV** (`/exportar/faltantes.csv`) para mandar el pedido al proveedor.
- Botones por fila: **Editar** (cambiar stock mínimo, precio o costo en Inventario) y **Recibir** (abre Recibir mercancía con el código precargado). Al registrar la llegada, el producto desaparece de la lista en cuanto supera el mínimo.
- Los productos inactivos no se incluyen. El costo estimado usa el costo unitario capturado y es solo una referencia (no genera compras ni pagos).

## 📦 Catálogo, ofertas e inventario
- En **Inventario** puedes crear, editar, desactivar y reactivar productos. Cada cambio de stock queda registrado como movimiento (`entrada`, `ajuste`, `venta`, `cancelacion`).
- **Precio de oferta**: opcional, debe ser menor al precio normal. Solo se aplica en los **días de oferta** configurados en **Ajustes**.
- El **stock** se descuenta al confirmar la venta (nunca queda negativo) y se devuelve al cancelar.
- Los **costos** son opcionales pero alimentan la ganancia estimada de los reportes.

## 🧾 Ventas y tickets
- El carrito guarda solo `producto_id` y `cantidad`: el servidor calcula precios, ofertas y stock al cobrar (no se puede manipular el precio desde el navegador).
- En **Cobrar**: método de pago, efectivo recibido (con cálculo de cambio en vivo) y botón de monto exacto; cliente y notas opcionales.
- El ticket se muestra en `/ticket/<folio>` con botón **Imprimir** (formato térmico 80 mm) y accesos a nueva venta / historial.
- En **Ventas** puedes filtrar por fecha, ver el resumen del día y cancelar ventas (admin) con confirmación.

## 🔄 Integración con el Centro de Operaciones
Al confirmar una venta (y al cancelarla), si la sincronización automática está activa, el POS:
- Agrega/actualiza en `centro/negocio/admin/ventas.csv` una fila por producto con folio `POS-000001-01`, `POS-000001-02`…, canal `Punto de venta`, estado `Entregado`, costo unitario y notas (`Venta POS-000001 | Pago: Efectivo | Cliente: …`). **Conserva** las filas que no son del POS (por ejemplo `V-001`).
- Escribe `centro/negocio/admin/inventario-pos.csv` con la foto actual del inventario y `pos-ultima-sincronizacion.txt`.
- Si una venta se cancela, elimina sus filas `POS-` de `ventas.csv` (la venta sigue en la base del POS como cancelada).
- La ruta del Centro se puede cambiar con la variable de entorno `CENTRO_DIR` (por defecto `..\centro`).

También hay sincronización manual (botón **🔄 Sincronizar con Centro** en Ventas/Reportes) y exportaciones CSV desde **Reportes**.

## 💾 Respaldos
- Al arrancar, se crea una copia diaria en `datos\respaldos\pos-AAAAMMDD.db` (se conservan las últimas 30).
- La carpeta del proyecto está en OneDrive, así que también se sincroniza a la nube.
- Exportaciones manuales: botones de CSV en **Reportes** y el archivo `datos\pos.db`.

## 🔐 Configuración y seguridad
- Contraseñas con hash (`werkzeug`), protección **CSRF** en todos los formularios, límite de 8 intentos fallidos de login por IP cada 10 minutos, sesiones de 14 días, cookies `HttpOnly`/`SameSite=Lax` y cabeceras de seguridad.
- La creación de la cuenta inicial (`/setup`) solo se permite desde la PC local y se desactiva al existir usuarios.
- Roles: `admin` (todo) y `vendedor` (vender, tickets e historial).
- Variables de entorno opcionales: `PORT` (5000), `POS_HOST` (0.0.0.0), `POS_DATA_DIR`, `POS_SECRET_KEY`, `POS_COOKIE_SECURE=1` (si usas HTTPS con dominio propio), `CENTRO_DIR`, `POS_NO_SEED=1`.
- Ya **no** se usa Google Sheets ni la cuenta de servicio antigua (el JSON `gleaming-abacus-…` ya no hace falta).
- **Recuperar acceso:** `uv run python admin_cli.py crear-admin <usuario> "Nombre"` o `uv run python admin_cli.py cambiar-password <usuario>`.

## 🧪 Pruebas
```powershell
uv sync
uv run pytest -q
```
11 pruebas: configuración inicial/CSRF/login, flujo de venta y sincronización, validación de precios y stock, ofertas por día, cancelación y permisos de vendedor, CRUD de inventario y ajustes, reportes/exportaciones, fallo de sincronización, **corte del empleado solo de su día y sin costos vs. historial completo del gerente**, **entradas de mercancía + protección de precios para empleados** y **faltantes / lista de pedido (cantidad exacta, costo estimado, CSV, badge y permisos)**.

## 🗂️ Estructura
```
punto-de-venta/
├─ app.py                 # entrada (waitress en producción; POS_DEV=1 para Flask dev)
├─ admin_cli.py           # crear admin / cambiar contraseña desde consola
├─ pos/
│  ├─ __init__.py         # create_app, respaldos, ProxyFix
│  ├─ db.py               # esquema SQLite, productos, carrito, ventas, reportes
│  ├─ centro.py           # sincronización con el Centro de Operaciones + CSV
│  ├─ routes.py           # rutas web (POS, cobro, tickets, cortes, entradas, inventario, ajustes…)
│  ├─ templates/          # HTML (Jinja) sin dependencias externas (incluye entradas.html y faltantes.html)
│  └─ static/estilos.css  # estilos responsive + impresión de ticket
├─ tests/test_pos.py      # pruebas pytest
├─ iniciar_pos.ps1 / detener_pos.ps1 / estado_pos.ps1
├─ datos/                 # base SQLite, respaldos, logs y URL pública (ignorada por git)
├─ pyproject.toml / requirements.txt
└─ README.md
```

## 🆘 Solución de problemas
- **"El puerto 5000 ya está en uso":** define otro puerto antes de iniciar: `$env:PORT=5001; .\iniciar_pos.ps1`.
- **No carga la URL pública:** revisa `datos\tunel-error.log` (cloudflared) o `datos\ngrok-error.log`; pulsa **🔄 Actualizar** en la página Celular; reinicia con `detener_pos.ps1` + `iniciar_pos.ps1`.
- **No aparecen ventas en el Centro:** confirma que exista `..\centro\negocio\admin\` y pulsa Sincronizar; el mensaje de error dirá la ruta exacta.
- **¿Quieres cambiar el nombre del negocio o los días de oferta?** En **Ajustes**.
