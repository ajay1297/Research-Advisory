"""verify_report.py checks and send_telegram.py's duplicate guard. Telegram is always faked."""
import contextlib
import io
import os
import socket
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "skills/report-generator/scripts/pipeline"))
import send_telegram  # noqa: E402
import verify_report  # noqa: E402

PARTS = ("As of 2026-12-24\n| 200 DMA | Validated |\nSupport Resistance Trendline Breakout Stage Multi-timeframe "
         "Momentum Relative strength RSI Risk management rules Position sizing\n")


class Temp(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def write(self, text, name="r.md"):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        return path

    def check(self, name, *args, **kwargs):
        with contextlib.redirect_stdout(io.StringIO()):
            return verify_report.CHECKS[name][0](*args, **kwargs)


class ReportChecks(Temp):
    def test_every_check_is_listed(self):
        self.assertEqual(set(verify_report.ORDER), set(verify_report.CHECKS))

    def test_technical_analysis_position_and_parts(self):
        good = f"## Situation Classification\nx\n## Technical Analysis\n{PARTS}## Near Term\n"
        moved = f"## Situation Classification\nx\n## Near Term\n## Technical Analysis\n{PARTS}"
        for text, ok in ((good, True), (moved, False), (good.replace("RSI", ""), False),
                         (good.replace("Validated", "MISMATCH"), False)):
            self.assertEqual(self.check("technicals", self.write(text), 99999), ok)

    def test_surveillance_must_be_in_key_risks(self):
        line = "- the stock is on the long-term Additional Surveillance Measure list at stage 4\n"
        inside = self.write(f"## Key Risks (Bear Case)\n{line}## Verdict\n", "in.md")
        outside = self.write(f"## Verdict\n{line}## Key Risks\n- debt\n", "out.md")
        self.assertTrue(self.check("surveillance", inside, "ASM-LT 4"))
        self.assertFalse(self.check("surveillance", inside, "ASM-LT 1"))
        self.assertFalse(self.check("surveillance", inside, "GSM 4"))
        self.assertFalse(self.check("surveillance", outside, "ASM-LT 4"))
        self.assertTrue(self.check("surveillance", outside, "none"))

    def test_unsourced_second_hand_claims(self):
        for text, ok in (
                ("Press reports say the plant is delayed.", False),
                ("The order is reportedly worth more (18%).", False),
                ("The unit has reportedly closed [Pending].", False),
                ("It reportedly won an order. Sales rose [3].", False),
                ("Press reports say the plant is delayed [18].", True),
                ("The plant is reportedly delayed. (Source: Mint, 3 Dec 2026)", True),
                ("No press reports were found.", True),
                ("Revenue rose 12%.", True)):
            self.assertEqual(self.check("claims", self.write(f"## Verdict\n{text}\n")), ok, text)
        self.assertTrue(self.check("claims", self.write("## Sources\n1. Mint press reports\n")))


class Scope(Temp):
    def test_only_changes_made_during_the_run_fail(self):
        plugin = os.path.dirname(self.write("a", "plugin/SKILL.md"))
        with mock.patch.dict(os.environ, {"HOME": self.dir}):
            self.assertFalse(self.check("scope", plugin, 120))  # file times alone: false alarm
            self.assertFalse(self.check("scope", plugin, 120, None, True))
            self.assertTrue(self.check("scope", plugin, 120, "acme", True))
            self.assertTrue(self.check("scope", plugin, 120, "acme"))
            stray = self.write("x", "plugin/stray.txt")
            self.assertFalse(self.check("scope", plugin, 120, "acme"))
            os.remove(stray)
            self.write("b", "plugin/SKILL.md")
            self.assertFalse(self.check("scope", plugin, 120, "acme"))


class Telegram(Temp):
    def setUp(self):
        super().setUp()
        self.pdf = self.write("pdf", "X_report.pdf")
        for p in (mock.patch.object(send_telegram, "LOG_PATH", os.path.join(self.dir, "sent.json")),
                  mock.patch.object(send_telegram, "ENV_PATH", os.path.join(self.dir, "none.env")),
                  mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "test", "TELEGRAM_CHAT_ID": "1"})):
            p.start()
            self.addCleanup(p.stop)

    def send(self, answer=b'{"ok":true}', error=None, resend=False):
        """(problem or None, how many times Telegram was contacted)"""
        reply = mock.MagicMock()
        reply.__enter__.return_value.read.return_value = answer
        with mock.patch.object(send_telegram.urllib.request, "urlopen", return_value=reply,
                               side_effect=error) as net, contextlib.redirect_stdout(io.StringIO()):
            try:
                send_telegram.send_document(self.pdf, resend=resend)
            except SystemExit as e:
                return str(e), net.call_count
        return None, net.call_count

    def test_same_pdf_is_sent_once(self):
        self.assertFalse(send_telegram.was_delivered(self.pdf))
        self.assertEqual(self.send(), (None, 1))
        self.assertTrue(send_telegram.was_delivered(self.pdf))
        problem, calls = self.send()
        self.assertIn("already delivered", problem)
        self.assertEqual(calls, 0)
        self.assertEqual(self.send(resend=True), (None, 1))
        self.write("rebuilt", "X_report.pdf")
        self.assertEqual(self.send(), (None, 1))

    def test_unclear_attempt_blocks_a_blind_retry(self):
        for error in (TimeoutError("slow"), urllib.error.URLError(TimeoutError("slow"))):
            self.assertEqual(self.send(error=error, resend=True)[1], 1)
            self.assertFalse(send_telegram.was_delivered(self.pdf))
            problem, calls = self.send()
            self.assertIn("may already", problem)
            self.assertEqual(calls, 0)

    def test_clear_failure_can_be_retried(self):
        refused = urllib.error.HTTPError("u", 400, "bad", {}, io.BytesIO(b"no"))
        self.addCleanup(refused.close)
        for error in (refused, urllib.error.URLError(socket.gaierror("offline"))):
            self.assertEqual(self.send(error=error)[1], 1)
        self.assertEqual(self.send(), (None, 1))


if __name__ == "__main__":
    unittest.main()
