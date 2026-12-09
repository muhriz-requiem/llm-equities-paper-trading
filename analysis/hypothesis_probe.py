"""Hypothesis-layer probe: can the model propose claims that survive OOS?

Experiment (b). The pipeline currently asks the analysts for a STANCE per name
and gets hedging that anti-correlates with the entry trigger. This asks for
something different: a falsifiable, mechanically checkable predicate over a
fixed feature vocabulary, with an explicit falsifier. Claims are then scored on
a held-out slice of `analysis/out/panel.csv`.

Design (pre-registered, written before the first run):
  * population: every bar of the deployed 51-name universe, market-relative
    overnight gap (close -> next open), minus SPY's same-window return;
  * split: earliest 70% of dates train, last 30% test.  Nothing is tuned on
    test; the model never sees returns or labels;
  * a claim is DIRECTIONAL: 'positive' means the conditional mean rel_open is
    expected > 0, 'negative' means < 0;
  * a claim must fire on 5-80% of dates' rows to count (trivial and
    unfalsifiable conditions are rejected);
  * multiple testing: 30 claims will produce a 'winner' by construction.  The
    honest bar is a permutation control -- shuffle rel_open within each date,
    recompute every claim's t, and report the 95th percentile of the BEST |t|.
    A claim that does not beat that is indistinguishable from noise.

Usage:
    python analysis/hypothesis_probe.py                # ask + score
    python analysis/hypothesis_probe.py --offline      # score a cached run
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
from pathlib import Path
from typing import List, Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field, field_validator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PANEL = ROOT / "analysis" / "out" / "panel.csv"
HYP = ROOT / "analysis" / "out" / "hypotheses.json"
SCORES = ROOT / "analysis" / "out" / "hypothesis_scores.csv"

DEFAULT_TICKERS = ["AAPL", "NVDA", "JPM", "XLE", "KO", "JNJ", "TSLA", "WMT",
                   "XLF", "DIS"]

#: The vocabulary the model may use.  Everything here is in the panel and is
#: observable at the decision bar -- no ratios, no look-ahead, no free text.
FEATURES = {
    "z_score": "20-day close z-score; BUY signals fire at z <= -2 (mean reversion)",
    "abs_z": "|z_score|, the distance from the mean regardless of direction",
    "momentum": "10/5 slope of the close series, percent per bar",
    "daily_vol": "20-day standard deviation of daily returns",
    "volume_z": "volume z-score (>0 = heavier than usual)",
    "volume_trend": "volume trend slope",
    "confidence": "the generator's own conviction in [0,1]",
    "gate_volume": "1 when the volume-confirmation gate passes, else 0",
    "gate_fear": "1 when the fear gate passes, else 0",
    "gate_breadth": "1 when the breadth gate passes, else 0",
    "signal_is_buy": "1 when the generator emits BUY",
    "signal_is_sell": "1 when the generator emits SELL",
}
OPS = ("<", "<=", ">", ">=")


class Condition(BaseModel):
    """One predicate.  Tolerant parsing: the model writes '=', '≤', 'zscore',
    etc. -- normalise rather than reject, because a schema miss throws away a
    whole call."""

    feature: str
    op: str
    value: float

    @field_validator("feature")
    @classmethod
    def _norm_feature(cls, v: str) -> str:
        key = str(v).strip().lower().replace(" ", "_").replace("-", "_")
        aliases = {
            "zscore": "z_score", "z": "z_score", "absz": "abs_z",
            "abs_zscore": "abs_z", "vol_z": "volume_z", "volumez": "volume_z",
            "vol_trend": "volume_trend", "vol": "daily_vol",
            "dailyvol": "daily_vol", "mom": "momentum",
            "gate_vol": "gate_volume", "gate_vol_ok": "gate_volume",
            "is_buy": "signal_is_buy", "buy": "signal_is_buy",
            "is_sell": "signal_is_sell", "sell": "signal_is_sell",
        }
        key = aliases.get(key, key)
        if key not in FEATURES:
            raise ValueError(f"unknown feature {v!r}; allowed: {sorted(FEATURES)}")
        return key

    @field_validator("op")
    @classmethod
    def _norm_op(cls, v: str) -> str:
        key = str(v).strip()
        table = {"=": "==", "==": "==", "eq": "==", "!=": "!=", "<>": "!=",
                 "<": "<", "<=": "<=", "≤": "<=", ">": ">", ">=": ">=", "≥": ">="}
        if key not in table:
            raise ValueError(f"unknown op {v!r}; allowed: <, <=, >, >=, ==, !=")
        return table[key]


class Claim(BaseModel):
    conditions: List[Condition] = Field(min_length=1, max_length=3)
    direction: Literal["positive", "negative"]  # type: ignore[valid-type]
    rationale: str = Field(min_length=8, max_length=500)
    falsifier: str = Field(min_length=8, max_length=500)


class TickerHypotheses(BaseModel):
    ticker: str
    claims: List[Claim] = Field(min_length=1, max_length=4)


SYSTEM = """You are a quantitative researcher generating FALSIFIABLE hypotheses
about overnight equity gaps. You do not give opinions or stances.

