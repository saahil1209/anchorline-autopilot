import { test } from "node:test";
import assert from "node:assert/strict";
import { dispatch, modeFor, MODES } from "../src/index.js";

const env = { GITHUB_TOKEN: "t0ken", GITHUB_REPO: "owner/repo", GITHUB_REF: "main", WORKFLOW_FILE: "autopilot.yml" };
const noSleep = async () => {};

test("five crons map to the five trading-day jobs", () => {
  assert.deepEqual(Object.values(MODES).sort(), ["close", "mark", "midday", "open", "report"]);
  assert.equal(modeFor("45 14 * * MON-FRI"), "open");
  assert.equal(modeFor("0 0 * * *"), null);
});

test("dispatch posts the mode to the workflow with the token and the ref", async () => {
  let seen;
  const fetchImpl = async (url, init) => { seen = { url, init }; return { status: 204 }; };
  const result = await dispatch(env, "open", fetchImpl, noSleep);
  assert.equal(result.attempt, 1);
  assert.equal(seen.url, "https://api.github.com/repos/owner/repo/actions/workflows/autopilot.yml/dispatches");
  assert.equal(seen.init.method, "POST");
  assert.equal(seen.init.headers.Authorization, "Bearer t0ken");
  assert.deepEqual(JSON.parse(seen.init.body), { ref: "main", inputs: { mode: "open" } });
});

test("a failed attempt is retried and a later success counts", async () => {
  let calls = 0;
  const fetchImpl = async () => (++calls < 3 ? { status: 502 } : { status: 204 });
  assert.equal((await dispatch(env, "mark", fetchImpl, noSleep)).attempt, 3);
});

test("a network error is retried, then reported", async () => {
  const fetchImpl = async () => { throw new Error("offline"); };
  await assert.rejects(dispatch(env, "close", fetchImpl, noSleep), /failed after 3 attempts: Error: offline/);
});

test("a missing token fails loudly without calling GitHub", async () => {
  let called = false;
  await assert.rejects(dispatch({ ...env, GITHUB_TOKEN: "" }, "open", async () => { called = true; }, noSleep), /GITHUB_TOKEN/);
  assert.equal(called, false);
});
