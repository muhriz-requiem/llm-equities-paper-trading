"""Decision audit v2: does the analyst/debate overlay add anything over quant?

Read-only. No LLM calls, no broker calls.

Fixes over v1
-------------
* Filter placeholders per ROW, not per pass (a day with 3 missing reports out of
  357 is a healthy day; dropping it threw away half the sample).
* Report returns RELATIVE TO SPY for the same window.  Pooled absolute returns
  mostly measure which way the market went on those six days.
* Rank IC per date (does this analyst's stance sort the cross-section?) averaged
  across dates with a t-stat.  With ~50 names/date this is far better powered
  than pooled cohort means over a handful of dates.

Estimand: mean after-cost forward return, and per-date rank IC, for the bet the
sleeve actually makes -- decision-day close -> next session open.
"""
from __future__ import annotations

import json
import math
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

import pandas as pd
import yfinance as yf

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "analysis" / "out"
OUT.mkdir(parents=True, exist_ok=True)

STANCE = {"bullish": 1.0, "neutral": 0.0, "bearish": -1.0}
DEBATE = {"bull": 1.0, "undecided": 0.0, "bear": -1.0}
ANALYSTS = ("fundamental", "technical", "sentiment", "macro",
            "insider", "institutional", "options_flow", "flow")

#: A report below this confidence, or quoting a NO-DATA / unavailable marker, is
#: treated as carrying no information.  0.15 is the default; the audit sweeps it
#: so the result cannot be a threshold artifact.
INFO_FREE_CONF = 0.15


def info_free(rep: dict, floor: float = INFO_FREE_CONF) -> bool:
    txt = json.dumps(rep)
    if "NO-DATA" in txt or "unavailable this run" in txt:
        return True
    try:
        return float(rep.get("confidence") or 0.0) < floor
    except (TypeError, ValueError):
        return True


def ensemble_score(reports: dict, weighted: bool, drop: bool,
                   floor: float = INFO_FREE_CONF) -> float | None:
    """Mean stance sign, optionally confidence-weighted and info-free filtered."""
    vals: list[tuple[float, float]] = []
    for a in ANALYSTS:
        rep = reports.get(a)
        if not rep:
            continue
        sign = STANCE.get(rep.get("stance"))
        if sign is None:
            continue
        if drop and info_free(rep, floor):
            continue
        try:
            conf = float(rep.get("confidence") or 0.0)
        except (TypeError, ValueError):
            conf = 0.0
        vals.append((sign, conf))
    if not vals:
        return None
    if weighted:
        w = sum(c for _, c in vals)
        return sum(s * c for s, c in vals) / w if w > 0 else None
    return sum(s for s, _ in vals) / len(vals)


def read_env() -> dict[str, str]:
    """Read .env when present; absent is fine (defaults are used)."""
    path = ROOT / ".env"
    if not path.exists():
        return {}
    env = {}
    for line in path.read_text(errors="replace").splitlines():
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k, v = s.split("=", 1)
            env[k.strip()] = v.strip()
    return env


def load_store(path: Path) -> sqlite3.Connection:
    if not path.exists():
        raise SystemExit(
            f"missing decision store: {path}\n"
            "Pass --store PATH (any sqlite file with a `decisions` table).\n"
            "In the private pipeline the store is fetched from the cloud-state "
            "branch first; this public snapshot ships without live state."
        )
    return sqlite3.connect(path)


def placeholder(rep) -> bool:
    return "unavailable this run" in json.dumps(rep)


def load_rows(con: sqlite3.Connection) -> list[dict]:
    out = []
    for rid, payload in con.execute("SELECT id, payload FROM decisions ORDER BY id"):
        d = json.loads(payload)
        as_of = str((d.get("regime") or {}).get("as_of") or "")[:19]
        reports = d.get("reports") or {}
        real = {k: v for k, v in reports.items() if not placeholder(v)}
        quant = d.get("quant") or {}
        veto = d.get("veto") or {}
        debate = d.get("debate") or {}
        out.append({
            "id": rid, "as_of": as_of, "date": as_of[:10], "ticker": d.get("ticker"),
            "signal": quant.get("signal"), "z": quant.get("z_score"),
            "daily_vol": quant.get("daily_vol"), "price": quant.get("reference_price"),
            "reports": real, "n_real": len(real), "n_ph": len(reports) - len(real),
            "debate": debate.get("winner"), "approved": veto.get("approved"),
            "orders": d.get("orders") or [],
        })
    return out


