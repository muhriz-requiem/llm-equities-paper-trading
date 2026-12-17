# analysis/ — offline decision audit

Read-only research scripts. Nothing here touches the trading path, the broker,
or the LLM budget.

## `decision_audit_v2.py`

Answers one question:

> Does the analyst/debate overlay sort the cross-section better than the
> deterministic quant signal — and does either beat the cost of the bet?

It joins every stored decision in the `cloud-state` store to realised forward
returns from Yahoo daily bars. Because the sleeve buys ~20 minutes before the
close and exits at the next open, the traded bet is measured as
**decision-day close → next session open**, with close→close as a secondary
horizon.

### Method

| choice | value | why |
|---|---|---|
| population | one pass per date (largest `regime.as_of` group) | the entry loop can run several passes a day; counting them all double-counts the same names |
| placeholders | dropped per **row**, not per pass | a day with 3 missing reports out of 357 is healthy; dropping the day throws away half the sample |
| returns | **relative to SPY**, same window | pooled absolute returns mostly measure which way the market went |
| aggregation | mean of per-date means | rows on the same date are cross-sectionally correlated; the effective sample size is the number of dates |
| error bars | `t = mean / (sd_dates / sqrt(n_dates))` | honest under clustering |
| sorting power | per-date rank IC, averaged over dates | far better powered than cohort means when events are rare |
| costs | `SPREAD_BPS + 2 x SLIPPAGE_BPS` from `.env` | same model as the replay |

### Running it

```powershell
cd <repo root>
python analysis\decision_audit_v2.py
```

No LLM calls, no broker calls, ~40 s. Writes `analysis/out/decision_audit_v2.csv`
(the raw join) and prints the cohort tables.

### Power, and how to read a null

A positive-control simulation on the observed ten dates (1,000 draws, between-date
sd 0.359) gives **~80% power at IC 0.35** and **~40% at 0.20**; the 80%-power
minimum detectable IC at ten dates is **0.35**. (The earlier per-date heuristic
is superseded by this simulation.) A null therefore means "no **strong** sorting
power", not "proven zero". The
audit gets more informative purely by accumulating clean run-days — which is
why pass-level reliability (one pass per day, no dead days) is worth more than
model tinkering.

### Snapshot 2026-12-07 (9 dates, 428 decisions)

- Everything the pipeline scores: **+6.9bp vs SPY** (t=0.43), **−9.1bp after
  the 16bp round trip**.
- Rank IC: analyst ensemble −0.010, debate +0.005, quant −z +0.025. Nothing.
- Quant BUY occurs on **1.9%** of name-days (8 in 432) → ~1 trade/night, so
  live P&L cannot resolve any question at this sample rate.
- Six orders ever: net of cost, five were −16 to −67bp, one (JNJ) +234bp.

### Ensemble weighting ablation (same 9 dates, same rows)

The first null could not distinguish "the overlay adds nothing" from "the
ensemble is diluted by a dead role and a style-constant confidence". Tested:

| variant | rows | days | IC | t | IC>0 |
|---|---|---|---|---|---|
| equal-weight, all (baseline) | 428 | 9 | −0.010 | −0.08 | 67% |
| equal-weight, info-free dropped | 428 | 9 | −0.011 | −0.09 | 67% |
| confidence-weighted, all | 428 | 9 | −0.020 | −0.17 | 67% |
| confidence-weighted, info-free dropped | 428 | 9 | −0.020 | −0.17 | 67% |

Threshold sweep on the last variant is flat: floor 0.05 → IC −0.020, 0.30 →
−0.024. **Reweighting does not move the verdict**, so the dilution hypothesis
is dead and the production ensemble should not be changed on this evidence.

### Mechanism: the ensemble is a defensive, anti-signal tilt

Per-date rank IC swings between −0.59 and +0.53, and the sign tracks the market:
`corr(SPY overnight move, IC) = −0.66` over 9 dates. Two stored quantities
explain it, both cross-sectionally consistent:

| correlation (per-date rank, mean over 9 dates) | value | t |
|---|---|---|
| ensemble score vs `daily_vol` | −0.336 | −5.78 |
| ensemble score vs `−z` (the entry trigger) | −0.322 | −8.65 |
| debate winner vs `−z` | −0.405 | −8.49 |

Sign consistency: `corr(ens, daily_vol)` is negative on **9 of 9** dates,
`corr(ens, −z)` on 8 of 9. So the overlay is not noisy — it is a coherent
low-volatility bet that leans **against** the mean-reversion entry rule. That
also explains why only 5 of 8 quant BUY rows were approved: the overlay is
systematically arguing with the gate that produces the trade.

