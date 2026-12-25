---
name: daily-screener
description: Nightly screen of BSE stocks on daily prices. Ranks them on technical
  analysis, picks the top 10 above a market-cap floor, then runs report-generator on
  each. Invoke explicitly via /research-advisory:daily-screener, $daily-screener or a
  scheduled task; not intended to auto-trigger from plain-language mentions of stocks.
---

# Daily Screener

Technical analysis picks the stocks; `report-generator` does the fundamental analysis.
This skill only decides *which* companies, so report rules stay in that skill.

`S` below is this skill's real directory, and `PY` is `~/.report-generator/venv/bin/python`.
State lives in `~/.report-generator/market/`, never in the plugin. The ranking rules are in
`scripts/screener.py`'s docstring.

## 1. Screen

```
PY -B S/scripts/screener.py update
PY -B S/scripts/screener.py screen
```

- `screen` exiting with code 3 means the latest session is already done (weekend, holiday).
  Stop there and say so. Don't re-run the same reports.
- "Part-finished" means an earlier run was cut off. Go straight to step 3.
- Any `ERROR`: stop and report it. Never pick stocks by hand or from memory instead.

## 2. Pick the top 10

Look up the shortlisted tickers in one call to a connected market-data tool. With TheWrap:
`custom_scan` with `market: in`, `companies: [the shortlist]`,
`columns: ["mcap", "sma50", "sma200", "stage", "surv_asm_lt_stage", "surv_asm_st_stage",
"surv_gsm_stage", "surv_esm_stage"]`, `format: json`, `limit: 100`, following `next` until
every row is in. Save it as `ticker,mcap,sma50,sma200,stage,surveillance` (blank where
missing) to `~/.report-generator/market/figures.csv`, copying the numbers exactly. Write
surveillance as `ASM-LT 4`, `ASM-ST 1`, `GSM 1`, `ESM 2`, or `none`. Then:

```
PY -B S/scripts/screener.py finalize --figures ~/.report-generator/market/figures.csv --mcap-unit rupees
```

Check the unit in the tool's answer: TheWrap's JSON gives market cap in rupees (`"unit":"INR"`)
although its figure list says crore. Copy the number as returned and set `--mcap-unit` to match.

This applies the ₹500 crore floor and drops any stock whose 200 DMA is more than 1% from the
published one. Fewer than 10 qualifying is a valid result: don't loosen a rule to fill up. Stocks under
exchange surveillance are kept but labelled; add `--exclude-surveillance` only if the user
asked for it.

Also save the Nifty 500's daily closes for the past year (`price_history`) as `date,close`
to `~/.report-generator/market/index_nifty500.csv`. One copy serves all the reports.

## 3. Report on each pick, one at a time

Run `screener.py status` and work through the `todo` rows in order. Where the host has
subagents, give each company its own fresh one and wait for it before starting the next, so
ten companies' documents never share one context. For each:

1. Follow `../report-generator/SKILL.md` for that company with the slug `status` shows. A
   company that already has a report takes the normal refresh path, never "from scratch".
2. For its Technical Analysis section use the `prices_daily.csv` already written to
   `~/.report-generator/sources/<slug>/`, with `--source "BSE daily price files"`, the shared
   index file as `--benchmark`, and `ref_sma50`, `ref_sma200` and `ref_stage` from the
   session's file in `~/.report-generator/market/runs/` as the references (`--ref-date` is
   the session date). Add `--weekly` and `--monthly` files only if they already exist and are
   current. Everything else about that section is unchanged.
3. Deliver as `report-generator`'s Step 3 says, only if the user has authorized delivery.
   Caption: `#<rank> <Company>: <list it came from>, RS <n>`, plus the distance above
   support when it is over 10% and the surveillance stage when there is one. State the
   surveillance status in the report's Key Risks too.
4. Only after the report passes `verify_report.py` and is delivered (or saved, when delivery
   isn't authorized): `PY -B S/scripts/screener.py done <ticker>`, adding `--not-sent` when
   delivery wasn't authorized. It re-checks the report, its Key Risks surveillance line and
   the Telegram record, and leaves the pick `todo` if anything is missing. Fix what it names;
   never edit the run file by hand.

If one company fails, leave it `todo`, note why, and go on to the next. If a usage limit
stops the run, the next run resumes from the `todo` rows; once a newer session has been
screened, the older session's unfinished rows are dropped.

`screener.py reject <ticker> --reason "..."` replaces a pick with the next in line. Use it
when the company turns out not to be researchable (for example no filings at all), not
because the fundamentals look poor: a weak company still gets its report.

## 4. Close

State the session date, the 10 picks with the list each came from, which reports were
delivered, and anything dropped, failed or left `todo`. The ranking describes past prices:
no buy/sell calls and no price targets.
