"""technical_analysis.py on price series whose right answer is known in advance."""
import json
import math
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "skills/report-generator/scripts/helpers/technical_analysis.py")
END = date(2026, 12, 24)
try:
    import talib  # noqa: F401
    HAVE_TALIB = True
except ImportError:
    HAVE_TALIB = False


def weekdays(n):
    out, d = [], END
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(1)
    return out[::-1]


def triangle(i):
    """Swings between -1 and 1 every 40 bars, touching each side exactly."""
    return (2 / math.pi) * math.asin(math.sin(2 * math.pi * i / 40))


def grow(rate, n=300):
    return [100 * (1 + rate) ** i for i in range(n)]


UP = grow(.003)
RANGE = [100 + 10 * triangle(i) for i in range(290)]


class TechnicalAnalysis(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def run_on(self, closes, *args, volumes=None):
        prices, out = os.path.join(self.dir, "p.csv"), os.path.join(self.dir, "out.json")
        with open(prices, "w") as f:
            f.write("date,open,high,low,close,volume\n")
            for i, (d, c) in enumerate(zip(weekdays(len(closes)), closes)):
                f.write(f"{d},{c},{c * 1.005},{c * .995},{c},{(volumes or {}).get(i, 1000)}\n")
        if os.path.exists(out):
            os.remove(out)
        r = subprocess.run([sys.executable, "-B", SCRIPT, prices, "--source", "test", "--json", out, *args],
                           capture_output=True, text=True)
        data = None
        if os.path.exists(out):
            with open(out) as f:
                data = json.load(f)
        return r, data

    def index(self, name, values):
        path = os.path.join(self.dir, name + ".csv")
        with open(path, "w") as f:
            f.writelines(f"{d},{v}\n" for d, v in zip(weekdays(len(values)), values))
        return path

    # --- trend, averages, stage
    def test_uptrend(self):
        _, j = self.run_on(UP)
        self.assertEqual(j["stage"]["stage"], 2)
        self.assertTrue(j["trend_200dma"].startswith("Up"))
        self.assertAlmostEqual(j["dmas"]["200"]["value"], sum(UP[-200:]) / 200, places=6)

    def test_downtrend_is_stage_4(self):
        _, j = self.run_on(UP[::-1])
        self.assertEqual(j["stage"]["stage"], 4)
        self.assertTrue(j["trend_200dma"].startswith("Down"))

    def test_flat_after_rise_is_stage_3_and_after_fall_stage_1(self):
        rise = grow(.004, 200)
        for start, stage in ((rise, 3), (rise[::-1], 1)):
            flat = [start[-1] * (1 + .01 * math.sin(i / 5)) for i in range(160)]
            _, j = self.run_on(start + flat)
            self.assertEqual(j["stage"]["stage"], stage)

    def test_short_history_has_no_200_dma(self):
        r, j = self.run_on(UP[:150])
        self.assertEqual(r.returncode, 0)
        self.assertIsNone(j["dmas"]["200"]["value"])
        self.assertIn("Not available", r.stdout)

    # --- validation
    def test_published_200_dma_mismatch_fails(self):
        good = sum(UP[-200:]) / 200
        r, _ = self.run_on(UP, "--ref-date", str(END), "--ref-200dma", str(good * 1.05))
        self.assertEqual(r.returncode, 2)
        self.assertIn("MISMATCH", r.stdout)
        r, _ = self.run_on(UP, "--ref-date", str(END), "--ref-200dma", str(good))
        self.assertEqual(r.returncode, 0)
        self.assertIn("Validated", r.stdout)

    def test_reference_from_another_day_is_unverified(self):
        r, _ = self.run_on(UP, "--ref-date", "2026-12-23", "--ref-200dma", str(sum(UP[-200:]) / 200))
        self.assertEqual(r.returncode, 0)
        self.assertIn("Unverified", r.stdout)

    def test_unadjusted_split_is_warned(self):
        r, _ = self.run_on(UP[:200] + [x / 2 for x in UP[200:]])
        self.assertIn("unadjusted 2:1", r.stderr)

    # --- levels, trendlines, breakouts
    def test_range_support_resistance_and_trendlines(self):
        _, j = self.run_on(RANGE)
        self.assertAlmostEqual(j["support"][0]["price"], 89.55, delta=.5)
        self.assertAlmostEqual(j["resistance"][0]["price"], 110.55, delta=.5)
        self.assertEqual(len(j["trendlines"]), 2)
        for line in j["trendlines"]:
            self.assertEqual(line["direction"], "flat")
            self.assertGreaterEqual(line["touches"], 3)
            self.assertFalse(line["broken"])

    def test_channel_slope(self):
        _, j = self.run_on([100 + .1 * i + 5 * triangle(i) for i in range(290)])
        line = next(x for x in j["trendlines"] if x["kind"] == "support")
        self.assertAlmostEqual(line["slope_per_session"], .1, delta=.01)

    def test_breakout_held_with_volume(self):
        _, j = self.run_on(RANGE + [115, 117, 118] + [119] * 12, volumes={290: 5000})
        last = j["breakouts"][-1]
        self.assertEqual(last["type"], "Breakout")
        self.assertTrue(last["volume_confirmed"])
        self.assertTrue(last["outcome"].startswith("Held"))

    def test_breakout_failed_without_volume(self):
        _, j = self.run_on(RANGE + [115, 112, 105] + [104] * 9)
        last = j["breakouts"][-1]
        self.assertFalse(last["volume_confirmed"])
        self.assertTrue(last["outcome"].startswith("Failed"))

    def test_one_long_run_is_one_breakout(self):
        _, j = self.run_on(grow(.01))
        self.assertEqual(len(j["breakouts"]), 1)

    def test_constant_price_does_not_crash(self):
        self.assertEqual(self.run_on([100] * 260)[0].returncode, 0)

    # --- relative strength, timeframes, momentum
    def test_relative_strength(self):
        flat, fast = self.index("flat", [1000] * 300), self.index("fast", grow(.006))
        r, j = self.run_on(UP, "--benchmark", "F=" + flat, "--benchmark", "G=" + fast)
        self.assertEqual([x["reading"] for x in j["relative"]], ["Outperforming", "Underperforming"])
        self.assertEqual(self.run_on(UP[:62], "--benchmark", "F=" + flat)[0].returncode, 0)

    def test_no_index_is_stated(self):
        self.assertIn("no index prices supplied", self.run_on(UP)[0].stdout)

    def test_timeframes_and_rsi(self):
        _, j = self.run_on(UP)
        self.assertEqual([t["trend"] for t in j["timeframes"]][1:], ["Up", "Up"])
        self.assertEqual(round(j["rsi14"]), 100)

    def test_mismatched_weekly_history_is_ignored(self):
        r, _ = self.run_on(UP, "--weekly", self.index("weekly", [50, 60]))
        self.assertIn("weekly history ignored", r.stderr)

    def test_momentum(self):
        r, j = self.run_on([100 * 1.004 ** i + 3 * math.sin(i / 6) for i in range(300)])
        self.assertEqual(j["momentum"]["available"], HAVE_TALIB)
        if HAVE_TALIB:
            self.assertIn("trending; buyers", j["momentum"]["rows"][0][2])
            self.assertEqual(j["momentum"]["rows"][2][1], "Up")
        else:
            self.assertIn("TA-Lib is not installed", r.stdout)

    # --- risk rules
    def test_position_size(self):
        r, j = self.run_on(RANGE, "--stop", "95", "--buy-price", "100", "--capital-risk-pct", "1,2,10")
        self.assertEqual([round(x, 6) for x in j["risk_levels"][0]["sizes"]], [20, 40, 100])
        self.assertIn("capped", r.stdout)

    def test_unusable_stops_get_no_size(self):
        _, j = self.run_on(RANGE, "--stop", "105", "--buy-price", "100")
        self.assertIsNone(j["risk_levels"][0]["sizes"])
        r, _ = self.run_on(RANGE, "--stop", "99.9", "--buy-price", "100")
        self.assertIn("too close, under 1x ATR", r.stdout)

    def test_far_above_support(self):
        self.assertIn("beyond the 10% limit", self.run_on(RANGE + [115, 120, 125, 130])[0].stdout)

    def test_zero_risk_rejected(self):
        r, _ = self.run_on(UP, "--capital-risk-pct", "0")
        self.assertEqual(r.returncode, 2)
        self.assertIn("must be above 0", r.stderr)


if __name__ == "__main__":
    unittest.main()
