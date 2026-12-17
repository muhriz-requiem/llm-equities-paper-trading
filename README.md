# LLM-driven equities research lab

[![tests](https://github.com/muhriz-requiem/llm-equities-paper-trading/actions/workflows/ci.yml/badge.svg)](https://github.com/muhriz-requiem/llm-equities-paper-trading/actions/workflows/ci.yml)

**The strategy result is negative. This repository publishes it, then measures why —
and rebuilds the research around the answer.**

An overnight equity sleeve: isolated LLM analysts read one data slice each, a
bull/bear debate runs, deterministic risk vetoes gate the outcome, and a sizing
layer places a fractional position before the close, exiting at the next open.
It ran unattended in the cloud against a paper account for a quarter.

It did not make money. Its own two-year backtest says the edge does not survive
transaction costs, and the live record (two round trips, +$0.10 on $1,000) is
consistent with that. The interesting work is what came after: proving *which*
part fails, and testing whether a different bet can be measured at all.

| | |
|---|---|
| Language / runtime | Python 3.12, asyncio pipeline |
| Tests | **701 passing**, ruff clean |
| Execution | GitHub Actions + cron-job.org → Alpaca paper API |
| Measured decisions | 1,222 stored decisions across 12 dates; 475 analysable across 10 |
| Live record | 2 round trips, **+$0.10** on $1,000 |

---

## 1. The v1 result (published 2026-11)

| 2-year backtest, stake 0.20, 10 bps round trip, 28 names | Portfolio | SPY |
|---|---|---|
| Total return | **−5.4%** | +33.8% |
| Sharpe | **−0.40** | 1.23 |
| Max drawdown | −12.8% | −18.6% |

Sharpe here is annualised with `sqrt(252)`, as the artefact stores it, on decision
dates rather than calendar sessions: 299 overnight bets over 1.88 years. On a
comparable basis the sleeve is **−0.32** (159 bets a year) against **+0.99** for
SPY over 466 sessions; `analysis/benchmark_conventions.py` prints both.

**Exposure-matched benchmark (corrected 2026-12-12).** The earlier "0.07
correlation / 0.03 like-for-like" figures compared the sleeve's close-to-open
returns with the index's close-to-close returns; that was a horizon artefact.
Against the index's actual overnight move on the 298 shared decision dates, the
sleeve's correlation is **0.693** (beta **0.724**, t 16.5; R² 0.480) and alpha
is **−7.86 bp/night** (t −2.9). It is a high-beta overnight book that lost to
its own exposure, not an uncorrelated one: cumulative sleeve **−5.28%** against
**+20.12%** for the index at beta-matched exposure. On the 178 one-session-matched
nights alone: correlation 0.654, beta 0.708, alpha −8.16 bp/night.

`data/portfolio_backtest.json`, stake `0.20`, `cost_bps` 10, 299 days, **794
round trips** (1,588 executions), average deployed 53.1%.

| Measure | n | Win rate | Sharpe | Verdict |
|---|---|---|---|---|
| Cost-free BUY side, 2y | 1123 | 0.548 | 0.84 | Kelly 0.086 — an edge, before costs |
| With 16 bps round trip | 1123 | 0.489 | −0.58 | **Kelly `None`, `usable: false`** |
| Portfolio vs SPY | 299 days | — | −0.40 | Loses money |

The signal is real and the signal is not tradable. Round-trip cost is
`spread_bps + 2 × slippage_bps` = 10 + 2(3) = **16 bps** (`src/backtest/costs.py`).

That publication also carries a retraction (`concerns.txt` #13): a favourable
Kelly number was withdrawn because the overnight replay rebuilt its frame with a
lowercase `volume` column, which the signal generator cannot see — pinning
`volume_z` to 0.0 in backtests while live gated on real values. The promoted
stat was measured on a population live would partly have blocked.

## 2. The v2 work: measuring why (2026-12)

Rather than tune parameters, the sleeve was instrumented. Three measurements,
each with a written decision rule *before* the data was looked at.

**The overlay adds nothing.** Rank IC per date, **10 dates / 475 analysable
decisions** (1,222 stored; degraded passes dropped), returns market-relative
(`analysis/decision_audit_v2.py`, verified 2026-12-08):

| score | mean IC | t |
|---|---|---|
| analyst ensemble | −0.037 | −0.33 |
| debate (bull/bear) | −0.043 | −0.31 |
| quant −z (the entry trigger) | +0.058 | +0.40 |

**And it leans the wrong way.** The ensemble is a low-volatility tilt that argues
with the gate that produces the trades:

| per-date correlation | mean | t |
|---|---|---|
| ensemble vs `daily_vol` | −0.367 | −6.06 |
| ensemble vs `−z` | −0.349 | −8.15 |
| debate vs `−z` | −0.435 | −8.27 |

Confidence-weighting or dropping information-free reports does not help
(−0.046, flat across a 0.05–0.30 confidence floor), and conditional on
volatility the ensemble contributes −0.022 (t = −0.32). That explains a fact
that had looked like a bug: only **7 of 10** quant BUY signals were ever
approved.

**The hypothesis layer fails too.** A separate probe asked the model for
falsifiable, mechanically checkable predicates over a fixed feature vocabulary,
then scored them out of sample on a 3-year panel (36,261 rows, 711 dates,
no look-ahead), with a permutation control for the 30-claim multiple-testing
problem: **0 of 19 eligible claims** reached |t| > 2 on the held-out slice; the
largest absolute statistic (1.70, and negative in direction) sat *below* the
median of the shuffled null (1.84).

**The constraint is the number of independent dates, not intelligence.** The
quant BUY is rare (10 of 475 name-days; the backtest averaged 2.66 positions a
night, 794 round trips over 299 dates). A positive-control simulation on the
observed ten analysis dates shows the design has ~80% power to detect a rank IC
of **0.35** and ~40% power at 0.20; the 80%-power minimum detectable IC is
**0.35**. The earlier "1,800 nights" heuristic is retired: it used the wrong
constant for t = 2, an assumed 5 bps edge below the measured 8.1 bps gross edge,
and a $90-notional illustration. The trade-count form gives ~3,600 trades for
t = 2 and ~8,900 for 80% power at 5 bps — but the net edge is negative at both
10 and 16 bps, so a trade count cannot be powered for a negative edge. The system
could not learn at the rate it traded.

## 3. Reliability work that the measurements depended on

A green run and a working strategy are unrelated facts, so the runs themselves
were hardened:

- fractional sell quantities truncate to 9 dp (`ROUND_DOWN`) — a 6 dp round-up
  caused a `403 insufficient qty` that held a position for 16 days;
- entry timing moved to 20 minutes before the close, with the dispatch retimed
  to match (a 10-minute deep analysis must finish inside the window);
- the entry loop **latches after one completed pass that places no orders** —
  it previously re-ran the full 51-name analysis on every 60-second wake
  (four passes in 17 minutes), which both cost money and double-counted rows in
  the audit;
- a degraded pass (every report a fail-open sentinel) does *not* latch, so a
  transient provider outage can still recover.

## 4. What the repo contains

```
src/            pipeline, agents, broker, data, backtest, pairs
tests/          701 tests; every reliability fix is pinned
analysis/       measurement, not trading
  decision_audit_v2.py    joins stored decisions to realised returns
  incremental_test.py     does the overlay survive its own factor exposure?
  panel_build.py          3-year feature/label panel, no look-ahead
  hypothesis_probe.py     LLM hypotheses, scored out of sample
deploy/         cron-job.org, GitHub Actions, Cloudflare Workers notes
data/           the pinned backtest stats the README quotes
```

## 5. Reproducing

```bash
python -m pip install -r requirements.txt
python -m pytest tests -q          # 701 passed, no keys needed

# measurement (the slim public decision store ships with the repo)
python analysis/decision_audit_v2.py --store data/decisions_public.sqlite3
python analysis/incremental_test.py
python analysis/panel_build.py     # ~90 s, yfinance only
python analysis/hypothesis_probe.py --offline
```

`data/decisions_public.sqlite3` is the 1,222 stored decisions reduced to the
fields the audit uses (ticker, quant features, analyst stances/confidences,
debate winner, approval, regime timestamp). It reproduces every published IC
and correlation; the forward returns come from Yahoo, so the measurement does
not depend on trusting the author's summary.

The live pipeline needs `ALPACA_API_KEY` / `ALPACA_SECRET_KEY` and (for the LLM
roles) an OpenAI-compatible endpoint; see `.env.example`. Nothing secret is
tracked, and the paper account is keyed read-only in every measurement script.

## 6. Timeline

| stage | what happened |
|---|---|
| v1 (Nov 2026) | pipeline built, backtested honestly, published as a negative result; a favourable stat retracted when backtest and live were found to disagree |
| v2 (Dec 2026) | overlay measured and found uninformative and anti-correlated; hypothesis layer tested and rejected; reliability fixes pinned by tests; decision rule written down |
| next | the overnight gap is retired as a research vehicle. Industry desks — narrow baskets, persistent dossiers, falsifiable forecasts scored out of sample — under a pre-registered protocol |

## 7. What this is not

Not investment advice, not a profitable strategy, and not a claim that LLMs
cannot analyse markets. It is a claim that *this* design — a public technical
signal on liquid mega-caps, with an LLM overlay asked for a stance — has no
measurable edge after costs, and that the honest response is to measure a
different question rather than optimise this one.

The companion claim is methodological: a negative result is only worth
publishing if the measurement could have said yes. Hence the written decision
rules, the permutation controls, and the tests that pin each reliability fix.