The population: large-cap US names, daily bars. The outcome is the gap from
today's close to tomorrow's OPEN, measured RELATIVE TO SPY over the same window
(market-relative, so a market-wide move cancels out).

You may ONLY use the features listed below. Each claim is a conjunction of 1-3
conditions over those features, plus a direction:
  direction='positive' -> the conditional mean outcome is expected ABOVE zero
  direction='negative' -> expected BELOW zero

Rules:
- A claim must be falsifiable and specific: state the observation that would
  kill it in `falsifier`, with a threshold you would accept as disproof.
- Do not propose conditions that almost always hold (e.g. abs_z > 0). The
  scorer rejects claims that fire on <5% or >80% of rows.
- Prefer a mechanism you can name (who is on the other side and why they are
  wrong), not a pattern you hope repeats.
- No look-ahead: every feature is observable at the decision bar.

FEATURES:
{features}
"""


def add_derived(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["signal_is_buy"] = (df["signal"].str.upper() == "BUY").astype(float)
    df["signal_is_sell"] = (df["signal"].str.upper() == "SELL").astype(float)
    for col in ("gate_volume", "gate_fear", "gate_breadth"):
        df[col] = df[col].astype(float)
    return df


def claim_mask(df: pd.DataFrame, claim: Claim) -> pd.Series:
    mask = pd.Series(True, index=df.index)
    for cond in claim.conditions:
        col = df[cond.feature]
        if cond.op == "<":
            mask &= col < cond.value
        elif cond.op == "<=":
            mask &= col <= cond.value
        elif cond.op == ">":
            mask &= col > cond.value
        elif cond.op == ">=":
            mask &= col >= cond.value
        elif cond.op == "==":
            mask &= (col - cond.value).abs() < 1e-9
        else:  # "!="
            mask &= (col - cond.value).abs() >= 1e-9
    return mask


def t_by_date(values: pd.Series, dates: pd.Series) -> tuple[float, int]:
    """Mean of per-date means and its t across dates (clustered)."""
    per = values.groupby(dates).mean()
    per = per.dropna()
    n = len(per)
    if n < 3:
        return float("nan"), n
    m = per.mean()
    sd = per.std(ddof=1)
    if not sd or not math.isfinite(sd):
        return float("nan"), n
    return float(m / (sd / math.sqrt(n))), n


def score(df: pd.DataFrame, claims: list[dict]) -> pd.DataFrame:
    rows = []
    for c in claims:
        claim = c["claim"] if isinstance(c["claim"], Claim) else Claim.model_validate(c["claim"])
        for name, sub in (("train", df[df["split"] == "train"]),
                          ("test", df[df["split"] == "test"])):
            if sub.empty:
                continue
            mask = claim_mask(sub, claim)
            hit = sub.loc[mask]
            sign = 1.0 if claim.direction == "positive" else -1.0
            if len(hit) == 0:
                continue
            vals = hit["rel_open"] * sign
            m, nd = t_by_date(vals, hit["date"])
            rows.append({
                "ticker": c["ticker"], "claim_id": c["id"], "split": name,
                "n": len(hit), "days": nd,
                "mean_bps": float(vals.mean() * 1e4),
                "t": m,
                "conditions": "; ".join(f"{x.feature} {x.op} {x.value:g}"
                                        for x in claim.conditions),
                "direction": claim.direction,
            })
    return pd.DataFrame(rows)


def permutation_bar(df_test: pd.DataFrame, claims: list[dict],
                    rng: np.random.Generator, draws: int = 200) -> dict:
    """Null distribution of the BEST |t| across the same claim set."""
    dates = df_test["date"].to_numpy()
    base = df_test["rel_open"].to_numpy()
    pos_by_date: dict[str, list[int]] = {}
    for i, d in enumerate(dates):
        pos_by_date.setdefault(d, []).append(i)
    groups = [np.array(v) for v in pos_by_date.values()]
    best: list[float] = []
    for _ in range(draws):
        perm = base.copy()
        for g in groups:
            perm[g] = rng.permutation(perm[g])
        frame = df_test.copy()
        frame["rel_open"] = perm
        frame["split"] = "test"
        sc = score(frame, claims)
        ts = sc["t"].dropna().abs()
        best.append(float(ts.max()) if len(ts) else 0.0)
    best_arr = np.array(best)
    return {"draws": draws, "p50": float(np.percentile(best_arr, 50)),
            "p95": float(np.percentile(best_arr, 95)),
            "p99": float(np.percentile(best_arr, 99))}


async def ask(tickers: list[str], per_name: int, effort: str) -> list[dict]:
    from src.agents.llm import LLMClient

    client = LLMClient()
    feature_block = "\n".join(f"  {k}: {v}" for k, v in FEATURES.items())
    system = SYSTEM.replace("{features}", feature_block)
    out: list[dict] = []
    for ticker in tickers:
        base = (
            f"TICKER: {ticker}\n"
            f"Produce exactly {per_name} claims for this name. Each claim must be\n"
            "about the overnight gap conditional on the features above.\n"
            "Allowed ops: <  <=  >  >=  ==  !=   (nothing else).\n"
            "Allowed feature names (exact spelling): "
            + ", ".join(FEATURES) + "\n"
            'Return JSON: {"ticker": "...", "claims": [{"conditions": '
            '[{"feature": "...", "op": "...", "value": 0}], "direction": '
            '"positive|negative", "rationale": "...", "falsifier": "..."}]}'
        )
        got = None
        last_error = ""
        for attempt in (1, 2):
            user = base if attempt == 1 else (
                base
                + "\n\nYour previous reply failed validation: "
                + last_error[:300]
                + "\nFix it: use only the listed ops and feature names, at least "
                  "one condition, and 20+ characters in rationale and falsifier."
            )
            try:
                got = await client.complete_json(system, user, TickerHypotheses,
                                                 effort=effort)
                break
            except Exception as exc:  # noqa: BLE001
                last_error = str(exc)
        if got is None:
            print(f"  {ticker}: FAILED ({last_error[:160]})")
            continue
        for i, claim in enumerate(got.claims):
            out.append({"ticker": ticker, "id": f"{ticker}-{i+1}",
                        "claim": claim.model_dump()})
        print(f"  {ticker}: {len(got.claims)} claims")
    await client.aclose()
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tickers", default=",".join(DEFAULT_TICKERS))
    ap.add_argument("--per-name", type=int, default=3)
    ap.add_argument("--effort", default="high")
    ap.add_argument("--split", type=float, default=0.7)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--offline", action="store_true")
    args = ap.parse_args()

    if not PANEL.exists():
        raise SystemExit(f"missing panel: {PANEL} (run analysis/panel_build.py)")
    df = add_derived(pd.read_csv(PANEL))
    dates = np.sort(df["date"].unique())
    cut = dates[int(len(dates) * args.split)]
    df["split"] = np.where(df["date"] < cut, "train", "test")
    print(f"panel: {len(df)} rows, {df['date'].nunique()} dates, "
          f"train < {cut} <= test")
    print(df.groupby("split")["date"].nunique().to_string())

    if args.offline and HYP.exists():
        claims = json.loads(HYP.read_text())["claims"]
        print(f"loaded {len(claims)} cached claims")
    else:
        tickers = [t.strip().upper() for t in args.tickers.split(",") if t.strip()]
        print(f"\nasking for {args.per_name} claims on {len(tickers)} names "
              f"(effort={args.effort})")
        claims = asyncio.run(ask(tickers, args.per_name, args.effort))
        if not claims:
            raise SystemExit("no claims produced")
        HYP.write_text(json.dumps({"model": "deepseek-v4.1-flash",
                                   "tickers": tickers, "claims": claims}, indent=1))

    sc = score(df, claims)
    sc = sc[sc["split"] == "test"].sort_values("t", ascending=False).copy()
    if sc.empty:
        raise SystemExit("no scorable claims")

    # eligibility: non-trivial firing rate
    total_test = int((df["split"] == "test").sum())
    sc["frac"] = sc["n"] / total_test
    ok = sc[(sc["frac"] >= 0.05) & (sc["frac"] <= 0.80)]
    print(f"\ntest rows: {total_test}  claims scored: {len(sc)}  "
          f"eligible (5-80% firing): {len(ok)}")
    cols = ["claim_id", "n", "frac", "days", "mean_bps", "t", "conditions"]
    print("\ntop 10 eligible claims by test t:")
    print(ok.head(10)[cols].to_string(index=False,
                                      float_format=lambda v: f"{v:+.3f}"))
    print("\nbottom 3 (worst) claims:")
    print(ok.tail(3)[cols].to_string(index=False,
                                     float_format=lambda v: f"{v:+.3f}"))

    n_sig = int((ok["t"].abs() > 2).sum())
    print(f"\nclaims with |t| > 2 on test: {n_sig} of {len(ok)} "
          f"(expected by chance at 5%: {0.05 * len(ok):.1f})")
    print(f"baseline: unconditional mean rel_open on test = "
          f"{(df.loc[df['split'] == 'test', 'rel_open'].mean() * 1e4):+.1f}bp")

    rng = np.random.default_rng(args.seed)
    test_df = df[df["split"] == "test"].copy()
    test_df["split"] = "test"
    bar = permutation_bar(test_df, claims, rng)
    best_obs = float(ok["t"].abs().max()) if len(ok) else float("nan")
    print(f"\npermutation control over {bar['draws']} shuffles of rel_open "
          f"WITHIN each date (same claims):")
    print(f"  best |t| observed: {best_obs:.2f}")
    print(f"  null best |t|:     p50={bar['p50']:.2f}  p95={bar['p95']:.2f}  "
          f"p99={bar['p99']:.2f}")
    verdict = ("BEATS the permutation null" if best_obs > bar["p95"]
               else "DOES NOT beat the permutation null")
    print(f"  -> {verdict}")

    sc.to_csv(SCORES, index=False)
    print(f"\nscores -> {SCORES}")
    print(f"claims  -> {HYP}")


if __name__ == "__main__":
    main()
