#!/usr/bin/env python3
"""
technical_analysis.py — compute the report's Technical Analysis section from a local
file of daily prices: moving averages (200 DMA is the primary one), trendlines,
support/resistance, breakouts, Weinstein stage, relative strength, multi-timeframe
trend, and position-size arithmetic for the report's risk management rules.

Runs entirely locally, no network. Everything except the momentum table is plain Python;
TA-Lib supplies that table and independently recomputes our averages, RSI and ATR, and
matplotlib draws --chart. Without TA-Lib the script still runs and says what is missing. Getting the prices is a separate step — see reference/data_sources.md's
"Daily price history" section.

Input is a CSV of split-adjusted daily bars, oldest or newest first, header optional:
    date,open,high,low,close,volume        (dates YYYY-MM-DD)

Usage:
    python3 technical_analysis.py <prices.csv> --source "TheWrap" \\
        --ref-date 2026-12-24 --ref-50dma 657.23 --ref-200dma 623.99 \\
        --ref-stage 1 --ref-source "TheWrap" \\
        --weekly <weekly.csv> --monthly <monthly.csv> --benchmark "Nifty 500=<index.csv>" \\
        --json <out.json> --chart <out.png>

--weekly/--monthly are optional longer histories in the same format (monthly dates may be
YYYY-MM); without them both are built from the daily bars, which is usually too short for
a monthly reading. --benchmark takes daily bars or plain date,close rows and can be
repeated, e.g. once for the index and once for the sector.

Prints a ready-to-paste markdown section. The --ref-* values are the same averages as
published by a data provider for the same session; they are what "validated" means:

    Validated    our average is within --tolerance percent (default 1) of the reference
    MISMATCH     it isn't: bad/missing bars, an unadjusted split, or a reference that
                 is an EMA or from another date. Exit code 2. Resolve it, don't publish.
    Unverified   no usable same-date reference was given

Definitions (fixed, so two runs on the same bars always agree):
    DMA          simple average of closes. Never shown with fewer bars than its length.
    Swing point  a high/low that is the extreme of the 5 sessions either side of it.
    Level        swing highs and lows clustered within max(1.5%, half an ATR); needs
                 2+ touches, or to be the 52-week high/low.
    Trendline    a line through 2 swing lows (support) or highs (resistance) that no
                 close violated by over half an ATR up to its last touch. 3+ touches is
                 "confirmed", 2 is "tentative". Lines from the last 130 sessions only, and
                 only if within 20% of the latest close.
    Breakout     first close above the prior 50-session high (breakdown: below the low).
                 Volume-confirmed at 1.5x the prior 50-session average volume. "Failed"
                 if a close returns through the level within 10 sessions.
    Stage        price against the 30-week average and that average's 4-week slope:
                 2 = above and rising, 4 = below and falling. In between it is 3 if the
                 last clear stage was 2, and 1 if it was 4.
    Timeframes   monthly: 10-month average; weekly: 20-week EMA; daily: 50 DMA. Up = close
                 above a rising average, Down = below a falling one, otherwise Mixed.
    Ratio        stock close / benchmark close on shared dates. Outperforming = above its
                 own rising 50-session average, Underperforming = below a falling one.
                 Relative return = stock return minus benchmark return, in points.
    Momentum     TA-Lib with its default settings: ADX 14 (25+ is a trend, under 20 is not),
                 MACD 12/26/9, Supertrend 10/3, Money Flow Index 14. ATR is Wilder's, 14.
    Sizing       position % of capital = capital risked % / distance to stop %, capped at
                 100% (no leverage). The reader picks the risk and the stop; this script
                 only does the division, and never sets a target.
"""
import argparse
import calendar
import csv
import json
import sys
from datetime import date, datetime, timedelta

PIVOT = 5
BREAKOUT_LOOKBACK = 50
BREAKOUT_VOLUME = 1.5
FAIL_WINDOW = 10
TREND_WINDOW = 130          # about 6 months of sessions
FLAT_PCT = 1.0
MAX_LINE_DISTANCE = 0.20    # a line further than this from price today isn't informative
DEFAULT_RISKS = "0.5,1,2"    # percent of capital, a range to read across, not a suggestion
SPLIT_RATIOS = (1.5, 2, 3, 4, 5, 10)
STAGE_NAMES = {1: "Stage 1 (basing)", 2: "Stage 2 (advancing)",
               3: "Stage 3 (topping)", 4: "Stage 4 (declining)"}


