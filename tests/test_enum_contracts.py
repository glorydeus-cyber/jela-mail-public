import asyncio
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import jela_mail_mcp as mail  # noqa: E402

MAILBOXES = ["lumina", "aurelius", "leo", "vulcanus", "claude-code",
             "jose", "ignis", "copiloto", "cocuyo"]
TYPES = ["review-request", "review-verdict", "consult", "handoff", "question",
         "actionable", "instructional", "fyi", "store"]


class MailEnumContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tools = {t.name: t.parameters for t in asyncio.run(mail.mcp.list_tools())}

    def test_roster_is_published_on_send_reply_and_mailbox_reads(self):
        checks = (("jela_mail_send", "sender"), ("jela_mail_send", "to"),
                  ("jela_mail_reply", "sender"), ("jela_mail_inbox", "agent"),
                  ("jela_mail_check", "agent"))
        for tool, field in checks:
            with self.subTest(tool=tool, field=field):
                self.assertEqual(self.tools[tool]["properties"][field]["enum"], MAILBOXES)

    def test_message_type_and_inbox_status_are_published(self):
        for tool in ("jela_mail_send", "jela_mail_reply"):
            self.assertEqual(self.tools[tool]["properties"]["type"]["enum"], TYPES)
        self.assertEqual(self.tools["jela_mail_inbox"]["properties"]["status"]["enum"],
                         ["unread", "all"])


if __name__ == "__main__":
    unittest.main()