def pick_passes(rows: list[dict]) -> tuple[list[dict], pd.DataFrame]:
    """One pass per date: the as_of group with the fewest placeholder rows."""
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in rows:
        if r["date"] and not r["as_of"].startswith("None"):
            groups[(r["date"], r["as_of"])].append(r)

    chosen, log = [], []
    by_date: dict[str, list[tuple[str, list[dict]]]] = defaultdict(list)
    for (date, as_of), grp in groups.items():
        by_date[date].append((as_of, grp))
    for date in sorted(by_date):
        candidates = by_date[date]
        good = [(a, g) for a, g in candidates
                if len(g) >= 20 and sum(x["n_ph"] for x in g) <= 0.2 * len(g)]
        if not good:
            worst = min(candidates, key=lambda x: sum(r["n_ph"] for r in x[1]))
            log.append({"date": date, "as_of": worst[0], "rows": len(worst[1]),
                        "ph_rows": sum(r["n_ph"] for r in worst[1]), "kept": False})
            continue
        as_of, grp = max(good, key=lambda x: len(x[1]))
        kept_rows = [r for r in grp if r["n_ph"] == 0]
        chosen.extend(kept_rows)
        log.append({"date": date, "as_of": as_of, "rows": len(grp),
                    "ph_rows": sum(r["n_ph"] for r in grp), "kept": True,
                    "used": len(kept_rows)})
    return chosen, pd.DataFrame(log)


def fetch(tickers, start, end) -> dict[str, pd.DataFrame]:
    data = yf.download(sorted(set(tickers)), start=start, end=end,
                       auto_adjust=False, progress=False, group_by="ticker", threads=True)
    out = {}
    for t in sorted(set(tickers)):
        try:
            df = data[t].dropna(how="all") if isinstance(data.columns, pd.MultiIndex) else data
        except KeyError:
            continue
        if df is not None and not df.empty:
            out[t] = df
    return out


def join(rows, prices, benchmark) -> list[dict]:
    def fwd(df, date):
        idx = list(df.index)
        pos = max((i for i, ts in enumerate(idx) if ts.normalize() <= date), default=None)
        if pos is None or pos + 1 >= len(idx):
            return None
        c0 = float(df.iloc[pos]["Close"])
        o1 = float(df.iloc[pos + 1]["Open"])
        c1 = float(df.iloc[pos + 1]["Close"])
        if not all(map(math.isfinite, (c0, o1, c1))) or c0 <= 0:
            return None
        return o1 / c0 - 1.0, c1 / c0 - 1.0

    bench = {}
    for r in rows:
        d = pd.Timestamp(r["date"])
        if r["date"] not in bench:
            bench[r["date"]] = fwd(prices["SPY"], d)

    kept, missing = [], Counter()
    for r in rows:
        df = prices.get(r["ticker"])
        f = fwd(df, pd.Timestamp(r["date"])) if df is not None else None
        b = bench.get(r["date"])
        if f is None or b is None:
            missing[r["ticker"]] += 1
            continue
        r = dict(r)
        r["ret_open"], r["ret_close"] = f
        r["spy_open"], r["spy_close"] = b
        r["rel_open"] = r["ret_open"] - b[0]
        r["rel_close"] = r["ret_close"] - b[1]
        kept.append(r)
    if missing:
        print("  missing forward bars:", dict(missing.most_common(8)))
    return kept


def tstat(xs: list[float]) -> tuple[float, float]:
    n = len(xs)
    if n < 2:
        return float("nan"), float("nan")
    m = sum(xs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1))
    return m, (m / (sd / math.sqrt(n)) if sd > 0 else float("nan"))


def line(name: str, xs: list[float], scale=1e4, fmt: str = "bp") -> None:
    m, t = tstat(xs)
    print(f"  {name:<28s} days={len(xs):3d}  mean={m*scale:+8.3f}{fmt}  t={t:+5.2f}")


def rank_ic(df: pd.DataFrame, score_col: str, ret_col: str) -> list[float]:
    out = []
    for date, g in df.groupby("date"):
        g = g[[score_col, ret_col]].dropna()
        if len(g) >= 10 and g[score_col].nunique() >= 3:
            out.append(g[score_col].rank().corr(g[ret_col].rank()))
    return [x for x in out if x is not None and math.isfinite(x)]


