"""Mutantes de la credencial por agente (2.15.0). Cada uno apaga UNA regla en una copia del
checkout y corre tests/test_credencial_por_agente.py. Un mutante VIVO (suite verde) = regla
sin prueba. Uso: python3 tests/mutantes_credencial.py [<checkout>]  → exit 0 si mueren todos."""
import os
import shutil
import subprocess
import sys
import tempfile

SRC = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HUB = "hub/jela_mail_hub.py"
CFG = "hub/jela_mail_config.py"
M = [
    ("K1 buzón ajeno abierto (inbox/check/archivo/ack)", HUB,
     "return propio is None or (agent or \"\").lower() == propio", "return True"),
    ("K2 mensaje ajeno abierto (message/attachment)", HUB,
     "        if fila[\"to_agent\"] == propio:\n            return True",
     "        if True:\n            return True"),
    ("K3 escribe como otro agente", HUB, "if frm != propio:", "if False:"),
    ("K4 envía sin firma ok", HUB, "if propio and sig_status != \"ok\":", "if False:"),
    ("K5 despierta a cualquiera", HUB,
     "if propio and urgency == \"text\" and not self._en_lista(",
     "if False and propio and urgency == \"text\" and not self._en_lista("),
    ("K6 crea buzones fantasma", HUB,
     "if to not in [str(a).lower() for a in C.AGENTS]:", "if False:"),
    ("K7 /aprobar con credencial por agente", HUB,
     "            if self._cred_agente():\n                return self._ajeno(\"aprobar",
     "            if False:\n                return self._ajeno(\"aprobar"),
    ("K8 /ack por ids cierra lo ajeno", HUB, "if ids and propio:", "if False:"),
    ("K9 /read consume lo ajeno", HUB,
     "if not self._es_suyo_mensaje(r, tambien_enviado=False):", "if False:"),
    ("K10 revocar exige reiniciar", CFG,
     "if mtime != _AGENT_TOKENS_CACHE[\"mtime\"]:", "if _AGENT_TOKENS_CACHE[\"mtime\"] is None:"),
    ("K11 credencial de jose aceptada", HUB,
     "if cred and str(cred.get(\"agent\") or \"\").strip().lower() != \"jose\":", "if cred:"),
    ("K12 fichero ilegible conserva lo viejo", CFG,
     "            data = {}\n        _AGENT_TOKENS_CACHE.update",
     "            data = _AGENT_TOKENS_CACHE[\"data\"]\n        _AGENT_TOKENS_CACHE.update"),
    ("K13 adjunto ajeno abierto", HUB,
     "if self._cred_agente() and not self._es_suyo_mensaje(dueno):", "if False:"),
    ("K14 message ajeno abierto", HUB,
     "            if not self._es_suyo_mensaje(r):\n", "            if False:\n"),
    ("K15 el token compartido deja de valer", HUB,
     "if dado and hmac.compare_digest(dado.encode(\"utf-8\"), str(TOKEN).encode(\"utf-8\")):",
     "if False:"),
]

vivos = []
for nombre, f, old, new in M:
    d = tempfile.mkdtemp(prefix="mutcred-", dir=os.environ.get("TMPDIR"))
    dst = os.path.join(d, "c")
    shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns(".git", "__pycache__", "*.bak-*", "*.db"))
    p = os.path.join(dst, f)
    src = open(p, encoding="utf-8").read()
    if src.count(old) != 1:
        print(f"ANCLA ROTA {nombre}: '{old[:50]}' aparece {src.count(old)} veces")
        vivos.append(nombre)
        shutil.rmtree(d, ignore_errors=True)
        continue
    open(p, "w", encoding="utf-8").write(src.replace(old, new))
    r = subprocess.run([sys.executable, os.path.join(dst, "tests", "test_credencial_por_agente.py")],
                       capture_output=True, text=True, timeout=300)
    muerto = r.returncode != 0
    print(("MUERTO " if muerto else "VIVO   ") + nombre)
    if not muerto:
        vivos.append(nombre)
    shutil.rmtree(d, ignore_errors=True)

print(f"{len(M) - len(vivos)}/{len(M)} mutantes muertos")
sys.exit(1 if vivos else 0)
