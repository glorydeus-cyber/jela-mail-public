"""El CLI expone el MODO DE ENVÍO también al contestar.

Por qué existe (2026-08-27): `reply` aceptaba `urgency` en la función Python pero
NO lo exponía en el parser, así que salía siempre `text` — y una carta diferida era
imposible por esa vía. Jose pidió carta a gilgamesh y el reply lo despertó igual.
Doctrina `jela:ley-sin-codigo-no-es-ley`: el flag no basta escrito, hace falta la
prueba que se pone roja si alguien lo quita.
"""
import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "hub"))
import jela_mail_client as cli  # noqa: E402

ORIGINAL = {"id": "m-1", "from_agent": "gilgamesh", "to_agent": "claude-code", "refs": []}


def _correr(argv):
    """Corre el CLI capturando el urgency que llegó a send()."""
    visto = {}

    def _send(frm, to, mtype="fyi", subject="", body="", refs=None,
              attachments=None, urgency="text", context="", continuar=""):
        visto.update(frm=frm, to=to, urgency=urgency)
        return {"id": "m-2", "urgency": urgency}

    with patch.object(cli, "peek", lambda mid: dict(ORIGINAL)), \
         patch.object(cli, "send", _send), \
         patch.object(cli, "read", lambda mid: {"status": "done"}), \
         patch.object(sys, "argv", ["jela_mail_client.py"] + argv):
        with redirect_stdout(io.StringIO()) as out:
            cli.main()
    return visto, json.loads(out.getvalue())


class ReplyExponeElModo(unittest.TestCase):
    BASE = ["reply", "--id", "m-1", "--from", "claude-code", "--body", "x"]

    def test_carta_llega_a_send(self):
        """El caso que faltaba: contestar SIN despertar al destinatario."""
        visto, _ = _correr(self.BASE + ["--urgency", "carta"])
        self.assertEqual(visto["urgency"], "carta")

    def test_text_llega_a_send(self):
        visto, _ = _correr(self.BASE + ["--urgency", "text"])
        self.assertEqual(visto["urgency"], "text")

    def test_default_sigue_siendo_text(self):
        """Una respuesta suele esperarse: el default no cambia, solo deja de ser único."""
        visto, _ = _correr(self.BASE)
        self.assertEqual(visto["urgency"], "text")

    def test_el_destino_se_hereda_del_original_no_del_modelo(self):
        visto, _ = _correr(self.BASE + ["--urgency", "carta"])
        self.assertEqual(visto["to"], "gilgamesh")


class ElGateQueSePublicaEsElDelHub(unittest.TestCase):
    """La ayuda de --continuar decía «obligatorio a partir del salto 3» y el hub exige el
    motivo desde el salto GATE_SALTOS_LIBRES+1 (6): un agente que leía la ayuda firmaba
    motivos donde no hacían falta o, al revés, creía haber pasado el gate. El número se
    lee del hub, no se escribe dos veces."""

    def test_la_ayuda_de_send_y_reply_dice_el_salto_del_hub(self):
        import subprocess
        sys.path.insert(0, str(ROOT / "hub"))
        import jela_mail_hub as H
        salto = f"salto {H.GATE_SALTOS_LIBRES + 1} "
        for sub in ("send", "reply"):
            with self.subTest(sub=sub):
                r = subprocess.run([sys.executable, str(ROOT / "hub" / "jela_mail_client.py"),
                                    sub, "--help"], capture_output=True, text=True, timeout=60)
                ayuda = " ".join(r.stdout.split())
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn(salto, ayuda)
                self.assertNotIn("salto 3 ", ayuda)


if __name__ == "__main__":
    unittest.main()
