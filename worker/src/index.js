// Starts the autopilot workflow on a schedule. The five crons in wrangler.toml are the primary trigger (SPEC D21);
// GitHub's own schedule is the backup, and a job that already ran for its slot does nothing, so a double start is harmless.
export const MODES = {
  "30 13 * * MON-FRI": "report",
  "45 14 * * MON-FRI": "open",
  "30 17 * * MON-FRI": "midday",
  "25 20 * * MON-FRI": "close",
  "15 21 * * MON-FRI": "mark",
};
const ATTEMPTS = 3;

export function modeFor(cron) {
  return MODES[cron] ?? null;
}

export async function dispatch(env, mode, fetchImpl = fetch, sleep = (ms) => new Promise((r) => setTimeout(r, ms))) {
  if (!env.GITHUB_TOKEN) throw new Error("GITHUB_TOKEN is not set");
  const url = `https://api.github.com/repos/${env.GITHUB_REPO}/actions/workflows/${env.WORKFLOW_FILE}/dispatches`;
  let last = "";
  for (let attempt = 1; attempt <= ATTEMPTS; attempt++) {
    try {
      const response = await fetchImpl(url, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${env.GITHUB_TOKEN}`,
          Accept: "application/vnd.github+json",
          "X-GitHub-Api-Version": "2022-11-28",
          "User-Agent": "autopilot-trigger",
        },
        body: JSON.stringify({ ref: env.GITHUB_REF, inputs: { mode } }),
      });
      if (response.status === 204) return { mode, attempt };
      last = `HTTP ${response.status}`;
    } catch (error) {
      last = String(error);
    }
    if (attempt < ATTEMPTS) await sleep(attempt * 2000);
  }
  throw new Error(`dispatch of ${mode} failed after ${ATTEMPTS} attempts: ${last}`);
}

export default {
  async scheduled(event, env, ctx) {
    const mode = modeFor(event.cron);
    if (mode === null) return;
    ctx.waitUntil(dispatch(env, mode));
  },
};
