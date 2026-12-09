# Cloudflare dispatch worker (SUPERSEDED 2026-11-14 — kept as a record)

> **This worker was deleted from the Cloudflare account on 2026-11-14.** Its
> cron triggers never fired a single scheduled invocation on the free plan
> (zero `scheduled` events over five scheduled windows on 2026-11-13, with
> schedules verified server-side via the API). The on-time trigger is now
> **cron-job.org → GitHub `workflow_dispatch`** — see
> `../cronjob/README.md`.
>
> Two durable lessons this experiment produced (both valid for any future
> Cloudflare Workers work):
>
> 1. **Dashboard-editor deploys reset the worker's cron schedules** to the
>    (stale) schedule list captured by the editor session — confirmed via
>    `GET /accounts/{id}/workers/scripts/{name}/schedules` showing
>    `modified_on` == the deploy timestamp after added triggers vanished.
>    Schedule edits made in the dashboard UI did not persist server-side
>    despite the UI showing them.
> 2. `PUT /accounts/{id}/workers/scripts/{name}/schedules` with
>    `[{"cron": "..."}]` works from the logged-in dashboard session and
>    propagates to the service-environment store.

---

# original setup notes (historical)

GitHub Actions' own `schedule` delivery degraded platform-wide (since
2026-08-26; community discussions #207346, #210625): our 11 observed
schedule events were materialized **2.5–7.5 h late**, so no trade window
was ever reached. `workflow_dispatch` bypasses the cron queue and starts
runs within seconds — a Worker fires it on time.

Architecture:

```
Cloudflare Worker (2 cron triggers, UTC)
  47 20 * * 1-5  -> POST dispatch project-main-overnight.yml          (entry)
  34 13 * * 1-5  -> POST dispatch project-main-overnight-morning.yml  (exit)
                   + 1 retry after 15 s on non-204
                   + Telegram ping on SUCCESS and FAILURE (dead-man's switch)
GitHub Actions workflows unchanged; the .yml `schedule` crons stay active
as a free fallback (idempotency: entered_today / exits-at-held-qty).
```

Timing (why 20:47/13:34): the runner needs ~3–5 min of setup before the
CLI loop starts. 20:47 → loop live ~20:50–20:52, either sleeps into the
entry window or (setup slow) starts the cycle immediately; analysis ~1–3
min; submissions land ~20:53–20:57, safely before the 21:00 close.
13:34 → exits fire right after the 13:35 exit window opens.

## One-time setup (browser only, ~10 min)

1. **Fine-grained PAT** — github.com → Settings → Developer settings →
   Personal access tokens → Fine-grained tokens → *Generate new token*:
   - Token name: `cloudflare-dispatch`; Expiration: **90 days**
     (calendar a reminder; the Worker alerts on HTTP 401 when it lapses).
   - Repository access: **Only select repositories** → `muhriz-requiem/llm-equities-paper-trading`.
   - Permissions → Repository permissions → **Actions: Read and write**
     (Metadata read-only is implicit).
   - Generate and copy the value **now** — GitHub shows it once. It goes
     ONLY into the Worker secret in step 3; never into chat, never into
     the repo.
2. **Cloudflare account** — dash.cloudflare.com → sign up (free).
3. **Create the Worker** — Workers & Pages → *Create* → *Worker* → name
   `project-main-dispatch` → Deploy the hello-world → *Edit code* → paste
   the full contents of `deploy/cloudflare/dispatch-worker.js` → Deploy.
4. **Secrets** — Worker → Settings → Variables & Secrets → add:
   - `GH_DISPATCH_TOKEN` (type **Secret**) = the PAT from step 1.
   - `TELEGRAM_BOT_TOKEN` (Secret) — same bot as the workflows.
   - `TELEGRAM_CHAT_ID` (Text) — your chat id.
5. **Cron triggers** — Worker → Settings → Triggers → Cron Triggers → add
   exactly: `47 20 * * 2-6` and `34 13 * * 2-6` (dashboard times are UTC).
   NOTE Cloudflare's day-of-week convention is shifted from standard cron:
   their `1-5` is displayed/fired as **Sunday–Thursday** (observed in the
   dashboard description 2026-11-13), so Mon–Fri must be written `2-6` —
   the trigger description should read "Monday through Friday".
6. **Verify today (no waiting for Monday)** — temporarily add a third
   trigger `0,5,10,15,20,25,30,35,40,45,50,55 * * *` (every 5 min; the
   dashboard rejects `*/5` step syntax, and the hour field `*` maps to
   the morning workflow). Within minutes, GitHub Actions shows
   `project-main-overnight-morning` runs (workflow_dispatch, exit 0) and
   Telegram receives the dispatcher ping. **Remove the test trigger
   afterwards** (the free plan caps cron triggers per Worker).

## What you should see in normal operation

- ~20:47 UTC Mon–Fri: Telegram `dispatcher: evening entry dispatched OK`,
  then the workflow's own run ping (~15 min later) with the entry result.
- ~13:34 UTC Mon–Fri: `dispatcher: morning exit dispatched OK`, then the
  run ping. Missing pings = something is wrong; the dispatch result
  itself is alerted, and run-level failures arrive via the workflow's
  `telegram ok: True` notify.

## Failure modes and fallbacks

| Failure | Detection | Fallback |
|---|---|---|
| PAT expires (90 d) | Worker Telegram alert `HTTP 401` | Generate a new PAT, update the secret |
| Worker dispatch error | Telegram alert with HTTP status | GitHub `schedule` crons (late but occasionally on-time; idempotent) |
| GitHub runner queue delay | run created fast, startedAt later | Rare; timeouts are outside trade windows by design |
| Cloudflare outage | Missing dispatcher ping | GitHub crons; restore the Worker when back |

Cost: 2 dispatch HTTP calls/day ≈ 60 req/mo against 100k/day free;
Actions minutes unchanged (~1,700/mo worst case, less now that no-op
runs exit in ~3 min).
