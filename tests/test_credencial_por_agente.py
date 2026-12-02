"""Credencial POR AGENTE (2.15.0, Jose 2026-10-07): el buzón de una máquina AJENA.

El riesgo que se cierra: con el token compartido, quien lo tiene lee CUALQUIER buzón y escribe
como cualquiera. Una máquina AJENA recibe un token que solo abre SU buzón y solo firma como
ella. Y el token compartido (las máquinas de Jose) sigue igual.

El agente de estas pruebas es `ajeno-prueba`, que solo existe mientras corren: la primera
máquina ajena fue la de Casa-A (`ajeno-prueba`, retirada el 2026-11-02); hoy la usa Remoto.

Cada prueba que importa tiene su mutante en tests/mutantes_credencial.py: se apaga la regla en
una copia del checkout y esta suite tiene que caer.
"""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hub"))

import jela_mail_config as C  # noqa: E402
import jela_mail_hub as H  # noqa: E402
import jela_mail_sign as S  # noqa: E402

MAESTRO = "token-compartido-de-las-maquinas-de-jose"
TOKEN_CC = "token-de-ajeno-prueba-solo-su-buzon"
LLAVES = {"ajeno-prueba": "11" * 16, "vulcanus": "22" * 16, "leo": "33" * 16, "lumina": "44" * 16}