def load_bars(path):
    """Return (bars, problems). Rows that can't be trusted raise, never get skipped."""
    bars = {}
    with open(path, newline="", encoding="utf-8-sig") as f:
        for n, row in enumerate(csv.reader(f), 1):
            row = [c.strip() for c in row]
            if not any(row):
                continue
            try:
                day = date.fromisoformat(row[0])
            except ValueError:
                if n == 1:
                    continue            # header
                raise SystemExit(f"ERROR: line {n}: {row[0]!r} is not a YYYY-MM-DD date")
            try:
                o, h, l, c, v = (float(x) for x in row[1:6])
            except ValueError:
                raise SystemExit(f"ERROR: line {n}: expected date,open,high,low,close,volume")
            if not (0 < l <= min(o, c) and max(o, c) <= h):
                raise SystemExit(f"ERROR: line {n} ({day}): impossible bar "
                                 f"O{o} H{h} L{l} C{c} — check it was copied correctly")
            if day in bars:
                raise SystemExit(f"ERROR: line {n}: duplicate date {day}")
            bars[day] = dict(date=day, open=o, high=h, low=l, close=c, volume=v)
    out = [bars[d] for d in sorted(bars)]
    if len(out) < 60:
        raise SystemExit(f"ERROR: only {len(out)} daily bars; at least 60 are needed "
                         "(200+ for the 200 DMA)")
    problems = []
    for a, b in zip(out, out[1:]):
        gap = (b["date"] - a["date"]).days
        if gap > 7:
            problems.append(f"{gap}-day gap in prices between {a['date']} and {b['date']}")
        ratio = a["close"] / b["open"]
        for r in SPLIT_RATIOS:
            if abs(ratio / r - 1) < 0.04:
                problems.append(f"possible unadjusted {r}:1 split or bonus on {b['date']} "
                                f"({a['close']:g} to {b['open']:g})")
                break
    return out, problems


def load_closes(path):
    """[(date, close)] from OHLCV or plain date,close rows; YYYY-MM means that month."""
    out = {}
    with open(path, newline="", encoding="utf-8-sig") as f:
        for n, row in enumerate(csv.reader(f), 1):
            row = [c.strip() for c in row]
            if not any(row):
                continue
            try:
                day = date.fromisoformat(row[0] + "-01" if len(row[0]) == 7 else row[0])
                out[day] = float(row[4] if len(row) >= 5 else row[1])
            except (ValueError, IndexError):
                if n > 1:
                    raise SystemExit(f"ERROR: {path} line {n}: can't read {','.join(row)!r}")
    if not out:
        raise SystemExit(f"ERROR: {path} has no price rows")
    return sorted(out.items())


def load_longer(path, bars, name, problems):
    """A weekly/monthly history, or None if it doesn't end where the daily bars do."""
    if not path:
        return None
    series = load_closes(path)
    if abs(series[-1][1] / bars[-1]["close"] - 1) > 0.005:
        problems.append(f"{name} history ignored: its last close {series[-1][1]:g} doesn't "
                        f"match the daily close {bars[-1]['close']:g}")
        return None
    return series


def ema(values, n):
    """Seeded with the first n-period simple average."""
    if len(values) < n:
        return [None] * len(values)
    out = [None] * (n - 1) + [sum(values[:n]) / n]
    for v in values[n:]:
        out.append(out[-1] + (v - out[-1]) * 2 / (n + 1))
    return out


def sma(values, n):
    out, total = [None] * len(values), 0.0
    for i, v in enumerate(values):
        total += v
        if i >= n:
            total -= values[i - n]
        if i >= n - 1:
            out[i] = total / n
    return out


def atr(bars, n=14):
    tr = [max(b["high"] - b["low"], abs(b["high"] - a["close"]), abs(b["low"] - a["close"]))
          for a, b in zip(bars, bars[1:])]
    out = sum(tr[:n]) / n
    for x in tr[n:]:
        out = (out * (n - 1) + x) / n       # Wilder's smoothing, as charting tools use
    return out


def rsi(closes, n=14):
    """Wilder's smoothing, the common charting default."""
    moves = [b - a for a, b in zip(closes, closes[1:])]
    gain = sum(max(m, 0) for m in moves[:n]) / n
    loss = sum(max(-m, 0) for m in moves[:n]) / n
    for m in moves[n:]:
        gain = (gain * (n - 1) + max(m, 0)) / n
        loss = (loss * (n - 1) + max(-m, 0)) / n
    if gain == loss == 0:
        return 50.0
    return 100.0 if loss == 0 else 100 - 100 / (1 + gain / loss)


def load_talib():
    """(talib, numpy), or (None, reason)."""
    try:
        import numpy
        import talib
    except ImportError:
        return None, "TA-Lib is not installed"
    if not hasattr(talib, "SUPERTREND"):
        return None, f"TA-Lib {talib.__version__} is too old; 0.8.4 or later is needed"
    return talib, numpy


