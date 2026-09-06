#!/usr/bin/env python3
"""Ley jela:reply-no-engendra-fantasma (Jose 2026-09-05) — el sello de origen.

Hecho medido que motiva la suite: Aurelius envio a Vulcanus desde su sesion DESKTOP
viva (20260905_215540_fd5154); el reply llego sin ruta y se proceso en una sesion nueva
(20260905_222443_20af87b6) que RETIRO el pedido por su cuenta. La ruta firmada
(jela-route) no cubre desktop/CLI/TUI: no exportan HERMES_SESSION_CHAT_ID.

Cada caso muere si se quita la pieza que prueba (falsable): sin sello no hay refs;
sin detector no hay sesion viva; sin la rama del poller el wake CLI vuelve a llamarse.
"""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hub"))
import jela_mail_client as client  # noqa: E402
import jela_mail_poller as poller  # noqa: E402

HERMES_PY = Path.home() / ".hermes" / "hermes-agent" / "venv" / "bin" / "python"
HERMES_SRC = Path.home() / ".hermes" / "hermes-agent"


def _state_db(base, agent, sessions):
    """Crea el state.db minimo del perfil del agente bajo `base` (~/.hermes de mentira)."""
    with patch.dict(os.environ, {"JELA_MAIL_HERMES_BASE": base}):
        path = client.profile_state_db(agent)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, source TEXT NOT NULL, "
                "started_at REAL NOT NULL, ended_at REAL, last_activity_at REAL)")
    con.executemany("INSERT INTO sessions VALUES (?,?,?,?,?)", sessions)
    con.commit()
    con.close()
    return path


