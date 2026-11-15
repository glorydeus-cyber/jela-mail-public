"""Entradas raras al hub: responden con código y motivo, nunca cortan la conexión.

Por qué existe (revisión 2026-11-15): en 2.15.0 un /send con cuerpo `[]`, un /ack con
`ids: 5` o un adjunto que no era objeto lanzaban dentro del handler; el hilo moría, el
cliente veía `RemoteDisconnected` (sin código, sin motivo) y el log JSONL del hub no
decía nada.

Aislamiento: hub de verdad en 127.0.0.1:0 con bases en un temporal; nada toca
~/.jela-state ni el hub vivo.
"""
import http.client
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hub"))

import jela_mail_config as C  # noqa: E402
import jela_mail_hub as H  # noqa: E402


class HubLocal(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self._orig = (C.DB_PATH, C.ARCHIVO_DB, C.KEYS_FILE, getattr(H, "TOKEN", None))
        C.DB_PATH = str(base / "hub.db")
        C.ARCHIVO_DB = str(base / "archivo.db")
        C.KEYS_FILE = str(base / "keys.json")
        H.TOKEN = "tok"
        self.srv = H.ThreadingHTTPServer(("127.0.0.1", 0), H.Handler)
        self.srv.handle_error = lambda *a: None  # un hilo que muere no ensucia la salida
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        C.DB_PATH, C.ARCHIVO_DB, C.KEYS_FILE, H.TOKEN = self._orig
        self._tmp.cleanup()

    def pedir(self, metodo, ruta, cuerpo=None):
        """(código, json) — o ('CORTADA', motivo) si el hub cerró sin responder."""
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            c.request(metodo, ruta, body=cuerpo,
                      headers={"X-JELA-Token": "tok", "Content-Type": "application/json"})
            r = c.getresponse()
            return r.status, json.loads(r.read() or b"{}")
        except (http.client.RemoteDisconnected, ConnectionError) as e:
            return "CORTADA", str(e)
        finally:
            c.close()


class NadaCortaLaConexion(HubLocal):
    def test_send_con_cuerpo_que_no_es_objeto_es_400(self):
        for cuerpo in (b"[]", b"5", b'"hola"', b"{roto"):
            with self.subTest(cuerpo=cuerpo):
                code, d = self.pedir("POST", "/send", cuerpo)
                self.assertEqual(code, 400, d)
                self.assertIn("faltan from/to", d["error"])

    def test_ack_con_ids_que_no_son_lista_es_400(self):
        for ids in (5, "m-1", [1, 2]):
            with self.subTest(ids=ids):
                code, d = self.pedir("POST", "/ack", json.dumps({"ids": ids}).encode())
                self.assertEqual(code, 400, d)

    def test_adjunto_que_no_es_objeto_es_400(self):
        code, d = self.pedir("POST", "/send", json.dumps(
            {"from": "leo", "to": "vulcanus", "attachments": [1]}).encode())
        self.assertEqual(code, 400, d)

    def test_un_fallo_inesperado_sale_como_500_con_motivo_y_el_hub_sigue(self):
        # `from` numérico: nadie lo valida antes de `.lower()`. Lo que importa no es el
        # código exacto sino que el cliente reciba respuesta y el hub siga sirviendo.
        code, d = self.pedir("POST", "/send", json.dumps({"from": 7, "to": "leo"}).encode())
        self.assertEqual(code, 500, d)
        self.assertIn("AttributeError", d["error"])
        code, d = self.pedir("GET", "/health")
        self.assertEqual(code, 200)


if __name__ == "__main__":
    unittest.main()