def momentum(bars, weekly):
    """TA-Lib indicator rows, plus a check of our own arithmetic against TA-Lib's."""
    ta, np = load_talib()
    if ta is None:
        return dict(available=False, reason=np, rows=[])
    o, h, l, c, v = (np.array([b[k] for b in bars], dtype=float)
                     for k in ("open", "high", "low", "close", "volume"))
    closes = c.tolist()
    pairs = [(f"{n} DMA", sma(closes, n)[-1], ta.SMA(c, n)[-1]) for n in (20, 50, 100, 200)
             if len(c) >= n]
    pairs += [("RSI", rsi(closes), ta.RSI(c, 14)[-1]), ("ATR", atr(bars), ta.ATR(h, l, c, 14)[-1])]
    if len(weekly) >= 20:
        pairs.append(("20-week EMA", ema(weekly, 20)[-1], ta.EMA(np.array(weekly, dtype=float), 20)[-1]))
    # Constant prices make RSI undefined; TA-Lib calls it 0 and we call it 50.
    wrong = [n for n, a, b in pairs if abs(a - b) > 1e-6 * max(1, abs(b)) and len(set(closes)) > 1]
    if wrong:
        raise SystemExit(f"ERROR: {', '.join(wrong)} disagrees with TA-Lib on the same prices — "
                         "a bug in this script, not a data problem")

    adx, plus, minus = (f(h, l, c, 14)[-1] for f in (ta.ADX, ta.PLUS_DI, ta.MINUS_DI))
    strength = "trending" if adx >= 25 else "no clear trend" if adx < 20 else "weak trend"
    line, signal, hist = ta.MACD(c)
    _, side = ta.SUPERTREND(h, l, c)
    mfi = ta.MFI(h, l, c, v, 14)[-1]
    valid = [i for i in range(len(c)) if not np.isnan(hist[i])]

    def since(sign):
        """Date the current sign began, or None if it held for the whole history."""
        k = len(sign) - 1
        while k > 0 and sign[k - 1] == sign[-1]:
            k -= 1
        return k

    k = since([bool(hist[i] > 0) for i in valid])
    word = "above" if hist[-1] > 0 else "below"
    macd_when = f" since {bars[valid[k]]['date']}" if k else ""
    s = since([int(x) for x in side])
    # TA-Lib reports 0 for the warm-up bars, so a run starting there has no real start date.
    st_when = f" since {bars[s]['date']}" if s and int(side[s - 1]) != 0 else ""
    rows = [
        ["Trend strength (ADX 14)", f"{adx:.1f}", f"{strength}; "
         f"{'buyers' if plus > minus else 'sellers'} ahead (+DI {plus:.1f}, -DI {minus:.1f})"],
        ["MACD (12, 26, 9)", f"{line[-1]:.2f}", f"{word} its signal line ({signal[-1]:.2f}){macd_when}"],
        ["Supertrend (10, 3)", "Up" if side[-1] > 0 else "Down",
         f"price {'above' if side[-1] > 0 else 'below'} the Supertrend line{st_when}"],
        ["Money flow (MFI 14)", f"{mfi:.0f}",
         "overbought" if mfi >= 80 else "oversold" if mfi <= 20 else "neutral; volume-weighted RSI"],
    ]
    return dict(available=True, version=ta.__version__, rows=rows, checked=[n for n, _, _ in pairs])


def slope(series, back):
    """(label, pct change) of an average over `back` periods; None if too short."""
    if len(series) <= back or series[-1] is None or series[-1 - back] is None:
        return None
    pct = (series[-1] / series[-1 - back] - 1) * 100
    return ("rising" if pct > FLAT_PCT else "falling" if pct < -FLAT_PCT else "flat", pct)


def last_cross(fast, slow, dates):
    """Most recent date `fast` moved across `slow`, as (date, 'above'|'below')."""
    for i in range(len(fast) - 1, 0, -1):
        if None in (fast[i], slow[i], fast[i - 1], slow[i - 1]):
            return None
        if fast[i] > slow[i] and fast[i - 1] <= slow[i - 1]:
            return dates[i], "above"
        if fast[i] < slow[i] and fast[i - 1] >= slow[i - 1]:
            return dates[i], "below"
    return None


def validate(n, computed, ref, ref_date, as_of, tolerance):
    if computed is None:
        return {"status": "Not available", "detail": f"fewer than {n} sessions of prices"}
    if ref is None:
        return {"status": "Unverified", "detail": "no published reference value supplied"}
    if ref_date != as_of:
        return {"status": "Unverified",
                "detail": f"reference is dated {ref_date}, prices end {as_of}"}
    diff = (computed / ref - 1) * 100
    return {"status": "Validated" if abs(diff) <= tolerance else "MISMATCH",
            "reference": ref, "diff_pct": diff, "detail": f"reference {ref:,.2f}, {diff:+.2f}%"}


def swings(bars):
    highs, lows = [], []
    for i in range(PIVOT, len(bars) - PIVOT):
        win = bars[i - PIVOT:i + PIVOT + 1]
        # Ties go to the first bar, so a flat double-top isn't counted twice.
        if bars[i]["high"] == max(b["high"] for b in win) and \
                all(b["high"] < bars[i]["high"] for b in win[:PIVOT]):
            highs.append((i, bars[i]["high"]))
        if bars[i]["low"] == min(b["low"] for b in win) and \
                all(b["low"] > bars[i]["low"] for b in win[:PIVOT]):
            lows.append((i, bars[i]["low"]))
    return highs, lows


def find_levels(bars, highs, lows, band):
    clusters = []
    for i, p in sorted(highs + lows, key=lambda x: x[1]):
        c = clusters[-1] if clusters else None
        if c and p - sum(x[1] for x in c) / len(c) <= band:
            c.append((i, p))
        else:
            clusters.append([(i, p)])
    levels = []
    for c in clusters:
        if len(c) >= 2:
            prices = [p for _, p in c]
            levels.append(dict(price=sum(prices) / len(c), low=min(prices), high=max(prices),
                               touches=len(c), last_tested=str(bars[max(i for i, _ in c)]["date"]),
                               basis=f"{len(c)} touches"))
    year = [b for b in bars if (bars[-1]["date"] - b["date"]).days <= 365]
    for key, pick, name in (("high", max, "52-week high"), ("low", min, "52-week low")):
        b = pick(year, key=lambda x: x[key])
        near = next((l for l in levels if abs(l["price"] - b[key]) <= band), None)
        if near:
            near["basis"] += f", includes {name}"
        else:
            levels.append(dict(price=b[key], low=b[key], high=b[key], touches=1,
                               last_tested=str(b["date"]), basis=name))
    close = bars[-1]["close"]
    for l in levels:
        l["distance_pct"] = (l["price"] / close - 1) * 100
    levels.sort(key=lambda l: l["price"])
    return ([l for l in levels if l["price"] <= close][::-1][:3],
            [l for l in levels if l["price"] > close][:3])