Do not flip the sign on this evidence; that is fitting a 9-date crack. The
implication is narrower and harder: reweighting cannot fix a direction error,
so the overlay must either move to the hypothesis layer or leave the entry
path — and that is a decision to test forward, not to infer from nine dates.

### Incremental test (`incremental_test.py`)

Per date, regress rank(SPY-relative overnight return) on rank(ensemble score)
and rank(`daily_vol`) together, so the ensemble has to compete with the vol
tilt it is correlated with:

| coefficient | mean | t |
|---|---|---|
| ensemble score | −0.036 | −0.48 |
| daily_vol | −0.093 | −0.69 |

mean R² 0.249 over 9 dates. Conditional on volatility the ensemble carries
**no independent information** — consistent with the mechanism above.

## Experiment (b): `panel_build.py` + `hypothesis_probe.py`

The stance layer is the wrong job for a text model. This pair tests the job it
is plausibly right for: proposing **falsifiable, mechanically checkable
predicates** that the deterministic layer can then score.

`panel_build.py` runs the *live* `generate_signal` over every bar of the
deployed 51-name universe (no look-ahead — the generator sees closes up to the
decision bar), records its features, and labels the traded bet as the
market-relative overnight gap (`open[t+1]/close[t] − 1`, minus SPY's same
window). 3 years, ~36k rows, ~90 s, zero LLM calls.

`hypothesis_probe.py` then asks the model for 1–3 claims per name over a fixed
feature vocabulary (`z_score`, `abs_z`, `momentum`, `daily_vol`, `volume_z`,
`volume_trend`, `confidence`, the three gates, and the signal flags), each with
an explicit direction and a stated falsifier — no stance, no prose thesis.

Scoring rules, fixed before the first run:

- earliest 70% of dates = train, last 30% = test; nothing is tuned on test;
- a claim must fire on 5–80% of test rows (trivial conditions are rejected);
- significance is computed on per-date means (t across dates), never pooled;
- **multiple testing is the whole risk**: ~30 claims guarantee a "winner", so
  the bar is a permutation control — shuffle `rel_open` within each date,
  recompute every claim, and report the 95th percentile of the best |t|. A claim
  that does not beat that is indistinguishable from noise.

First run, 2026-12-07 (10 names × 3 claims, deepseek-v4.1-flash, `high`):

| metric | value |
|---|---|
| claims produced / scored / eligible (5–80% firing) | 30 / 28 / 19 |
| claims with \|t\| > 2 on test | **0** (expected 1.0 at 5% by chance) |
| largest positive t | `XLE momentum >= 0.2; volume_z >= 0.3; gate_volume == 1` → t = +1.19 |
| largest absolute t (negative direction) | `WMT z_score >= 1; volume_z >= 0.25` → t = −1.71 |
| permutation null best \|t\| | p50 1.84, **p95 2.66**, p99 2.90 |

The largest absolute statistic in the set (1.70) is **below the median** of the
permutation null (1.84) —
i.e. below what a random reshuffle of returns typically produces. Verdict: on
this vocabulary and horizon, the hypothesis layer produced nothing that survives
out of sample. That is a result, not a harness failure: it says the creative
layer needs richer input (filings, earnings dates, news, longer horizons) before
it can plausibly beat a technical feature set the deterministic layer already
consumes.

There is also a guardrail lesson from the first attempt: 8 of 10 calls died on
schema validation (`op` spellings, short rationales), which cost the whole
sample. The schema now normalises synonyms and retries once with the validation
error appended to the prompt.





### Decision rule (written before the next run)

- If ensemble **or** debate IC ≥ 0.05 with t ≥ 2 at ≥ 20 dates, the overlay is
  real and the model-budget question opens — debate first, since that is the
  judgment layer.
- If IC stays ≈ 0 at 40 dates, the overlay is decoration and the binding
  problem is structural (the bet, the universe, the horizon) — not the model.
- A cohort mean without its per-date t-stat is not a finding; do not quote one.

### Regime break: 23/5 trading began 2026-12-06

Nasdaq and NYSE Arca moved to near-continuous trading — Sunday 9:00pm → Friday
8:00pm ET, with a one-hour pause Monday–Thursday 8:00–9:00pm (SEC approved
Nasdaq's proposal 2026-04-10; NYSE itself did not extend, NYSE-listed names
trade overnight on Arca). Sessions: overnight 9pm–4am, early 4am–9:30,
core 9:30–4pm, late 4–8pm.

Verified 2026-12-07 against our own stack:

