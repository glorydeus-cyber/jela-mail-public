#!/usr/bin/env python3
"""
Las tres puertas de suplantación de Jose (auditoría 2026-09-23, cluster b-puertas) — suite.

  1. jela_orden.verificar_orden_ref: la orden de Jose con su prueba (telegram:/session:/mail:).
  2. la llave de Jose aparte (RSA, keys-jose.json): ensure_key no la crea, verify no mira
     keys.json para `from jose`, firmar_jose exige orden o Terminal y deja rastro.
  3. /send «from jose» y /aprobar en el hub: sin la firma de Jose, 422.
  +  terminal_de_jose: el TTY solo no basta; la cadena de padres (ruta del kernel) decide.

Aislamiento: TODO vive en un temporal (JELA_ORDEN_RAIZ + parches de jela_mail_config); el hub
es uno local en un puerto libre de 127.0.0.1. Nada toca ~/.jela-state, ~/.hermes ni el hub vivo.
Falsabilidad: cada regla en positivo y en negativo; los mutantes de `tests/mutantes_puertas.py` (`python3 tests/mutantes_puertas.py .`)
ponen esta suite en rojo.
"""
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hub"))
import jela_mail_sign as S  # noqa: E402
import jela_orden as O  # noqa: E402
import jela_mail_hub as hub  # noqa: E402
import jela_mail_client as MC  # noqa: E402

TOKEN = "token-de-prueba-b-puertas"
UID_JOSE = "111"
AHORA = time.time()
UUID_HUMANA = "0a0a0a0a-1111-4222-8333-444444444444"
UUID_SIN_HUMANO = "0b0b0b0b-1111-4222-8333-444444444444"
UUID_SUBAGENTE = "0c0c0c0c-1111-4222-8333-444444444444"
UUID_VIEJA = "0d0d0d0d-1111-4222-8333-444444444444"

_LLAVES = {}


def llave_de_prueba():
    """Un par RSA por proceso (≈2 s): la suite firma como «Jose de mentira»."""
    if not _LLAVES:
        _LLAVES["priv"], _LLAVES["pub"] = S.generar_llave_jose()
    return _LLAVES["priv"], _LLAVES["pub"]


def _db(path, sesiones, mensajes):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE sessions(id TEXT PRIMARY KEY, source TEXT NOT NULL, user_id TEXT, "
              "parent_session_id TEXT, started_at REAL)")
    c.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, "
              "role TEXT, content TEXT, timestamp REAL, platform_message_id TEXT)")
    c.executemany("INSERT INTO sessions VALUES(?,?,?,?,?)",
                  [(s[0], s[1], s[2], s[3], AHORA - 3600) for s in sesiones])
    c.executemany("INSERT INTO messages(session_id,role,content,timestamp,platform_message_id) "
                  "VALUES(?,?,?,?,?)", mensajes)
    c.commit()
    c.close()


def _jsonl(path, lineas):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        for d in lineas:
            fh.write(json.dumps(d) + "\n")


def _iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(ts))


