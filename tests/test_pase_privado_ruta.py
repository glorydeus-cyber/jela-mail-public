#!/usr/bin/env python3
"""El verificador de órdenes encuentra `pase_privado` por la ruta del CORPUS (relativa a su
propio fichero), no solo por $HOME; y si falta o no importa, rechaza (falla cerrado) DICIENDO qué
falta. Aislamiento: un Corpus de mentira en un temporal con una copia de jela_orden.py, HOME y
JELA_ORDEN_RAIZ falsos, sin el módulo real en ninguna ruta de $HOME."""
import importlib.util
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ORIGINAL = Path(__file__).resolve().parents[1] / "hub" / "jela_orden.py"


def _res_tupla(r):
    """Normaliza: antes devolvía bool, ahora (bool, motivo)."""
    return r if isinstance(r, tuple) else (r, None)


class PasePrivadoRutaTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.mkdtemp(prefix="pase-ruta-")
        self.corpus = os.path.join(self.td, "Corpus")
        hub = os.path.join(self.corpus, "nerves", "jela-mail", "hub")
        os.makedirs(hub)
        shutil.copy(ORIGINAL, hub)
        self.hooks = os.path.join(self.corpus, "heart", "jela-heart", "hooks")
        self.home = os.path.join(self.td, "home")
        prof = os.path.join(self.home, ".hermes", "profiles", "leo")
        os.makedirs(prof)
        open(os.path.join(prof, "state.db"), "w").close()
        self._p = [patch.dict(os.environ, {"HOME": self.home, "JELA_ORDEN_RAIZ": self.home}),
                   patch.dict(sys.modules), patch.object(sys, "path", list(sys.path))]
        for p in self._p:
            p.start()
        sys.modules.pop("pase_privado", None)
        spec = importlib.util.spec_from_file_location(
            "jela_orden_copia", os.path.join(hub, "jela_orden.py"))
        self.O = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.O)

    def tearDown(self):
        for p in reversed(self._p):
            p.stop()
        shutil.rmtree(self.td, ignore_errors=True)

    def _modulo(self, cuerpo):
        os.makedirs(self.hooks, exist_ok=True)
        with open(os.path.join(self.hooks, "pase_privado.py"), "w", encoding="utf-8") as fh:
            fh.write(cuerpo)

    def test_lo_encuentra_por_la_ruta_del_corpus_sin_home(self):
        self._modulo("def fuera_de(perfil):\n    return {'S1'}\n")
        self.assertEqual(_res_tupla(self.O._sesion_sensible("S1")), (True, None))
        # la sesión que NO es sensible pasa: antes se rechazaba toda orden session:
        self.assertEqual(_res_tupla(self.O._sesion_sensible("S2")), (False, None))

    def test_sin_modulo_falla_cerrado_con_mensaje_que_dice_que_falta(self):
        sens, motivo = _res_tupla(self.O._sesion_sensible("S2"))
        self.assertTrue(sens)
        self.assertIn("no se encontró pase_privado.py", motivo or "")
        self.assertIn(os.path.join("heart", "jela-heart", "hooks"), motivo)

    def test_modulo_que_no_importa_falla_cerrado_con_causa(self):
        self._modulo("import modulo_que_no_existe_xyz\n")
        sens, motivo = _res_tupla(self.O._sesion_sensible("S2"))
        self.assertTrue(sens)
        self.assertIn("no se pudo importar", motivo or "")
        self.assertIn("modulo_que_no_existe_xyz", motivo)

    def test_el_motivo_llega_al_resultado_de_la_orden(self):
        r = self.O._sesion_hermes("20260924_010101_aaaa01", 24, 0)
        self.assertIsNotNone(r)
        self.assertFalse(r["valida"])
        self.assertIn("no se encontró pase_privado.py", r["detalle"])


if __name__ == "__main__":
    unittest.main()
