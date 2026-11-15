"""El poller y el freno de agentes (ronda 2, 2026-09-24).

Lo que se midió antes de escribirlo (verificador r1 del freno, y ~/.hermes/state.db):
  1. FRENOS MUDOS Y SIN DUEÑO. El poller despierta con `hermes -z`, que etiqueta la sesión
     `oneshot` —la misma etiqueta que el `hermes -z` que Jose escribe en su Terminal— y cuyo
     frenado nadie podía soltar: cada despertar era una sesión nueva con presupuesto nuevo.
     De 38 sesiones oneshot en la state.db del default, 25 son despertares de este poller.
  2. DESPERTAR A UN FRENADO. Un agente frenado se volvía a despertar en cada pasada: la sesión
     nacía frenada (0 pedidos al modelo), pero pagaba el arranque y un intento del tope por
     correo, y tras dos intentos el correo ya no despertaba ni después de la orden de Jose.

Cada clase trae su control de falsabilidad: se apaga el arreglo y la aserción cae.
El estado del freno se lee con el `estado.py` REAL del plugin (JELA_FRENO_ESTADO_PY; por
defecto el del Corpus) en una carpeta temporal (JELA_FRENO_ESTADO_DIR).
"""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hub"))
sys.path.insert(0, str(ROOT / "tests"))

import jela_mail_poller as poller  # noqa: E402

TEXTO = {"id": "20260924-050000-000001__lumina__to-aurelius__fyi", "from_agent": "lumina",
         "to_agent": "aurelius", "urgency": "text", "subject": "hola", "body": "x"}


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self._orig = (poller.WAKES_DIR, poller.STATE, poller.LATIDO_DIR, poller.COOLDOWN)
        poller.WAKES_DIR = str(base / "wakes")
        poller.STATE = str(base / "poller-state.json")
        poller.LATIDO_DIR = str(base / "latidos")
        poller.COOLDOWN = 0
        self.freno_dir = base / "freno"
        self._env = patch.dict(os.environ, {"JELA_FRENO_ESTADO_DIR": str(self.freno_dir)})
        self._env.start()
        poller._FRENO.update({"mod": None, "probado": False})
        self.despertares = []
        self._p = [
            patch.object(poller, "POLL_AGENTS", ["aurelius"]),
            patch.object(poller, "_despertar_suelto",
                         side_effect=lambda cmd, agent, env: self.despertares.append((agent, env))),
            patch.object(poller, "_wake_cmd", return_value=["noop", "prompt"]),
        ]
        for p in self._p:
            p.start()

    def tearDown(self):
        for p in self._p:
            p.stop()
        self._env.stop()
        poller.WAKES_DIR, poller.STATE, poller.LATIDO_DIR, poller.COOLDOWN = self._orig
        poller._FRENO.update({"mod": None, "probado": False})
        self._tmp.cleanup()

    def pasada(self):
        with patch.object(poller.MC, "inbox", return_value={"messages": [dict(TEXTO)]}):
            return poller.poll_once(dry=False, verbose=False)

    def estado_freno(self):
        mod = poller._freno_mod()
        if mod is None:
            self.skipTest(f"no está el estado.py del freno en {poller.FRENO_ESTADO_PY}")
        return mod

    def frenar(self, agente="aurelius"):
        est = self.estado_freno()
        clave = f"despertar:{agente}"
        s = est.cargar_sesion(clave)
        s["frenada"] = {"ts": time.time(), "fuente": "jela-mail", "tokens": 16_000_000, "pedidos": 40}
        est.guardar_sesion(clave, s)
        return est, clave


class FuenteDelDespertar(Base):
    def test_el_despertar_lleva_fuente_jela_mail_y_la_clave_del_agente(self):
        self.pasada()
        self.assertEqual(len(self.despertares), 1)
        agente, env = self.despertares[0]
        self.assertEqual(env.get("HERMES_SESSION_SOURCE"), "jela-mail")
        self.assertEqual(env.get("HERMES_SESSION_SOURCE_EXPLICIT"), "1")
        self.assertEqual(env.get("JELA_MAIL_DESPERTAR"), "aurelius")
        self.assertEqual(env.get("JELA_WAKE_FORCE"), "1")   # lo de siempre sigue

    def test_MUTANTE_sin_la_fuente_vuelve_oneshot(self):
        with patch.object(poller, "_wake_env", side_effect=lambda agent, base=None: dict(base or {})):
            self.pasada()
        _agente, env = self.despertares[0]
        self.assertNotEqual(env.get("HERMES_SESSION_SOURCE"), "jela-mail")


class NoDespertarAUnFrenado(Base):
    def test_agente_frenado_no_se_despierta_ni_gasta_intento(self):
        self.frenar()
        self.pasada()
        self.pasada()
        self.assertEqual(self.despertares, [])
        intentos = json.loads(Path(poller.STATE).read_text()).get("wake_intentos", {})
        self.assertEqual(intentos.get(TEXTO["id"], 0), 0)

    def test_tras_la_orden_de_jose_se_despierta(self):
        est, clave = self.frenar()
        self.pasada()
        self.assertEqual(self.despertares, [])
        est.autorizar(clave, "jose-telegram:111", 1)
        self.pasada()
        self.assertEqual([a for a, _ in self.despertares], ["aurelius"])

    def test_con_el_freno_apagado_se_despierta(self):
        est, _clave = self.frenar()
        est.poner_interruptor(False, "jose-terminal")
        self.pasada()
        self.assertEqual(len(self.despertares), 1)

    def test_otro_agente_frenado_no_toca_a_este(self):
        self.frenar("lumina")
        self.pasada()
        self.assertEqual(len(self.despertares), 1)

    def test_MUTANTE_sin_consultar_el_freno_despierta_al_frenado(self):
        self.frenar()
        with patch.object(poller, "_frenado", return_value=False):
            self.pasada()
        self.assertEqual(len(self.despertares), 1)

    def test_sin_el_modulo_del_freno_despierta_como_siempre(self):
        with patch.object(poller, "FRENO_ESTADO_PY", str(Path(self._tmp.name) / "no-existe.py")):
            poller._FRENO.update({"mod": None, "probado": False})
            self.pasada()
        self.assertEqual(len(self.despertares), 1)


class ElPromptDelDespertarDiceLaVerdad(unittest.TestCase):
    """El prompt de cada despertar pedía cerrar todo con `read --id` «o la cola te lo
    re-entrega y avisa de atasco». Desde 2.6.1 /check marca 'done' y nada se re-entrega;
    pasada la gracia el mensaje está en el archivo y ese `read` da 404."""

    def test_no_amenaza_con_una_reentrega_que_ya_no_existe(self):
        prompt = poller._wake_cmd("vulcanus", 1, ["m-1"])[-1]
        self.assertIn("check", prompt)
        self.assertNotIn("re-entrega", prompt)
        self.assertNotIn("atasco", prompt)
        self.assertNotIn("CIERRA CADA mensaje", prompt)


if __name__ == "__main__":
    unittest.main()