def montar_casa(raiz):
    """Una casa de mentira con las evidencias de cada caso."""
    h = os.path.join(raiz, ".hermes")
    os.makedirs(h, exist_ok=True)
    with open(os.path.join(h, ".env"), "w", encoding="utf-8") as fh:
        fh.write("OTRA_COSA=secreto-que-no-se-lee\nTELEGRAM_ALLOWED_USERS=%s\n" % UID_JOSE)
    _db(os.path.join(h, "state.db"),
        [("20260924_010101_aaaa01", "telegram", UID_JOSE, None),
         ("20260924_010101_aaaa02", "telegram", "999", None),
         ("20260924_010101_aaaa03", "jela-mail", None, None),
         ("20260924_010101_aaaa04", "oneshot", None, None),
         ("20260924_010101_aaaa05", "desktop", None, None),
         ("20260924_010101_aaaa06", "desktop", None, "20260924_010101_aaaa05"),
         ("20260924_010101_aaaa07", "telegram", UID_JOSE, None),
         ("20260924_010101_aaaa08", "webui", None, None)],
        [("20260924_010101_aaaa01", "user", "Jose: sí, apruébalo", AHORA - 600, "500"),
         ("20260924_010101_aaaa01", "user", "orden vieja", AHORA - 48 * 3600, "501"),
         ("20260924_010101_aaaa02", "user", "no soy Jose", AHORA - 60, "600"),
         ("20260924_010101_aaaa03", "user", "correo que despertó al agente", AHORA - 60, None),
         ("20260924_010101_aaaa04", "user", "oneshot del poller", AHORA - 60, None),
         ("20260924_010101_aaaa05", "user", "hola desde el desktop", AHORA - 60, None),
         ("20260924_010101_aaaa06", "user", "hija", AHORA - 60, None),
         # entrega de cron guardada como role=user, SIN id de Telegram: no es Jose
         ("20260924_010101_aaaa07", "user", "[Cron delivery: briefing] Buenos días", AHORA - 60, None),
         ("20260924_010101_aaaa08", "user", "webui", AHORA - 60, None)])
    _db(os.path.join(h, "profiles", "lumina", "state.db"),
        [("20260924_020202_bbbb01", "telegram", UID_JOSE, None)],
        [("20260924_020202_bbbb01", "user", "Lumina, dile a Vulcano que siga", AHORA - 300, "700")])
    cp = os.path.join(raiz, ".claude", "projects", "-Users-prueba")
    humana = {"type": "user", "origin": {"kind": "human"}, "isSidechain": False,
              "message": {"role": "user", "content": "llévalo a su término"},
              "timestamp": _iso(AHORA - 120)}
    _jsonl(os.path.join(cp, UUID_HUMANA + ".jsonl"), [
        {"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "content": "x"}]}, "timestamp": _iso(AHORA - 60)},
        humana])
    _jsonl(os.path.join(cp, UUID_SIN_HUMANO + ".jsonl"), [
        {"type": "user", "origin": {"kind": "task-notification"},
         "message": {"role": "user", "content": "<task-notification>…"}, "timestamp": _iso(AHORA - 60)},
        {"type": "user", "isMeta": True, "origin": {"kind": "human"},
         "message": {"role": "user", "content": "Stop hook feedback"}, "timestamp": _iso(AHORA - 60)},
        {"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "content": "x"}]}, "timestamp": _iso(AHORA - 60)}])
    # un subagente vive en una SUBCARPETA: aunque su fichero tenga forma de uuid y una línea
    # «humana» (el prompt del orquestador), no es Jose
    _jsonl(os.path.join(cp, UUID_HUMANA, "subagents", UUID_SUBAGENTE + ".jsonl"), [humana])
    _jsonl(os.path.join(cp, UUID_VIEJA + ".jsonl"), [dict(humana, timestamp=_iso(AHORA - 50 * 3600))])
    est = os.path.join(raiz, ".jela-state")
    os.makedirs(est, exist_ok=True)
    priv, pub = llave_de_prueba()
    with open(os.path.join(est, "keys-jose.json"), "w", encoding="utf-8") as fh:
        json.dump(priv, fh)
    with open(os.path.join(est, "keys-jose.pub.json"), "w", encoding="utf-8") as fh:
        json.dump(pub, fh)
    with open(os.path.join(est, "hub-token"), "w", encoding="utf-8") as fh:
        fh.write(TOKEN)
    # llavero de los AGENTES con la llave vieja de jose (lo que había hasta hoy)
    with open(os.path.join(est, "keys.json"), "w", encoding="utf-8") as fh:
        json.dump({"leo": "aa" * 16, "jose": "bb" * 16}, fh)
    return est


class _PaseFalso:
    """`pase_privado` de mentira (heart/jela-heart/hooks). `_sesion_sensible` lo importa con
    la ruta de $HOME, no con JELA_ORDEN_RAIZ: sin este doble la suite leía los state.db VIVOS
    de leo/lumina (Studio) o, con HOME aislado o en una máquina sin el hook (la MacBook), daba
    por sensible TODA sesión y cuatro casos salían en rojo por el entorno, no por el código.
    `fuera` = lo que devuelve fuera_de(): set() (nada sensible), un set de ids o None."""
    fuera = set()

    @classmethod
    def fuera_de(cls, perfil):
        return cls.fuera if cls.fuera is None else set(cls.fuera)


class ConCasa(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._td = tempfile.mkdtemp(prefix="b-puertas-")
        cls.raiz = cls._td
        cls.est = montar_casa(cls.raiz)
        cls._env = patch.dict(os.environ, {"JELA_ORDEN_RAIZ": cls.raiz})
        cls._env.start()
        _PaseFalso.fuera = set()
        cls._pase = patch.dict(sys.modules, {"pase_privado": _PaseFalso})
        cls._pase.start()

    @classmethod
    def tearDownClass(cls):
        cls._pase.stop()
        cls._env.stop()
        shutil.rmtree(cls._td, ignore_errors=True)

    def v(self, ref, **kw):
        return O.verificar_orden_ref(ref, **kw)


# ═══ 1. la orden con su prueba ══════════════════════════════════════════════
class OrdenRefTests(ConCasa):
    def test_telegram_de_jose_reciente_es_alta(self):
        r = self.v("telegram:500")
        self.assertEqual((r["valida"], r["fuerza"]), (True, "alta"), r)
        self.assertIn("apruébalo", r["extracto"])

    def test_telegram_en_perfil_tambien_cuenta(self):
        r = self.v("telegram:700")
        self.assertEqual((r["valida"], r.get("perfil")), (True, "lumina"), r)

    def test_telegram_viejo_no_se_reutiliza(self):
        r = self.v("telegram:501")
        self.assertFalse(r["valida"])
        self.assertIn("24 h", r["detalle"])

    def test_telegram_de_otro_usuario_rebota(self):
        r = self.v("telegram:600")
        self.assertFalse(r["valida"])
        self.assertIn("NO es de un user_id de Jose", r["detalle"])

    def test_telegram_inexistente_y_con_forma_rara(self):
        self.assertFalse(self.v("telegram:424242")["valida"])
        self.assertFalse(self.v("telegram:500 OR 1=1")["valida"])

    def test_sin_ids_de_jose_no_se_afirma_nada(self):
        env = os.path.join(self.raiz, ".hermes", ".env")
        os.rename(env, env + ".fuera")
        try:
            r = self.v("telegram:500")
        finally:
            os.rename(env + ".fuera", env)
        self.assertFalse(r["valida"])

    def test_session_telegram_de_jose_es_alta(self):
        r = self.v("session:20260924_010101_aaaa01")
        self.assertEqual((r["valida"], r["fuerza"]), (True, "alta"), r)

    def test_session_telegram_solo_con_entrega_de_cron_rebota(self):
        # role=user sin platform_message_id (cron, avisos) NO es Jose
        r = self.v("session:20260924_010101_aaaa07")
        self.assertFalse(r["valida"], r)

    def test_sesiones_de_agente_rebotan(self):
        for sid, fuente in (("20260924_010101_aaaa03", "jela-mail"),
                            ("20260924_010101_aaaa04", "oneshot")):
            r = self.v("session:" + sid)
            self.assertFalse(r["valida"], r)
            self.assertIn(fuente, r["detalle"])

    def test_desktop_raiz_es_media_y_la_hija_rebota(self):
        r = self.v("session:20260924_010101_aaaa05")
        self.assertEqual((r["valida"], r["fuerza"]), (True, "media"), r)
        self.assertFalse(self.v("session:20260924_010101_aaaa06")["valida"])

    def test_sesion_sensible_no_se_extrae_y_sin_motor_falla_cerrado(self):
        sid = "20260924_010101_aaaa01"
        try:
            _PaseFalso.fuera = {sid}
            self.assertFalse(self.v("session:" + sid)["valida"])
            _PaseFalso.fuera = None  # el motor no supo: falla CERRADO
            self.assertFalse(self.v("session:" + sid)["valida"])
        finally:
            _PaseFalso.fuera = set()
        self.assertTrue(self.v("session:" + sid)["valida"])

    def test_fuente_no_reconocida_rebota(self):
        self.assertFalse(self.v("session:20260924_010101_aaaa08")["valida"])

    def test_claude_code_con_humano_es_alta(self):
        r = self.v("session:" + UUID_HUMANA)
        self.assertEqual((r["valida"], r["fuerza"], r.get("casa")), (True, "alta", "claude-code"), r)
        self.assertIn("término", r["extracto"])

    def test_claude_code_sin_humano_rebota(self):
        r = self.v("session:" + UUID_SIN_HUMANO)
        self.assertFalse(r["valida"], r)

    def test_subagente_no_cuenta(self):
        r = self.v("session:" + UUID_SUBAGENTE)
        self.assertFalse(r["valida"], r)

    def test_claude_code_viejo_rebota(self):
        self.assertFalse(self.v("session:" + UUID_VIEJA)["valida"])

    def test_formatos_rotos_redirigen(self):
        for ref in ("", "orden de jose", "jose:1", "session:../../etc", "session:*"):
            r = self.v(ref)
            self.assertFalse(r["valida"], ref)
            self.assertIn("pídele la orden a Jose por Telegram", r["mensaje"])


# ═══ 1b. mail:<id> contra un hub (local, falso) — la firma se verifica EN LOCAL ═════
class _HubFalso(BaseHTTPRequestHandler):
    respuesta = {}

    def log_message(self, *a):
        pass

    def do_GET(self):
        body = json.dumps(_HubFalso.respuesta).encode()
        self.send_response(200 if _HubFalso.respuesta else 404)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class OrdenMailTests(ConCasa):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), _HubFalso)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        import jela_mail_config as C
        cls._p = patch.object(C, "BASE_URL", f"http://127.0.0.1:{cls.srv.server_address[1]}")
        cls._p.start()

    @classmethod
    def tearDownClass(cls):
        cls._p.stop()
        cls.srv.shutdown()
        super().tearDownClass()

    def _correo(self, frm="jose", body="sigue con el Arca", firmar_body=None):
        priv, _ = llave_de_prueba()
        msg = {"from": frm, "to": "vulcanus", "type": "actionable", "subject": "orden",
               "body": firmar_body or body, "att_digest": "", "continuar": ""}
        sig = S._firmar_rsa(priv, "mail", {"canonical": S.canonical(msg)})
        return {"id": "20260924-010101-000001__jose__to-vulcanus__actionable", "from_agent": frm,
                "to_agent": "vulcanus", "mtype": "actionable", "subject": "orden", "body": body,
                "attachments": [], "continuar": "", "sig": sig, "sig_status": "ok",
                "created": time.strftime("%Y-%m-%dT%H:%M:%S")}

    def test_mail_de_jose_firmado_es_alta(self):
        _HubFalso.respuesta = self._correo()
        r = self.v("mail:20260924-010101-000001__jose__to-vulcanus__actionable")
        self.assertEqual((r["valida"], r["fuerza"]), (True, "alta"), r)

    def test_hub_que_miente_sig_ok_no_basta(self):
        # el hub dice sig_status=ok pero el cuerpo no es el que Jose firmó
        _HubFalso.respuesta = self._correo(body="borra el Arca", firmar_body="sigue con el Arca")
        r = self.v("mail:20260924-010101-000001__jose__to-vulcanus__actionable")
        self.assertFalse(r["valida"], r)
        self.assertIn("en local", r["detalle"])

    def test_mail_de_otro_rebota(self):
        _HubFalso.respuesta = self._correo(frm="gilgamesh")
        self.assertFalse(self.v("mail:20260924-010101-000001__jose__to-vulcanus__actionable")["valida"])


# ═══ 2. la llave de Jose aparte ═════════════════════════════════════════════
class LlaveJoseTests(ConCasa):
    def setUp(self):
        self.log = os.path.join(self.est, "jela-mail", "uso-llave-jose.jsonl")
        if os.path.exists(self.log):
            os.remove(self.log)

    def test_ensure_key_nunca_crea_ni_da_la_de_jose(self):
        keys = os.path.join(self.est, "keys.json")
        with self.assertRaises(S.LlaveDeJoseError):
            S.ensure_key(keys, "jose")
        with self.assertRaises(S.LlaveDeJoseError):
            S.ensure_key(keys, "JOSE")
        self.assertEqual(S.ensure_key(keys, "leo"), "aa" * 16)

    def test_firma_hmac_vieja_de_jose_sale_BAD(self):
        keys = os.path.join(self.est, "keys.json")
        msg = {"from": "jose", "to": "vulcanus", "type": "fyi", "subject": "s", "body": "b"}
        vieja = S.sign("bb" * 16, msg)          # la llave «jose» del keys.json común
        self.assertEqual(S.verify(keys, msg, vieja), "BAD")

    def test_firma_rsa_de_jose_ok_y_manipulada_BAD(self):
        keys = os.path.join(self.est, "keys.json")
        priv, _ = llave_de_prueba()
        msg = {"from": "jose", "to": "vulcanus", "type": "fyi", "subject": "s", "body": "b"}
        sig = S._firmar_rsa(priv, "mail", {"canonical": S.canonical(msg)})
        self.assertEqual(S.verify(keys, msg, sig), "ok")
        self.assertEqual(S.verify(keys, dict(msg, body="otra"), sig), "BAD")
        # una firma de OTRO dominio (p.ej. de un permiso) no vale como correo
        otra = S._firmar_rsa(priv, "ollama-permiso", {"canonical": S.canonical(msg)})
        self.assertEqual(S.verify(keys, msg, otra), "BAD")
        self.assertEqual(S.verify(os.path.join(self.raiz, "nada", "keys.json"), msg, sig), "nokey")

    def test_agentes_siguen_firmando_con_hmac(self):
        keys = os.path.join(self.est, "keys.json")
        msg = {"from": "leo", "to": "vulcanus", "type": "fyi", "subject": "s", "body": "b"}
        self.assertEqual(S.verify(keys, msg, S.sign("aa" * 16, msg)), "ok")

    def test_sin_orden_ni_terminal_no_hay_firma_ni_rastro(self):
        with patch.object(O, "terminal_de_jose", return_value={"ok": False, "motivo": "sin TTY"}):
            with self.assertRaises(S.LlaveDeJoseError) as cm:
                S.firmar_jose("aprobar", {"x": 1})
        self.assertIn("Telegram", str(cm.exception))
        self.assertFalse(os.path.exists(self.log))

    def test_orden_media_no_basta(self):
        with self.assertRaises(S.LlaveDeJoseError) as cm:
            S.firmar_jose("aprobar", {"x": 1}, orden_ref="session:20260924_010101_aaaa05")
        self.assertIn("ALTA", str(cm.exception))

    def test_orden_alta_firma_y_deja_rastro(self):
        _, pub = llave_de_prueba()
        r = S.firmar_jose("aprobar", {"x": 1}, orden_ref="telegram:500", para_que="prueba")
        self.assertTrue(S.verificar_jose(pub, "aprobar", {"x": 1}, r["sig"]))
        with open(self.log, encoding="utf-8") as fh:
            filas = [json.loads(x) for x in fh]
        self.assertEqual(len(filas), 1)
        f = filas[0]
        self.assertEqual((f["orden_ref"], f["via"], f["para"], f["pid"]),
                         ("telegram:500", "orden", "aprobar", os.getpid()))
        self.assertTrue(f["cadena"], "el rastro dice quién la usó: la cadena de padres")
        self.assertIn("argv", f)
        self.assertEqual(oct(os.stat(self.log).st_mode & 0o777), "0o600")

    def test_terminal_de_jose_firma_sin_orden(self):
        with patch.object(O, "terminal_de_jose", return_value={"ok": True, "motivo": "Terminal"}):
            r = S.firmar_jose("mail", {"canonical": "c"})
        self.assertEqual(r["via"], "terminal")

    def test_sin_rastro_no_hay_firma(self):
        os.makedirs(os.path.dirname(self.log), exist_ok=True)
        os.makedirs(self.log)           # el rastro es un DIRECTORIO: no se puede escribir
        try:
            with self.assertRaises(S.LlaveDeJoseError) as cm:
                S.firmar_jose("aprobar", {"x": 1}, orden_ref="telegram:500")
            self.assertIn("sin rastro", str(cm.exception))
        finally:
            os.rmdir(self.log)

    def test_rsa_coincide_con_openssl(self):
        """La firma casera la verifica OpenSSL (implementación independiente)."""
        if not shutil.which("openssl"):
            self.skipTest("sin openssl")
        priv, pub = llave_de_prueba()

        def der_int(v):
            b = v.to_bytes((v.bit_length() + 8) // 8, "big")
            return b"\x02" + der_len(len(b)) + b

        def der_len(n):
            if n < 128:
                return bytes([n])
            b = n.to_bytes((n.bit_length() + 7) // 8, "big")
            return bytes([0x80 | len(b)]) + b
        cuerpo = der_int(int(pub["n"], 16)) + der_int(pub["e"])
        der = b"\x30" + der_len(len(cuerpo)) + cuerpo
        d = tempfile.mkdtemp(dir=self.raiz)
        Path(d, "pub.der").write_bytes(der)
        datos = {"id": "m", "nota": "ñandú", "ts": 1}
        Path(d, "msg").write_bytes(S.mensaje_jose("aprobar", datos))
        Path(d, "sig").write_bytes(bytes.fromhex(S._firmar_rsa(priv, "aprobar", datos)[5:]))
        subprocess.run(["openssl", "rsa", "-RSAPublicKey_in", "-inform", "DER", "-in",
                        f"{d}/pub.der", "-pubout", "-out", f"{d}/pub.pem"],
                       check=True, capture_output=True)
        r = subprocess.run(["openssl", "dgst", "-sha256", "-verify", f"{d}/pub.pem",
                            "-signature", f"{d}/sig", f"{d}/msg"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        Path(d, "msg").write_bytes(S.mensaje_jose("aprobar", dict(datos, ts=2)))
        r = subprocess.run(["openssl", "dgst", "-sha256", "-verify", f"{d}/pub.pem",
                            "-signature", f"{d}/sig", f"{d}/msg"], capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)

    def test_verificar_jose_no_lanza_con_basura(self):
        _, pub = llave_de_prueba()
        for sig in ("", "rsa1:", "rsa1:zz", "rsa1:" + "00" * 256, "rsa1:" + "ff" * 256,
                    "hmac:" + "00" * 32, None, 12):
            self.assertFalse(S.verificar_jose(pub, "x", {}, sig), sig)


# ═══ 3. terminal_de_jose — la cadena de padres (ruta del kernel) decide ══════════
TERM = O.TERMINAL_APP
LD = "/sbin/launchd"


class TerminalTests(unittest.TestCase):
    def t(self, tabla, tty=True):
        return O.terminal_de_jose(tabla=tabla, pid=100, tty=tty)

    def test_terminal_de_verdad_pasa(self):
        tabla = {100: (99, "/opt/homebrew/bin/python3.14"), 99: (98, "/bin/zsh"),
                 98: (97, "/usr/bin/login"), 97: (1, TERM), 1: (0, LD)}
        self.assertTrue(self.t(tabla)["ok"])

    def test_sin_tty_no(self):
        tabla = {100: (99, "x"), 99: (97, "/bin/zsh"), 97: (1, TERM), 1: (0, LD)}
        self.assertFalse(self.t(tabla, tty=False)["ok"])

    def test_despegues_del_verificador_A4_A7(self):
        casos = {
            "A4 script despegado": {100: (99, "p"), 99: (1, "/usr/bin/script"), 1: (0, LD)},
            "A5 pty de python": {100: (99, "p"), 99: (1, "/usr/bin/python3"), 1: (0, LD)},
            "A6 expect": {100: (99, "p"), 99: (1, "/usr/bin/expect"), 1: (0, LD)},
            "A7 setsid+doble fork": {100: (1, "p"), 1: (0, LD)},
            "A8 ssh -tt localhost": {100: (99, "p"), 99: (98, "/bin/zsh"),
                                     98: (97, "/usr/libexec/sshd-session"), 97: (1, "/usr/sbin/sshd"),
                                     1: (0, LD)},
            "agente Hermes dentro de la Terminal": {100: (99, "p"), 99: (98, "/bin/zsh"),
                                                     98: (97, "/Users/x/.hermes/hermes-agent/venv/bin/python3"),
                                                     97: (96, "/bin/zsh"), 96: (95, "/usr/bin/login"),
                                                     95: (1, TERM), 1: (0, LD)},
            "Claude Code": {100: (99, "p"), 99: (98, "/bin/zsh"),
                            98: (97, "/Users/x/Library/Application Support/Claude/claude-code/2/claude.app/Contents/MacOS/claude"),
                            97: (1, "/Applications/Claude.app/Contents/MacOS/Claude"), 1: (0, LD)},
            "Terminal de mentira fuera de /System": {100: (99, "p"), 99: (98, "/bin/zsh"),
                                                     98: (1, "/tmp/Terminal.app/Contents/MacOS/Terminal"),
                                                     1: (0, LD)},
            "iTerm plantado en /Applications": {100: (99, "p"), 99: (98, "/bin/zsh"),
                                                98: (1, "/Applications/iTerm.app/Contents/MacOS/iTerm2"),
                                                1: (0, LD)},
            "tmux": {100: (99, "p"), 99: (98, "/bin/zsh"), 98: (1, "/opt/homebrew/bin/tmux"), 1: (0, LD)},
        }
        for nombre, tabla in casos.items():
            self.assertFalse(self.t(tabla)["ok"], nombre)

    def test_ruta_ilegible_no_se_afirma(self):
        tabla = {100: (99, "p"), 99: (97, ""), 97: (1, TERM), 1: (0, LD)}
        self.assertFalse(self.t(tabla)["ok"])

    def test_proceso_real_de_esta_suite_no_es_la_terminal(self):
        # corre bajo unittest (python) → la cadena real nunca da ok, ni con tty forzado
        self.assertFalse(O.terminal_de_jose(tty=True)["ok"])

    def test_ruta_real_no_se_deja_engañar_por_argv0(self):
        p = subprocess.Popen(["/bin/bash", "-c", f"exec -a {TERM} /bin/sleep 3"])
        try:
            time.sleep(0.4)
            self.assertEqual(O.ruta_real(p.pid), "/bin/sleep")
        finally:
            p.kill()
            p.wait()


# ═══ 4. el hub: from jose y /aprobar ═════════════════════════════════════════
class HubPuertasTests(ConCasa):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        est = cls.est
        cls._patches = [
            patch.object(hub.C, "DB_PATH", os.path.join(est, "hub.db")),
            patch.object(hub.C, "ARCHIVO_DB", os.path.join(est, "archivo.db")),
            patch.object(hub.C, "KEYS_FILE", os.path.join(est, "keys.json")),
            patch.object(hub.C, "TOKEN_FILE", os.path.join(est, "hub-token")),
            patch.object(hub.C, "TAILNET_PREFIXES", ("127.",)),
            patch.object(hub, "TOKEN", TOKEN, create=True),
        ]
        for p in cls._patches:
            p.start()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), hub.Handler)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls._pu = patch.object(hub.C, "BASE_URL", f"http://127.0.0.1:{cls.port}")
        cls._pu.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls._pu.stop()
        for p in cls._patches:
            p.stop()
        super().tearDownClass()

    def _post(self, ruta, payload):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{ruta}",
                                     data=json.dumps(payload).encode("utf-8"), method="POST")
        req.add_header("X-JELA-Token", TOKEN)
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    def _raiz_del_hilo(self):
        c, r = self._post("/send", {"from": "gilgamesh", "to": "vulcanus", "type": "fyi",
                                    "subject": "hilo", "body": f"raíz {time.time()}"})
        self.assertEqual(c, 200, r)
        return r["id"]

    # -- /send from jose --
    def test_from_jose_sin_firma_rebota_aunque_salte_gates(self):
        c, r = self._post("/send", {"from": "jose", "to": "gilgamesh", "type": "fyi",
                                    "subject": "s", "body": "curl sin firma",
                                    "refs": [f"jela-in-reply-to:m{i}" for i in range(12)]})
        self.assertEqual((c, r.get("gate")), (422, "firma_jose"), r)
        self.assertNotIn("id", r)

    def test_from_jose_con_llave_vieja_de_keys_json_rebota(self):
        msg = {"from": "jose", "to": "gilgamesh", "type": "fyi", "subject": "s", "body": "vieja"}
        c, r = self._post("/send", dict(msg, sig=S.sign("bb" * 16, msg)))
        self.assertEqual((c, r.get("sig_status")), (422, "BAD"), r)

    def test_cliente_from_jose_con_orden_pasa_ok_y_exento(self):
        r = MC.send("jose", "gilgamesh", "fyi", "orden", "sigue, es orden mía",
                    refs=[f"jela-in-reply-to:m{i}" for i in range(12)], orden_ref="telegram:500")
        self.assertEqual((r.get("sig_status"), r.get("saltos")), ("ok", 12), r)

    def test_cliente_from_jose_sin_orden_no_envia(self):
        with patch.object(O, "terminal_de_jose", return_value={"ok": False, "motivo": "sin TTY"}):
            r = MC.send("jose", "gilgamesh", "fyi", "botón", "parte de protección")
        self.assertEqual(r.get("gate"), "firma_jose", r)

    # -- /aprobar --
    def test_curl_con_el_token_ya_no_aprueba(self):
        mid = self._raiz_del_hilo()
        c, r = self._post("/aprobar", {"id": mid, "aprobado_por": "jose",
                                       "nota": "OK de Jose por Telegram hace un rato"})
        self.assertEqual((c, r.get("falta")), (422, "orden_ref"), r)
        self.assertIn("jela_mail_aprobar_hilo", r["error"])

    def test_orden_sin_firma_o_con_firma_ajena_rebota(self):
        mid = self._raiz_del_hilo()
        base = {"id": mid, "aprobado_por": "jose", "nota": "OK de Jose por Telegram hace un rato",
                "orden_ref": "telegram:500", "ts": int(time.time())}
        c, r = self._post("/aprobar", base)
        self.assertEqual((c, r.get("falta")), (422, "firma de Jose"), r)
        otra, _ = S.generar_llave_jose()     # una llave que NO es la de Jose
        datos = {"id": mid, "nota": base["nota"], "orden_ref": "telegram:500", "ts": base["ts"]}
        c, r = self._post("/aprobar", dict(base, firma=S._firmar_rsa(otra, "aprobar", datos)))
        self.assertEqual(c, 422, r)

    def test_firma_sobre_otra_nota_o_vieja_rebota(self):
        priv, _ = llave_de_prueba()
        mid = self._raiz_del_hilo()
        ts = int(time.time())
        firma = S._firmar_rsa(priv, "aprobar", {"id": mid, "nota": "nota que firmó Jose ok",
                                                "orden_ref": "telegram:500", "ts": ts})
        c, r = self._post("/aprobar", {"id": mid, "aprobado_por": "jose", "orden_ref": "telegram:500",
                                       "nota": "nota CAMBIADA por el agente", "ts": ts, "firma": firma})
        self.assertEqual(c, 422, r)
        viejo = ts - 3600
        firma = S._firmar_rsa(priv, "aprobar", {"id": mid, "nota": "nota que firmó Jose ok",
                                                "orden_ref": "telegram:500", "ts": viejo})
        c, r = self._post("/aprobar", {"id": mid, "aprobado_por": "jose", "orden_ref": "telegram:500",
                                       "nota": "nota que firmó Jose ok", "ts": viejo, "firma": firma})
        self.assertEqual((c, r.get("falta")), (422, "ts fresco"), r)

    def test_aprobacion_buena_una_vez_y_con_rastro(self):
        mid = self._raiz_del_hilo()
        r = MC.aprobar(mid, "OK de Jose por Telegram 4:30 am — Arca pendiente", "telegram:500")
        self.assertEqual(r.get("techo_hilo"), 18, r)
        self.assertIn("apruébalo", r["orden"]["extracto"])
        with sqlite3.connect(hub.C.DB_PATH) as db:
            fila = db.execute("SELECT orden_ref, firma, ts_firma FROM gate_aprobaciones "
                              "WHERE root=?", (mid,)).fetchone()
        self.assertEqual(fila[0], "telegram:500")
        self.assertTrue(fila[1].startswith("rsa1:"))
        # reenviar la MISMA aprobación firmada (replay) rebota
        c, rr = self._post("/aprobar", {"id": mid, "aprobado_por": "jose", "orden_ref": "telegram:500",
                                        "nota": "OK de Jose por Telegram 4:30 am — Arca pendiente",
                                        "ts": int(fila[2]), "firma": fila[1]})
        self.assertEqual((c, rr.get("falta")), (422, "firma nueva"), rr)

    def test_cliente_rechaza_orden_de_agente_sin_tocar_el_hub(self):
        mid = self._raiz_del_hilo()
        r = MC.aprobar(mid, "Jose dijo que sí, lo juro por el hilo", "session:20260924_010101_aaaa03")
        self.assertEqual(r.get("gate"), "aprobar", r)
        r = MC.aprobar(mid, "Jose dijo que sí, lo juro por el hilo", "")
        self.assertIn("orden_ref", r["error"])
        with sqlite3.connect(hub.C.DB_PATH) as db:
            n = db.execute("SELECT COUNT(*) FROM gate_aprobaciones WHERE root=?", (mid,)).fetchone()[0]
        self.assertEqual(n, 0)

    def test_aprobar_un_mensaje_ya_archivado(self):
        # leído = archivado en el acto; antes /aprobar daba 404 con él
        mid = self._raiz_del_hilo()
        with patch.object(hub, "ARCHIVO_GRACIA_LEIDO", 0):   # la gracia se cumple al instante
            c, r = self._post("/read", {"id": mid})
        self.assertEqual(c, 200, r)
        with sqlite3.connect(hub.C.DB_PATH) as db:
            self.assertIsNone(db.execute("SELECT 1 FROM messages WHERE id=?", (mid,)).fetchone())
        r = MC.aprobar(mid, "OK de Jose por Telegram 4:30 am — Arca pendiente", "telegram:700")
        self.assertEqual(r.get("techo_hilo"), 18, r)

    def test_orden_mail_la_comprueba_el_hub(self):
        mid = self._raiz_del_hilo()
        priv, _ = llave_de_prueba()
        ts = int(time.time())
        datos = {"id": mid, "nota": "OK de Jose en su correo firmado", "orden_ref": "mail:no-existe-123",
                 "ts": ts}
        c, r = self._post("/aprobar", dict(datos, aprobado_por="jose",
                                           firma=S._firmar_rsa(priv, "aprobar", datos)))
        self.assertEqual((c, r.get("falta")), (422, "mail de jose con firma ok"), r)

    def test_message_devuelve_la_firma(self):
        mid = self._raiz_del_hilo()
        d = MC.peek(mid)
        self.assertIn("sig", d)


if __name__ == "__main__":
    unittest.main(verbosity=2)
