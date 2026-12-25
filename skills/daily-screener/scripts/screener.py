#!/usr/bin/env python3
"""
screener.py — rank BSE stocks on daily prices and pick the night's top 10.

Steps, run in this order (state lives in ~/.report-generator/market/):

    screener.py update                  fetch BSE's daily price files not held yet
    screener.py screen                  rank everything; write a shortlist
    screener.py finalize --figures FILE keep market cap >= 500 crore, pick the top 10
    screener.py reject CODE --reason R  drop a pick, promote the next in line
    screener.py done CODE [--not-sent]  mark a pick's report finished. Refused unless a PDF and
                                        .md newer than the pick exist, pass verify_report.py,
                                        and Telegram confirmed that exact PDF (--not-sent: the
                                        user has not authorized delivery)
    screener.py status                  what is left to do

`screen` exits 3 when the latest session was already fully processed (weekend, holiday, or
a repeat run), which means: nothing to do tonight.

FILE is a CSV of ticker,market_cap,50_dma,200_dma,stage,surveillance, copied from a
market-data tool; --mcap-unit says whether market cap is in crore or rupees. BSE's price file has no market cap. The published 200 DMA must be
within 1% of ours or the stock is dropped: that catches a small bonus issue the split
detection can't see. A stock with no published 200 DMA is kept and marked unverified.
Surveillance is text such as "ASM-LT 4" or "none"; it is shown on each pick, and
--exclude-surveillance drops those stocks instead.

Three lists, each sorted by relative strength (RS), then merged in turn with no repeats:
    near_support   Stage 2, above a rising 200 DMA, RS 70+, at most 10% above support
    breakout       closed above the prior 50-session high within the last 5 sessions on
                   1.5x volume, hasn't fallen back, and is above the 200 DMA
    strong_trend   Stage 2 and above a rising 200 DMA
RS is the percentile (1-99) of 40% 3-month + 30% 6-month + 30% 12-month return among all
eligible stocks. Stage, support and breakouts come from report-generator's
technical_analysis.py, so a pick and its report can't disagree on the rules.

Prices are BSE's own: volumes exclude NSE, and stocks listed only on NSE are not covered.
Splits and bonuses are detected and adjusted; a stock with a jump that doesn't look like
either is left out rather than guessed at.
"""
import argparse
import csv
import io
import json
import os
import re
import sqlite3
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta

HERE = os.path.dirname(os.path.realpath(__file__))
REPORT_SCRIPTS = os.path.join(HERE, "..", "..", "report-generator", "scripts")
sys.path[:0] = [os.path.join(REPORT_SCRIPTS, "helpers"), os.path.join(REPORT_SCRIPTS, "pipeline")]
import send_telegram  # noqa: E402
import technical_analysis as ta  # noqa: E402

HOME = os.environ.get("REPORT_GENERATOR_HOME") or os.path.expanduser("~/.report-generator")
MARKET = os.path.join(HOME, "market")
URL = "https://www.bseindia.com/download/BhavCopy/Equity/BhavCopy_BSE_CM_0_0_0_{:%Y%m%d}_F_0000.CSV"
HISTORY_DAYS = 660                  # calendar days: 200 DMA, 12-month return, 20+ monthly bars
GROUPS = {"A", "B", "X", "XT", "T", "M", "MT"}  # no debt, funds, trusts or Z (non-compliant)
MIN_BARS = 220
MIN_TRADED = 1_000_000              # median value traded a day on BSE, rupees (10 lakh), over 50 and 5 days
CLEAN_RATIOS = (4 / 3, 1.5, 5 / 3, 2, 2.5, 3, 4, 5, 6, 8, 10, 11, 15, 20)
LISTS = ("near_support", "breakout", "strong_trend")


def db():
    os.makedirs(MARKET, exist_ok=True)
    con = sqlite3.connect(os.path.join(MARKET, "prices.sqlite"))
    con.executescript("""
        CREATE TABLE IF NOT EXISTS bars(code TEXT, day TEXT, isin TEXT, open REAL, high REAL,
            low REAL, close REAL, volume REAL, value REAL, PRIMARY KEY(code, day)) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS days(day TEXT PRIMARY KEY, traded INTEGER);
        CREATE TABLE IF NOT EXISTS names(code TEXT PRIMARY KEY, ticker TEXT, name TEXT, grp TEXT);
        CREATE TABLE IF NOT EXISTS slugs(code TEXT PRIMARY KEY, slug TEXT);""")
    return con


