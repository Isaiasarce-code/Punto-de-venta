"""Punto de venta — Garnituras y Carne Seca.

Uso:
    uv run python app.py           # servidor de producción (waitress)
    POS_DEV=1 uv run python app.py # servidor de desarrollo de Flask
"""
from __future__ import annotations

import os

from pos import create_app

app = create_app()

if __name__ == "__main__":
    host = os.environ.get("POS_HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "5000"))
    if os.environ.get("POS_DEV") == "1":
        app.run(host=host, port=port, debug=True)
    else:
        from waitress import serve
        print(f"Punto de venta escuchando en http://127.0.0.1:{port} (red local: {host}:{port})", flush=True)
        serve(app, host=host, port=port, threads=8)