def find_trendline(bars, points, kind, tol):
    """Best line through swing points in the recent window, or None."""
    sign = 1 if kind == "support" else -1      # sign*(price-line) < 0 is a violation
    end = len(bars) - 1
    pts = [p for p in points if p[0] >= end - TREND_WINDOW]
    best = None
    for a in range(len(pts)):
        for b in range(a + 1, len(pts)):
            (i, p), (j, q) = pts[a], pts[b]
            if j - i < 2 * PIVOT:
                continue
            m = (q - p) / (j - i)
            touches = [k for k, v in pts if k >= i and abs(v - (p + m * (k - i))) <= tol]
            last = max(touches)
            if any(sign * (bars[k]["close"] - (p + m * (k - i))) < -tol
                   for k in range(i, last + 1)):
                continue
            if abs((p + m * (end - i)) / bars[end]["close"] - 1) > MAX_LINE_DISTANCE:
                continue
            score = (min(len(touches), 4), last - i, last)
            if best is None or score > best[0]:
                best = (score, i, p, m, touches, last)
    if not best:
        return None
    _, i, p, m, touches, last = best
    line = lambda k: p + m * (k - i)
    broken = next((k for k in range(last + 1, end + 1)
                   if sign * (bars[k]["close"] - line(k)) < -tol), None)
    change = m * 20 / line(end) * 100 if line(end) > 0 else 0
    back = broken is not None and sign * (bars[end]["close"] - line(end)) >= 0
    status = "Intact"
    if broken is not None:
        status = f"Broken {'below' if kind == 'support' else 'above'} on {bars[broken]['date']}"
        if back:
            status += ", since back " + ("above" if kind == "support" else "below")
    return dict(kind=kind, start_index=i, slope_per_session=m, start_price=p,
                direction="rising" if change > 0.5 else "falling" if change < -0.5 else "flat",
                start_date=str(bars[i]["date"]), last_touch=str(bars[last]["date"]),
                touches=len(touches), strength="confirmed" if len(touches) >= 3 else "tentative",
                value_now=line(end), broken=broken is not None, status=status)


def find_breakouts(bars):
    events, n = [], BREAKOUT_LOOKBACK
    last_seen = {}
    for t in range(n, len(bars)):
        win = bars[t - n:t]
        top, floor = max(b["high"] for b in win), min(b["low"] for b in win)
        close, sign = bars[t]["close"], 0
        if close > top:
            sign, level = 1, top
        elif close < floor:
            sign, level = -1, floor
        if not sign:
            continue
        # A run of successive new highs is one breakout, not one per day.
        repeat = t - last_seen.get(sign, -999) <= 20
        last_seen[sign] = t
        if repeat:
            continue
        avg = sum(b["volume"] for b in win) / n
        ratio = bars[t]["volume"] / avg if avg else None
        after = bars[t + 1:t + 1 + FAIL_WINDOW]
        fail = next((b["date"] for b in after if sign * (b["close"] - level) < 0), None)
        outcome = (f"Failed on {fail}" if fail else
                   "Too recent to judge" if len(after) < FAIL_WINDOW else
                   f"Held {FAIL_WINDOW} sessions")
        events.append(dict(date=str(bars[t]["date"]), type="Breakout" if sign > 0 else "Breakdown",
                           level=level, close=close, volume_ratio=ratio,
                           volume_confirmed=ratio is not None and ratio >= BREAKOUT_VOLUME,
                           outcome=outcome))
    return events


def resample(bars, key):
    out = {}
    for b in bars:
        out[key(b["date"])] = b["close"]
    return sorted(out.items())


def monday(d):
    return d - timedelta(days=d.weekday())


def timeframe(name, closes, avg, avg_name, back, need):
    v = avg[-1] if avg else None
    if v is None or len(closes) < need:
        return dict(name=name, trend="Not available", basis=f"only {len(closes)} periods of prices",
                    average=None, rsi=None)
    sl, above = slope(avg, back), closes[-1] > v
    trend = "Mixed"
    if sl and above and sl[0] == "rising":
        trend = "Up"
    elif sl and not above and sl[0] == "falling":
        trend = "Down"
    return dict(name=name, trend=trend, average=v, average_name=avg_name, rsi=rsi(closes),
                basis=f"close {'above' if above else 'below'} the {avg_name} ({v:,.2f}), "
                      f"{sl[0] if sl else 'slope not available'}")


def close_on(series, day):
    """Last close on or before `day`, or None if the series starts later."""
    prior = [c for d, c in series if d <= day]
    return prior[-1] if prior else None


