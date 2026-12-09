"""Build the feature/label panel the hypothesis probe scores against.

For every trading bar of the deployed 51-name universe, run the *live*
deterministic signal generator on the closes up to that bar (no look-ahead),
record its features, and label the two forward outcomes:

    rel_open  = (open[t+1] / close[t] - 1) - same for SPY   <- the traded bet
    rel_close = (close[t+1] / close[t] - 1) - same for SPY

Output: analysis/out/panel.csv (gitignored).  ~90 s, no LLM calls, no network
beyond one Yahoo download.

Usage:
    python analysis/panel_build.py [--years 3] [--out analysis/out/panel.csv]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd
import yfinance as yf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.quant.signals import generate_signal  # noqa: E402

OUT_DEFAULT = Path(__file__).resolve().parent / "out" / "panel.csv"

#: The deployed overnight universe (CLOUD_WATCHLIST in the workflows).
UNIVERSE = (
    "AAPL MSFT GOOGL AMZN NVDA META TSLA SPY QQQ AMD COST AVGO ADBE CRM NFLX "
    "JPM WMT XLK XLF XLV XLE XLY XLI XLP XLU XLB XLC XLRE BAC WFC GS V MA UNH "
    "JNJ LLY MRK ABBV KO PG HD MCD NKE XOM CVX CAT HON UPS DIS T VZ"
).split()

MIN_BARS = 40


def _frame(raw: pd.DataFrame, ticker: str) -> pd.DataFrame | None:
    try:
        df = raw[ticker] if isinstance(raw.columns, pd.MultiIndex) else raw
    except KeyError:
        return None
    df = df.dropna(how="all")
    if df.empty or not {"Open", "Close"}.issubset(df.columns):
        return None
    out = pd.concat([
        df["Close"].rename("close"),
        df["Open"].rename("open"),
        (df["Volume"] if "Volume" in df.columns else pd.Series(index=df.index, dtype=float)
         ).rename("Volume"),
    ], axis=1).dropna(subset=["close", "open"])
    return out


def _spy_labels(frame: pd.DataFrame) -> dict[str, tuple[float, float]]:
    c = frame["close"].to_numpy()
    o = frame["open"].to_numpy()
    idx = frame.index
    out: dict[str, tuple[float, float]] = {}
    for t in range(len(frame) - 1):
        if c[t] > 0:
            out[idx[t].date().isoformat()] = (o[t + 1] / c[t] - 1.0,
                                              c[t + 1] / c[t] - 1.0)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--years", type=int, default=3)
    ap.add_argument("--out", type=Path, default=OUT_DEFAULT)
    args = ap.parse_args()

    raw = yf.download(UNIVERSE, period=f"{args.years}y", interval="1d",
                      auto_adjust=False, progress=False, group_by="ticker",
                      threads=True)
    spy = _frame(raw, "SPY")
    if spy is None:
        raise SystemExit("SPY download failed — cannot build market-relative labels")
    spy_labels = _spy_labels(spy)
    print(f"SPY bars: {len(spy)}  labelled dates: {len(spy_labels)}")

    rows = []
    for ticker in UNIVERSE:
        frame = _frame(raw, ticker)
        if frame is None or len(frame) < MIN_BARS + 2:
            print(f"  {ticker}: skipped")
            continue
        c = frame["close"].to_numpy()
        o = frame["open"].to_numpy()
        idx = frame.index
        n = 0
        for t in range(MIN_BARS, len(frame) - 1):
            date = idx[t].date().isoformat()
            spy_lab = spy_labels.get(date)
            if spy_lab is None or c[t] <= 0:
                continue
            sig = generate_signal(frame.iloc[: t + 1])
            gates = sig.get("gates") or {}
            rows.append({
                "date": date, "ticker": ticker,
                "signal": sig.get("signal"),
                "confidence": sig.get("confidence"),
                "z_score": sig.get("z_score"),
                "momentum": sig.get("momentum"),
                "daily_vol": sig.get("daily_vol"),
                "volume_z": sig.get("volume_z"),
                "volume_trend": sig.get("volume_trend"),
                "gate_volume": bool(gates.get("volume_ok")),
                "gate_fear": bool(gates.get("fear_ok")),
                "gate_breadth": bool(gates.get("breadth_ok")),
                "ret_open": o[t + 1] / c[t] - 1.0,
                "ret_close": c[t + 1] / c[t] - 1.0,
                "spy_open": spy_lab[0],
                "spy_close": spy_lab[1],
            })
            n += 1
        print(f"  {ticker}: {n} bars")

    if not rows:
        raise SystemExit("no rows collected")
    df = pd.DataFrame(rows)
    df["rel_open"] = df["ret_open"] - df["spy_open"]
    df["rel_close"] = df["ret_close"] - df["spy_close"]
    df["abs_z"] = df["z_score"].abs()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(args.out, index=False)
    print(f"\npanel: {len(df)} rows, {df['ticker'].nunique()} tickers, "
          f"{df['date'].nunique()} dates -> {args.out}")
    print(df[["rel_open", "rel_close"]].describe().to_string())


if __name__ == "__main__":
    main()
