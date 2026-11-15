"""Los frenos de 2.12.2, uno por hallazgo de la revision del 2026-09-22.

Lo que se midio antes de escribirlos:

  1. LECTOR DOBLE. El poller despertaba por CLI a agentes cuyo adaptador de gateway ya
     les entregaba el correo en su sesion-pareja: el mismo correo se trabajaba dos veces.
  2. ESTADO PISADO. poll_once guardaba al final una foto tomada al empezar y borraba lo
     que las funciones de dentro escribian (origin_fail no persistia nunca).
  3. SIN TOPE POR CORREO. Un correo que la sesion no consumia re-despertaba cada 180 s
     hasta que el archivo lo sacaba a las 24 h.
  4. ORIGIN-WAKE SIN COOLDOWN. Se estampaba y no se consultaba.
  5. GATE ESQUIVABLE. La profundidad del hilo sale de refs que pone el cliente: `send`
     en vez de `reply` abre hilo nuevo con 0 saltos. El tope por pareja no depende de refs.
  6. AVISO DE ATASCO QUE DESPIERTA. Entraba como 'text' y despertaba a Vulcanus.
  7. SUITES QUE ESCRIBEN EN EL ESTADO REAL. 894 despertares falsos en ~/.jela-state/wakes.

Cada clase trae su control de falsabilidad: se apaga el freno y la aserción cae.
"""
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hub"))
sys.path.insert(0, str(ROOT / "tests"))

import jela_mail_config as C  # noqa: E402
import jela_mail_hub as H  # noqa: E402
import jela_mail_poller as poller  # noqa: E402
from test_archivo import PuertasHTTP  # noqa: E402

_WAKES_REAL = poller.WAKES_DIR