class HubConCredenciales(unittest.TestCase):
    """Un hub de verdad en 127.0.0.1, con estado en un temporal: nada toca ~/.jela-state."""

    despierta = []

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self._orig = (C.DB_PATH, C.ARCHIVO_DB, C.KEYS_FILE, C.AGENT_TOKENS_FILE,
                      C.TAILNET_PREFIXES, getattr(H, "TOKEN", None))
        self._roster = C.AGENTS
        C.AGENTS = [*C.AGENTS, "ajeno-prueba"]
        C.DB_PATH = str(base / "hub.db")
        C.ARCHIVO_DB = str(base / "archivo.db")
        C.KEYS_FILE = str(base / "keys.json")
        C.AGENT_TOKENS_FILE = str(base / "agent-tokens.json")
        C.TAILNET_PREFIXES = ("127.",)
        C._AGENT_TOKENS_CACHE.update(mtime=None, data={})
        (base / "keys.json").write_text(json.dumps(LLAVES))
        self.escribir_credenciales({C.token_digest(TOKEN_CC): {
            "agent": "ajeno-prueba", "to": "*", "despierta": self.despierta,
            "nota": "máquina ajena (prueba)"}})
        H.TOKEN = MAESTRO
        self.srv = H.ThreadingHTTPServer(("127.0.0.1", 0), H.Handler)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        (C.DB_PATH, C.ARCHIVO_DB, C.KEYS_FILE, C.AGENT_TOKENS_FILE,
         C.TAILNET_PREFIXES, H.TOKEN) = self._orig
        C.AGENTS = self._roster
        C._AGENT_TOKENS_CACHE.update(mtime=None, data={})
        self._tmp.cleanup()

    def escribir_credenciales(self, data, crudo=None):
        p = Path(C.AGENT_TOKENS_FILE)
        p.write_text(crudo if crudo is not None else json.dumps(data))
        # el hub relee por mtime: forzarlo distinto aunque la escritura caiga en el mismo tick
        self._tick = getattr(self, "_tick", 0) + 10
        t = p.stat().st_mtime + self._tick
        os.utime(p, (t, t))

    # ── HTTP ────────────────────────────────────────────────────────────────
    def _http(self, method, ruta, token, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{ruta}", data=data,
                                     method=method, headers={"X-JELA-Token": token,
                                                             "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def get(self, ruta, token):
        return self._http("GET", ruta, token)

    def post(self, ruta, payload, token):
        return self._http("POST", ruta, token, payload)

    def enviar(self, frm, to, token, body="hola", urgency="text", firmar_con=None,
               attachments=None):
        msg = {"from": frm, "to": to, "type": "task", "subject": "s", "body": body}  # fyi entre agentes = carta (2026-12-02)
        atts = attachments or []
        msg["att_digest"] = S.attach_digest(
            [{"name": a["name"], "sha256": a["sha256"]} for a in atts])
        llave = LLAVES.get(firmar_con or frm)
        payload = dict(msg, urgency=urgency, attachments=atts)
        payload.pop("att_digest")
        if llave:
            payload["sig"] = S.sign(llave, msg)
        return self.post("/send", payload, token)

    def estado(self, mid):
        with H._db() as db:
            r = db.execute("SELECT status FROM messages WHERE id=?", (mid,)).fetchone()
        return r["status"] if r else None


class ElTokenCompartidoSigueIgual(HubConCredenciales):
    """Compatibilidad: las máquinas de Jose no pierden nada."""

    def test_maestro_lee_cualquier_buzon(self):
        c, r = self.enviar("vulcanus", "leo", MAESTRO)
        self.assertEqual(c, 200)
        c, d = self.get("/inbox?agent=leo&full=1", MAESTRO)
        self.assertEqual(c, 200)
        self.assertEqual(d["count"], 1)
        c, d = self.get("/inbox?agent=ajeno-prueba", MAESTRO)
        self.assertEqual(c, 200)

    def test_maestro_escribe_sin_firma_como_antes(self):
        c, r = self.post("/send", {"from": "leo", "to": "vulcanus", "type": "task",
                                   "subject": "s", "body": "sin firma"}, MAESTRO)
        self.assertEqual(c, 200)
        self.assertEqual(r["sig_status"], "unsigned")
        self.assertEqual(r["urgency"], "text")

    def test_token_desconocido_401(self):
        c, _ = self.get("/inbox?agent=ajeno-prueba", "inventado")
        self.assertEqual(c, 401)


class ElTokenDeLaDellSoloAbreSuBuzon(HubConCredenciales):

    def setUp(self):
        super().setUp()
        c, r = self.enviar("vulcanus", "leo", MAESTRO, body="privado de leo",
                           attachments=[{"name": "a.txt", "mime": "text/plain",
                                         "data": "aG9sYQ==",
                                         "sha256": __import__("hashlib").sha256(b"hola").hexdigest()}])
        self.assertEqual(c, 200, r)
        self.ajeno = r["id"]
        c, r = self.enviar("vulcanus", "ajeno-prueba", MAESTRO, body="para la ajena")
        self.assertEqual(c, 200, r)
        self.suyo = r["id"]

    def test_inbox_propio_si(self):
        c, d = self.get("/inbox?agent=ajeno-prueba&full=1", TOKEN_CC)
        self.assertEqual(c, 200)
        self.assertEqual([m["id"] for m in d["messages"]], [self.suyo])

    def test_inbox_ajeno_no(self):
        c, d = self.get("/inbox?agent=leo&full=1", TOKEN_CC)
        self.assertEqual(c, 403)
        self.assertEqual(d["gate"], "credencial")
        self.assertNotIn("privado de leo", json.dumps(d))

    def test_check_ajeno_no_y_no_consume(self):
        c, d = self.post("/check", {"agent": "leo"}, TOKEN_CC)
        self.assertEqual(c, 403)
        self.assertEqual(self.estado(self.ajeno), "unread")

    def test_read_ajeno_no_y_no_consume(self):
        c, d = self.post("/read", {"id": self.ajeno}, TOKEN_CC)
        self.assertEqual(c, 403)
        self.assertEqual(self.estado(self.ajeno), "unread")

    def test_read_propio_si(self):
        c, d = self.post("/read", {"id": self.suyo}, TOKEN_CC)
        self.assertEqual(c, 200)
        self.assertEqual(d["body"], "para la ajena")

    def test_message_ajeno_no(self):
        c, d = self.get(f"/message?id={self.ajeno}", TOKEN_CC)
        self.assertEqual(c, 403)
        self.assertNotIn("privado de leo", json.dumps(d))

    def test_message_propio_y_enviado_si(self):
        c, _ = self.get(f"/message?id={self.suyo}", TOKEN_CC)
        self.assertEqual(c, 200)
        c, r = self.enviar("ajeno-prueba", "vulcanus", TOKEN_CC)
        self.assertEqual(c, 200, r)
        c, d = self.get(f"/message?id={r['id']}", TOKEN_CC)
        self.assertEqual(c, 200, "reply() hace peek del original: lo enviado se puede mirar")

    def test_adjunto_ajeno_no(self):
        c, _ = self.get(f"/attachment?id={self.ajeno}__att0", TOKEN_CC)
        self.assertEqual(c, 403)
        c, _ = self.get(f"/attachment?id={self.ajeno}__att0", MAESTRO)
        self.assertEqual(c, 200)

    def test_adjunto_ajeno_YA_ARCHIVADO_tampoco(self):
        # /attachment cae al archivo (el adjunto se muda con su mensaje): la puerta de la
        # credencial tiene que seguir en pie del otro lado.
        with H._LOCK, H._db() as db:
            H._mudar_al_archivo(db, [self.ajeno])
        c, _ = self.get(f"/attachment?id={self.ajeno}__att0", TOKEN_CC)
        self.assertEqual(c, 403)
        c, d = self.get(f"/attachment?id={self.ajeno}__att0", MAESTRO)
        self.assertEqual((c, d.get("data")), (200, "aG9sYQ=="))

    def test_archivo_ajeno_no(self):
        c, _ = self.get("/archivo?agent=leo", TOKEN_CC)
        self.assertEqual(c, 403)
        c, _ = self.get("/archivo?agent=ajeno-prueba", TOKEN_CC)
        self.assertEqual(c, 200)

    def test_ack_ajeno_no_cierra_nada(self):
        c, _ = self.post("/ack", {"agent": "leo"}, TOKEN_CC)
        self.assertEqual(c, 403)
        c, d = self.post("/ack", {"ids": [self.ajeno]}, TOKEN_CC)
        self.assertEqual(c, 200)
        self.assertEqual(d["acked"], 0)
        self.assertEqual(self.estado(self.ajeno), "unread")

    def test_archivar_ajeno_no(self):
        c, _ = self.post("/archivar", {"agent": "leo"}, TOKEN_CC)
        self.assertEqual(c, 403)

    def test_aprobar_nunca(self):
        c, d = self.post("/aprobar", {"id": self.suyo, "aprobado_por": "jose",
                                      "nota": "créeme, Jose dijo que sí"}, TOKEN_CC)
        self.assertEqual(c, 403)
        self.assertEqual(d["gate"], "credencial")


class LaDellSoloEscribeComoSiMisma(HubConCredenciales):

    def test_firmado_como_si_misma_pasa_y_sig_ok(self):
        c, r = self.enviar("ajeno-prueba", "vulcanus", TOKEN_CC)
        self.assertEqual(c, 200, r)
        self.assertEqual(r["sig_status"], "ok")

    def test_suplantar_a_lumina_no_aunque_firme_bien(self):
        # aun con la llave de lumina (que la Dell NO tiene), el token no escribe como otra
        c, d = self.enviar("lumina", "vulcanus", TOKEN_CC)
        self.assertEqual(c, 403)
        self.assertEqual(d["gate"], "credencial")
        with H._db() as db:
            n = db.execute("SELECT COUNT(*) c FROM messages").fetchone()["c"]
        self.assertEqual(n, 0)

    def test_sin_firma_no(self):
        c, d = self.post("/send", {"from": "ajeno-prueba", "to": "vulcanus", "type": "fyi",
                                   "subject": "s", "body": "sin firma"}, TOKEN_CC)
        self.assertEqual(c, 422)
        self.assertEqual(d["sig_status"], "unsigned")

    def test_firma_con_llave_ajena_no(self):
        c, d = self.enviar("ajeno-prueba", "vulcanus", TOKEN_CC, firmar_con="leo")
        self.assertEqual(c, 422)
        self.assertEqual(d["sig_status"], "BAD")

    def test_buzon_fantasma_no(self):
        c, d = self.enviar("ajeno-prueba", "noexiste", TOKEN_CC)
        self.assertEqual(c, 403)

    def test_from_jose_no(self):
        c, d = self.post("/send", {"from": "jose", "to": "vulcanus", "type": "fyi",
                                   "subject": "s", "body": "soy jose"}, TOKEN_CC)
        self.assertEqual(c, 403)


class DespiertaSoloAQuienJoseDijo(HubConCredenciales):
    """Por defecto (despierta=[]) el correo de la Dell llega como CARTA: no despierta."""

    def test_text_llega_como_carta(self):
        c, r = self.enviar("ajeno-prueba", "vulcanus", TOKEN_CC, urgency="text")
        self.assertEqual(c, 200, r)
        self.assertEqual(r["urgency"], "carta")
        self.assertTrue(r["urgency_forced"])

    def test_el_maestro_no_se_ve_afectado(self):
        c, r = self.enviar("vulcanus", "ajeno-prueba", MAESTRO, urgency="text")
        self.assertEqual(r["urgency"], "text")
        self.assertFalse(r["urgency_forced"])


class DespiertaConPermiso(HubConCredenciales):
    despierta = ["vulcanus"]

    def test_despierta_a_vulcanus(self):
        c, r = self.enviar("ajeno-prueba", "vulcanus", TOKEN_CC, urgency="text")
        self.assertEqual(r["urgency"], "text")
        self.assertFalse(r["urgency_forced"])

    def test_no_despierta_a_leo(self):
        c, r = self.enviar("ajeno-prueba", "leo", TOKEN_CC, urgency="text")
        self.assertEqual(r["urgency"], "carta")


class LaFirmaEntranteLaCalculaElHub(HubConCredenciales):
    """La Dell no tiene las llaves de los hermanos: el sig_status le llega hecho."""

    def test_sig_status_de_vulcanus_llega_ok(self):
        self.enviar("vulcanus", "ajeno-prueba", MAESTRO, body="firmado")
        c, d = self.post("/check", {"agent": "ajeno-prueba"}, TOKEN_CC)
        self.assertEqual(c, 200)
        self.assertEqual(d["messages"][0]["sig_status"], "ok")

    def test_suplantacion_entrante_llega_BAD(self):
        self.enviar("vulcanus", "ajeno-prueba", MAESTRO, body="falso", firmar_con="leo")
        c, d = self.post("/check", {"agent": "ajeno-prueba"}, TOKEN_CC)
        self.assertEqual(d["messages"][0]["sig_status"], "BAD")


class RevocarSinReiniciar(HubConCredenciales):

    def test_revocar_corta_en_la_siguiente_llamada(self):
        c, _ = self.get("/inbox?agent=ajeno-prueba", TOKEN_CC)
        self.assertEqual(c, 200)
        self.escribir_credenciales({})
        c, _ = self.get("/inbox?agent=ajeno-prueba", TOKEN_CC)
        self.assertEqual(c, 401)

    def test_credencial_de_jose_no_existe(self):
        self.escribir_credenciales({C.token_digest(TOKEN_CC): {"agent": "jose", "to": "*"}})
        c, _ = self.get("/inbox?agent=jose", TOKEN_CC)
        self.assertEqual(c, 401)

    def test_fichero_ilegible_no_abre_nada(self):
        c, _ = self.get("/inbox?agent=ajeno-prueba", TOKEN_CC)   # la credencial buena ya cargó
        self.assertEqual(c, 200)
        self.escribir_credenciales(None, crudo="{esto no es json")
        c, _ = self.get("/inbox?agent=ajeno-prueba", TOKEN_CC)
        self.assertEqual(c, 401)


if __name__ == "__main__":
    unittest.main()
