"""Incremental test: does the ensemble add anything *beyond* its vol tilt?

Per date, regress rank(SPY-relative overnight return) on rank(ensemble score)
and rank(daily_vol) together.  If the ensemble coefficient collapses to zero,
the ensemble is just a volatility proxy and carries no independent information.
"""
import numpy as np
import pandas as pd
from pathlib import Path

CSV = Path(__file__).resolve().parent / "out" / "decision_audit_v2.csv"
df = pd.read_csv(CSV)
df = df.dropna(subset=["analyst_score", "daily_vol", "rel_open"])

coef_ens, coef_vol, r2 = [], [], []
for date, g in df.groupby("date"):
    if len(g) < 20:
        continue
    r = lambda s: s.rank(pct=True).to_numpy()
    y = r(g["rel_open"])
    X = np.column_stack([np.ones(len(g)), r(g["analyst_score"]), r(g["daily_vol"])])
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    resid = y - X @ beta
    ss_tot = ((y - y.mean()) ** 2).sum()
    coef_ens.append(beta[1])
    coef_vol.append(beta[2])
    r2.append(1 - (resid ** 2).sum() / ss_tot if ss_tot > 0 else np.nan)

def tstat(xs):
    xs = np.asarray(xs, dtype=float)
    m = xs.mean()
    se = xs.std(ddof=1) / np.sqrt(len(xs))
    return m, m / se if se > 0 else float("nan")

m, t = tstat(coef_ens)
mv, tv = tstat(coef_vol)
print(f"dates={len(coef_ens)}  mean R^2={np.nanmean(r2):.3f}")
print(f"ensemble coef: {m:+.3f}  t={t:+.2f}   (rank-scale: +1.0 = perfect ordering)")
print(f"daily_vol coef: {mv:+.3f}  t={tv:+.2f}")
print("\nper-date ensemble coefficient:")
for i, c in enumerate(coef_ens):
    print(f"  {c:+.3f}")
