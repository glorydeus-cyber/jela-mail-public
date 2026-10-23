"""Vacía el WAL del buzón y del archivo y los copia a una carpeta de salida.

Uso: python _checkpoint.py <dir de estado> <dir de salida>. Con el hub PARADO.
Lo usan plan-b-hub.ps1 (finca) y bin/jela-mail-plan-b (Mac): mismo fichero en las dos.
Sale 1 si el checkpoint no se completa (un WAL que no se vació = correo que se perdería).
"""
import os
import shutil
import sqlite3
import sys

estado, salida = sys.argv[1], sys.argv[2]
os.makedirs(salida, exist_ok=True)
for nombre in ("jela-mail.db", "jela-mail-archivo.db"):
    ruta = os.path.join(estado, nombre)
    cx = sqlite3.connect(ruta)
    ocupado, _, _ = cx.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    total = cx.execute("SELECT count(*) FROM messages").fetchone()[0] if nombre == "jela-mail.db" else None
    cx.close()
    if ocupado:
        print(f"FALLO: {nombre} sigue ocupado (otro proceso lo tiene abierto)")
        sys.exit(1)
    shutil.copy2(ruta, os.path.join(salida, nombre))
    print(nombre, "copiado", f"({total} mensajes en el buzón)" if total is not None else "")
