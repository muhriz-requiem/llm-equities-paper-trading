"""Regenerate the paper's figures from the committed artefacts.

    python analysis/make_figures.py --out <dir>

Figure 1  equity curve, sleeve vs SPY (portfolio_backtest.json)
Figure 2  rank IC by date, ensemble vs debate (analysis/out/decision_audit_v2.csv)
Figure 3  what the ensemble score tracks: daily volatility (same CSV)
Figure 4  hypothesis probe: eligible |t| against the permutation null

Output is 300 dpi PNG, sized for a double-spaced page with 1-inch margins.
Grayscale-safe: line styles and marker shapes differ, not only colour.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "analysis" / "out"

plt.rcParams.update({
    "font.family": "sans-serif",
    "font.sans-serif": ["Arial", "Helvetica", "DejaVu Sans"],
    "font.size": 9,
    "axes.spines.top": False,
    "axes.spines.right": False,
    "axes.grid": True,
    "grid.linewidth": 0.4,
    "grid.alpha": 0.35,
    "savefig.dpi": 300,
    "savefig.bbox": "tight",
})


def fig_equity(out: Path) -> None:
    d = json.loads((ROOT / "data" / "portfolio_backtest.json").read_text(encoding="utf-8"))
    stake = d["stakes"]["0.20"]["portfolio"]
    bench = d["benchmark"]
    s = pd.Series(stake["daily_returns"], dtype=float).sort_index()
    b = pd.Series(bench["daily_returns"], dtype=float).sort_index()
    s.index = pd.to_datetime(s.index)
    b.index = pd.to_datetime(b.index)
    pos = {ts: i for i, ts in enumerate(s.index)}
    eq_s = (1.0 + s).cumprod()
    bx = [pos[ts] for ts in b.index if ts in pos]
    eq_b = (1.0 + b.loc[[ts for ts in b.index if ts in pos]]).cumprod()

    fig, ax = plt.subplots(figsize=(6.4, 3.4))
    ax.plot(np.arange(len(eq_s)), eq_s.values, color="black", lw=1.4, ls="-",
            label="Overnight sleeve")
    ax.plot(bx, eq_b.values, color="0.35", lw=1.4, ls="--",
            label=f"{d['benchmark_ticker']} (buy and hold)")
    ax.axhline(1.0, color="0.6", lw=0.8, ls=":")
    ax.set_xlabel(f"Decision date, {s.index[0].date()} to {s.index[-1].date()} "
                  f"({len(s)} overnight bets)")
    ax.set_ylabel("Equity, start = 1.0")
    ax.set_title(
        f"Overnight sleeve {eq_s.iloc[-1] - 1:+.1%} vs {d['benchmark_ticker']} "
        f"{eq_b.iloc[-1] - 1:+.1%}, 10 bps round trip",
        fontsize=10,
    )
    ax.legend(frameon=False, loc="upper left")
    fig.savefig(out / "fig1_equity_curve.png")
    plt.close(fig)

    print(f"sleeve {eq_s.iloc[-1] - 1:+.4%} over {len(s)} bets; "
          f"{d['benchmark_ticker']} {eq_b.iloc[-1] - 1:+.4%} over {len(bx)} sampled dates")


def fig_ic_by_date(out: Path) -> None:
    df = pd.read_csv(OUT / "decision_audit_v2.csv")
    rows = []
    for date, g in df.groupby("date"):
        rows.append((
            date,
            g["analyst_score"].rank().corr(g["rel_open"].rank()),
            g["debate_score"].rank().corr(g["rel_open"].rank()),
        ))
    t = pd.DataFrame(rows, columns=["date", "ensemble", "debate"])
    x = np.arange(len(t))

    fig, ax = plt.subplots(figsize=(6.4, 3.4))
    ax.bar(x - 0.19, t["ensemble"], width=0.36, color="0.15", label="Analyst ensemble")
    ax.bar(x + 0.19, t["debate"], width=0.36, color="0.65", hatch="//",
           edgecolor="black", linewidth=0.4, label="Bull/bear debate")
    ax.axhline(0.0, color="black", lw=0.9)
    ax.axhline(t["ensemble"].mean(), color="0.15", lw=1.0, ls="--")
    ax.set_xticks(x)
    ax.set_xticklabels([s[5:] for s in t["date"]], rotation=0, fontsize=7)
    ax.set_ylabel("Rank IC (stance vs relative return)")
    ax.set_title(f"Per-date rank IC, {len(t)} dates, {len(df)} decisions", fontsize=10)
    ax.legend(frameon=False, loc="lower left", fontsize=8)
    fig.savefig(out / "fig2_rank_ic_by_date.png")
    plt.close(fig)


def fig_ensemble_vs_vol(out: Path) -> None:
    df = pd.read_csv(OUT / "decision_audit_v2.csv").dropna(subset=["daily_vol", "analyst_score"])
    x = df["daily_vol"].to_numpy(dtype=float)
    y = df["analyst_score"].to_numpy(dtype=float)
    r = pd.Series(x).rank().corr(pd.Series(y).rank())
    b, a = np.polyfit(x, y, 1)

    fig, ax = plt.subplots(figsize=(6.4, 3.4))
    ax.scatter(x * 100, y, s=9, facecolor="none", edgecolor="black", linewidth=0.5, alpha=0.6)
    xs = np.linspace(x.min(), x.max(), 50)
    ax.plot(xs * 100, a + b * xs, color="black", lw=1.1, ls="--")
    ax.set_xlabel("Daily volatility (%)")
    ax.set_ylabel("Ensemble stance score")
    ax.set_title(f"Ensemble score vs volatility, rank correlation {r:+.3f}", fontsize=10)
    fig.savefig(out / "fig3_ensemble_vs_vol.png")
    plt.close(fig)


def fig_probe(out: Path) -> None:
    s = pd.read_csv(OUT / "hypothesis_scores.csv")
    elig = s[(s["frac"] >= 0.05) & (s["frac"] <= 0.80)].copy()
    elig["abs_t"] = elig["t"].abs()
    elig = elig.sort_values("abs_t", ascending=False).reset_index(drop=True)

    fig, ax = plt.subplots(figsize=(6.4, 3.4))
    idx = np.arange(len(elig))
    pos = elig["t"] >= 0
    ax.vlines(idx[pos], 0, elig.loc[pos, "t"], color="0.2", lw=1.0)
    ax.vlines(idx[~pos], 0, elig.loc[~pos, "t"], color="0.55", lw=1.0, linestyles="dashed")
    ax.plot(idx[pos], elig.loc[pos, "t"], "o", ms=4, color="black", label="positive t")
    ax.plot(idx[~pos], elig.loc[~pos, "t"], "s", ms=4, mfc="white", mec="black",
            label="negative t")
    ax.axhline(2.0, color="black", lw=1.0, ls="-")
    ax.axhline(-2.0, color="black", lw=1.0, ls="-")
    ax.axhline(1.84, color="0.45", lw=1.0, ls="--")
    ax.axhline(-1.84, color="0.45", lw=1.0, ls="--")
    ax.text(0.2, 2.06, r"$|t| = 2$", ha="left", va="bottom", fontsize=7)
    ax.text(0.2, 1.90, "null median 1.84", ha="left", va="bottom",
            fontsize=7, color="0.35")
    ax.axhline(0.0, color="black", lw=0.7)
    ax.set_xticks(idx)
    ax.set_xticklabels(elig["claim_id"], rotation=90, fontsize=6)
    ax.set_xlim(-0.8, len(elig) - 0.2)
    ax.set_ylim(-2.4, 2.4)
    ax.set_ylabel("t statistic on held-out slice")
    ax.set_title("19 eligible model-proposed claims, 0 beyond the test bar", fontsize=10)
    ax.legend(frameon=False, fontsize=7, loc="lower right", ncol=2)
    fig.savefig(out / "fig4_probe_claims.png")
    plt.close(fig)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "figures"))
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    fig_equity(out)
    fig_ic_by_date(out)
    fig_ensemble_vs_vol(out)
    fig_probe(out)
    for p in sorted(out.glob("fig*.png")):
        print(f"wrote {p} ({p.stat().st_size / 1024:.0f} KB)")


if __name__ == "__main__":
    main()