class PollerBase(unittest.TestCase):
    """Estado del poller en un temporal; nada toca ~/.jela-state."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig = (poller.WAKES_DIR, poller.STATE, poller.LATIDO_DIR, poller.COOLDOWN)
        base = Path(self._tmp.name)
        poller.WAKES_DIR = str(base / "wakes")
        poller.STATE = str(base / "poller-state.json")
        poller.LATIDO_DIR = str(base / "latidos")
        poller.COOLDOWN = 0
        self.despertares = []
        self._p = [
            patch.object(poller, "POLL_AGENTS", ["aurelius"]),
            patch.object(poller, "_despertar_suelto",
                         side_effect=lambda cmd, agent, env: self.despertares.append(agent)),
            patch.object(poller, "_wake_cmd", return_value=["noop", "prompt"]),
        ]
        for p in self._p:
            p.start()

    def tearDown(self):
        for p in self._p:
            p.stop()
        poller.WAKES_DIR, poller.STATE, poller.LATIDO_DIR, poller.COOLDOWN = self._orig
        self._tmp.cleanup()

    def latir(self, agent, hace=0):
        Path(poller.LATIDO_DIR).mkdir(parents=True, exist_ok=True)
        Path(poller.LATIDO_DIR, f"{agent}.json").write_text(
            json.dumps({"ts": time.time() - hace, "agent": agent}))

    def pasada(self, mensajes):
        with patch.object(poller.MC, "inbox", return_value={"messages": list(mensajes)}):
            return poller.poll_once(dry=False, verbose=False)


TEXTO = {"id": "20260923-010000-000001__ignis__to-aurelius__fyi", "from_agent": "ignis",
         "urgency": "text", "sig_status": "ok", "refs": []}
CON_RUTA = {"id": "20260923-010000-000002__leo__to-aurelius__fyi", "from_agent": "leo",
            "urgency": "text", "sig_status": "ok",
            "refs": ["jela-route:v1:abc", "jela-in-reply-to:m0"]}


class UnSoloLector(PollerBase):
    def test_con_latido_fresco_el_poller_no_despierta(self):
        self.latir("aurelius")
        self.pasada([TEXTO])
        self.assertEqual(self.despertares, [])

    def test_sin_latido_el_poller_es_el_respaldo(self):
        self.pasada([TEXTO])
        self.assertEqual(self.despertares, ["aurelius"])

    def test_con_latido_viejo_el_poller_vuelve_a_despertar(self):
        self.latir("aurelius", hace=poller.LATIDO_MAX + 5)
        self.pasada([TEXTO])
        self.assertEqual(self.despertares, ["aurelius"])

    def test_con_latido_fresco_el_reply_con_ruta_se_sigue_entregando(self):
        # lo unico que el adaptador no sabe hacer: la entrega al chat de Telegram
        self.latir("aurelius")
        with patch.object(poller, "_deliver_routed_reply", return_value={"success": True}) as d:
            self.pasada([CON_RUTA, TEXTO])
        self.assertEqual([c.args[1]["id"] for c in d.call_args_list], [CON_RUTA["id"]])
        self.assertEqual(self.despertares, [])

    def test_MUTANTE_sin_mirar_el_latido_vuelve_el_lector_doble(self):
        self.latir("aurelius")
        with patch.object(poller, "_adaptador_vivo", return_value=False):
            self.pasada([TEXTO])
        self.assertEqual(self.despertares, ["aurelius"], "el control debe ver el despertar doble")


class EstadoNoSePisa(PollerBase):
    def test_origin_fail_escrito_dentro_de_la_pasada_persiste(self):
        sellado = {"id": "m-sello", "from_agent": "vulcanus", "urgency": "text", "sig_status": "ok",
                   "refs": ["jela-origin:v1:aurelius:s1:desktop", "jela-in-reply-to:m1"]}

        def _rompe(*a):
            raise poller.MC.OriginStateError("database is locked")

        with patch.object(poller.MC, "origin_session", side_effect=_rompe):
            self.pasada([sellado])
        estado = json.loads(Path(poller.STATE).read_text())
        self.assertIn("m-sello", estado.get("origin_fail", {}),
                      "la foto del principio de la pasada ya no pisa lo escrito dentro")

    def test_escritura_atomica(self):
        poller._actualizar_estado(lambda s: s.__setitem__("x", 1))
        self.assertEqual(json.loads(Path(poller.STATE).read_text())["x"], 1)
        self.assertFalse(Path(poller.STATE + ".tmp").exists())


class TopeDeIntentosPorCorreo(PollerBase):
    def test_un_correo_no_despierta_mas_de_dos_veces(self):
        for _ in range(4):
            self.pasada([TEXTO])
        self.assertEqual(self.despertares, ["aurelius"] * poller.WAKE_MAX_INTENTOS)

    def test_un_correo_nuevo_si_despierta_aunque_otro_este_agotado(self):
        for _ in range(3):
            self.pasada([TEXTO])
        nuevo = dict(TEXTO, id="20260923-020000-000009__ignis__to-aurelius__fyi")
        self.pasada([TEXTO, nuevo])
        self.assertEqual(len(self.despertares), poller.WAKE_MAX_INTENTOS + 1)

    def test_MUTANTE_sin_tope_despierta_cada_pasada(self):
        with patch.object(poller, "WAKE_MAX_INTENTOS", 10 ** 6):
            for _ in range(4):
                self.pasada([TEXTO])
        self.assertEqual(len(self.despertares), 4)


class OriginWakeRespetaElCooldown(PollerBase):
    def test_originario_en_cooldown_no_se_despierta(self):
        poller.COOLDOWN = 300
        poller._actualizar_estado(lambda s: s.__setitem__("vulcanus", time.time()))
        ruta = {"origin_agent": "vulcanus"}
        with patch.object(poller, "POLL_AGENTS", ["vulcanus"]):
            r = poller._wake_origin_agent(ruta, {"id": "m1", "from_agent": "leo"})
        self.assertIsNone(r)
        self.assertEqual(self.despertares, [])

    def test_originario_fuera_de_cooldown_si(self):
        poller.COOLDOWN = 300
        with patch.object(poller, "POLL_AGENTS", ["vulcanus"]):
            poller._wake_origin_agent({"origin_agent": "vulcanus"}, {"id": "m1", "from_agent": "leo"})
        self.assertEqual(self.despertares, ["vulcanus"])


class LogConFecha(unittest.TestCase):
    def test_cada_linea_lleva_fecha(self):
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            poller.print("hola")
        self.assertRegex(buf.getvalue(), r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} hola")


class TopePorPareja(PuertasHTTP):
    def _enviar(self, frm, to, cuerpo):
        m = {"from": frm, "to": to, "type": "fyi", "subject": "s", "body": cuerpo,
             "urgency": "carta"}
        if frm == "jose":
            # 2.13.0: la exención de jose solo vale con SU firma (puertas, auditoría 2026-09-23).
            # La suite firma con un par de prueba y deja la pública junto a keys.json.
            import jela_mail_sign as S
            if not hasattr(TopePorPareja, "_priv"):
                TopePorPareja._priv, TopePorPareja._pub = S.generar_llave_jose()
            canon = {k: m[k] for k in ("from", "to", "type", "subject")}
            canon["body"] = cuerpo
            m["sig"] = S._firmar_rsa(TopePorPareja._priv, "mail", {"canonical": S.canonical(canon)})
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/send",
            data=json.dumps(m).encode(),
            headers={"X-JELA-Token": H.TOKEN, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_la_pareja_se_frena_al_pasar_el_tope(self):
        tope = H.GATE_TOPE_PAREJA_HORA
        for i in range(tope):
            code, _ = self._enviar("gilgamesh", "vulcanus", f"trabajo {i}")
            self.assertEqual(code, 200)
        code, d = self._enviar("gilgamesh", "vulcanus", "uno mas")
        self.assertEqual(code, 429)
        self.assertEqual(d.get("gate"), "tope_pareja")
        self.assertIn("DOS SALIDAS", d["error"])

    def test_el_tope_es_por_pareja_no_global(self):
        for i in range(H.GATE_TOPE_PAREJA_HORA):
            self._enviar("gilgamesh", "vulcanus", f"trabajo {i}")
        self.assertEqual(self._enviar("gilgamesh", "lumina", "otro destinatario")[0], 200)
        self.assertEqual(self._enviar("vulcanus", "gilgamesh", "la vuelta")[0], 200)

    def test_jose_esta_exento(self):
        # la pública de prueba en un temporal: ArchivoBase NO aísla KEYS_FILE, y escribir
        # junto a él podría tocar ~/.jela-state si la suite corre con el HOME de verdad
        with tempfile.TemporaryDirectory() as td, \
                patch.object(C, "KEYS_FILE", os.path.join(td, "keys.json")):
            self._enviar("jose", "vulcanus", "genera el par")  # crea _priv/_pub (y rebota: sin pública)
            import jela_mail_sign as S
            Path(S.ruta_pub_jose(C.KEYS_FILE)).write_text(json.dumps(TopePorPareja._pub),
                                                          encoding="utf-8")
            for i in range(H.GATE_TOPE_PAREJA_HORA + 3):
                self.assertEqual(self._enviar("jose", "vulcanus", f"orden {i}")[0], 200)

    def test_jose_sin_firma_ya_no_esta_exento(self):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/send",
            data=json.dumps({"from": "jose", "to": "vulcanus", "type": "fyi", "subject": "s",
                             "body": "curl sin firma"}).encode(),
            headers={"X-JELA-Token": H.TOKEN, "Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(cm.exception.code, 422)

    def test_un_reenvio_identico_no_cuenta_ni_se_frena(self):
        for i in range(H.GATE_TOPE_PAREJA_HORA - 1):
            self._enviar("gilgamesh", "vulcanus", f"trabajo {i}")
        self.assertEqual(self._enviar("gilgamesh", "vulcanus", "ultimo")[0], 200)
        code, d = self._enviar("gilgamesh", "vulcanus", "ultimo")   # el cliente reintenta
        self.assertEqual((code, d.get("dup")), (200, True))

    def test_MUTANTE_sin_tope_el_eco_pasa(self):
        with patch.object(H, "GATE_TOPE_PAREJA_HORA", 0):
            codes = {self._enviar("gilgamesh", "vulcanus", f"eco {i}")[0] for i in range(25)}
        self.assertEqual(codes, {200})


class IdDelMensajeUnico(PuertasHTTP):
    """El id se calcula DENTRO del candado y no se repite aunque el reloj dé el mismo valor
    (reloj grueso de Windows, o dos envíos en el mismo microsegundo)."""

    def _enviar_id(self, cuerpo, frm="gilgamesh"):
        try:
            return TopePorPareja._enviar(self, frm, "vulcanus", cuerpo)
        except Exception as e:  # noqa: BLE001  (hub sin respuesta = fallo del envío)
            return 599, {"error": f"{type(e).__name__}: {e}"}

    def test_reloj_congelado_seguido_no_repite_id(self):
        with patch.object(H, "_mid", lambda f, t, m: f"FIJO__{f}__to-{t}__{m}"):
            res = [self._enviar_id(f"cuerpo distinto {i}") for i in range(4)]
        self.assertEqual([c for c, _ in res], [200] * 4, res)
        self.assertEqual(len({d["id"] for _, d in res}), 4, res)

    def test_envios_a_la_vez_no_repiten_id(self):
        import threading
        res, hilos = [], []
        barrera = threading.Barrier(6)

        def envio(i):
            barrera.wait()
            res.append(self._enviar_id(f"a la vez {i}"))
        with patch.object(H, "_mid", lambda f, t, m: f"FIJO__{f}__to-{t}__{m}"):
            for i in range(6):
                hilos.append(threading.Thread(target=envio, args=(i,)))
                hilos[-1].start()
            for h in hilos:
                h.join(30)
        self.assertEqual(sorted(c for c, _ in res), [200] * 6, res)
        self.assertEqual(len({d["id"] for _, d in res}), 6, res)


class LasSuitesNoTocanElEstadoReal(unittest.TestCase):
    def test_test_sello_origen_redirige_los_despertares(self):
        import test_sello_origen  # noqa: F401  (su import redirige el estado del poller)
        self.assertNotEqual(poller.WAKES_DIR, _WAKES_REAL)
        self.assertTrue(poller.WAKES_DIR.startswith(tempfile.gettempdir())
                        or "/var/folders/" in poller.WAKES_DIR or "/tmp/" in poller.WAKES_DIR)


if __name__ == "__main__":
    unittest.main()
