import asyncio
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    import jela_mail_mcp as mail  # noqa: E402
except ModuleNotFoundError as e:  # pragma: no cover
    # Un ModuleNotFoundError pelado aquí sale como UN error de carga y esconde las
    # CINCO aserciones de contrato que hay debajo. Así estuvo esta suite en rojo
    # desde el 2026-08-26 sin que nadie lo notara: parecía un fallito, eran cinco.
    raise SystemExit(
        f"\n[SUITE NO EJECUTADA] falta '{e.name}' en este intérprete.\n"
        "Esta suite necesita el MISMO venv que corre el MCP en producción:\n"
        "  ~/Developer/JELA-Corpus/brain/JELA-BRAIN/.venv/bin/python "
        "-m unittest discover -s tests\n"
        "Correrla con `python3` pelado NO la ejecuta: la salta fingiendo un error menor.\n")

# El roster NO se escribe aquí: se LEE de la fuente. Un roster escrito dos veces
# envejece dos veces — así fue como `gilgamesh` entró al código el 2026-08-26 y esta
# suite se quedó en rojo sin que nadie lo viera (cabo jela-mail-suite-roja-en-head).
MAILBOXES = list(mail.Mailbox.__args__)
TYPES = ["review-request", "review-verdict", "consult", "handoff", "question",
         "actionable", "instructional", "fyi", "store", "aviso"]
# Buzones de máquinas AJENAS (2.15.0): se les escribe, pero nadie de esta casa firma como
# ellos — su llave vive solo en su máquina y en el hub (credencial por agente). Hoy ninguno
# en el MCP: `lumina-cc` salió el 2026-11-02 (Remoto entra solo por el overlay del hub).
AJENOS = ()


class MailEnumContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tools = {t.name: t.parameters for t in asyncio.run(mail.mcp.list_tools())}

    def test_roster_is_published_on_send_reply_and_mailbox_reads(self):
        checks = (("jela_mail_send", "to"), ("jela_mail_inbox", "agent"),
                  ("jela_mail_check", "agent"))
        for tool, field in checks:
            with self.subTest(tool=tool, field=field):
                self.assertEqual(self.tools[tool]["properties"][field]["enum"], MAILBOXES)

    def test_ningun_agente_firma_como_jose(self):
        """2.12.2: el remitente es el roster MENOS jose. El hub exime a jose del gate y
        del tope por pareja; firmar como el pasaba los dos frenos con sig_status=ok."""
        esperado = [m for m in MAILBOXES if m != "jose" and m not in AJENOS]
        for tool in ("jela_mail_send", "jela_mail_reply"):
            with self.subTest(tool=tool):
                enum = self.tools[tool]["properties"]["sender"]["enum"]
                self.assertNotIn("jose", enum)
                for ajeno in AJENOS:
                    self.assertNotIn(ajeno, enum, "la Mac no firma como una máquina ajena")
                self.assertEqual(enum, esperado)

    def test_message_type_and_inbox_status_are_published(self):
        for tool in ("jela_mail_send", "jela_mail_reply"):
            self.assertEqual(self.tools[tool]["properties"]["type"]["enum"], TYPES)
        self.assertEqual(self.tools["jela_mail_inbox"]["properties"]["status"]["enum"],
                         ["unread", "all"])


    def test_el_mcp_no_se_queda_atras_del_roster_del_hub(self):
        """El fallo de clase: un buzón entra al hub y nadie lo añade al MCP.

        Comparar el enum contra una lista escrita a mano no lo detecta (la lista a
        mano envejece igual). Se compara contra `hub/jela_mail_config.AGENTS`, que es
        lo que el hub acepta de verdad.
        """
        sys.path.insert(0, str(ROOT / "hub"))
        import jela_mail_config as C  # noqa: E402
        faltan = [a for a in C.AGENTS if a not in MAILBOXES]
        self.assertEqual(faltan, [],
                         f"buzones que el hub acepta y el MCP no declara: {faltan}")

    def test_el_gate_que_describen_send_y_reply_es_el_del_hub(self):
        """jela_mail_reply decía «a partir del salto 3» y el hub exige el motivo desde el
        salto GATE_SALTOS_LIBRES+1 (6). La descripción de la tool ES el contrato que lee
        el modelo: se compara con el número del hub, no con uno escrito a mano."""
        sys.path.insert(0, str(ROOT / "hub"))
        import jela_mail_hub as H  # noqa: E402
        tools = {t.name: t for t in asyncio.run(mail.mcp.list_tools())}
        salto = f"salto {H.GATE_SALTOS_LIBRES + 1} "
        for tool in ("jela_mail_send", "jela_mail_reply"):
            with self.subTest(tool=tool):
                desc = " ".join((tools[tool].description or "").split())
                self.assertIn(salto, desc)
                self.assertNotIn("salto 3 ", desc)

    def test_las_instrucciones_no_mandan_al_hub_viejo(self):
        """Las instrucciones del MCP llegan a TODOS los agentes en cada sesión. Decían
        «vía el hub 24/7 (glorydeus)»: el hub vive en la Mac Studio desde 2026-10-23 y la
        finca es solo puente. Un agente que diagnostica el correo iba a mirar la finca."""
        texto = mail.mcp.instructions or ""
        self.assertNotIn("(glorydeus)", texto)
        self.assertIn("Mac Studio", texto)


if __name__ == "__main__":
    unittest.main()
