"""Recompute the headline comparison under a single, stated annualisation.

The backtest grid is not the calendar: the sleeve takes one overnight bet per
decision date, and there are 298 decision dates in a 1.88-year window (159 a
year), not 252.  The stored artefacts annualise both series with sqrt(252),
which is wrong for both - it deflates the sleeve (fewer bets than sessions) and
inflates the index (multi-session gaps counted as one session).

This script prints both conventions so the paper can report one and footnote
the other.

    python analysis/benchmark_conventions.py

Needs yfinance for the calendar series.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    d = json.loads((ROOT / "data" / "portfolio_backtest.json").read_text(encoding="utf-8"))
    s = pd.Series(d["stakes"]["0.20"]["portfolio"]["daily_returns"], dtype=float)
    s.index = pd.to_datetime(s.index)
    b = pd.Series(d["benchmark"]["daily_returns"], dtype=float)
    b.index = pd.to_datetime(b.index)

    years = (s.index[-1] - s.index[0]).days / 365.25
    bets_per_year = len(s) / years
    mu, sd = float(s.mean()), float(s.std(ddof=1))

    print(f"window {s.index[0].date()} .. {s.index[-1].date()}")
    print(f"sleeve: {len(s)} overnight bets over {years:.2f} years "
          f"({bets_per_year:.0f} bets/year)")
    print(f"index : {len(b)} grid dates, and 466 calendar sessions in the same span")
    print()

    eq = (1 + s).cumprod()
    print("SLEEVE  total %+.2f%%   per-bet mean %+.4f%%   per-bet sd %.4f%%"
          % ((eq.iloc[-1] - 1) * 100, mu * 100, sd * 100))
    print("        Sharpe per bet %+.3f" % (mu / sd))
    print("        annualised on %.0f bets/year  %+.2f" % (bets_per_year, mu / sd * np.sqrt(bets_per_year)))
    print("        annualised on 252 (the stored value) %+.2f"
          % (mu / sd * np.sqrt(252)))
    print("        max drawdown %.2f%%" % ((eq / eq.cummax() - 1).min() * 100))

    df = yf.download(d["benchmark_ticker"], start="2024-10-29", end="2026-09-11",
                     auto_adjust=True, progress=False)
    c = df["Close"][d["benchmark_ticker"]] if d["benchmark_ticker"] in df["Close"] else df["Close"]
    r = c.pct_change().dropna()
    print()
    print("INDEX   calendar series, %d sessions" % len(r))
    print("        total %+.2f%%   ann. Sharpe %+.2f   ann. vol %.1f%%"
          % ((c.iloc[-1] / c.iloc[0] - 1) * 100,
             r.mean() / r.std(ddof=1) * np.sqrt(252),
             r.std(ddof=1) * np.sqrt(252) * 100))
    print("        max drawdown %.2f%%" % ((c / c.cummax() - 1).min() * 100))

    common = s.index.intersection(b.index).sort_values()
    bc = b.loc[common]
    eqb = (1 + bc).cumprod()
    print("        sampled on the %d decision dates: total %+.2f%%, "
          "sqrt(252) Sharpe %+.2f, max drawdown %.2f%%"
          % (len(bc), (eqb.iloc[-1] - 1) * 100,
             bc.mean() / bc.std(ddof=1) * np.sqrt(252),
             (eqb / eqb.cummax() - 1).min() * 100))

    gaps = pd.Series(common).diff().dt.days
    one = (gaps == 1).values
    print()
    print("CORRELATION sleeve vs index")
    print("        all %d decision dates          %+.4f" % (len(common), s.loc[common].corr(bc)))
    print("        %d matched one-session nights %+.4f   <- the like-for-like number"
          % (int(one.sum()), s.loc[common][one].corr(bc[one])))
    print("        (%d of %d decision dates follow a gap of more than one session, "
          "up to %d days)" % (int((~one).sum()), len(common), int(gaps.max())))


if __name__ == "__main__":
    main()
