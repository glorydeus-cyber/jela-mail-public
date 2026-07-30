#!/usr/bin/env python3
import json
import os
import sqlite3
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
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE messages(id TEXT,from_agent TEXT,to_agent TEXT,mtype TEXT,subject TEXT,body TEXT,refs TEXT,sig_status TEXT,created TEXT,status TEXT)")
        conn.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?,?)",
                     ("m", "a", "b", "fyi", "s", "body", json.dumps(["r"]), "ok", "now", "unread"))
        row = conn.execute("SELECT * FROM messages").fetchone()
        full = hub._row_full(row, [])
        self.assertEqual(full["body"], "body")
        self.assertEqual(full["refs"], ["r"])
        self.assertEqual(full["status"], "unread")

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

        request = dict(routed_reply, id="req", refs=["jela-route:v1:x.y"])
        with patch.object(poller.MC, "inbox", return_value={"messages": [request]}), \
             patch.object(poller, "POLL_AGENTS", ["vulcanus"]), \
             patch.object(poller, "_load_state", return_value={}), \
             patch.object(poller, "_save_state"), \
             patch.object(poller, "_wake_cmd", return_value=["noop", "prompt"]) as wake:
            poller.poll_once(dry=True, verbose=False)
        wake.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
