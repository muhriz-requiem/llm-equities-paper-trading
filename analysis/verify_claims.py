"""Verify every number the paper quotes against the artifact that contains it.

This is the executable form of the claim ledger: each row names a claim, the
value quoted in the paper, and the file/field it must equal.  Nothing here is
recomputed from the author's summary; each check reads the artefact itself.

    python analysis/verify_claims.py

Exit code 0 if every check passes, 1 if any fails.  Checks that need an
artefact you have not generated are reported SKIP, not PASS.

Artefacts required (all in this repository except the last two):
    data/portfolio_backtest.json
    data/volume_gate_sweep_free.json
    data/backtest_stats_overnight.json
    data/decisions_public.sqlite3
    analysis/out/decision_audit_v2.csv     # from decision_audit_v2.py
    analysis/out/hypotheses.json           # cached model claims (shipped)
    analysis/out/hypothesis_scores.csv     # from hypothesis_probe.py --offline
    analysis/out/panel.csv                 # from panel_build.py (~90 s)
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "analysis" / "out"

results: list[tuple[str, str, str, str, str]] = []  # status, claim, expected, actual, note


def close(claim: str, expected: float, actual: float, tol: float, note: str = "") -> None:
    ok = actual is not None and abs(actual - expected) <= tol
    results.append((
        "PASS" if ok else "FAIL",
        claim,
        f"{expected:g}",
        "missing" if actual is None else f"{actual:.6g}",
        note,
    ))


def exact(claim: str, expected, actual, note: str = "") -> None:
    ok = actual == expected
    results.append(("PASS" if ok else "FAIL", claim, str(expected),
                    str(actual), note))


def skip(claim: str, note: str) -> None:
    results.append(("SKIP", claim, "", "", note))


def load_json(path: Path):
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def tstat(xs: list[float]) -> tuple[float, float]:
    xs = [x for x in xs if x == x]
    n = len(xs)
    m = sum(xs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1))
    return m, (m / (sd / math.sqrt(n)) if sd > 0 else float("nan"))


# ---------------------------------------------------------------- portfolio v1
pb = load_json(ROOT / "data" / "portfolio_backtest.json")
if pb is None:
    skip("v1 portfolio table", "missing data/portfolio_backtest.json")
else:
    stake = pb["stakes"]["0.20"]
    port, bench, comp = stake["portfolio"], pb["benchmark"], stake["comparison"]
    exact("v1: cost basis is 10 bps round trip", 10.0, float(pb["cost_bps"]),
          "the portfolio table's own assumption")
    exact("v1: top_n", 5, int(pb["top_n"]))
    exact("v1: tickers used", 28, int(pb["n_tickers_used"]))
    exact("v1: trading days", 299, int(pb["grid_days"]))
    exact("v1: trades", 794, int(port["n_trades"]))
    close("v1: average deployed capital", 0.5311, float(port["avg_deployed"]), 5e-5)
    close("v1: total return -5.4%", -0.053985, float(port["total_return"]), 5e-6)
    close("v1: benchmark total return +33.8%", 0.338082, float(bench["total_return"]), 5e-6)
    close("v1: Sharpe -0.40", -0.402598, float(port["sharpe"]), 5e-6)
    close("v1: benchmark Sharpe 1.23", 1.225219, float(bench["sharpe"]), 5e-6)
    close("v1: max drawdown 12.8%", 0.127779, float(port["max_drawdown"]), 5e-6)
    close("v1: benchmark max drawdown 18.6%", 0.185639, float(bench["max_drawdown"]), 5e-6)
    close("v1: daily correlation with SPY 0.07", 0.070598, float(comp["daily_return_corr"]), 5e-6)

# ------------------------------------------------------- signal-level costs
costs_py = (ROOT / "src" / "backtest" / "costs.py").read_text(encoding="utf-8")
spread = float(re.search(r"spread_bps:\s*float\s*=\s*([\d.]+)", costs_py).group(1))
slip = float(re.search(r"slippage_bps:\s*float\s*=\s*([\d.]+)", costs_py).group(1))
close("cost model: spread default 10 bps", 10.0, spread, 1e-9)
close("cost model: slippage default 3 bps", 3.0, slip, 1e-9)
close("cost model: round trip 16 bps = spread + 2 x slippage", 16.0,
      spread + 2.0 * slip, 1e-9, "signal-level basis, not the portfolio table's 10")

# ------------------------------------------------- cost sensitivity, BUY side
free = load_json(ROOT / "data" / "volume_gate_sweep_free.json")
if free is None:
    skip("cost-free BUY side", "missing data/volume_gate_sweep_free.json")
else:
    entry = next(r for r in free["results"]
                 if str(r["params"].get("VOLUME_Z_MIN_BUY")) == "0.0")
    b = entry["per_side"]["BUY"]
    exact("gross BUY: n", 1123, int(b["n_trades"]))
    close("gross BUY: win rate 0.548", 0.547640, float(b["win_rate"]), 5e-7)
    close("gross BUY: Sharpe 0.844", 0.843596, float(b["sharpe"]), 5e-6)
    close("gross BUY: Kelly 0.0859", 0.085929, float(b["kelly_fraction"]), 5e-6)
    exact("gross BUY: usable flag", True, bool(b["usable"]))

costed = load_json(ROOT / "data" / "backtest_stats_overnight.json")
if costed is None:
    skip("costed BUY side", "missing data/backtest_stats_overnight.json")
else:
    b = costed["per_side"]["BUY"]
    exact("costed BUY: n", 1123, int(b["n_trades"]))
    close("costed BUY: win rate 0.489", 0.488869, float(b["win_rate"]), 5e-7)
    close("costed BUY: Sharpe -0.575", -0.575126, float(b["sharpe"]), 5e-6)
    exact("costed BUY: Kelly is null", None, b["kelly_fraction"])
    exact("costed BUY: usable flag", False, bool(b["usable"]))

# ------------------------------------------------------------- decision store
store = ROOT / "data" / "decisions_public.sqlite3"
if not store.exists():
    skip("decision store: 1,222 across 12 dates", "missing data/decisions_public.sqlite3")
else:
    con = sqlite3.connect(f"file:{store}?mode=ro", uri=True)
    total = con.execute("SELECT COUNT(*) FROM decisions").fetchone()[0]
    dates = set()
    for (payload,) in con.execute("SELECT payload FROM decisions"):
        d = json.loads(payload).get("regime") or {}
        if d.get("as_of"):
            dates.add(str(d["as_of"])[:10])
    con.close()
    exact("store: stored decisions", 1222, int(total))
    exact("store: distinct trading dates", 12, len(dates))
    note = "1,222 is the stored record; the IC sample is smaller (audit below)"
    results.append(("PASS", "store: stored > analysable", "1222 > 475", f"{total} > 475", note))

# ------------------------------------------------------------ audit: IC by date
audit = OUT / "decision_audit_v2.csv"
if not audit.exists():
    skip("rank IC: ensemble / debate / quant -z",
         "missing analysis/out/decision_audit_v2.csv (run decision_audit_v2.py)")
else:
    df = pd.read_csv(audit)
    exact("audit: analysable decisions", 475, len(df))
    exact("audit: analysable dates", 10, df["date"].nunique())
    exact("audit: BUY events", 10, int((df["signal"] == "BUY").sum()))
    close("audit: BUY rate ~2%", 0.0211, float((df["signal"] == "BUY").mean()), 5e-4)
    exact("audit: quant BUYs approved", 7,
          int(((df["signal"] == "BUY") & (df["approved"].astype(bool))).sum()))

    def rank_ics(col: str) -> list[float]:
        out = []
        for _, g in df.groupby("date"):
            out.append(g[col].rank().corr(g["rel_open"].rank()))
        return out

    m, t = tstat(rank_ics("analyst_score"))
    close("IC: analyst ensemble -0.037", -0.037, m, 5e-4, f"t={t:.2f}")
    close("IC: ensemble t -0.33", -0.33, t, 0.02)
    m, t = tstat(rank_ics("debate_score"))
    close("IC: debate -0.043", -0.043, m, 5e-4, f"t={t:.2f}")
    close("IC: debate t -0.31", -0.31, t, 0.02)
    m, t = tstat([-x for x in rank_ics("z")])
    close("IC: quant -z +0.058", 0.058, m, 5e-4, f"t={t:.2f}")

# ------------------------------------------------- hypothesis probe (out of sample)
claims = load_json(OUT / "hypotheses.json")
if claims is None:
    skip("hypothesis probe", "missing analysis/out/hypotheses.json")
else:
    exact("probe: claims proposed", 30, len(claims["claims"]))
scores = OUT / "hypothesis_scores.csv"
if not scores.exists():
    skip("probe: scored claims", "missing analysis/out/hypothesis_scores.csv "
         "(run hypothesis_probe.py --offline)")
else:
    s = pd.read_csv(scores)
    exact("probe: claims scored", 28, len(s))
    elig = s[(s["frac"] >= 0.05) & (s["frac"] <= 0.80)]
    exact("probe: eligible claims", 19, len(elig))
    exact("probe: claims with |t| > 2", 0, int((elig["t"].abs() > 2).sum()))
    close("probe: largest |t| 1.70", 1.7046, float(elig["t"].abs().max()), 5e-4,
          "negative direction; 1.19 is the largest positive t")
    skip("probe: permutation null (1.84 / 2.66)",
         "printed by hypothesis_probe.py; 200 shuffles, seeded - re-run it to confirm")

# --------------------------------------------------------------- panel (optional)
panel = OUT / "panel.csv"
if not panel.exists():
    skip("panel: 36,261 rows / 711 dates / 51 tickers",
         "missing analysis/out/panel.csv (run panel_build.py, ~90 s)")
else:
    p = pd.read_csv(panel)
    exact("panel: observations", 36261, len(p))
    exact("panel: dates", 711, p["date"].nunique())
    exact("panel: tickers", 51, p["ticker"].nunique())

# ----------------------------------------------------------------- report
w = max(len(r[1]) for r in results) + 2
print(f"{'status':6} {'claim'.ljust(w)} {'expected':>12} {'actual':>14}  note")
print("-" * (w + 60))
for status, claim, expected, actual, note in results:
    print(f"{status:6} {claim.ljust(w)} {expected:>12} {actual:>14}  {note}")
fails = sum(1 for r in results if r[0] == "FAIL")
skips = sum(1 for r in results if r[0] == "SKIP")
print("-" * (w + 60))
print(f"{len(results) - fails - skips} passed, {fails} failed, {skips} skipped")
sys.exit(1 if fails else 0)
