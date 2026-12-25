"""screener.py on made-up stocks in a temporary folder. Nothing is downloaded or sent."""
import contextlib
import io
import math
import os
import sys
import tempfile
import unittest
import warnings
from datetime import date, timedelta
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "skills/daily-screener/scripts"))
import screener as s  # noqa: E402

DAYS = [d for d in (date(2025, 10, 1) + timedelta(i) for i in range(400)) if d.weekday() < 5][:285]


def rows(price, split_at=None, ratio=5, new_isin=True, volume=1e5):
    """Daily rows as BSE prints them, with an unadjusted split at one bar if asked."""
    out = []
    for i, d in enumerate(DAYS):
        after = split_at is not None and i >= split_at
        k = ratio if after else 1
        c = price(i) / k
        out.append((str(d), "INE2" if after and new_isin else "INE1",
                    c * .998, c * 1.01, c * .99, c, volume * k, price(i) * volume))
    return out


class SplitAdjustment(unittest.TestCase):
    def test_split_restored(self):
        plain, _ = s.adjust(rows(lambda i: 100 + i * .3))
        split, notes = s.adjust(rows(lambda i: 100 + i * .3, 200))
        self.assertEqual(len(notes), 1)
        for a, b in zip(split, plain):
            self.assertAlmostEqual(a["close"], b["close"] / 5, delta=.02)
        self.assertAlmostEqual(split[0]["volume"], split[-1]["volume"], delta=1)

    def test_unexplained_jump_is_excluded(self):
        bars, why = s.adjust(rows(lambda i: 100, 150, 1.85, False))
        self.assertIsNone(bars)
        self.assertIn("unexplained", why)

    def test_consolidation(self):
        bars, _ = s.adjust(rows(lambda i: 100, 150, .1))
        self.assertAlmostEqual(bars[0]["close"], 1000, delta=30)


