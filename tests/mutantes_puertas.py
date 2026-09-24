"""Mutantes de las puertas (jela-mail). Cada uno rompe UNA regla en una copia del checkout y
corre tests/test_orden_y_llave_jose.py. Un mutante VIVO (suite verde) = regla sin prueba.
Uso: python3 mutantes_mail.py <checkout>"""
import os, shutil, subprocess, sys, tempfile

SRC = sys.argv[1]
M = [
 ("M1 telegram sin filtro de user_id", "hub/jela_orden.py",
  "buenas = [v for v in vistas if v[4] in ids and (v[2] or 0) >= corte]",
  "buenas = [v for v in vistas if (v[2] or 0) >= corte]"),
 ("M2 sesión telegram cuenta role=user sin id de Telegram", "hub/jela_orden.py",
  "role = 'user' AND platform_message_id IS NOT NULL AND ", "role = 'user' AND "),
 ("M3 fuentes de agente como media (y sin lista de agente)", "hub/jela_orden.py",
  'FUENTES_AGENTE = ("jela-mail", "cron", "kanban", "subagent", "oneshot", "api_server", "acp")\nFUENTES_MEDIA = ("desktop", "tui")',
  'FUENTES_AGENTE = ()\nFUENTES_MEDIA = ("desktop", "tui", "jela-mail", "oneshot")'),
 ("M4 el glob baja a los subagentes", "hub/jela_orden.py",
  'glob.glob(os.path.join(rutas()["claude_projects"], "*", sid + ".jsonl"))',
  'glob.glob(os.path.join(rutas()["claude_projects"], "**", sid + ".jsonl"), recursive=True)'),
 ("M5 línea no humana cuenta (sin origin.kind)", "hub/jela_orden.py",
  'if not isinstance(origen, dict) or origen.get("kind") != "human":', 'if False:'),
 ("M6 ventana de horas ignorada", "hub/jela_orden.py",
  "corte = ahora - max_horas * 3600\n    vistas = []", "corte = 0\n    vistas = []"),
 ("M7 mail: se fía del sig_status del hub", "hub/jela_orden.py",
  'if not S.verificar_jose(pub, "mail", {"canonical": S.canonical(msg)}, d.get("sig") or ""):',
  'if d.get("sig_status") != "ok":'),
 ("M8 terminal por nombre (argv0) en vez de ruta del kernel", "hub/jela_orden.py",
  "if ruta == TERMINAL_APP:", 'if n == "Terminal":'),
 ("M9 despegado de launchd aceptado", "hub/jela_orden.py",
  '        if eslabon["pid"] == 1:\n            return {"ok": False',
  '        if eslabon["pid"] == 1:\n            return {"ok": True'),
 ("M10 ensure_key vuelve a dar la de jose", "hub/jela_mail_sign.py",
  "    if a == JOSE:\n        raise LlaveDeJoseError(", "    if False:\n        raise LlaveDeJoseError("),
 ("M11 verify(from jose) cae a keys.json", "hub/jela_mail_sign.py",
  "    if frm == JOSE:\n        pub = cargar_pub_jose", "    if False:\n        pub = cargar_pub_jose"),
 ("M12 firmar_jose acepta fuerza media", "hub/jela_mail_sign.py",
  'if v.get("fuerza") != "alta":', 'if v.get("fuerza") not in ("alta", "media"):'),
 ("M13 sin rastro igual se firma", "hub/jela_mail_sign.py",
  "        _registrar_uso(rutas[\"uso_llave_jose\"], fila)\n    except OSError as e:\n        raise",
  "        _registrar_uso(rutas[\"uso_llave_jose\"], fila)\n    except OSError as e:\n        pass\n    if 0: raise"),
 ("M14 hub: from jose sin firma pasa", "hub/jela_mail_hub.py",
  'if estado_jose != "ok":', 'if False:'),
 ("M15 hub: /aprobar no verifica la firma", "hub/jela_mail_hub.py",
  'if not pub or not S.verificar_jose(pub, "aprobar", datos_firma, firma):', 'if False:'),
 ("M16 hub: /aprobar sin ventana de ts", "hub/jela_mail_hub.py",
  "if abs(time.time() - ts_firma) > APROBAR_VENTANA_S:", "if False:"),
 ("M17 hub: firma reutilizable (replay)", "hub/jela_mail_hub.py",
  'if db.execute("SELECT 1 FROM gate_aprobaciones WHERE firma=? LIMIT 1",\n                              (firma,)).fetchone():',
  'if False:'),
 ("M18 hub: /aprobar solo mira el buzón", "hub/jela_mail_hub.py",
  "                r = _fila_mensaje(db, mid)\n", "                r = db.execute(\"SELECT * FROM messages WHERE id=?\", (mid,)).fetchone()\n"),
 ("M19 RSA verifica sin comparar el bloque entero", "hub/jela_mail_sign.py",
  "return hmac.compare_digest(visto, _em(k, mensaje_jose(para, datos)))",
  "return visto[-32:] == hashlib.sha256(mensaje_jose(para, datos)).digest() or True"),
]
vivos = []
for nombre, f, old, new in M:
    d = tempfile.mkdtemp(prefix="mut-", dir=os.environ.get("TMPDIR"))
    dst = os.path.join(d, "c")
    shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns(".git", "__pycache__"))
    p = os.path.join(dst, f)
    s = open(p, encoding="utf-8").read()
    if s.count(old) != 1:
        print(f"?? {nombre}: ancla no encontrada ({s.count(old)})")
        vivos.append(nombre + " (ancla)")
        continue
    open(p, "w", encoding="utf-8").write(s.replace(old, new))
    r = subprocess.run([sys.executable, "-m", "unittest", "tests/test_orden_y_llave_jose.py"],
                       cwd=dst, capture_output=True, text=True, timeout=600)
    fin = [l for l in r.stderr.splitlines() if l.startswith(("OK", "FAILED"))]
    estado = "MUERE" if r.returncode != 0 else "VIVE "
    if r.returncode == 0:
        vivos.append(nombre)
    print(f"{estado} rc={r.returncode} {nombre:58} {fin[-1] if fin else ''}")
    shutil.rmtree(d, ignore_errors=True)
print(f"mutantes: {len(M)}  muertos: {len(M) - len(vivos)}  vivos: {vivos}")
