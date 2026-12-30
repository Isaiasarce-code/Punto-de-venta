"""Utilidades de administración por línea de comandos.

Uso:
    uv run python admin_cli.py crear-admin <usuario> ["Nombre"]
    uv run python admin_cli.py cambiar-password <usuario>
"""
from __future__ import annotations

import getpass
import os
import sys
from pathlib import Path

from werkzeug.security import generate_password_hash

from pos import db


def _conexion():
    datos = Path(os.environ.get("POS_DATA_DIR") or (Path(__file__).resolve().parent / "datos"))
    datos.mkdir(parents=True, exist_ok=True)
    con = db.connect(datos / "pos.db")
    db.init_db(con, seed_ejemplos=os.environ.get("POS_NO_SEED", "0") != "1")
    return con


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 1
    accion, usuario = sys.argv[1], sys.argv[2].strip()
    con = _conexion()
    try:
        if accion == "crear-admin":
            nombre = sys.argv[3] if len(sys.argv) > 3 else usuario
            pw1 = getpass.getpass("Contraseña nueva (mín. 8): ")
            pw2 = getpass.getpass("Repite la contraseña: ")
            if pw1 != pw2:
                print("Las contraseñas no coinciden.")
                return 1
            if len(pw1) < 8:
                print("La contraseña debe tener al menos 8 caracteres.")
                return 1
            db.crear_usuario(con, usuario, nombre, pw1, rol="admin")
            print(f"Administrador '{usuario}' creado.")
            return 0
        if accion == "cambiar-password":
            fila = con.execute("SELECT * FROM usuarios WHERE usuario = ?", (usuario,)).fetchone()
            if not fila:
                print(f"No existe el usuario '{usuario}'.")
                return 1
            pw1 = getpass.getpass("Contraseña nueva (mín. 6): ")
            pw2 = getpass.getpass("Repite la contraseña: ")
            if pw1 != pw2 or len(pw1) < 6:
                print("Las contraseñas no coinciden o son demasiado cortas.")
                return 1
            con.execute("UPDATE usuarios SET password_hash = ? WHERE id = ?", (generate_password_hash(pw1), fila["id"]))
            con.commit()
            print(f"Contraseña de '{usuario}' actualizada.")
            return 0
        print(__doc__)
        return 1
    finally:
        con.close()


if __name__ == "__main__":
    raise SystemExit(main())
