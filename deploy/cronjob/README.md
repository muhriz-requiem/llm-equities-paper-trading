# On-time trigger: cron-job.org → GitHub workflow_dispatch

GitHub Actions' `schedule` delivery has been degraded platform-wide since
2026-08-26 (community discussions #207346/#210625): our 11 observed schedule
events were materialized **2.5–7.5 h late**, so no trade window was ever
reached. A Cloudflare-Worker dispatcher was tried first and abandoned — its
cron triggers never fired on the free plan (see `../cloudflare/README.md`).
**cron-job.org is the on-time trigger**: dispatches start GitHub runs within
seconds, and each job page has a **Test run** button that verifies the full
chain instantly, no waiting.

Architecture:

```
cron-job.org (2 jobs, timezone America/New_York, Mon-Fri)
  15:42 ET  -> POST .../project-main-overnight.yml/dispatches           (entry)
  08:34 ET  -> POST .../project-main-overnight-morning.yml/dispatches   (exit)
               headers: Authorization: Bearer <fine-grained PAT>
                        Content-Type: application/json
                        Accept: application/vnd.github+json
                        X-GitHub-Api-Version: 2022-11-28
               body:    {"ref":"v3-research-lane","inputs":{"mode":"entry"|"exit"}}
GitHub Actions workflows unchanged; the .yml `schedule` crons stay active as
a fallback (idempotent: entered_today / exits-at-held-qty; late no-op runs
now exit in ~3 min thanks to the post-close guard in cmd_overnight).
```

## The two gotchas that cost a day

1. **`workflow_dispatch` inputs have DEFAULTS even via the API.** A dispatch
   body with no `inputs` made the workflow receive `mode="test"`
   (analysis-only, never submits). The body must carry
   `"inputs":{"mode":"entry"}` (evening) / `{"mode":"exit"}` (morning)
   explicitly. Verified via run logs: `submit=False no-wait` → fixed to
   `submit=True`.
2. **Cloudflare free-plan cron triggers did not fire at all** for a
   brand-new worker over five scheduled windows (details in
   `../cloudflare/README.md`). Don't route time-critical triggers through
   Cloudflare Workers cron on the free plan.

## Current job configuration (cron-job.org, free account)

| Job | Title | Schedule (ET) | Workflow | inputs.mode |
|---|---|---|---|---|
| evening entry | `project-main evening entry` | `42 15 * * 1-5` | `project-main-overnight.yml` | `entry` |
| morning exit | `project-main morning exit` | `34 8 * * 1-5` | `project-main-overnight-morning.yml` | `exit` |
| post-open exit | `project-main post-open exit` (id 8952526) | `32 9 * * 1-5` | `project-main-overnight-morning.yml` | `open` |

**The post-open job is required, not optional.** The broker accepts
`opg` (market-on-open) only for WHOLE quantities:

```
HTTP 422 {"code":42210000,"message":"fractional orders must be DAY orders"}
```

Every position this account has opened is fractional (notional sizing,
Kelly still unusable), so a fractional exit can never be armed before the
open — it must be sold with a DAY market order inside the session. The
08:34 job therefore *defers* (`overnight exit deferred to the open: SPY`)
and stops; the 09:32 job (`--submit --exit-only`) sells it. GitHub's own
`32 14 * * 1-5` cron is in the workflow as a fallback but is subject to
the platform-wide lateness already documented here; the 15:47 ET entry run
is the last-resort exit (it is inside regular hours, so it sells too).

Job 8952526 was created 2026-11-26 by cloning the morning job, so it
inherits the Authorization header, `Accept`/`Content-Type` headers,
timezone (America/New_York), Mon–Fri day selection and POST method
without any secret being re-entered. Its Test run returned
`204 No Content` and dispatched run 45877640491, which took the
`MODE="open"` branch (`--submit --exit-only`). The same response showed
`github-authentication-token-expiration: 2027-02-12`, matching the PAT
rotation date below.

Timing rationale: the runner needs ~1 min setup (measured 42 s on
2026-12-02); 15:42 ET → loop live ~15:43 ET, `DEFAULT_ENTRY_BEFORE_CLOSE=20`
starts the deep analysis immediately (10m18s measured at high/max on the
51-name universe; a medium/high downshift is faster but is no longer in
force), and entries submit ~15:52–15:54, inside the 15:50–16:00 ET window
with ~6 minutes of slack. The previous 15:47 dispatch started the analysis with only 10 minutes
left and finished after the close. 08:34 ET → exits fire right after the
08:35 ET exit window opens. Both verified end-to-end on 2026-11-14
(HTTP 204 → run in seconds → correct branch → `telegram ok: True`).

## PAT lifecycle

- Fine-grained PAT, **only `muhriz-requiem/llm-equities-paper-trading`**, permission
  **Actions: Read and write**. Stored ONLY in the cron-job.org header
  configs (never committed, never pasted in chat). The token is pasted by
  the operator into cron-job.org's UI.
- Expires ~2027-02-12 (90 days from 2026-11-14 creation). Confirmed live
  on 2026-11-26 by the `github-authentication-token-expiration` response
  header of a test run. The replacement ritual: generate a new token,
  update ALL THREE jobs' Authorization headers (select-all + paste in
  each), run each job's Test run once, delete the old token. A dead token
  shows up as HTTP 401 in the job history.
- If the operator chooses to rotate, nothing else holds the token (the
  Cloudflare worker that had a copy was deleted).

## Failure modes and fallbacks

| Failure | Detection | Fallback |
|---|---|---|
| Fractional exit deferred, no post-open trigger | 08:34 ping says `deferred to the open` but no 09:32 run appears | The 15:47 ET entry run sells it in-session (its exit gate runs first) |
| PAT expired/revoked | cron-job.org job history shows HTTP 401; the workflow's Telegram ping goes silent at the expected time | Update both jobs' headers with a new PAT |
| cron-job.org outage | Missing dispatcher run in GitHub Actions at the expected time | GitHub `schedule` crons (late but occasionally on-time; idempotent) |
| GitHub runner queue delay | run created fast, startedAt later | Rare; timeouts sit outside trade windows by design |
| Missed Telegram ping | The expected-time ping absent | Check Actions directly; the run history in cron-job.org shows every execution + status |

Cost: 3 dispatch HTTP calls/day ≈ 90 req/mo against cron-job.org's free
tier; Actions minutes unchanged (~1,700/mo worst case, less now that no-op
runs exit in ~3 min).