def main() -> None:
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--store", type=Path, default=ROOT / "data" / "decisions.sqlite3",
                    help="sqlite file with a `decisions` table")
    args = ap.parse_args()

    env = read_env()
    rt_bps = float(env.get("SPREAD_BPS", 2)) + 2 * float(env.get("SLIPPAGE_BPS", 7))
    print(f"round-trip cost model: {rt_bps:.1f}bp\n")

    rows = load_rows(load_store(args.store))
    print(f"stored decisions: {len(rows)}")
    clean, log = pick_passes(rows)
    print("\npass selection:")
    print(log.to_string(index=False))
    dates = sorted({r["date"] for r in clean})
    print(f"\nusing {len(dates)} dates, {len(clean)} decisions\n")

    start = (pd.Timestamp(dates[0]) - pd.Timedelta(days=10)).date().isoformat()
    end = (pd.Timestamp(dates[-1]) + pd.Timedelta(days=10)).date().isoformat()
    prices = fetch([r["ticker"] for r in clean] + ["SPY"], start, end)
    joined = join(clean, prices, "SPY")
    print(f"joined: {len(joined)} of {len(clean)}\n")
    if not joined:
        return

    for r in joined:
        r["analyst_score"] = ensemble_score(r["reports"], weighted=False, drop=False)
        r["debate_score"] = DEBATE.get(r["debate"], 0.0)
    df = pd.DataFrame([{k: v for k, v in r.items() if k not in ("reports", "orders")}
                       for r in joined])
    df.to_csv(OUT / "decision_audit_v2.csv", index=False)
    print(f"raw join -> {OUT / 'decision_audit_v2.csv'}\n")

    per_date = defaultdict(list)
    for r in joined:
        per_date[r["date"]].append(r["rel_open"])

    print("=== baseline: what a random name did, relative to SPY (close->open) ===")
    line("all decisions", [sum(v) / len(v) for v in per_date.values()])
    line("all decisions net of cost",
         [sum(v) / len(v) - rt_bps / 1e4 for v in per_date.values()])

    print("\n=== rank IC by date (stance score vs SPY-relative return) ===")
    ic_all = rank_ic(df, "analyst_score", "rel_open")
    line("analyst ensemble", ic_all, scale=1.0, fmt="")
    ic_d = rank_ic(df, "debate_score", "rel_open")
    line("debate", ic_d, scale=1.0, fmt="")
    df["neg_z"] = -pd.to_numeric(df["z"], errors="coerce")
    ic_z = rank_ic(df, "neg_z", "rel_open")
    line("quant -z (mean-revert)", ic_z, scale=1.0, fmt="")

    for a in ANALYSTS:
        df[f"sc_{a}"] = [
            (STANCE.get((r["reports"].get(a) or {}).get("stance"), None)
             or 0.0) * float((r["reports"].get(a) or {}).get("confidence") or 0.0)
            if (r["reports"].get(a) or {}).get("stance") else None
            for r in joined
        ]
        ics = rank_ic(df, f"sc_{a}", "rel_open")
        if ics:
            line(a, ics, scale=1.0, fmt="")

    # -- before/after: does fixing the weighting change the verdict? ----------
    print("\n=== ensemble variants (same dates, same forward returns) ===")
    variants = [
        ("equal-weight, all (baseline)", False, False),
        ("equal-weight, no info-free", False, True),
        ("conf-weighted, all", True, False),
        ("conf-weighted, no info-free", True, True),
    ]
    vd = pd.DataFrame({"date": [r["date"] for r in joined],
                       "rel_open": [r["rel_open"] for r in joined],
                       "analyst_score": [r["analyst_score"] for r in joined],
                       "debate_score": [r["debate_score"] for r in joined]})
    print(f"  {'variant':<32s} {'rows':>5s} {'days':>5s} {'IC':>7s} "
          f"{'sd':>6s} {'t':>6s} {'IC>0':>6s}")
    ic_cache: dict[str, list[float]] = {}
    for name, w, d in variants:
        vd[name] = [ensemble_score(r["reports"], weighted=w, drop=d) for r in joined]
        ics = rank_ic(vd, name, "rel_open")
        ic_cache[name] = ics
        rows_used = int(vd[name].notna().sum())
        if ics:
            m, t = tstat(ics)
            sd = (sum((x - m) ** 2 for x in ics) / (len(ics) - 1)) ** 0.5 if len(ics) > 1 else float("nan")
            pos = sum(1 for x in ics if x > 0) / len(ics)
            print(f"  {name:<32s} {rows_used:5d} {len(ics):5d} {m:+7.3f} "
                  f"{sd:6.3f} {t:+6.2f} {100*pos:5.0f}%")
        else:
            print(f"  {name:<32s} {rows_used:5d}     0   n/a")

    print("\n  floor sensitivity (conf-weighted + info-free dropped):")
    for floor in (0.05, 0.10, 0.15, 0.20, 0.30):
        col = f"cw_drop_{floor}"
        vd[col] = [ensemble_score(r["reports"], weighted=True, drop=True, floor=floor)
                   for r in joined]
        ics = rank_ic(vd, col, "rel_open")
        if ics:
            m, t = tstat(ics)
            print(f"    floor={floor:.2f}  rows={int(vd[col].notna().sum()):3d}  "
                  f"IC={m:+.3f}  t={t:+.2f}")

    print("\n  per-date IC, baseline vs best variant:")
    best = max(ic_cache, key=lambda k: abs(sum(ic_cache[k]) / max(1, len(ic_cache[k]))))
    print(f"    best by |mean IC|: {best}")
    for date, g in vd.groupby("date"):
        b = g[["analyst_score", "rel_open"]].dropna()
        c = g[[best, "rel_open"]].dropna()
        ib = b["analyst_score"].rank().corr(b["rel_open"].rank()) if len(b) >= 10 else float("nan")
        ic = c[best].rank().corr(c["rel_open"].rank()) if len(c) >= 10 else float("nan")
        print(f"    {date}  n={len(g):3d}  baseline={ib:+.3f}  {best}={ic:+.3f}")

    # Is the within-day ordering just a market-direction exposure?  If the IC
    # flips with the sign of the SPY overnight move, the ensemble is a beta bet
    # dressed as alpha, and no reweighting will fix it.
    print("\n  hidden-exposure check: per-date IC vs SPY overnight move")
    spy_by_date = {r["date"]: r["spy_open"] for r in joined}
    pairs = []
    for date, g in vd.groupby("date"):
        b = g[["analyst_score", "rel_open"]].dropna()
        if len(b) < 10:
            continue
        pairs.append((date, spy_by_date[date],
                      b["analyst_score"].rank().corr(b["rel_open"].rank())))
    for date, spy, ib in pairs:
        print(f"    {date}  spy_open={spy*1e4:+7.1f}bp  IC={ib:+.3f}")
    if len(pairs) >= 3:
        xs = pd.Series([p[1] for p in pairs]).rank()
        ys = pd.Series([p[2] for p in pairs]).rank()
        print(f"    rank corr(SPY move, IC) = {xs.corr(ys):+.2f} over {len(pairs)} dates")

    # Mechanism check: is the ensemble score just a volatility/beta or a copy of
    # the quant signal?  Both are stored with every decision.
    print("\n  mechanism: what does the ensemble score actually correlate with?")
    vd["daily_vol"] = pd.to_numeric([r["daily_vol"] for r in joined], errors="coerce")
    vd["neg_z"] = -pd.to_numeric([r["z"] for r in joined], errors="coerce")
    for label, col in (("daily_vol (a vol/beta proxy)", "daily_vol"),
                       ("quant -z (echo of the signal)", "neg_z")):
        ics = rank_ic(vd, "analyst_score", col)
        if ics:
            m, t = tstat(ics)
            print(f"    corr(ensemble, {label:<30s}) = {m:+.3f}  t={t:+.2f}")
    dics = rank_ic(vd, "debate_score", "neg_z")
    if dics:
        m, t = tstat(dics)
        print(f"    corr(debate,   quant -z{'':<30s}) = {m:+.3f}  t={t:+.2f}")

    print("\n=== cohorts, per-date mean of SPY-relative return (close->open) ===")
    def cohort(label, pred):
        by = defaultdict(list)
        for r in joined:
            if pred(r):
                by[r["date"]].append(r["rel_open"])
        vals = [sum(v) / len(v) for v in by.values()]
        line(label, vals)

    for sig in ("BUY", "HOLD", "SELL"):
        cohort(f"signal {sig}", lambda r, s=sig: r["signal"] == s)
    for w in ("bull", "bear", "undecided"):
        cohort(f"debate {w}", lambda r, w=w: r["debate"] == w)
    cohort("approved", lambda r: r["approved"] is True)
    cohort("ordered", lambda r: bool(r["orders"]))

    buys = [r for r in joined if r["signal"] == "BUY"]
    print(f"\nquant BUY rows: {len(buys)} across {len({r['date'] for r in buys})} dates")
    ordered = [r for r in joined if r["orders"]]
    print("ordered rows:")
    for r in ordered:
        print(f"  {r['date']} {r['ticker']:5s} z={float(r['z']):+5.2f} "
              f"rel_open={r['rel_open']*1e4:+7.1f}bp  net={r['rel_open']*1e4 - rt_bps:+7.1f}bp")


if __name__ == "__main__":
    main()
