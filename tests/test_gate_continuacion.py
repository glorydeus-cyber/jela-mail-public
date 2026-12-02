#!/usr/bin/env python3
"""
Gate de continuación (v2.8.0, Jose 2026-08-31) — prueba en las DOS direcciones.

Nacido del eco gilgamesh↔vulcanus (2026-08-30/31, ~700 mensajes en una noche):
el reply de cierre del turno viajaba como 'text' aunque dijera «hilo detenido»,
despertaba al otro lado, y así toda la noche. La ley: saltos 1-2 de un hilo
fluyen libres (5 desde v2.11.0: el reply automático del adaptador se apagó y
responder es deliberado); saltos 6-9 exigen motivo firmado `continuar` de
sustancia (422 si falta o es acuse); del salto 10 en adelante el hub rechaza
SIEMPRE — techo de
Jose. Con su OK (dado por Telegram) /aprobar sube el techo DE ESE HILO en 9
rondas: el MISMO hilo sigue, cada ronda con su motivo firmado.

Falsabilidad: cada regla se prueba en positivo (lo bueno pasa) Y en negativo
(lo malo rebota). Un suite que no puede fallar no prueba nada.
"""
import json
import sys
import tempfile
import threading
import unittest
import urllib.request
import urllib.error
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hub"))
import jela_mail_hub as hub  # noqa: E402
import jela_mail_sign as sign  # noqa: E402

TOKEN = "token-de-prueba"
# Desde 2.13.0 (puertas de suplantación, auditoría 2026-09-23) «from jose» y /aprobar exigen
# la firma RSA de Jose: la suite firma con un par de prueba cuya pública deja junto a keys.json.
_PAR_JOSE = {}


def _llave_jose():
    if not _PAR_JOSE:
        _PAR_JOSE["priv"], _PAR_JOSE["pub"] = sign.generar_llave_jose()
    return _PAR_JOSE["priv"]
MOTIVO_OK = "continuar el casting de voz porque quedó pendiente elegir la voz final"


# La raíz de estos hilos la abre jose: así se prueba el gate de siempre (5 libres, techo 9).
# Los hilos que abren los agentes solos tienen su propia suite abajo (FugaCorreoHTTPTests).
RAIZ_JOSE = "20260101-000000-000000__jose__to-gilgamesh__task"
RAIZ_AGENTE = "20260101-000000-000001__lumina__to-vulcanus__consult"


def _saltos(n, raiz=RAIZ_JOSE):
    return [f"jela-in-reply-to:{raiz}"] + [f"jela-in-reply-to:msg-{i}" for i in range(1, n)] if n else []


class GateContinuarUnitTests(unittest.TestCase):
    """_gate_continuar directo: None = pasa, str = rechazo."""

    def test_motivo_valido_pasa(self):
        self.assertIsNone(hub._gate_continuar(MOTIVO_OK, 3))

    def test_motivo_vacio_rebota(self):
        self.assertIn("falta el motivo", hub._gate_continuar("", 3))

    def test_acuse_rebota_aunque_sea_largo(self):
        v = hub._gate_continuar(
            "Recibido, gracias por el detalle completo del parte de anoche", 5)
        self.assertIsNotNone(v)
        self.assertIn("acuse", v)

    def test_acuse_con_emoji_delante_rebota(self):
        # el eco real mandaba «⏹️ Recibido. Hilo detenido...»
        v = hub._gate_continuar("⏹️ Recibido. Hilo detenido; no se ejecuta nada", 7)
        self.assertIsNotNone(v)

    def test_motivo_corto_rebota(self):
        self.assertIsNotNone(hub._gate_continuar("porque sí", 3))

    def test_sin_conector_causal_rebota(self):
        v = hub._gate_continuar(
            "seguimos hablando del casting de voz del emperador", 3)
        self.assertIsNotNone(v)
        self.assertIn("POR QUÉ", v)

    def test_mencionar_recibido_adentro_no_rebota(self):
        # lista negativa por PREFIJO: mencionar un acuse adentro no mata el motivo
        self.assertIsNone(hub._gate_continuar(
            "continuar la revisión porque quedó pendiente verificar lo recibido", 3))