def months_back(d, n):
    y, m = divmod(d.year * 12 + d.month - 1 - n, 12)
    return date(y, m + 1, min(d.day, calendar.monthrange(y, m + 1)[1]))


def relative_strength(bars, name, bench):
    index = dict(bench)
    shared = [(b["date"], b["close"], index[b["date"]]) for b in bars if b["date"] in index]
    if len(shared) < 60 or shared[-1][0] != bars[-1]["date"]:
        return dict(name=name, reading="Not available",
                    basis="index prices don't cover the same dates as the stock")
    base = shared[0][1] / shared[0][2]
    ratio = [100 * c / x / base for _, c, x in shared]
    avg, end = sma(ratio, 50), shared[-1][0]
    sl, above = slope(avg, 20), ratio[-1] > avg[-1]
    reading = "Mixed"
    if sl and above and sl[0] == "rising":
        reading = "Outperforming"
    elif sl and not above and sl[0] == "falling":
        reading = "Underperforming"
    stock, relative = [(b["date"], b["close"]) for b in bars], {}
    for label, n in (("1M", 1), ("3M", 3), ("6M", 6), ("1Y", 12)):
        a, b = close_on(stock, months_back(end, n)), close_on(bench, months_back(end, n))
        relative[label] = (stock[-1][1] / a - bench[-1][1] / b) * 100 if a and b else None
    return dict(name=name, reading=reading, relative_return=relative,
                from_high_pct=(ratio[-1] / max(ratio) - 1) * 100,
                dates=[str(d) for d, _, _ in shared], ratio=ratio,
                basis=f"ratio {'above' if above else 'below'} its 50-session average, "
                      f"{sl[0] if sl else 'slope not available'}")


def risk_levels(r, args):
    """Candidate stops and what each implies for size. Arithmetic only."""
    entry = args.buy_price or r["close"]
    rows = [("Stop you supplied", args.stop)] if args.stop else []
    for name, l in zip(("Below nearest support", "Below next support"), r["support"]):
        rows.append((name, l["low"]))
    week = r["timeframes"][1]
    if week["average"]:
        rows.append(("20-week EMA", week["average"]))
    return entry, [dict(name=n, stop=v, distance_pct=(entry - v) / entry * 100,
                        sizes=[min(100.0, k / ((entry - v) / entry * 100) * 100) for k in args.risks]
                        if v < entry and not ((entry - v) / entry * 100 < (r["atr_pct"] or 0)) else None)
                   for n, v in rows]


def find_stage(weeks):
    ma = sma([c for _, c in weeks], 30)
    prior, history = None, []
    for i in range(len(weeks)):
        if i < 4 or ma[i] is None or ma[i - 4] is None:
            continue
        trend, pct = slope(ma[:i + 1], 4)
        above = weeks[i][1] > ma[i]
        if above and trend == "rising":
            stage = prior = 2
        elif not above and trend == "falling":
            stage = prior = 4
        else:
            stage = {2: 3, 4: 1}.get(prior)     # None: no clear trend seen yet
        history.append((stage, weeks[i][0], ma[i], trend, pct))
    if not history:
        return dict(stage=None, label="Not available",
                    basis="needs about 34 weeks of prices for a 30-week average and its slope")
    stage, _, avg, trend, pct = history[-1]
    k = len(history) - 1
    while k > 0 and history[k - 1][0] == stage:
        k -= 1
    pos = "above" if weeks[-1][1] > avg else "below"
    return dict(stage=stage,
                label=STAGE_NAMES.get(stage, "Stage 1 or 3 (no clear prior trend in the data)"),
                since=str(history[k][1]), since_is_data_start=k == 0, ma30w=avg,
                basis=f"close {pos} the 30-week average ({avg:,.2f}), which is {trend} "
                      f"({pct:+.1f}% in 4 weeks)")


