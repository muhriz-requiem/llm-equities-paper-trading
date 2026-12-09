// project_main dispatcher Worker (Cloudflare Workers, free plan).
//
// Why: GitHub Actions' own scheduler has been delivering `schedule` events
// 2.5-7.5h late since 2026-08-26 (community discussions #207346/#210625),
// so every trade window was missed.  `workflow_dispatch` runs start within
// seconds — this Worker fires the dispatch API on time, retries once on
// transient errors, and Telegram-pings BOTH outcomes so a silent failure
// is impossible.
//
// Cron triggers to configure in the dashboard (UTC).  NOTE Cloudflare's
// day-of-week convention: `1-5` is displayed/fired as SUNDAY-THURSDAY
// (observed 2026-11-13 in the dashboard description), so Mon-Fri is
// expressed as `2-6`:
//   47 20 * * 2-6   -> evening ENTRY workflow  (window opens 20:50 UTC)
//   34 13 * * 2-6   -> morning EXIT workflow   (window opens 13:35 UTC)
//
// Secrets (Worker -> Settings -> Variables & Secrets):
//   GH_DISPATCH_TOKEN   REQUIRED. Fine-grained PAT, ONLY muhriz-requiem/
//                       workspace, Actions: Read and write, 90-day expiry.
//                       Never commit it, never paste it in chat.
//   TELEGRAM_BOT_TOKEN  optional. Enables success/failure pings.
//   TELEGRAM_CHAT_ID    optional. Your chat id.
//
// Dispatch body carries NO inputs, so the workflow's mode falls back to
// "scheduled" semantics (the CLOUD_TRADING_ENABLED repo-variable gate
// applies, exactly like a scheduled run).

const REPO = "muhriz-requiem/llm-equities-paper-trading";
const REF = "v3-research-lane";

const EVENING = { file: "project-main-overnight.yml", label: "evening entry" };
const MORNING = { file: "project-main-overnight-morning.yml", label: "morning exit" };

async function dispatchOnce(token, file) {
  return fetch(
    `https://api.github.com/repos/${REPO}/actions/workflows/${file}/dispatches`,
    {
      method: "POST",
      headers: {
        Authorization: `Bearer ${token}`,
        Accept: "application/vnd.github+json",
        "Content-Type": "application/json",
        "User-Agent": "project-main-dispatcher",
        "X-GitHub-Api-Version": "2022-11-28",
      },
      // No "inputs": mode stays empty -> scheduled semantics in the workflow.
      body: JSON.stringify({ ref: REF }),
    },
  );
}

async function telegram(env, text) {
  if (!env.TELEGRAM_BOT_TOKEN || !env.TELEGRAM_CHAT_ID) return;
  try {
    await fetch(
      `https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/sendMessage`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ chat_id: env.TELEGRAM_CHAT_ID, text }),
      },
    );
  } catch (err) {
    // Alerting is best-effort; never let it mask the dispatch result.
    console.log("telegram ping failed:", String(err));
  }
}

async function runDispatch(env, wf) {
  const token = env.GH_DISPATCH_TOKEN;
  if (!token) {
    console.log(`dispatcher: GH_DISPATCH_TOKEN unset — ${wf.label} NOT dispatched`);
    await telegram(env, `dispatcher: GH_DISPATCH_TOKEN unset — ${wf.label} NOT dispatched`);
    return;
  }
  let resp = await dispatchOnce(token, wf.file);
  console.log(`dispatcher: ${wf.label} attempt 1 -> HTTP ${resp.status}`);
  if (resp.status !== 204) {
    // One retry after 15s (transient 5xx / rate-limit hiccups).
    await new Promise((resolve) => setTimeout(resolve, 15000));
    resp = await dispatchOnce(token, wf.file);
    console.log(`dispatcher: ${wf.label} attempt 2 -> HTTP ${resp.status}`);
  }
  if (resp.status === 204) {
    console.log(`dispatcher: ${wf.label} dispatched OK`);
    await telegram(env, `dispatcher: ${wf.label} dispatched OK — run starts within seconds`);
  } else {
    console.log(`dispatcher: ${wf.label} dispatch FAILED (HTTP ${resp.status})`);
    await telegram(
      env,
      `dispatcher: ${wf.label} dispatch FAILED (HTTP ${resp.status}) — ` +
        "check the PAT (expiry/permissions); GitHub crons remain the fallback",
    );
  }
}

export default {
  async scheduled(event, env, ctx) {
    console.log(`dispatcher: cron '${event.cron}' fired`);
    // event.cron is the exact cron string that fired; map on the HOUR field
    // so dashboard edits to the minute do not break the mapping.
    const hour = (event.cron || "").split(" ")[1];
    const wf = hour === "20" ? EVENING : hour === "13" ? MORNING : null;
    if (!wf) {
      console.log(`dispatcher: unmapped cron '${event.cron}'`);
      await telegram(env, `dispatcher: unmapped cron '${event.cron}' fired — check dashboard triggers`);
      return;
    }
    ctx.waitUntil(
      runDispatch(env, wf).catch((err) => {
        console.log(`dispatcher: ${wf.label} threw ${String(err)}`);
        return telegram(env, `dispatcher: ${wf.label} threw ${String(err)} — GitHub crons remain the fallback`);
      }),
    );
  },
};
