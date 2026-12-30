"""Fábrica de la aplicación Flask del punto de venta."""
from __future__ import annotations

import os
import secrets
import sqlite3
from datetime import timedelta
from pathlib import Path

from flask import Flask
from werkzeug.middleware.proxy_fix import ProxyFix

from . import db

BASE_DIR = Path(__file__).resolve().parent.parent


def _cargar_secret_key(datos_dir: Path) -> str:
    env = os.environ.get("POS_SECRET_KEY")
    if env:
        return env
    ruta = datos_dir / "secret.key"
    if ruta.exists():
        valor = ruta.read_text(encoding="utf-8").strip()
        if valor:
            return valor
    valor = secrets.token_hex(32)
    datos_dir.mkdir(parents=True, exist_ok=True)
    ruta.write_text(valor, encoding="utf-8")
    return valor


def _respaldar(db_path: str, backups_dir: Path) -> None:
    """Copia diaria de la base (pos-AAAAMMDD.db); conserva los últimos 30 respaldos."""
    try:
        backups_dir.mkdir(parents=True, exist_ok=True)
        destino = backups_dir / f"pos-{db.ahora_local().strftime('%Y%m%d')}.db"
        if not destino.exists() and Path(db_path).exists():
            origen = sqlite3.connect(db_path)
            copia = sqlite3.connect(destino)
            try:
                origen.backup(copia)
            finally:
                copia.close()
                origen.close()
            archivos = sorted(backups_dir.glob("pos-*.db"))
            for viejo in archivos[:-30]:
                viejo.unlink(missing_ok=True)
    except Exception:
        # Un respaldo fallido nunca debe impedir que el punto de venta arranque.
        pass


def create_app(test_config: dict | None = None) -> Flask:
    app = Flask(__name__)
    datos_dir = Path(os.environ.get("POS_DATA_DIR") or (BASE_DIR / "datos"))
    datos_dir.mkdir(parents=True, exist_ok=True)

    app.config.from_mapping(
        DATABASE=str(datos_dir / "pos.db"),
        BACKUP_DIR=str(datos_dir / "respaldos"),
        SECRET_KEY=_cargar_secret_key(datos_dir),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("POS_COOKIE_SECURE", "0") == "1",
        PERMANENT_SESSION_LIFETIME=timedelta(days=14),
        SEED_EJEMPLOS=os.environ.get("POS_NO_SEED", "0") != "1",
        MAX_CONTENT_LENGTH=2 * 1024 * 1024,
    )
    if test_config:
        app.config.update(test_config)

    # Detrás de ngrok (https) se respeta X-Forwarded-Proto/Host para generar URLs correctas.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=0)

    con = db.connect(app.config["DATABASE"])
    try:
        db.init_db(con, seed_ejemplos=bool(app.config["SEED_EJEMPLOS"]))
    finally:
        con.close()

    if not test_config:
        _respaldar(app.config["DATABASE"], Path(app.config["BACKUP_DIR"]))

    app.teardown_appcontext(db.close_db)

    from .routes import bp
    app.register_blueprint(bp)
    return app