def fetch(day):
    """CSV text, or None when BSE has no file for that day (it answers with a web page)."""
    req = urllib.request.Request(URL.format(day), headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            text = r.read().decode("utf-8-sig", errors="replace")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    return text if text.startswith("TradDt,") else None


def store(con, day, text):
    rows, names = [], []
    for x in csv.DictReader(io.StringIO(text)):
        if x["TradDt"] != str(day):
            raise SystemExit(f"ERROR: the file for {day} contains {x['TradDt']}")
        if x["FinInstrmTp"] != "STK" or x["SctySrs"].strip() not in GROUPS or \
                not x["ISIN"].startswith("INE"):
            continue
        o, h, l, c = (float(x[k] or 0) for k in ("OpnPric", "HghPric", "LwPric", "ClsPric"))
        if min(o, h, l, c) <= 0:
            continue
        # The official close is an average and can sit just outside the traded range.
        rows.append((x["FinInstrmId"], str(day), x["ISIN"], o, max(o, h, c), min(o, l, c), c,
                     float(x["TtlTradgVol"] or 0), float(x["TtlTrfVal"] or 0)))
        names.append((x["FinInstrmId"], x["TckrSymb"].strip(), x["FinInstrmNm"].strip(), x["SctySrs"].strip()))
    if len(rows) < 1000:
        raise SystemExit(f"ERROR: only {len(rows)} usable rows for {day}; the file format may have changed")
    con.executemany("INSERT OR REPLACE INTO bars VALUES(?,?,?,?,?,?,?,?,?)", rows)
    # Companies get renamed, so an older file must never overwrite a newer one's names.
    newest = con.execute("SELECT max(day) FROM days WHERE traded=1").fetchone()[0]
    keep = "REPLACE" if newest is None or str(day) >= newest else "IGNORE"
    con.executemany(f"INSERT OR {keep} INTO names VALUES(?,?,?,?)", names)


def update(args):
    con, today = db(), date.today()
    held = {d for d, in con.execute("SELECT day FROM days")}
    # Last week's "no file" answers are retried, in case a file was published late.
    recent = str(today - timedelta(days=7))
    held -= {d for d, in con.execute("SELECT day FROM days WHERE traded=0 AND day>=?", (recent,))}
    want = [today - timedelta(days=n) for n in range(args.days, -1, -1)]
    want = [d for d in want if str(d) not in held]
    added = 0
    for d in want:
        for attempt in (1, 2):
            try:
                text = fetch(d)
                break
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                if attempt == 2:
                    raise SystemExit(f"ERROR: BSE price file for {d} failed twice ({e}). "
                                     f"{added} day(s) saved; run update again to continue.")
                time.sleep(10)
        if text:
            store(con, d, text)
            added += 1
        con.execute("INSERT OR REPLACE INTO days VALUES(?,?)", (str(d), int(bool(text))))
        con.commit()
        time.sleep(1)
    con.execute("DELETE FROM bars WHERE day < ?", (str(today - timedelta(days=HISTORY_DAYS + 30)),))
    con.commit()
    last = con.execute("SELECT max(day) FROM days WHERE traded=1").fetchone()[0]
    print(f"Added {added} session(s). Latest session held: {last}")
    if last and (today - date.fromisoformat(last)).days > 5:
        raise SystemExit("ERROR: the latest session is more than 5 days old")


def adjust(rows):
    """Back-adjust one stock's bars for splits/bonuses. Returns (bars, notes) or (None, why)."""
    factor, out, notes = 1.0, [], []
    for i in range(len(rows) - 1, -1, -1):
        day, isin, o, h, l, c, v, _ = rows[i]
        out.append(dict(date=date.fromisoformat(day), open=o / factor, high=h / factor,
                        low=l / factor, close=c / factor, volume=v * factor))
        if i:
            ratio = rows[i - 1][5] / o
            if ratio > 1.3 or ratio < 0.7:
                big = max(ratio, 1 / ratio)
                clean = min(CLEAN_RATIOS, key=lambda r: abs(big / r - 1))
                tolerance = 0.12 if rows[i - 1][1] != isin else 0.05
                if abs(big / clean - 1) > tolerance:
                    return None, f"unexplained {ratio:.2f}x price jump on {day}"
                factor *= clean if ratio > 1 else 1 / clean
                notes.append(f"{day}: adjusted {clean:g}:1 " + ("split/bonus" if ratio > 1 else "consolidation"))
    return out[::-1], notes


def measure(bars):
    """Everything the three lists need for one stock, or None if it can't be ranked."""
    closes = [b["close"] for b in bars]
    end, close = bars[-1]["date"], closes[-1]
    dma200 = ta.sma(closes, 200)
    sl = ta.slope(dma200, 20)
    if not sl:
        return None
    series = [(b["date"], b["close"]) for b in bars]
    past = [ta.close_on(series, ta.months_back(end, n)) for n in (3, 6, 12)]
    if None in past:
        return None
    r3, r6, r12 = (close / p - 1 for p in past)
    return dict(close=close, dma200=dma200[-1], above200=(close / dma200[-1] - 1) * 100,
                rising=sl[0] == "rising", strength=0.4 * r3 + 0.3 * r6 + 0.3 * r12,
                ret3=r3 * 100, ret12=r12 * 100)


def detail(bars):
    """The slower measures, only needed for stocks already above their 200 DMA."""
    stage = ta.find_stage(ta.resample(bars, ta.monday))["stage"]
    band = max(0.015 * bars[-1]["close"], 0.5 * ta.atr(bars))
    highs, lows = ta.swings(bars)
    support, _ = ta.find_levels(bars, highs, lows, band)
    gap = max(0.0, (bars[-1]["close"] / support[0]["high"] - 1) * 100) if support else None
    recent = {str(b["date"]) for b in bars[-5:]}
    events = [e for e in ta.find_breakouts(bars) if e["type"] == "Breakout" and e["date"] in recent
              and e["volume_confirmed"] and not e["outcome"].startswith("Failed")]
    return dict(stage=stage, support_gap=gap, breakout=events[-1] if events else None)


def slug_for(con, code, name):
    """Reuse the slug an earlier report already has, so its history carries on."""
    row = con.execute("SELECT slug FROM slugs WHERE code=?", (code,)).fetchone()
    if row:
        return row[0]
    cut = len(name) >= 30  # BSE cuts names at 30 characters, often mid-"Limited"
    if cut:
        name = re.sub(r"\s(l|li|lim|limi|limit|limite)$", "", name, flags=re.I)
    clean = re.sub(r"\b(ltd|limited|the)\b\.?", " ", name.lower().replace("&", " and "))
    slug = re.sub(r"[^a-z0-9]+", "_", clean).strip("_")
    cache, squash = os.path.join(HOME, "research_cache"), lambda s: s.replace("_", "")
    same = [s for s in (os.listdir(cache) if os.path.isdir(cache) else []) if squash(s) == squash(slug)
            or cut and squash(s).startswith(squash(slug))]
    if same:
        slug = max(same, key=lambda s: os.path.getmtime(os.path.join(cache, s)))
    con.execute("INSERT INTO slugs VALUES(?,?)", (code, slug))
    con.commit()
    return slug


def run_path(day):
    return os.path.join(MARKET, "runs", f"{day}.json")


def load_run(day=None):
    if day is None:
        folder = os.path.join(MARKET, "runs")
        files = sorted(os.listdir(folder)) if os.path.isdir(folder) else []
        if not files:
            raise SystemExit("ERROR: no run yet; start with `update` then `screen`")
        day = files[-1][:-5]
    with open(run_path(day), encoding="utf-8") as f:
        return json.load(f)


def save_run(run):
    os.makedirs(os.path.join(MARKET, "runs"), exist_ok=True)
    tmp = run_path(run["session"]) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(run, f, indent=2, ensure_ascii=False)
    os.replace(tmp, run_path(run["session"]))


def pending(run):
    return [p for p in run.get("picks", []) if not p["done"]]


def stock_rows(con, code):
    return con.execute("SELECT day,isin,open,high,low,close,volume,value FROM bars WHERE code=? "
                       "ORDER BY day", (code,)).fetchall()


def take_turns(ranked, limit):
    """Next best from each list in turn, no repeats, so no one list crowds out the others."""
    queues = {l: [s for s in ranked if l in s["lists"]] for l in LISTS}
    out, seen = [], set()
    while len(out) < limit and any(queues.values()):
        for l in LISTS:
            while queues[l] and queues[l][0]["code"] in seen:
                queues[l].pop(0)
            if queues[l] and len(out) < limit:
                s = queues[l].pop(0)
                seen.add(s["code"])
                out.append(dict(s, picked_from=l))
    return out


def screen(args):
    con = db()
    session = con.execute("SELECT max(day) FROM days WHERE traded=1").fetchone()[0]
    if not session:
        raise SystemExit("ERROR: no prices held; run `update` first")
    if os.path.exists(run_path(session)) and not args.again:
        run = load_run(session)
        if run.get("picks") is not None:
            left = pending(run)
            if left:
                print(f"Session {session} is part-finished: {len(left)} report(s) left. "
                      "Skip finalize and continue with `status`.")
                return
            print(f"Session {session} was already processed. Nothing to do.")
            sys.exit(3)
    stocks, skipped = [], {"short or patchy history": 0, "thinly traded": 0, "unexplained price jump": 0}
    sessions = [d for d, in con.execute("SELECT day FROM days WHERE traded=1 ORDER BY day")]
    if len(sessions) < MIN_BARS:
        raise SystemExit(f"ERROR: only {len(sessions)} sessions held; {MIN_BARS} are needed. Run `update`.")
    names = {c: (t, n, g) for c, t, n, g in con.execute("SELECT * FROM names")}
    today = [c for c, in con.execute("SELECT code FROM bars WHERE day=?", (session,))]
    for code in today:
        rows = stock_rows(con, code)
        # The last week counts too: a stock locked at its price limit can stop trading overnight.
        if min(statistics.median(r[7] for r in rows[-n:]) for n in (50, 5)) < MIN_TRADED:
            skipped["thinly traded"] += 1
            continue
        # Missing sessions would quietly stretch a "200-day" average.
        if len(rows) < MIN_BARS or sum(r[0] >= sessions[-200] for r in rows) < 195:
            skipped["short or patchy history"] += 1
            continue
        bars, notes = adjust(rows)
        if bars is None:
            skipped["unexplained price jump"] += 1
            continue
        m = measure(bars)
        if m is None:
            skipped["short or patchy history"] += 1
            continue
        ticker, name, group = names[code]
        stocks.append(dict(code=code, ticker=ticker, name=name, group=group, adjustments=notes,
                           bars=bars, **m))
    order = sorted(stocks, key=lambda s: s["strength"])
    for i, s in enumerate(order):
        s["rs"] = 1 + round(98 * i / max(1, len(order) - 1))
    for s in stocks:
        s["lists"] = []
        bars = s.pop("bars")
        if s["above200"] <= 0:
            continue
        s.update(detail(bars))
        uptrend = s["stage"] == 2 and s["rising"]
        if uptrend and s["rs"] >= 70 and s["support_gap"] is not None and s["support_gap"] <= 10:
            s["lists"].append("near_support")
        if s["breakout"]:
            s["lists"].append("breakout")
        if uptrend:
            s["lists"].append("strong_trend")
    ranked = sorted((s for s in stocks if s["lists"]), key=lambda s: (-s["rs"], -s["strength"]))
    counts = {l: sum(l in s["lists"] for s in ranked) for l in LISTS}
    short = take_turns(ranked, args.shortlist)
    save_run(dict(session=session, screened=len(stocks), skipped=skipped, list_sizes=counts,
                  shortlist=short, picks=None))
    print(f"Session {session}: {len(stocks)} stocks ranked, skipped {skipped}")
    print(f"List sizes: {counts}\nShortlist of {len(short)} (look up market cap for these):")
    print(json.dumps([s["ticker"] for s in short]))


def read_figures(path, unit):
    """{ticker: (mcap, sma50, sma200, stage, surveillance)}; blanks become None."""
    def num(x):
        try:
            return float(x)
        except ValueError:
            return None
    out = {}
    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.reader(f):
            vals = [num(x.strip()) for x in row[1:5]]
            if vals and vals[0] is not None:
                out[row[0].strip().upper()] = tuple(vals + [None] * (4 - len(vals)) +
                                                     [row[5].strip() or None if len(row) > 5 else None])
    if not out:
        raise SystemExit("ERROR: no ticker,market_cap,... rows found")
    if unit == "rupees":
        out = {k: (v[0] / 1e7,) + v[1:] for k, v in out.items()}
    # Even the largest listed company is near 20 lakh crore; a wrong unit is 10 million times off.
    middle = statistics.median(v[0] for v in out.values())
    if not 1 <= middle <= 1_000_000:
        raise SystemExit(f"ERROR: median market cap of {middle:,.4g} crore is impossible; check --mcap-unit")
    return out


def make_pick(con, s):
    slug = slug_for(con, s["code"], s["name"])
    folder = os.path.join(HOME, "sources", slug)
    os.makedirs(folder, exist_ok=True)
    bars, _ = adjust(stock_rows(con, s["code"]))
    with open(os.path.join(folder, "prices_daily.csv"), "w", encoding="utf-8") as f:
        f.write("date,open,high,low,close,volume\n")
        for b in bars:
            # Round outwards so a rounded close can't fall outside its own range.
            o, c = round(b["open"], 2), round(b["close"], 2)
            f.write(f"{b['date']},{o},{max(o, c, round(b['high'], 2))},{min(o, c, round(b['low'], 2))},"
                    f"{c},{b['volume']:.0f}\n")
    return dict(s, slug=slug, prices=os.path.join(folder, "prices_daily.csv"), done=False,
                picked_at=datetime.now().isoformat(timespec="seconds"))


def show(run):
    print(f"Top {len(run['picks'])} for session {run['session']}:")
    for i, p in enumerate(run["picks"], 1):
        gap = "no support found" if p["support_gap"] is None else f"{p['support_gap']:.1f}% above support"
        if p["support_gap"] is not None and p["support_gap"] > 10:
            gap += " (beyond the 10% rule)"
        print(f"{i:2}. [{'done' if p['done'] else 'todo'}] {p['name']} ({p['ticker']}, BSE {p['code']}) "
              f"slug={p['slug']} | from {p['picked_from']}, on {'/'.join(p['lists'])} | RS {p['rs']} | "
              f"mcap ₹{p['mcap']:,.0f} cr | {p['above200']:+.1f}% vs 200 DMA "
              f"({'validated' if p['ref_sma200'] else 'unverified'}) | {gap} | "
              f"surveillance: {p['surveillance'] or 'not checked'}")


def finalize(args):
    run, con = load_run(), db()
    if run["picks"] is not None:
        raise SystemExit("ERROR: this session already has its picks; see `status`")
    figures, reserve, unknown, bad = read_figures(args.figures, args.mcap_unit), [], [], []
    for s in run["shortlist"]:
        got = figures.get(s["ticker"].upper(), figures.get(s["code"]))
        if got is None:
            unknown.append(s["ticker"])
            continue
        cap, sma50, sma200, stage, watch = got
        if cap < args.min_mcap:
            continue
        if args.exclude_surveillance and watch != "none":
            bad.append(dict(ticker=s["ticker"], reason=f"surveillance: {watch or 'status unknown'}"))
            continue
        diff = (s["dma200"] / sma200 - 1) * 100 if sma200 else None
        if diff is not None and abs(diff) > 1:
            bad.append(dict(ticker=s["ticker"], reason=f"200 DMA {s['dma200']:.2f} is {diff:+.1f}% from "
                                                       f"the published {sma200:.2f}"))
            continue
        reserve.append(dict(s, mcap=cap, ref_sma50=sma50, ref_sma200=sma200, dma_diff_pct=diff, surveillance=watch,
                            ref_stage=int(stage) if stage else None))
    # Turns are taken again here: the market-cap floor removes far more from some lists.
    reserve.sort(key=lambda s: (-s["rs"], -s["strength"]))
    reserve = take_turns(reserve, len(reserve))
    if len(unknown) > len(run["shortlist"]) / 2:
        raise SystemExit(f"ERROR: no market cap for {len(unknown)} of {len(run['shortlist'])} shortlisted stocks")
    run["picks"] = [make_pick(con, s) for s in reserve[:args.top]]
    run["reserve"], run["mcap_unknown"], run["rejected"] = reserve[args.top:], unknown, bad
    save_run(run)
    show(run)
    if unknown:
        print(f"Left out, market cap not found: {', '.join(unknown)}")
    for b in bad:
        print(f"Dropped {b['ticker']}: {b['reason']}")
    if len(run["picks"]) < args.top:
        print(f"NOTE: only {len(run['picks'])} stocks qualified tonight")


def find_pick(run, code):
    p = next((p for p in run["picks"] or [] if code.upper() in (p["code"], p["ticker"].upper())), None)
    if not p:
        raise SystemExit(f"ERROR: {code} is not one of this session's picks")
    return p


def reject(args):
    run = load_run()
    p = find_pick(run, args.code)
    run["picks"].remove(p)
    run["rejected"].append(dict(ticker=p["ticker"], reason=args.reason))
    if run["reserve"]:
        run["picks"].append(make_pick(db(), run["reserve"].pop(0)))
    save_run(run)
    show(run)


def report_problems(p, session):
    """(problems, pdf) for a pick's saved report. No problems means it is fit to mark done."""
    folder = os.path.join(HOME, "output", p["slug"])
    names = sorted(n for n in (os.listdir(folder) if os.path.isdir(folder) else [])
                   if n.endswith("_report.pdf"))
    if len(names) != 1:
        return [f"expected one *_report.pdf in {folder}, found {len(names)}"], None
    pdf = os.path.join(folder, names[0])
    md = pdf[:-4] + ".md"
    if not os.path.exists(md):
        return [f"{md} is missing"], pdf
    # Runs saved before picked_at existed fall back to the session date.
    since = datetime.fromisoformat(p.get("picked_at") or session).timestamp()
    old = [os.path.basename(f) for f in (pdf, md) if os.path.getmtime(f) < since]
    if old:
        return [f"{', '.join(old)} predates this pick, so the report was not refreshed"], pdf
    checks = [("report", md), ("technicals", md), ("claims", md), ("disclaimer", md), ("gaps", md),
              ("paragraphs", md), ("quotes", md, os.path.join(HOME, "sources", p["slug"])),
              ("surveillance", md, "--status", p.get("surveillance") or "not checked"),
              ("filenames", p["slug"]), ("whitespace", pdf)]
    problems = []
    for c in checks:
        r = subprocess.run([sys.executable, "-B", os.path.join(REPORT_SCRIPTS, "pipeline", "verify_report.py"), *c],
                           capture_output=True, text=True)
        if r.returncode:
            lines = [l for l in r.stdout.splitlines() if l.startswith("FAIL")] or r.stderr.splitlines()[-1:]
            problems.append(f"check `{c[0]}`: {' / '.join(lines)[:300]}")
    return problems, pdf


def done(args):
    run = load_run()
    p = find_pick(run, args.code)
    problems, pdf = report_problems(p, run["session"])
    if pdf and not args.not_sent and not send_telegram.was_delivered(pdf):
        problems.append("Telegram has no confirmed delivery of this exact PDF "
                        "(--not-sent if the user has not authorized delivery)")
    if problems:
        raise SystemExit(f"ERROR: {p['ticker']} stays todo:\n  - " + "\n  - ".join(problems))
    p["delivered"] = not args.not_sent
    p["done"], p["finished_at"] = True, datetime.now().isoformat(timespec="seconds")
    save_run(run)
    print(f"{p['ticker']} done, {len(pending(run))} left")


def status(args):
    run = load_run()
    if run["picks"] is None:
        print(f"Session {run['session']}: screened, waiting for market caps (`finalize`)")
        print(json.dumps([s["ticker"] for s in run["shortlist"]]))
    else:
        show(run)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(required=True)
    a = sub.add_parser("update")
    a.add_argument("--days", type=int, default=HISTORY_DAYS)
    a.set_defaults(fn=update)
    a = sub.add_parser("screen")
    a.add_argument("--shortlist", type=int, default=90)
    a.add_argument("--again", action="store_true", help="redo a session, discarding its picks")
    a.set_defaults(fn=screen)
    a = sub.add_parser("finalize")
    a.add_argument("--figures", required=True)
    a.add_argument("--mcap-unit", choices=("crore", "rupees"), required=True)
    a.add_argument("--min-mcap", type=float, default=500, help="crore (default 500)")
    a.add_argument("--exclude-surveillance", action="store_true", help="drop ASM/GSM/ESM stocks")
    a.add_argument("--top", type=int, default=10)
    a.set_defaults(fn=finalize)
    a = sub.add_parser("reject")
    a.add_argument("code")
    a.add_argument("--reason", required=True)
    a.set_defaults(fn=reject)
    a = sub.add_parser("done")
    a.add_argument("code")
    a.add_argument("--not-sent", action="store_true", help="saved only; delivery was not authorized")
    a.set_defaults(fn=done)
    sub.add_parser("status").set_defaults(fn=status)
    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
