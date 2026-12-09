# Cloud overnight autopilot (GitHub Actions, free tier)

> 2026-11-10 update: split into two workflow files (evening entries /
> morning exits) after observing GitHub schedule skips and delays; added
> the checked-delivery Telegram notify and a 51-name universe.  The
> defensive-sleeve (SH/PSQ/GLD/TLT) + panic-exception idea was studied and
> is documented-but-not-adopted — see
> `experiments/study_defensive_overnight.py` and
> `data/defensive_sleeve_study.json`.
>
> 2026-11-13 update: GitHub's scheduler degraded platform-wide (schedule
> events delivered 2.5-7.5h late -> every trade window missed for a week).
> Overnight-loop fixes shipped that day pin the same-run instant-exit bug,
> post-close resting exits for missed mornings, and cheap no-op runs
> (tests in `tests/test_overnight_loop.py`).
>
> 2026-11-14 update: the on-time trigger is **cron-job.org →
> `workflow_dispatch`** (15:47 ET entry / 08:34 ET exit, Mon-Fri) — setup
> and the two dispatch gotchas documented in `../cronjob/README.md`. A
> Cloudflare-Worker dispatcher was tried first and abandoned (its free-plan
> cron triggers never fired; see `../cloudflare/README.md`). The `.yml`
> schedule crons stay active as a fallback; late no-op runs now exit in
> ~3 min with a visible guard line instead of burning their timeout.

## What it does

Two workflow files at the repo root run the existing
`python -m src.cli overnight` cycle with **no PC**:

| File | Cron (UTC) | What happens |
|---|---|---|
| `project-main-overnight.yml` (evening) | `35 20` + backup `50 20`, Mon–Fri | Loop sleeps to 20 min before the close, runs the full LLM analysis (~10 min measured at deepseek high/max on 51 names), submits top-N approved BUYs ~20:52–20:56; close 21:00; the **30-min** timeout ends the run post-close — inert, state already persisted. The kill must never land inside the submit window. |
| `project-main-overnight-morning.yml` (morning) | `40 13` + backup `5 14`, Mon–Fri | Same CLI: mechanical next-open **SELLs at held quantity** of every overnight entry (window opens 13:35; sells land ~13:36–13:40). The **10-min** timeout kills it ~13:50 — hours before any entry window, so the morning file can never place an entry order. |

Backup crons are safe by construction: entries are idempotent
(`entered_today` session-store check), exits are idempotent (a ticker with
no live position is never re-sold), and the shared concurrency groups
serialize runs. Cost math: 2 evening × 30 min + 2 morning × 10 min ≈ 80
min/trading day ≈ **1,700 min/mo**, inside the 2,000 free private-repo
minutes.

Actions being minutes-late is safe **by construction**: the loop queries
Alpaca `/v2/clock` itself; a late start inside the entry window enters
immediately; a start after the close sleeps to the next open — **no order
can ever land after hours** (worst case: a skipped day).

## Why the state branch

The overnight cycle's cross-run memory (which entries must exit tomorrow)
lives in `data/decisions.sqlite3`'s session store.
Runners are ephemeral, so every run:

1. Restores the file from the dedicated `cloud-state` branch (if any), and
2. Force-pushes it back (`Persist state` step, `if: always()`).

The branch is a data mirror only — one bot commit per run, source commits
stay on the default branch. Deleting the branch resets cloud state to the
last committed repo value (a fresh paper start is also fine: the broker
already owns positions; the store being empty only means those positions
stop receiving *mechanical* overnight exits — reconcile/unwind them in the
Alpaca paper UI).

## Setup (one time, ~5 minutes)

1. **Create the private repo** (this monorepo has no remote yet):
   GitHub → New repository → name e.g. `workspace` → Private → no
   README/initialize. Then from `<repo root>`:
   ```
   git remote add origin https://github.com/<you>/workspace.git
   git push -u origin v3-research-lane
   ```
   (Or install the GitHub CLI and I can script every step:
   `winget install GitHub.cli` then `gh auth login` once.)
2. **Secrets** (Settings → Secrets and variables → Actions → Secrets):
   * `ALPACA_API_KEY`, `ALPACA_SECRET_KEY` — the paper keys from `.env`
   * `LLM_API_KEY` — OpenCode Go personal key
   * `EDGAR_IDENTITY` — optional (insider analyst)
   * `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` — optional; send @BotFather
     a `/newbot` token and your chat id to get run notifications
3. **Variable**: `CLOUD_TRADING_ENABLED` (Variables tab) — leave unset
   until the test pass is green, then set to `true` to arm the schedule.
4. **First validation**: Actions → project-main-overnight → Run workflow
   → mode `test`. Expected: dependencies install, clock resolves, one
   analysis-only overnight pass (zero orders — the CLI forbids submit
   under `--no-wait`), `cloud-state` branch created, optional Telegram
   ping. Broken keys/data show up here at $0 risk.

## Cost

| Item | Free budget | Our use |
|---|---|---|
| Actions minutes (private repo) | 2,000 min/mo | ≈ 80 min/trading day ≈ 1,700/mo worst case (incl. backup-cron no-ops and holidays) |
| Go LLM | $60/mo allowance | `deepseek-v4.1-flash`. Measured on a real technical prompt: low 3.9k / 25 s, medium 4.8k / 34 s, high 6.1k / 42 s completion. 2026-12-02 the allowance hit 97% and analysts were downshifted to `medium`/debate `high`; 2026-12-04 it hit 100% and the entry run 429'd every call (51 placeholder decisions, no buys). Back on `high`/`max`; the meter resets 2026-12-07T01:12Z. |
| Alpaca paper | free | — |

## Known trade-offs / not adoptable

* The submit↔session-log window is a (tiny) race: a timeout landing
  exactly between broker submission and `log_action` would leave an order
  live but unrecorded → next morning it doesn't receive its mechanical
  exit. Millisecond-scale, but non-zero; the Alpaca paper UI reconcile
  (RUNBOOK step 4 / section C) remains the human catch-all. A
  "log-before-submit journal + post-hoc reconcile" upgrade is available
  if this ever materially matters.
* Cron timestamps and holiday calendars: monday-friday schedule fires on
  market holidays too (cheap no-ops: the loop sleeps and the timeout
  wastes ≤ job-timeout minutes).
* Regime/data caches (`data/cache`) are NOT carried across runs (only the
  session store); each cloud run refetches them — costs a bit of
  yfinance quota, nothing else.