def analyse(bars, problems, args):
    closes, dates = [b["close"] for b in bars], [b["date"] for b in bars]
    as_of, close = dates[-1], closes[-1]
    series = {n: sma(closes, n) for n in (20, 50, 100, 200)}
    refs = {50: args.ref_50dma, 200: args.ref_200dma}
    dmas = {}
    for n, s in series.items():
        v = s[-1]
        dmas[n] = dict(value=v, distance_pct=(close / v - 1) * 100 if v else None,
                       slope=slope(s, 20),
                       validation=validate(n, v, refs.get(n), args.ref_date, as_of, args.tolerance))
    main, trend = dmas[200], "Not available (fewer than 200 sessions of prices)"
    if main["value"]:
        up, sl = close > main["value"], (main["slope"] or ("slope not available", 0))[0]
        trend = ("Up" if up and sl == "rising" else "Down" if not up and sl == "falling" else "Mixed")
        trend += f": close is {abs(main['distance_pct']):.1f}% {'above' if up else 'below'} the 200 DMA"
        trend += f", which is {sl}" if main["slope"] else "; not enough history for its slope"
    band = max(0.015 * close, 0.5 * atr(bars))
    highs, lows = swings(bars)
    support, resistance = find_levels(bars, highs, lows, band)
    year = [b for b in bars if (as_of - b["date"]).days <= 365]
    stage = find_stage([(monday(d), c) for d, c in args.weekly_closes or
                        resample(bars, monday)])
    if args.ref_stage:
        stage["reference_stage"] = args.ref_stage
        stage["agrees"] = stage["stage"] == args.ref_stage
    weekly = args.weekly_closes or resample(bars, monday)
    monthly = args.monthly_closes or resample(bars, lambda d: d.replace(day=1))
    wc, mc = [c for _, c in weekly], [c for _, c in monthly]
    frames = [timeframe("Monthly", mc, sma(mc, 10), "10-month average", 3, 15),
              timeframe("Weekly", wc, ema(wc, 20), "20-week EMA", 4, 24),
              timeframe("Daily", closes, series[50], "50 DMA", 20, 60)]
    result = dict(
        as_of=str(as_of), sessions=len(bars), first_date=str(dates[0]), source=args.source,
        ref_source=args.ref_source, close=close, trend_200dma=trend, dmas=dmas,
        price_vs_200dma_cross=last_cross(closes, series[200], dates),
        cross_50_200=last_cross(series[50], series[200], dates),
        rsi14=rsi(closes), atr_pct=atr(bars) / close * 100,
        high_52w=max(b["high"] for b in year), low_52w=min(b["low"] for b in year),
        full_year=(as_of - dates[0]).days >= 360,
        support=support, resistance=resistance,
        trendlines=[t for t in (find_trendline(bars, lows, "support", 0.5 * atr(bars)),
                                find_trendline(bars, highs, "resistance", 0.5 * atr(bars))) if t],
        breakouts=find_breakouts(bars), stage=stage, data_problems=problems, timeframes=frames,
        relative=[relative_strength(bars, n, b) for n, b in args.benchmarks],
        risks=args.risks, max_support_gap=args.max_support_gap)
    result["momentum"] = momentum(bars, wc)
    result["entry"], result["risk_levels"] = risk_levels(result, args)
    return result


def money(x):
    return f"₹{x:,.2f}"


def tables(r):
    """Section content as (title, headers, rows); shared by markdown and PDF assembly."""
    dma_rows = []
    for n in (200, 100, 50, 20):
        d, v = r["dmas"][n], r["dmas"][n]["validation"]
        name = f"{n} DMA" + (" (primary)" if n == 200 else "")
        if d["value"] is None:
            dma_rows.append([name, "Not available", "—", "—", v["detail"]])
            continue
        check = v["status"] + f" ({v['detail']})" if n in (50, 200) else \
            "Arithmetic matches TA-Lib" if r["momentum"]["available"] else "Computed, not cross-checked"
        sl = f"{d['slope'][0].capitalize()} ({d['slope'][1]:+.1f}%)" if d["slope"] else "Not enough history"
        dma_rows.append([name, money(d["value"]), f"{d['distance_pct']:+.1f}%", sl, check])

    tf_rows = [[t["name"], t["trend"], t["basis"], f"{t['rsi']:.0f} ({rsi_word(t['rsi'])})"
                if t["rsi"] is not None else "—"] for t in r["timeframes"]]
    rs_rows = [[x["name"], x["reading"] + f": {x['basis']}"] +
               [f"{v:+.1f}" if v is not None else "—" for v in x["relative_return"].values()] +
               [f"{x['from_high_pct']:+.1f}%"] if x.get("ratio") else
               [x["name"], f"Not available: {x['basis']}"] + ["—"] * 5 for x in r["relative"]] or \
              [["—", "Not available: no index prices supplied"] + ["—"] * 5]

    mo = r["momentum"]
    mo_rows = (mo["rows"] or [["TA-Lib indicators", "Not available", mo["reason"]]]) + \
        [["Daily range (ATR 14)", f"{r['atr_pct']:.1f}%", "typical day's movement as a % of price"]]

    level_rows = []
    for name, ls in (("Resistance", r["resistance"][::-1]), ("Support", r["support"])):
        if not ls:
            level_rows.append([name, "None identified in this price history", "—", "—", "—"])
        for l in ls:
            zone = money(l["price"]) if l["high"] - l["low"] < 0.01 else \
                f"{money(l['low'])} to {money(l['high'])}"
            level_rows.append([name, zone, f"{l['distance_pct']:+.1f}%", l["basis"], l["last_tested"]])

    line_rows = []
    for kind in ("support", "resistance"):
        t = next((t for t in r["trendlines"] if t["kind"] == kind), None)
        if not t:
            line_rows.append([kind.capitalize(), "No valid line found", "—", "—", "—"])
        else:
            line_rows.append([f"{t['direction'].capitalize()} {kind}",
                              f"{t['start_date']} to {t['last_touch']}",
                              f"{t['touches']} ({t['strength']})", money(t["value_now"]), t["status"]])

    ev_rows = [[e["date"], e["type"], money(e["level"]), money(e["close"]),
                f"{e['volume_ratio']:.1f}x ({'confirmed' if e['volume_confirmed'] else 'not confirmed'})"
                if e["volume_ratio"] is not None else "—", e["outcome"]]
               for e in r["breakouts"][-4:][::-1]] or \
              [["—", "None in this price history", "—", "—", "—", "—"]]
    return [
        ("Moving averages", ["Average", "Value", "Close vs average", "20-session slope", "Validation"], dma_rows),
        ("Multi-timeframe analysis", ["Timeframe", "Trend", "Basis", "RSI (14)"], tf_rows),
        ("Momentum and trend strength", ["Indicator", "Value", "Reading"], mo_rows),
        ("Relative strength (ratio to index)", ["Against", "Ratio trend", "1M pts", "3M pts", "6M pts",
                                                "1Y pts", "Ratio vs its high"], rs_rows),
        ("Support and resistance", ["Type", "Level or zone", "From close", "Basis", "Last tested"], level_rows),
        ("Trendlines", ["Trendline", "Drawn from", "Touches", "Value today", "Status"], line_rows),
        ("Breakouts and breakdowns", ["Date", "Event", "Level crossed", "Close", "Volume vs 50-day avg", "Outcome"], ev_rows),
    ]


