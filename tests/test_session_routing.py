#!/usr/bin/env python3
import atexit
import json
import os
import sqlite3
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hub"))
import jela_mail_client as client
import jela_mail_hub as hub
import jela_mail_poller as poller
import jela_mail_sign as sign

# La suite no escribe en ~/.jela-state (2026-09-22): el origin-wake dejaba cabeceras
# vacias de «despertar vulcanus» en la carpeta real de despertares.
_ESTADO_SUITE = tempfile.mkdtemp(prefix="jm-routing-suite-")
# y se va al acabar: sin esto cada corrida dejaba una carpeta en el TMPDIR (jela:basura)
atexit.register(shutil.rmtree, _ESTADO_SUITE, ignore_errors=True)
poller.WAKES_DIR = os.path.join(_ESTADO_SUITE, "wakes")
poller.STATE = os.path.join(_ESTADO_SUITE, "poller-state.json")
poller.LATIDO_DIR = os.path.join(_ESTADO_SUITE, "latidos")


class SessionRoutingTests(unittest.TestCase):
    def test_signed_route_roundtrip_and_tamper_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            keys = str(Path(td) / "keys.json")
            route = {"session_id": "sess-1", "profile": "default",
                     "platform": "telegram", "chat_id": "123"}
            token = sign.encode_route(keys, "vulcanus", route)
            checked = sign.verify_route(keys, token)
            self.assertTrue(checked["ok"])
            self.assertEqual(checked["route"]["session_id"], "sess-1")
            corrupted = token[:-1] + ("0" if token[-1] != "0" else "1")
            self.assertFalse(sign.verify_route(keys, corrupted)["ok"])

    def test_route_from_env_requires_live_gateway_context(self):
        env = {"HERMES_SESSION_ID": "s1", "HERMES_SESSION_PLATFORM": "telegram",
               "HERMES_SESSION_CHAT_ID": "123", "HERMES_SESSION_PROFILE": ""}
        with tempfile.TemporaryDirectory() as td, patch.object(client.C, "KEYS_FILE", str(Path(td) / "keys.json")):
            token = client.route_from_env("vulcanus", env)
            route = sign.verify_route(client.C.KEYS_FILE, token)["route"]
            self.assertEqual(route["profile"], "default")
        with self.assertRaises(RuntimeError):
            client.route_from_env("vulcanus", {})

    def test_reply_inherits_route_and_destination(self):
        original = {
            "id": "m1", "from_agent": "vulcanus", "to_agent": "claude-code",
            "refs": ["jela-route:v1:opaque.sig", "audit"],
        }
        with patch.object(client, "peek", return_value=original), \
             patch.object(client, "read", return_value={"status": "done"}) as read, \
             patch.object(client, "send", return_value={"id": "m2"}) as send:
            result = client.reply("m1", "claude-code", "review-verdict", "RE", "ok")
        self.assertEqual(result["id"], "m2")
        self.assertTrue(result["original_acked"])
        read.assert_called_once_with("m1")
        args = send.call_args.args
        self.assertEqual(args[0:2], ("claude-code", "vulcanus"))
        self.assertIn("jela-route:v1:opaque.sig", args[5])
        self.assertIn("jela-in-reply-to:m1", args[5])

    def test_reply_a_original_ya_archivado_dice_que_ya_estaba_cerrado(self):
        original = {"id": "m1", "from_agent": "vulcanus", "to_agent": "claude-code",
                    "refs": [], "desde": "archivo"}
        # el hub real contesta 404 a /read de un mensaje que ya salió del buzón
        with patch.object(client, "peek", return_value=original), \
             patch.object(client, "read", return_value={"error": "sin mensaje id=m1"}) as read, \
             patch.object(client, "send", return_value={"id": "m2"}):
            result = client.reply("m1", "claude-code", "fyi", "RE", "ok")
        self.assertTrue(result["original_acked"], result)
        self.assertIn("ya estaba archivado", result["original_nota"])
        read.assert_not_called()

    def test_reply_con_cierre_fallido_en_buzon_si_lo_dice(self):
        original = {"id": "m1", "from_agent": "vulcanus", "to_agent": "claude-code",
                    "refs": [], "desde": "buzon"}
        with patch.object(client, "peek", return_value=original), \
             patch.object(client, "read", return_value={"error": "hub caído"}), \
             patch.object(client, "send", return_value={"id": "m2"}):
            result = client.reply("m1", "claude-code", "fyi", "RE", "ok")
        self.assertFalse(result["original_acked"])
        self.assertIn("hub caído", result["original_nota"])

    def test_reply_rejects_wrong_sender(self):
        original = {"from_agent": "vulcanus", "to_agent": "claude-code", "refs": []}
        with patch.object(client, "peek", return_value=original), \
             patch.object(client, "read") as read, patch.object(client, "send") as send:
            result = client.reply("m1", "leo", body="no")
        self.assertIn("error", result)
        send.assert_not_called()
        read.assert_not_called()

    def test_reply_does_not_ack_if_send_fails(self):
        original = {"from_agent": "vulcanus", "to_agent": "claude-code", "refs": []}
        with patch.object(client, "peek", return_value=original), \
             patch.object(client, "read") as read, \
             patch.object(client, "send", return_value={"error": "network"}):
            result = client.reply("m1", "claude-code", body="no")
        self.assertEqual(result["error"], "network")
        read.assert_not_called()

    def test_hub_full_shape_contains_body_refs_without_consuming(self):
        # El esquema NO se escribe a mano: se pide al propio hub. El CREATE TABLE
        # duplicado se quedó sin `urgency` ni `context` cuando v2.6.0 las añadió, y
        # `_row_meta` reventaba con IndexError (cabo jela-mail-suite-roja-en-head).
        with tempfile.TemporaryDirectory() as td, \
             patch.object(hub.C, "DB_PATH", str(Path(td) / "hub.db")):
            with hub._db() as conn:
                conn.execute(
                    "INSERT INTO messages(id,from_agent,to_agent,mtype,subject,body,"
                    "refs,sig_status,created,status) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    ("m", "a", "b", "fyi", "s", "body", json.dumps(["r"]), "ok",
                     "now", "unread"))
                conn.commit()
                row = conn.execute("SELECT * FROM messages").fetchone()
                full = hub._row_full(row, [])
                self.assertEqual(full["body"], "body")
                self.assertEqual(full["refs"], ["r"])
                self.assertEqual(full["status"], "unread")
                # La razón por la que este test estaba en rojo: `_row_meta` exige
                # `urgency` y `context`, columnas de v2.6.0 que el CREATE TABLE a mano
                # no tenía. La columna trae DEFAULT 'text'.
                self.assertEqual(full["urgency"], "text")
                self.assertEqual(full["context"], "")
        # El fallback de `_row_meta` (NULL = carta) es para DBs migradas a mano: la
        # columna real es NOT NULL DEFAULT 'text', así que por SQL esa rama es
        # inalcanzable. Se ejercita donde vive, sobre la función.
        fila_vieja = {"id": "v", "from_agent": "a", "to_agent": "b", "mtype": "fyi",
                      "subject": "s", "created": "now", "status": "unread",
                      "sig_status": "ok", "urgency": None, "context": None,
                      "continuar": None}
        self.assertEqual(hub._row_meta(fila_vieja)["urgency"], "carta",
                         "una fila anterior a la columna urgency se lee como carta")
        self.assertEqual(hub._row_meta(fila_vieja)["context"], "")

    def test_hub_full_http_is_non_consuming(self):
        with tempfile.TemporaryDirectory() as td, \
             patch.object(hub.C, "DB_PATH", str(Path(td) / "hub.db")), \
             patch.object(hub.C, "KEYS_FILE", str(Path(td) / "keys.json")):
            hub.TOKEN = "test-token"
            with hub._db() as db:
                db.execute("INSERT INTO messages(id,from_agent,to_agent,mtype,subject,body,refs,sig_status,created,status) VALUES(?,?,?,?,?,?,?,?,?,?)",
                           ("m-http", "a", "b", "fyi", "s", "body", json.dumps(["r"]), "ok", "now", "unread"))
                db.commit()
            server = ThreadingHTTPServer(("127.0.0.1", 0), hub.Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{server.server_port}/health", timeout=5
                ) as response:
                    health = json.loads(response.read().decode("utf-8"))
                self.assertEqual(health["version"], hub.VERSION)
                req = urllib.request.Request(
                    f"http://127.0.0.1:{server.server_port}/inbox?agent=b&status=unread&full=1",
                    headers={"X-JELA-Token": "test-token"},
                )
                with urllib.request.urlopen(req, timeout=5) as response:
                    data = json.loads(response.read().decode("utf-8"))
                self.assertEqual(data["messages"][0]["body"], "body")
                self.assertEqual(data["messages"][0]["refs"], ["r"])
                req = urllib.request.Request(
                    f"http://127.0.0.1:{server.server_port}/message?id=m-http",
                    headers={"X-JELA-Token": "test-token"},
                )
                with urllib.request.urlopen(req, timeout=5) as response:
                    peek = json.loads(response.read().decode("utf-8"))
                self.assertEqual(peek["status"], "unread")
                self.assertEqual(peek["body"], "body")
                with hub._db() as db:
                    status = db.execute("SELECT status FROM messages WHERE id='m-http'").fetchone()[0]
                self.assertEqual(status, "unread")
            finally:
                server.shutdown()
                server.server_close()

    def test_hub_dedup_distinguishes_routes(self):
        with tempfile.TemporaryDirectory() as td, \
             patch.object(hub.C, "DB_PATH", str(Path(td) / "hub.db")), \
             patch.object(hub.C, "KEYS_FILE", str(Path(td) / "keys.json")):
            hub.TOKEN = "test-token"
            key = sign.ensure_key(hub.C.KEYS_FILE, "vulcanus")
            msg = {"from": "vulcanus", "to": "leo", "type": "question",
                   "subject": "same", "body": "same", "att_digest": ""}
            server = ThreadingHTTPServer(("127.0.0.1", 0), hub.Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                ids = []
                for route in ("route-A", "route-B"):
                    payload = dict(msg, refs=[route], sig=sign.sign(key, msg))
                    payload.pop("att_digest")
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{server.server_port}/send",
                        data=json.dumps(payload).encode("utf-8"), method="POST",
                        headers={"X-JELA-Token": "test-token", "Content-Type": "application/json"},
                    )
                    with urllib.request.urlopen(req, timeout=5) as response:
                        ids.append(json.loads(response.read().decode("utf-8"))["id"])
                self.assertNotEqual(ids[0], ids[1])
            finally:
                server.shutdown()
                server.server_close()

    def test_poller_routes_replies_but_not_requests(self):
        routed_reply = {"id": "reply", "sig_status": "ok", "from_agent": "claude-code",
                        "refs": ["jela-route:v1:x.y", "jela-in-reply-to:req"], "body": "ok"}
        with patch.object(poller.MC, "inbox", side_effect=[
                {"messages": [routed_reply]}, {"messages": []}, {"messages": []}, {"messages": []}
             ]), patch.object(poller, "POLL_AGENTS", ["vulcanus", "lumina", "aurelius", "leo"]), \
             patch.object(poller, "_wake_cmd") as wake:
            fired = poller.poll_once(dry=True, verbose=False)
        self.assertEqual(fired, 1)
        wake.assert_not_called()

        # `urgency="text"` es OBLIGATORIO desde la REGLA DURA (commit ccaea29): el
        # poller solo despierta con TEXTO. El fixture no lo traía y por eso este test
        # llevaba en rojo desde entonces.
        request = dict(routed_reply, id="req", refs=["jela-route:v1:x.y"],
                       urgency="text")
        with patch.object(poller.MC, "inbox", return_value={"messages": [request]}), \
             patch.object(poller, "POLL_AGENTS", ["vulcanus"]), \
             patch.object(poller, "_load_state", return_value={}), \
             patch.object(poller, "_save_state"), \
             patch.object(poller, "_wake_cmd", return_value=["noop", "prompt"]) as wake:
            poller.poll_once(dry=True, verbose=False)
        wake.assert_called_once()

    def test_una_carta_no_despierta_a_nadie(self):
        """La otra mitad de la REGLA DURA, que no tenía prueba.

        `text` despierta (arriba). `carta` NO: espera a la Fase 0 del agente. Sin esta
        prueba, romper el gate del poller dejaría la suite en verde.
        """
        carta = {"id": "carta-1", "sig_status": "ok", "from_agent": "claude-code",
                 "refs": ["jela-route:v1:x.y"], "body": "sin prisa", "urgency": "carta"}
        with patch.object(poller.MC, "inbox", return_value={"messages": [carta]}), \
             patch.object(poller, "POLL_AGENTS", ["vulcanus"]), \
             patch.object(poller, "_load_state", return_value={}), \
             patch.object(poller, "_save_state"), \
             patch.object(poller, "_wake_cmd", return_value=["noop", "prompt"]) as wake:
            poller.poll_once(dry=True, verbose=False)
        wake.assert_not_called()

    def test_deliver_wakes_origin_agent_on_success(self):
        """Fase C: un reply enrutado y entregado DESPIERTA al agente originario."""
        with tempfile.TemporaryDirectory() as td:
            keys = str(Path(td) / "keys.json")
            route = {"session_id": "sess-1", "profile": "default",
                     "platform": "telegram", "chat_id": "123"}
            token = sign.encode_route(keys, "vulcanus", route)
            reply = {"id": "m-reply", "sig_status": "ok", "from_agent": "leo",
                     "refs": [token, "jela-in-reply-to:m-req"],
                     "body": "respuesta de leo", "urgency": "text"}
            with patch.object(poller, "S") as fake_sign:
                fake_sign.verify_route.return_value = {"ok": True, "route": dict(route, origin_agent="vulcanus")}
                with patch.object(poller, "subprocess") as sub, \
                     patch.object(poller, "_load_state", return_value={}), \
                     patch.object(poller, "_save_state"), \
                     patch.object(poller, "CLIENT", "/hub/jela_mail_client.py"):
                    cmd = poller._wake_origin_agent(token, reply)
            self.assertIsNotNone(cmd)
            self.assertIn("leo", cmd[-1], "el prompt debe nombrar al agente que respondió")
            self.assertIn("m-reply", cmd[-1], "el prompt debe citar el id del reply")
            self.assertIn("peek", cmd[-1], "el prompt debe indicar cómo leer el reply")

    def test_deliver_does_not_wake_origin_on_bad_route(self):
        """Ruta corrupta/BAD → sin originario confiable → no despierta."""
        reply = {"id": "m-reply", "sig_status": "ok", "from_agent": "leo",
                 "refs": ["jela-route:v1:corrupted.sig", "jela-in-reply-to:m-req"],
                 "body": "x"}
        with tempfile.TemporaryDirectory() as td, \
             patch.object(poller.C, "KEYS_FILE", str(Path(td) / "keys.json")):
            result = poller._wake_origin_agent("jela-route:v1:corrupted.sig", reply)
        self.assertIsNone(result)

    def test_wake_origin_skips_non_hermes_agent(self):
        """jose/claude-code no tienen perfil Hermes → no despierta."""
        with tempfile.TemporaryDirectory() as td:
            keys = str(Path(td) / "keys.json")
            route = {"session_id": "s", "profile": "default",
                     "platform": "telegram", "chat_id": "123"}
            token = sign.encode_route(keys, "claude-code", route)
            reply = {"id": "m", "sig_status": "ok", "from_agent": "leo",
                     "refs": [token, "jela-in-reply-to:m"]}
            with patch.object(poller, "S") as fake_sign:
                fake_sign.verify_route.return_value = {"ok": True, "route": dict(route, origin_agent="claude-code")}
                result = poller._wake_origin_agent(token, reply)
            self.assertIsNone(result)

    def test_poll_once_e2e_delivers_and_wakes_origin(self):
        """E2E del round-trip completo: reply con ruta REAL firmada en el buzón de
        vulcanus → poller entrega (route-deliver) → DESPIERTA al originario.

        Usa la ruta firmada real (sign.encode_route + S.verify_route real, sin
        mockear la verificación) para probar la cadena de confianza completa.
        subprocess.run se mockea: el route-deliver devuelve éxito y el wake se
        captura sin lanzar un hermes real (evita auto-despertarse y gastar).
        """
        with tempfile.TemporaryDirectory() as td:
            keys = str(Path(td) / "keys.json")
            route = {"session_id": "sess-e2e", "profile": "default",
                     "platform": "telegram", "chat_id": "123"}
            token = sign.encode_route(keys, "vulcanus", route)
            reply = {"id": "m-e2e", "sig_status": "ok", "from_agent": "leo",
                     "refs": [token, "jela-in-reply-to:m-orig"],
                     "body": "respuesta e2e", "urgency": "text"}

            calls = []
            class FakeProc:
                def __init__(self, out):
                    self.stdout = out
            def fake_run(cmd, **kw):
                calls.append(cmd)
                if cmd[-1].endswith("jela-mail-route-deliver"):
                    return FakeProc('{"success": true, "platform_sent": true, "session_id": "sess-e2e"}\n')
                return FakeProc("")  # jela-wake capturado, no ejecutado

            # jela-wake de mentira: sin esto la prueba dependia de que ~/.local/bin/jela-wake
            # existiera en la maquina (con HOME aislado el poller cae a `hermes -p` y la
            # prueba salia en rojo por el entorno, no por el codigo).
            jw = Path(td) / "jela-wake"
            jw.write_text("#!/bin/sh\nexit 0\n")
            with patch.object(poller.C, "KEYS_FILE", keys), \
                 patch.object(poller.shutil, "which",
                              lambda n, *a, **k: str(jw) if n == "jela-wake" else None), \
                 patch.object(poller, "POLL_AGENTS", ["vulcanus"]), \
                 patch.object(poller.MC, "inbox", return_value={"messages": [reply]}), \
                 patch.object(poller.MC, "read", return_value={"status": "done"}), \
                 patch.object(poller, "_load_state", return_value={}), \
                 patch.object(poller, "_save_state"), \
                 patch.object(poller, "subprocess") as sub:
                sub.run.side_effect = fake_run
                # Desde 2026-09-10 el despertar se SUELTA con Popen (_despertar_suelto), no
                # con run: esta prueba seguia contando run y llevaba en rojo desde entonces.
                sub.Popen.side_effect = lambda cmd, **kw: calls.append(cmd)
                fired = poller.poll_once(dry=False, verbose=False)

            self.assertEqual(fired, 1)
            wake_calls = [c for c in calls if "jela-wake" in c[0]]
            self.assertEqual(len(wake_calls), 1, "debe despertar al originario")
            self.assertEqual(wake_calls[0][1], "vulcanus")
            prompt = wake_calls[0][2]
            self.assertIn("leo", prompt)
            self.assertIn("m-e2e", prompt)


if __name__ == "__main__":
    unittest.main(verbosity=2)
