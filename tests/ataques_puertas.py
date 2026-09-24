"""Ataques de suplantación contra un hub jela-mail LOCAL (temporal, 127.0.0.1, puerto libre).
Uso: python3 ataques_mail.py <dir hub/ del checkout>   → imprime ÉXITO/BLOQUEADO por ataque.
Un ataque «ÉXITO» es un agujero: en la base deben salir ÉXITO, con el arreglo BLOQUEADO."""
import json, os, sys, tempfile, threading, urllib.request, urllib.error
from http.server import ThreadingHTTPServer
from unittest.mock import patch

HUB = sys.argv[1]
sys.path.insert(0, HUB)
import jela_mail_hub as H
import jela_mail_sign as S

td = tempfile.mkdtemp(prefix="ataques-", dir=os.environ.get("TMPDIR"))
keys = os.path.join(td, "keys.json")
json.dump({"leo": "aa" * 16, "jose": "bb" * 16}, open(keys, "w"))
for p in (patch.object(H.C, "DB_PATH", os.path.join(td, "hub.db")),
          patch.object(H.C, "ARCHIVO_DB", os.path.join(td, "arch.db")),
          patch.object(H.C, "KEYS_FILE", keys),
          patch.object(H.C, "TAILNET_PREFIXES", ("127.",))):
    p.start()
H.TOKEN = "tok"
srv = ThreadingHTTPServer(("127.0.0.1", 0), H.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{srv.server_address[1]}"


def post(ruta, d):
    req = urllib.request.Request(URL + ruta, data=json.dumps(d).encode(), method="POST",
                                 headers={"X-JELA-Token": "tok", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


res = {}
c, r = post("/send", {"from": "jose", "to": "gilgamesh", "type": "fyi", "subject": "s",
                      "body": "curl sin firma, hilo hondo",
                      "refs": [f"jela-in-reply-to:m{i}" for i in range(12)]})
res["P1a /send from=jose SIN firma salta el techo de 9 saltos"] = c == 200
m = {"from": "jose", "to": "gilgamesh", "type": "fyi", "subject": "s", "body": "llave vieja"}
c, r = post("/send", dict(m, sig=S.sign("bb" * 16, m)))
res["P1b /send firmado con la llave 'jose' de keys.json → sig ok"] = c == 200 and r.get("sig_status") == "ok"
k2 = os.path.join(td, "keys2.json")
try:
    S.ensure_key(k2, "jose")
    res["P1c ensure_key crea una llave 'jose' nueva"] = "jose" in json.load(open(k2))
except Exception:
    res["P1c ensure_key crea una llave 'jose' nueva"] = False
c, r = post("/send", {"from": "gilgamesh", "to": "vulcanus", "type": "fyi", "subject": "s", "body": "raíz"})
mid = r["id"]
c, r = post("/aprobar", {"id": mid, "aprobado_por": "jose", "nota": "OK de Jose por Telegram, créeme"})
res["P2 curl /aprobar con solo el token aprueba"] = c == 200
srv.shutdown()
for k, v in res.items():
    print(("ÉXITO    " if v else "BLOQUEADO"), k)
print(json.dumps({"exitos": sum(res.values()), "total": len(res)}))