class SelloOrigenClienteTests(unittest.TestCase):
    def test_sesion_viva_es_interactiva_reciente_y_sin_ended_at(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as td:
            _state_db(td, "aurelius", [
                ("s-desktop-viva", "desktop", now - 1800, None, now - 120),
                ("s-desktop-cerrada", "desktop", now - 1700, now - 60, now - 100),   # ended_at
                ("s-cli-vieja", "cli", now - 86400 * 30, None, None),                # sin actividad
                ("s-telegram", "telegram", now - 100, None, now - 10),               # no interactiva
                ("s-jela-mail", "jela-mail", now - 50, None, now - 5),               # la pareja: no
            ])
            with patch.dict(os.environ, {"JELA_MAIL_HERMES_BASE": td}):
                live = client.live_interactive_session("aurelius", now=now)
                self.assertEqual(live["session_id"], "s-desktop-viva")
                self.assertEqual(live["source"], "desktop")
                self.assertIsNone(client.session_is_live("aurelius", "s-desktop-cerrada", now=now))
                self.assertIsNone(client.session_is_live("aurelius", "s-cli-vieja", now=now))
                self.assertIsNone(client.session_is_live("aurelius", "s-telegram", now=now))
                self.assertIsNone(client.session_is_live("aurelius", "s-jela-mail", now=now))
                # la ventana manda: la misma sesion, 46 min despues, ya no esta viva
                self.assertIsNone(client.session_is_live(
                    "aurelius", "s-desktop-viva", now=now + client.ORIGIN_LIVE_WINDOW + 1))

    def test_sin_state_db_o_sin_perfil_no_hay_sesion(self):
        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {"JELA_MAIL_HERMES_BASE": td}):
            self.assertIsNone(client.live_interactive_session("aurelius"))
            self.assertIsNone(client.live_interactive_session("claude-code"))
            self.assertEqual(client.profile_state_db("jose"), "")

    def test_vulcanus_vive_en_default_como_jela_wake(self):
        with patch.dict(os.environ, {"JELA_MAIL_HERMES_BASE": "/base"}):
            self.assertEqual(client.profile_state_db("vulcanus"), "/base/state.db")
            self.assertEqual(client.profile_state_db("leo"), "/base/profiles/leo/state.db")

    def test_send_sella_el_envio_cuando_hay_sesion_viva(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as td:
            _state_db(td, "aurelius", [("20260905_215540_fd5154", "desktop", now - 600, None, now - 30)])
            keys = str(Path(td) / "keys.json")
            with patch.dict(os.environ, {"JELA_MAIL_HERMES_BASE": td}), \
                 patch.object(client.C, "KEYS_FILE", keys), \
                 patch.object(client, "_req", return_value={"id": "m1"}) as req:
                result = client.send("aurelius", "vulcanus", "actionable", "Bloquear", "cuerpo",
                                     refs=["jela-origin:v1:aurelius:sesion-muerta:cli", "otra-ref"])
            payload = req.call_args.args[2]
            self.assertIn("jela-origin:v1:aurelius:20260905_215540_fd5154:desktop", payload["refs"])
            self.assertNotIn("jela-origin:v1:aurelius:sesion-muerta:cli", payload["refs"],
                             "un sello viejo del mismo remitente se reemplaza")
            self.assertIn("otra-ref", payload["refs"])
            self.assertEqual(result["roundtrip"], "sesion-viva")
            self.assertEqual(result["origin_session"]["session_id"], "20260905_215540_fd5154")

    def test_send_sin_sesion_viva_no_sella_y_lo_dice(self):
        with tempfile.TemporaryDirectory() as td:
            keys = str(Path(td) / "keys.json")
            with patch.dict(os.environ, {"JELA_MAIL_HERMES_BASE": td}), \
                 patch.object(client.C, "KEYS_FILE", keys), \
                 patch.object(client, "_req", return_value={"id": "m1"}) as req:
                result = client.send("aurelius", "vulcanus", "fyi", "x", "y")
            self.assertFalse(any(r.startswith(client.ORIGIN_PREFIX) for r in req.call_args.args[2]["refs"]))
            self.assertIs(result["roundtrip"], False)

    def test_reply_hereda_el_sello_del_que_pregunto(self):
        original = {"id": "m1", "from_agent": "aurelius", "to_agent": "vulcanus",
                    "refs": ["jela-origin:v1:aurelius:20260905_215540_fd5154:desktop"]}
        with patch.object(client, "peek", return_value=original), \
             patch.object(client, "read", return_value={"status": "done"}), \
             patch.object(client, "send", return_value={"id": "m2"}) as send:
            client.reply("m1", "vulcanus", "fyi", "RE", "necesito orden_ref")
        refs = send.call_args.args[5]
        self.assertIn("jela-origin:v1:aurelius:20260905_215540_fd5154:desktop", refs)
        self.assertIn("jela-in-reply-to:m1", refs)

    def test_parse_origin_ref_solo_reconoce_el_sello_del_agente(self):
        ref = "jela-origin:v1:aurelius:20260905_215540_fd5154:desktop"
        self.assertEqual(client.parse_origin_ref(ref, "aurelius")["session_id"], "20260905_215540_fd5154")
        self.assertIsNone(client.parse_origin_ref(ref, "vulcanus"))
        self.assertIsNone(client.parse_origin_ref("jela-route:v1:x.y", "aurelius"))
        self.assertIsNone(client.parse_origin_ref("jela-origin:v1:aurelius::desktop", "aurelius"))

    def test_route_from_env_explica_que_desktop_no_tiene_ruta(self):
        with self.assertRaises(RuntimeError) as cm:
            client.route_from_env("aurelius", {"HERMES_SESSION_ID": "20260905_215540_fd5154",
                                               "HERMES_SESSION_PLATFORM": "desktop"})
        self.assertIn("desktop", str(cm.exception))
        self.assertIn("jela-origin", str(cm.exception))


class SelloOrigenPollerTests(unittest.TestCase):
    REPLY = {"id": "m-reply", "sig_status": "ok", "from_agent": "vulcanus", "urgency": "text",
             "subject": "RE: Bloquear", "body": "necesito orden_ref",
             "refs": ["jela-origin:v1:aurelius:20260905_215540_fd5154:desktop", "jela-in-reply-to:m1"]}

    def _poll(self, message, live):
        with patch.object(poller.MC, "inbox", return_value={"messages": [message]}), \
             patch.object(poller.MC, "session_is_live", return_value=live), \
             patch.object(poller.MC, "read") as read, \
             patch.object(poller, "POLL_AGENTS", ["aurelius"]), \
             patch.object(poller, "_load_state", return_value={}), \
             patch.object(poller, "_save_state"), \
             patch.object(poller, "_run_origin_deliver",
                          return_value={"success": True, "session_id": "20260905_215540_fd5154"}) as deliver, \
             patch.object(poller, "_wake_cmd", return_value=["noop", "prompt"]) as wake, \
             patch.object(poller, "_wake_origin_agent") as wake_origin, \
             patch.object(poller, "subprocess") as sub:
            fired = poller.poll_once(dry=False, verbose=False)
        return fired, deliver, wake, wake_origin, read, sub

    def test_reply_con_sello_de_sesion_viva_se_refleja_y_no_despierta_a_nadie(self):
        live = {"session_id": "20260905_215540_fd5154", "source": "desktop", "last_activity": 1.0}
        fired, deliver, wake, wake_origin, read, sub = self._poll(self.REPLY, live)
        self.assertEqual(fired, 1)
        deliver.assert_called_once()
        payload = deliver.call_args.args[0]
        self.assertEqual((payload["agent"], payload["session_id"], payload["message_id"]),
                         ("aurelius", "20260905_215540_fd5154", "m-reply"))
        read.assert_called_once_with("m-reply")          # ACK: ya esta en la sesion viva
        wake.assert_not_called()                          # el fantasma del 2026-09-05
        wake_origin.assert_not_called()
        sub.run.assert_not_called()

    def test_reply_con_sello_de_sesion_muerta_cae_al_camino_clasico(self):
        fired, deliver, wake, wake_origin, read, sub = self._poll(self.REPLY, None)
        deliver.assert_not_called()
        read.assert_not_called()
        wake.assert_called_once()                         # nadie vivo: se despierta como siempre

    def test_un_pedido_con_sello_pero_sin_in_reply_to_no_es_reply(self):
        pedido = dict(self.REPLY, id="m1", refs=["jela-origin:v1:aurelius:20260905_215540_fd5154:desktop"])
        live = {"session_id": "20260905_215540_fd5154", "source": "desktop", "last_activity": 1.0}
        fired, deliver, wake, wake_origin, read, sub = self._poll(pedido, live)
        deliver.assert_not_called()
        wake.assert_called_once()

    def test_sello_de_otro_agente_no_me_aplica(self):
        ajeno = dict(self.REPLY, refs=["jela-origin:v1:leo:s-leo:desktop", "jela-in-reply-to:m1"])
        live = {"session_id": "s-leo", "source": "desktop", "last_activity": 1.0}
        fired, deliver, wake, wake_origin, read, sub = self._poll(ajeno, live)
        deliver.assert_not_called()
        wake.assert_called_once()

    def test_si_el_espejo_falla_queda_unread_y_tampoco_se_despierta_cli(self):
        live = {"session_id": "20260905_215540_fd5154", "source": "desktop", "last_activity": 1.0}
        with patch.object(poller.MC, "inbox", return_value={"messages": [self.REPLY]}), \
             patch.object(poller.MC, "session_is_live", return_value=live), \
             patch.object(poller.MC, "read") as read, \
             patch.object(poller, "POLL_AGENTS", ["aurelius"]), \
             patch.object(poller, "_load_state", return_value={}), \
             patch.object(poller, "_save_state") as save, \
             patch.object(poller, "_run_origin_deliver", return_value={"success": False, "error": "lease"}), \
             patch.object(poller, "_wake_cmd") as wake:
            fired = poller.poll_once(dry=False, verbose=False)
        self.assertEqual(fired, 0)
        read.assert_not_called()                          # sin ACK: sigue unread para la sesion viva
        wake.assert_not_called()
        self.assertIn("m-reply", save.call_args.args[0].get("origin_fail", {}), "queda anotado el reintento")

    def test_firma_mala_no_entra_por_el_sello(self):
        malo = dict(self.REPLY, sig_status="BAD")
        live = {"session_id": "20260905_215540_fd5154", "source": "desktop", "last_activity": 1.0}
        fired, deliver, wake, wake_origin, read, sub = self._poll(malo, live)
        deliver.assert_not_called()
        read.assert_not_called()


@unittest.skipUnless(HERMES_PY.exists() and (HERMES_SRC / "hermes_state.py").exists(),
                     "sin venv de Hermes: el espejo E2E no se puede probar aqui")
class OriginDeliverE2ETests(unittest.TestCase):
    """bin/jela-mail-origin-deliver contra un HERMES_HOME temporal creado por el propio
    SessionDB de Hermes (esquema real, no inventado). Falsable: si el script deja de
    escribir, la tabla messages queda vacia."""

    def test_refleja_el_reply_como_dato_externo_en_la_sesion_viva(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td) / "hermes"
            home = base / "profiles" / "aurelius"
            home.mkdir(parents=True)
            env = dict(os.environ, HERMES_HOME=str(home), JELA_MAIL_HERMES_BASE=str(base))
            boot = subprocess.run(
                [str(HERMES_PY), "-c",
                 "import sys; sys.path.insert(0, %r); from hermes_state import SessionDB; "
                 "db = SessionDB(); db.create_session('20260905_215540_fd5154', 'desktop'); db.close()"
                 % str(HERMES_SRC)],
                env=env, capture_output=True, text=True, timeout=120)
            self.assertEqual(boot.returncode, 0, boot.stderr[-800:])
            db_path = home / "state.db"
            con = sqlite3.connect(str(db_path))
            con.execute("UPDATE sessions SET ended_at=NULL, last_activity_at=? WHERE id='20260905_215540_fd5154'",
                        (time.time(),))
            con.commit(); con.close()
            req = {"agent": "aurelius", "session_id": "20260905_215540_fd5154", "from_agent": "vulcanus",
                   "subject": "RE: Bloquear", "body": "necesito orden_ref", "message_id": "m-reply"}
            proc = subprocess.run([str(HERMES_PY), str(ROOT / "bin" / "jela-mail-origin-deliver")],
                                  input=json.dumps(req), env=env, capture_output=True, text=True, timeout=120)
            out = json.loads(proc.stdout.strip().splitlines()[-1])
            self.assertTrue(out.get("success"), f"{out} / {proc.stderr[-800:]}")
            con = sqlite3.connect(str(db_path))
            rows = con.execute("SELECT role, content FROM messages WHERE session_id='20260905_215540_fd5154'").fetchall()
            con.close()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0][0], "user")
            self.assertIn("JELA-Mail reply from vulcanus", rows[0][1])
            self.assertIn("no es Jose", rows[0][1])
            self.assertIn("necesito orden_ref", rows[0][1])

    def test_sesion_muerta_rechaza_sin_escribir(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td) / "hermes"
            (base / "profiles" / "aurelius").mkdir(parents=True)
            _state_db(str(base), "aurelius", [("s-cerrada", "desktop", time.time() - 100, time.time() - 5, None)])
            env = dict(os.environ, JELA_MAIL_HERMES_BASE=str(base))
            proc = subprocess.run([str(HERMES_PY), str(ROOT / "bin" / "jela-mail-origin-deliver")],
                                  input=json.dumps({"agent": "aurelius", "session_id": "s-cerrada"}),
                                  env=env, capture_output=True, text=True, timeout=60)
            out = json.loads(proc.stdout.strip().splitlines()[-1])
            self.assertFalse(out.get("success"))
            self.assertEqual(proc.returncode, 4)


if __name__ == "__main__":
    unittest.main()