class GateContinuarHTTPTests(unittest.TestCase):
    """El gate vivo en /send, con hub real sobre DB temporal."""

    @classmethod
    def setUpClass(cls):
        cls._td = tempfile.TemporaryDirectory()
        td = Path(cls._td.name)
        cls._patches = [
            patch.object(hub.C, "DB_PATH", str(td / "hub.db")),
            patch.object(hub.C, "KEYS_FILE", str(td / "keys.json")),
            patch.object(hub.C, "TAILNET_PREFIXES", ("127.",)),
            patch.object(hub, "TOKEN", TOKEN, create=True),
        ]
        for p in cls._patches:
            p.start()
        _llave_jose()
        (td / "keys-jose.pub.json").write_text(json.dumps(_PAR_JOSE["pub"]), encoding="utf-8")
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), hub.Handler)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        for p in cls._patches:
            p.stop()
        cls._td.cleanup()

    def _send(self, payload):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/send",
            data=json.dumps(payload).encode("utf-8"), method="POST")
        req.add_header("X-JELA-Token", TOKEN)
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    def _msg(self, body, refs=None, frm="gilgamesh", to="vulcanus", **extra):
        m = {"from": frm, "to": to, "type": extra.pop("type", "task"), "subject": "hilo de prueba",
             "body": body, "refs": refs or []}
        m.update(extra)
        return m

    def test_salto_0_y_5_fluyen_libres(self):
        code, r = self._send(self._msg("mensaje fresco sin cadena"))
        self.assertEqual((code, r.get("saltos")), (200, 0))
        code, r = self._send(self._msg("quinto salto libre", _saltos(5)))
        self.assertEqual((code, r.get("saltos"), r.get("urgency")), (200, 5, "text"))

    def test_salto_6_sin_motivo_rebota_422_y_no_persiste(self):
        code, r = self._send(self._msg("cuerpo del salto 6", _saltos(6)))
        self.assertEqual(code, 422)
        self.assertEqual(r.get("gate"), "continuacion")
        self.assertNotIn("id", r)  # rechazado = NO entra al buzón

    def test_salto_6_con_acuse_rebota(self):
        code, r = self._send(self._msg("cuerpo con acuse", _saltos(6),
                                       continuar="Entendido, gracias por avisar del hilo"))
        self.assertEqual((code, r.get("gate")), (422, "continuacion"))

    def test_salto_6_con_motivo_valido_pasa_en_text(self):
        code, r = self._send(self._msg("cuerpo con motivo válido", _saltos(6),
                                       continuar=MOTIVO_OK))
        self.assertEqual((code, r.get("urgency")), (200, "text"))
        self.assertNotIn("urgency_demoted", r)

    def test_jose_exento_del_gate_incluso_sobre_el_techo(self):
        m = self._msg("orden de jose en hilo hondo", _saltos(12), frm="jose", to="gilgamesh")
        canon = {"from": "jose", "to": "gilgamesh", "type": "task", "subject": m["subject"],
                 "body": m["body"]}
        m["sig"] = sign._firmar_rsa(_llave_jose(), "mail", {"canonical": sign.canonical(canon)})
        code, r = self._send(m)
        self.assertEqual((code, r.get("sig_status")), (200, "ok"))

    def test_jose_sin_su_firma_ya_no_se_salta_el_gate(self):
        # antes bastaba escribir from=jose (curl con el token) para saltarse los dos frenos
        code, r = self._send(self._msg("orden de jose en hilo hondo", _saltos(12),
                                       frm="jose", to="gilgamesh"))
        self.assertEqual((code, r.get("gate")), (422, "firma_jose"))

    def test_salto_9_con_motivo_valido_pasa(self):
        # el borde: 9 saltos es lo MÁXIMO que sostiene un motivo firmado
        code, r = self._send(self._msg("cuerpo del borde del techo", _saltos(9),
                                       continuar=MOTIVO_OK, urgency="text"))
        self.assertEqual((code, r.get("urgency")), (200, "text"))

    def test_salto_10_rebota_aun_con_motivo_valido(self):
        # techo de Jose: ni el mejor motivo sostiene el salto 10 sin su OK
        code, r = self._send(self._msg("cuerpo del hilo interminable", _saltos(10),
                                       continuar=MOTIVO_OK, urgency="text"))
        self.assertEqual((code, r.get("gate")), (422, "continuacion"))
        self.assertTrue(r.get("techo"))
        self.assertIn("TELEGRAM", r.get("error", ""))
        self.assertNotIn("id", r)  # rechazado = NO entra al buzón

    def _aprobar(self, payload):
        # si trae nota y aprobado_por=jose, la firma «Jose» (la suite hace de cliente de la Mac)
        if payload.get("aprobado_por") == "jose" and "firma" not in payload:
            import time as _t
            payload = dict(payload, orden_ref=payload.get("orden_ref", "telegram:1458"),
                           ts=int(_t.time()))
            datos = {"id": payload["id"], "nota": (payload.get("nota") or "").strip(),
                     "orden_ref": payload["orden_ref"], "ts": payload["ts"]}
            payload["firma"] = sign._firmar_rsa(_llave_jose(), "aprobar", datos)
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/aprobar",
            data=json.dumps(payload).encode("utf-8"), method="POST")
        req.add_header("X-JELA-Token", TOKEN)
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    def test_aprobacion_de_jose_extiende_el_MISMO_hilo(self):
        # 1. nace el hilo (raíz real en el buzón)
        code, raiz = self._send(self._msg("raíz del hilo aprobado", frm="claude-code"))
        self.assertEqual(code, 200)
        rid = raiz["id"]
        refs_hilo = [f"jela-in-reply-to:{rid}"] + _saltos(9)  # 10 saltos, raíz = rid
        # 2. sin aprobación: salto 10 rebota
        code, r = self._send(self._msg("salto 10 sin OK", refs_hilo, continuar=MOTIVO_OK))
        self.assertEqual((code, r.get("techo")), (422, True))
        # 3. aprobación SIN nota rebota; aprobado_por ≠ jose rebota
        code, r = self._aprobar({"id": rid, "aprobado_por": "jose", "nota": "x"})
        self.assertEqual(code, 422)
        code, r = self._aprobar({"id": rid, "aprobado_por": "gilgamesh",
                                 "nota": "OK de Jose por Telegram 2026-08-31 7am"})
        self.assertEqual(code, 422)
        # 4. aprobación buena: el techo del hilo sube a 18
        code, r = self._aprobar({"id": rid, "aprobado_por": "jose",
                                 "nota": "OK de Jose por Telegram 2026-08-31 7am — casting pendiente"})
        self.assertEqual((code, r.get("techo_hilo")), (200, 18))
        # 5. el MISMO hilo ahora pasa el salto 10 (con motivo, siempre)
        code, r = self._send(self._msg("salto 10 con OK", refs_hilo, continuar=MOTIVO_OK))
        self.assertEqual((code, r.get("urgency")), (200, "text"))
        # 6. ...pero sin motivo sigue rebotando (la aprobación no exime el motivo)
        code, r = self._send(self._msg("salto 10 con OK sin motivo", refs_hilo))
        self.assertEqual(code, 422)
        # 7. y el salto 19 vuelve a rebotar (la extensión también tiene techo)
        refs_19 = [f"jela-in-reply-to:{rid}"] + _saltos(18)
        code, r = self._send(self._msg("salto 19 agota la extensión", refs_19,
                                       continuar=MOTIVO_OK))
        self.assertEqual((code, r.get("techo")), (422, True))
        self.assertIn("9 base + 9 aprobados", r.get("error", ""))
        # 8. OTRO hilo no hereda la aprobación
        code, r = self._send(self._msg("otro hilo salto 10", _saltos(10),
                                       continuar=MOTIVO_OK))
        self.assertEqual((code, r.get("techo")), (422, True))

    def test_motivo_firmado_ok_y_manipulado_BAD(self):
        keys = hub.C.KEYS_FILE
        key = sign.ensure_key(keys, "gilgamesh")
        base = {"from": "gilgamesh", "to": "vulcanus", "type": "task",
                "subject": "firma", "body": "cuerpo firmado con motivo",
                "continuar": MOTIVO_OK}
        firmado = dict(self._msg(base["body"], _saltos(6), subject="firma"),
                       continuar=MOTIVO_OK, sig=sign.sign(key, base))
        firmado["subject"] = "firma"
        code, r = self._send(firmado)
        self.assertEqual((code, r.get("sig_status")), (200, "ok"))
        # mismo sig, motivo cambiado (sigue siendo válido para el gate) → firma BAD
        manipulado = dict(firmado)
        manipulado["body"] = "cuerpo firmado con motivo alterado"
        manipulado["continuar"] = ("continuar la auditoría porque quedó "
                                   "pendiente el veredicto final")
        code, r = self._send(manipulado)
        self.assertEqual((code, r.get("sig_status")), (200, "BAD"))