def rsi_word(v):
    return "overbought" if v >= 70 else "oversold" if v <= 30 else "neutral"


def rules(r):
    """The user's risk management rules, with the measurable ones applied to this stock."""
    near, limit = (r["support"] or [None])[0], r["max_support_gap"]
    if near:
        gap = max(0.0, (r["entry"] / near["high"] - 1) * 100)
        zone = f"{money(r['entry'])} is {gap:.1f}% above the nearest support zone " \
               f"({money(near['low'])} to {money(near['high'])})"
        check = f"{zone}, {'beyond' if gap > limit else 'within'} the {limit:g}% limit used here"
    else:
        check = "no support identified in this price history, so this can't be checked"
    week = r["timeframes"][1]["average"]
    trail = "20-week EMA not available" if not week else \
        f"20-week EMA is {money(week)}, {'below' if week < r['close'] else 'above'} the close"
    return [
        ("Don't open a position when price is far above the nearest support", check),
        ("The stop-loss decides the position size", "see the sizing table below"),
        ("Keep the stop-loss in the system, not in your head", "place it as an order with the broker"),
        ("Let price decide the target, not the other way around", "no price target is given here"),
        ("Trail the stop-loss", f"along the 20-week EMA or the immediate support, depending on risk; {trail}"),
        ("Keep emotions in check, preferably out", "decide the stop and size before entering"),
    ]


def sizing(r):
    head = ["Possible stop", "Stop price", "Risk per share"] + \
           [f"Size at {k:g}% capital risk" for k in r["risks"]]
    rows = []
    for l in r["risk_levels"]:
        if l["sizes"] is None and l["distance_pct"] > 0:
            # A stop this near would be hit by noise, and the formula would answer "bet everything".
            rows.append([l["name"], money(l["stop"]), f"{l['distance_pct']:.1f}%: too close, under 1x ATR "
                         f"({r['atr_pct']:.1f}%)"] + ["—"] * len(r["risks"]))
        elif l["sizes"] is None:
            rows.append([l["name"], money(l["stop"]), "Not usable: at or above the buy price"] +
                        ["—"] * len(r["risks"]))
        else:
            rows.append([l["name"], money(l["stop"]), f"{l['distance_pct']:.1f}% ({l['distance_pct'] / r['atr_pct']:.1f}x ATR)"
                         if r["atr_pct"] else f"{l['distance_pct']:.1f}%"] +
                        [f"{x:.1f}%" + (" (capped)" if x >= 100 else "") for x in l["sizes"]])
    return ("Position sizing (% of capital)", head,
            rows or [["None identified", "—", "—"] + ["—"] * len(r["risks"])])


def sizing_note(r):
    return (f"Position size = capital at risk ÷ (buy price − stop-loss) as a % of buy price, using a buy price "
            f"of {money(r['entry'])}. A near stop allows a bigger position; a far stop needs a smaller "
            "one. A stop closer than 1x ATR sits inside a normal day's movement, so no size is given for it. The risk levels are examples to choose between, not a suggestion. A price gap "
            "can cause a larger loss than planned.")


def summary(r):
    """Headline (label, text) pairs shown above the tables."""
    s = r["stage"]
    stage = s["label"]
    if s.get("since"):
        stage += f", {'since at least' if s['since_is_data_start'] else 'since the week of'} {s['since']}"
    stage += f": {s['basis']}"
    if s.get("reference_stage"):
        stage += (f". {r['ref_source']} also shows Stage {s['reference_stage']}" if s["agrees"] else
                  f". {r['ref_source']} classifies it as Stage {s['reference_stage']}, so treat the "
                  "stage as unsettled")
    out = [("Primary trend", r["trend_200dma"])]
    for key, label, fmt in (("price_vs_200dma_cross", "Last 200 DMA crossing", "close moved {} it on {}"),
                            ("cross_50_200", "50/200 DMA cross", "50 DMA moved {} the 200 DMA on {}")):
        if r["dmas"][200]["value"]:
            c = r[key]
            out.append((label, fmt.format(c[1], c[0]) if c else "none in the period covered"))
    trends = [f"{t['name'].lower()} {t['trend'].lower()}" for t in r["timeframes"]]
    same = len({t["trend"] for t in r["timeframes"]}) == 1 and r["timeframes"][0]["trend"] in ("Up", "Down")
    out.append(("Timeframes", ("Aligned: " if same else "Not aligned: ") + ", ".join(trends)))
    out += [(f"Relative strength vs {x['name']}", f"{x['reading']}: {x['basis']}") for x in r["relative"]]
    rs = r["rsi14"]
    span = "52-week range" if r["full_year"] else f"Range since {r['first_date']}"
    out += [("Stage", stage),
            ("RSI (14-day)", f"{rs:.0f}, {rsi_word(rs)}"),
            (span, f"{money(r['low_52w'])} to {money(r['high_52w'])}")]
    return out