class Run(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = tmp.name
        warnings.simplefilter("ignore", ResourceWarning)  # connections close with the process
        for p in (mock.patch.object(s, "HOME", self.home),
                  mock.patch.object(s, "MARKET", os.path.join(self.home, "market"))):
            p.start()
            self.addCleanup(p.stop)
        con = s.db()

        def add(code, name, data):
            con.executemany("INSERT INTO bars VALUES(?,?,?,?,?,?,?,?,?)", [(code,) + r for r in data])
            con.execute("INSERT INTO names VALUES(?,?,?,?)", (code, "T" + code, name, "A"))
        con.executemany("INSERT INTO days VALUES(?,1)", [(str(d),) for d in DAYS])
        for n in range(14):
            add(str(100 + n), f"Up {n} Ltd.",
                rows(lambda i: 100 * (1 + .0004 * (n + 1)) ** i + 2 * math.sin(i / 7)))
        for n in range(5):
            add(str(200 + n), f"Down {n} Ltd.", rows(lambda i: 200 * (1 - .001 * (n + 1)) ** i))
        add("300", "Thin Ltd", rows(lambda i: 100 + i, volume=1))
        add("301", "New Ltd", rows(lambda i: 100 + i)[100:])
        con.commit()
        con.close()

    def cli(self, *args):
        """Exit code (0 when it returns normally) or the error text."""
        with mock.patch.object(sys, "argv", ["screener.py", *args]), \
                contextlib.redirect_stdout(io.StringIO()):
            try:
                s.main()
            except SystemExit as e:
                return e.code
        return 0

    def pick(self, surveillance="none", first_cap=900, bad_dma=None):
        self.assertEqual(self.cli("screen"), 0)
        path = os.path.join(self.home, "figures.csv")
        with open(path, "w") as f:
            f.write("ticker,mcap,sma50,sma200,stage,surveillance\n")
            for i, x in enumerate(s.load_run()["shortlist"]):
                f.write(f"{x['ticker']},{first_cap if i == 0 else 900},,"
                        f"{x['dma200'] * (1.05 if i == bad_dma else 1):.2f},2,{surveillance}\n")
        return path

    def test_screen_keeps_only_eligible_uptrends(self):
        self.assertEqual(self.cli("screen"), 0)
        run = s.load_run()
        tickers = [x["ticker"] for x in run["shortlist"]]
        self.assertFalse([t for t in tickers if t.startswith("T2")])
        self.assertEqual(len(tickers), len(set(tickers)))
        self.assertEqual(run["skipped"]["thinly traded"], 1)
        self.assertEqual(run["skipped"]["short or patchy history"], 1)

    def test_wrong_market_cap_unit_refused(self):
        figures = self.pick()
        self.assertIn("impossible", self.cli("finalize", "--figures", figures, "--mcap-unit", "rupees"))

    def test_floor_dma_mismatch_resume_and_reject(self):
        figures = self.pick(first_cap=400, bad_dma=1)
        short = [x["ticker"] for x in s.load_run()["shortlist"]]
        self.assertEqual(self.cli("finalize", "--figures", figures, "--mcap-unit", "crore"), 0)
        picks = [x["ticker"] for x in s.load_run()["picks"]]
        self.assertEqual(len(picks), 10)
        self.assertNotIn(short[0], picks)
        self.assertNotIn(short[1], picks)
        self.assertEqual(self.cli("screen"), 0)  # resumes instead of starting again
        self.assertEqual([x["ticker"] for x in s.load_run()["picks"]], picks)
        self.assertEqual(self.cli("reject", picks[0], "--reason", "test"), 0)
        self.assertNotIn(picks[0], [x["ticker"] for x in s.load_run()["picks"]])

    def test_pick_prices_load_in_technical_analysis(self):
        self.cli("finalize", "--figures", self.pick(), "--mcap-unit", "crore")
        with open(s.load_run()["picks"][0]["prices"]) as f:
            self.assertEqual(len(f.readlines()), len(DAYS) + 1)
        s.ta.load_bars(s.load_run()["picks"][0]["prices"])

    # --- a pick can't be marked done without proof
    def report(self, p):
        folder = os.path.join(self.home, "output", p["slug"])
        os.makedirs(folder, exist_ok=True)
        for ext in ("md", "pdf"):
            with open(os.path.join(folder, f"X_report.{ext}"), "w") as f:
                f.write(p["slug"])
        return os.path.join(folder, "X_report.pdf")

    def checks(self, failing=None):
        def fake(cmd, **_):
            bad = cmd[3] == failing
            return mock.Mock(returncode=int(bad), stdout=f"FAIL: {failing} broke" if bad else "", stderr="")
        return mock.patch.object(s.subprocess, "run", side_effect=fake)

    def test_done_needs_report_checks_and_delivery(self):
        self.cli("finalize", "--figures", self.pick("ASM-LT 4"), "--mcap-unit", "crore")
        p = s.load_run()["picks"][0]
        self.assertIn("found 0", self.cli("done", p["ticker"]))

        pdf = self.report(p)
        os.utime(pdf, (1, 1))
        self.assertIn("predates this pick", self.cli("done", p["ticker"]))

        self.report(p)
        os.utime(pdf, None)
        with self.checks("quotes"), mock.patch.object(s.send_telegram, "was_delivered", return_value=True):
            self.assertIn("quotes broke", self.cli("done", p["ticker"]))
        with self.checks(), mock.patch.object(s.send_telegram, "was_delivered", return_value=False):
            self.assertIn("no confirmed delivery", self.cli("done", p["ticker"]))
        self.assertFalse(s.load_run()["picks"][0]["done"])

        with self.checks() as ran, mock.patch.object(s.send_telegram, "was_delivered", return_value=True):
            self.assertEqual(self.cli("done", p["ticker"]), 0)
        self.assertTrue(any(c.args[0][3] == "surveillance" and c.args[0][-1] == "ASM-LT 4"
                            for c in ran.call_args_list))
        self.assertTrue(s.load_run()["picks"][0]["done"])

    def test_every_check_done_runs_exists(self):
        self.cli("finalize", "--figures", self.pick(), "--mcap-unit", "crore")
        p = s.load_run()["picks"][0]
        self.report(p)
        problems, _ = s.report_problems(p, s.load_run()["session"])  # real verify_report.py
        self.assertTrue(problems)
        self.assertNotIn("invalid choice", " ".join(problems))
        self.assertNotIn("usage:", " ".join(problems))
        self.assertNotIn("unrecognized", " ".join(problems))

    def test_all_done_means_nothing_to_do(self):
        self.cli("finalize", "--figures", self.pick(), "--mcap-unit", "crore")
        with self.checks():
            for p in s.load_run()["picks"]:
                self.report(p)
                self.assertEqual(self.cli("done", p["ticker"], "--not-sent"), 0)
        self.assertEqual(self.cli("screen"), 3)


if __name__ == "__main__":
    unittest.main()