- Alpaca `/v2/clock` still reports **core-session semantics** — `is_open` in
  09:30–16:00, `next_close` 16:00, `next_open` 09:30. The entry-window and
  exit gates therefore keep behaving as designed; no schedule change needed.
- The vendor daily bar still **opens at the 09:30 print** (AAPL 2026-12-07:
  daily Open 348.82 = 09:30 bar open, while the tape's first print was 345.37
  at 04:01). So `close -> open` keeps its meaning and the audit's labels are
  intact.

Consequences for this measurement:

- every row dated before 2026-12-06 is a **pre-change** sample: the gap was
  only partly tradeable then and is continuously tradeable now, so pre/post
  numbers are not directly comparable. Read the current estimate as a
  pre-23/5 baseline.
- the failure mode to watch is a silent vendor redefinition: if the daily Open
  ever equals the 04:00 print instead of the 09:30 one, both the signals and
  these labels change definition with no code moving. Spot-check it whenever
  the audit is re-run.
- if the sleeve's edge was compensation for holding through an untradeable
  window, this change compresses it. That is a hypothesis about the thesis,
  not something we can measure from pre-change data.


- 9 dates is one regime; the store's history is sparse and non-contiguous.
- Stances were produced by different model/effort configurations over the
  period, so this is not a clean A/B of any single configuration.
- The `institutional` analyst returned `neutral` at confidence 0.04 on **100%**
  of 406 rows — it carries no information. The ensemble score still includes it
  at equal weight, which dilutes the roles that do read data.

---

## Verifying the numbers: `verify_claims.py`, `benchmark_conventions.py`, `make_figures.py`

Three scripts exist so a reader does not have to trust the prose.

```
python analysis/verify_claims.py           # 44 checks, each against its artefact
python analysis/benchmark_conventions.py   # annualisation and horizon, both ways
python analysis/make_figures.py --out figures
```

`verify_claims.py` prints PASS/FAIL per claim: the v1 portfolio figures, the cost
model, both costed BUY sides, the decision-store counts, the rank ICs
(recomputed from the join, not re-read), and the probe statistics. It exits
non-zero if any check fails. `panel.csv` is the one input it will not download
for you; the panel checks report SKIP until `panel_build.py` has run.

### Annualisation: two conventions, one of them wrong

The decision grid is **not** the calendar. The sleeve takes one overnight bet per
decision date: 299 bets over 1.88 years, about **159 a year**, not 252. The
stored metrics annualise both series with `sqrt(252)`, which deflates the sleeve
and inflates the index, because the index's returns on decision dates span
multi-session gaps (119 of 298 dates follow a gap of more than one session, up to
22 days).

Measured both ways:

| | stored (`sqrt(252)`) | comparable basis |
|---|---:|---:|
| sleeve Sharpe | −0.40 | **−0.32** (159 bets/yr) |
| SPY Sharpe | 1.23 | **+0.99** (466 calendar sessions) |
| correlation with SPY (close-to-close, horizon-mismatched) | 0.071 (298 dates) | 0.031 (179 matched one-session nights) |

Total returns are unaffected: sleeve **−5.4%**, SPY **+33.8%** on the decision
dates and **+32.9%** on the calendar series. Maximum drawdowns are unaffected:
−12.8% and −18.6%.

**Correction (2026-12-12): the correlation rows above are a horizon artefact.**
The sleeve's returns are close-to-open, while the stored benchmark series is
close-to-close; restricting to one-session gaps fixes the calendar mismatch, not
the window mismatch. Against the index's actual overnight return
(`open[t+1] / close[t] − 1`) on all 298 shared decision dates: correlation
**0.693**, beta **0.724** (t 16.5), R² 0.480, sleeve mean −1.61 bp/night, index
overnight mean +8.64 bp/night, **alpha −7.86 bp/night (t −2.9)**. Cumulative
sleeve −5.28% versus **+20.12%** at beta-matched exposure. On the 178
one-session-matched nights: correlation 0.654, beta 0.708, alpha −8.16 bp/night.
So the sleeve is a high-beta overnight book that lost to its own exposure
(beta paid, alpha did not, costs finished it) — not an uncorrelated one. The
0.071/0.031 figures illustrate the horizon error only and must not be reported
as the relationship between the sleeve and the market.

A 14.2% single-day move in the stored index series on 2025-05-13 looks like an
error and is not one: it is 22 calendar sessions of SPY compounded, because the
previous decision date was three weeks earlier. Every such value in the series
was checked against a fresh close-to-close series; 79% of dates match to 1e-6
and the rest are gap-spanning values.