def footer(r):
    note = (f"Computed from {r['sessions']} daily prices, {r['first_date']} to {r['as_of']} "
            f"(source: {r['source']}). Levels go stale within days; this describes past prices "
            "and is not a forecast or a recommendation.")
    if r["data_problems"]:
        note += " Data caveats: " + "; ".join(r["data_problems"]) + "."
    return note


def markdown(r):
    out = ["## Technical Analysis", "", f"**As of {r['as_of']}, close {money(r['close'])}.**", ""]
    out += [f"- **{k}**: {v}." for k, v in summary(r)]

    def table(title, head, rows):
        return ["", f"### {title}", "", "| " + " | ".join(head) + " |", "|" + "---|" * len(head)] + \
               ["| " + " | ".join(row) + " |" for row in rows]

    for t in tables(r):
        out += table(*t)
    out += ["", "### Risk management rules", ""] + [f"- **{k}**: {v}." for k, v in rules(r)]
    out += table(*sizing(r)) + ["", sizing_note(r)]
    return "\n".join(out + ["", f"*{footer(r)}*"])


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("prices_csv")
    p.add_argument("--source", required=True, help="where the prices came from, shown in the report")
    p.add_argument("--ref-date", type=date.fromisoformat, help="session the --ref-* averages are for")
    p.add_argument("--ref-50dma", type=float)
    p.add_argument("--ref-200dma", type=float, help="published SIMPLE 200-day average, not an EMA")
    p.add_argument("--ref-stage", type=int, choices=[1, 2, 3, 4])
    p.add_argument("--ref-source", default="the reference source")
    p.add_argument("--tolerance", type=float, default=1.0, help="percent (default 1)")
    p.add_argument("--weekly", help="longer weekly history CSV")
    p.add_argument("--monthly", help="longer monthly history CSV")
    p.add_argument("--benchmark", action="append", default=[], metavar="NAME=CSV",
                   help="index daily prices for the ratio chart; repeatable")
    p.add_argument("--max-support-gap", type=float, default=10.0,
                   help="percent above nearest support counted as 'far' (default 10)")
    p.add_argument("--capital-risk-pct", default=DEFAULT_RISKS,
                   help=f"comma-separated percents of capital at risk (default {DEFAULT_RISKS})")
    p.add_argument("--buy-price", type=float, help="defaults to the latest close")
    p.add_argument("--stop", type=float, help="add the reader's own stop to the sizing table")
    p.add_argument("--json", help="write the full result here")
    p.add_argument("--chart", help="write the annotated price chart PNG here (needs matplotlib)")
    args = p.parse_args()

    try:
        args.risks = [float(x) for x in args.capital_risk_pct.split(",")]
    except ValueError:
        p.error("--capital-risk-pct must be numbers separated by commas")
    if not all(0 < x <= 100 for x in args.risks):
        p.error("--capital-risk-pct values must be above 0 and at most 100")
    for name in ("buy_price", "stop"):
        if getattr(args, name) is not None and getattr(args, name) <= 0:
            p.error(f"--{name.replace('_', '-')} must be positive")
    if not all("=" in b for b in args.benchmark):
        p.error("--benchmark must look like \"Nifty 500=path.csv\"")

    bars, problems = load_bars(args.prices_csv)
    args.weekly_closes = load_longer(args.weekly, bars, "weekly", problems)
    args.monthly_closes = load_longer(args.monthly, bars, "monthly", problems)
    args.benchmarks = [(n, load_closes(f)) for n, f in (b.split("=", 1) for b in args.benchmark)]
    r = analyse(bars, problems, args)
    print(markdown(r))
    if args.json:
        # What the PDF assembly needs, already worded identically to the markdown.
        r["sections"] = dict(summary=summary(r), tables=tables(r), rules=rules(r),
                             sizing=sizing(r), sizing_note=sizing_note(r), footer=footer(r))
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(r, f, indent=2, default=str, ensure_ascii=False)
    if args.chart:
        from charts import technical_chart
        closes = [b["close"] for b in bars]
        technical_chart(args.chart, bars, sma(closes, 50), sma(closes, 200), r)

    age = (datetime.now().date() - bars[-1]["date"]).days
    if age > 7:
        print(f"WARN: latest price is {age} days old — refetch before publishing", file=sys.stderr)
    for msg in problems:
        print(f"WARN: {msg}", file=sys.stderr)
    bad = [n for n in (50, 200) if r["dmas"][n]["validation"]["status"] == "MISMATCH"]
    if bad:
        print(f"FAIL: {', '.join(f'{n} DMA' for n in bad)} disagrees with the reference by more "
              f"than {args.tolerance}% — check for missing bars, an unadjusted split, or an EMA "
              "reference. Do not publish this section until resolved.", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