class FugaCorreoHTTPTests(unittest.TestCase):
    """Fuga del correo (Jose 2026-12-02): fyi entre agentes y respuestas en hilos que
    abrieron los agentes solos llegan como carta; ese hilo tiene 2 respuestas libres.
    Usa el mismo hub temporal que GateContinuarHTTPTests, sin heredar sus tests."""

    setUpClass = classmethod(GateContinuarHTTPTests.setUpClass.__func__)
    tearDownClass = classmethod(GateContinuarHTTPTests.tearDownClass.__func__)
    _send = GateContinuarHTTPTests._send
    _msg = GateContinuarHTTPTests._msg

    def test_fyi_entre_agentes_llega_como_carta(self):
        code, r = self._send(self._msg("ya copié la skill", frm="vulcanus", to="lumina",
                                       type="fyi", urgency="text"))
        self.assertEqual((code, r.get("urgency"), r.get("urgency_forced")), (200, "carta", True))

    def test_consulta_nueva_entre_agentes_sigue_despertando(self):
        code, r = self._send(self._msg("tu parte es la memoria", frm="lumina", to="aurelius",
                                       type="consult", urgency="text"))
        self.assertEqual((code, r.get("urgency")), (200, "text"))

    def test_respuesta_en_hilo_de_agentes_llega_como_carta(self):
        code, r = self._send(self._msg("mi veredicto", _saltos(1, RAIZ_AGENTE),
                                       frm="aurelius", to="lumina", type="review-verdict",
                                       urgency="text"))
        self.assertEqual((code, r.get("urgency")), (200, "carta"))

    def test_hilo_de_agentes_tiene_2_libres(self):
        code, r = self._send(self._msg("segunda respuesta", _saltos(2, RAIZ_AGENTE),
                                       frm="lumina", to="aurelius", type="consult"))
        self.assertEqual(code, 200)
        code, r = self._send(self._msg("tercera sin motivo", _saltos(3, RAIZ_AGENTE),
                                       frm="aurelius", to="lumina", type="consult"))
        self.assertEqual((code, r.get("gate")), (422, "continuacion"))
        self.assertIn("libres: 2", r.get("error", ""))

    def test_hilo_de_jose_conserva_5_libres_y_despierta(self):
        code, r = self._send(self._msg("quinta en hilo de jose", _saltos(5),
                                       frm="vulcanus", to="leo", type="consult"))
        self.assertEqual((code, r.get("urgency")), (200, "text"))

    def test_encargo_de_claude_code_no_se_toca(self):
        code, r = self._send(self._msg("encargo con orden de jose", frm="claude-code",
                                       to="vulcanus", type="fyi", urgency="text"))
        self.assertEqual((code, r.get("urgency")), (200, "text"))

    def test_interruptor_apaga_la_regla(self):
        with patch.object(hub, "RESPUESTA_CARTA", False):
            code, r = self._send(self._msg("aviso con la regla apagada", frm="vulcanus",
                                           to="lumina", type="fyi", urgency="text"))
        self.assertEqual((code, r.get("urgency")), (200, "text"))

if __name__ == "__main__":
    unittest.main(verbosity=2)
