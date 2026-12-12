# Claude Code prompts: Autopilot v2 (Anchorline news pilot)

One slice per session. Start each with `/clear`, switch to plan mode (Shift+Tab), paste the prompt, review the plan, approve. Before clearing, ask Claude Code to record decisions in `docs/DESIGN.md`. Commit after each slice passes its gate.

## Timeline (IST)

| When | Slices |
|---|---|
| Fri 11 Dec, daytime | K0, S1, S2 |
| Fri 11 Dec, afternoon to evening | S3, S4 |
| **Fri 11 Dec, 8:00 pm to 2:30 am** | **S5: live paper smoke test on the test account** (the only market session before the pilot) |
| Sat 12 Dec | S6, S7 |
| Sun 13 Dec | S8, go-live checklist, **submit by end of day** |
| Mon 14 to Fri 18 Dec | W: the test window; daily check only |
| Sat 19 Dec | R: final review |

If you fall behind, cut in this order:
1. the midday run;
2. the Cloudflare backup trigger (keep the duplicate GitHub crons);
3. free-text restrictions from email (keep typed changes);
4. dashboard charts (keep tables);
5. the Claude-written summary (send the template);
6. eval cases beyond 20 for proposals and 10 for conditions.

Never cut:
- paper-only;
- the gate;
- the 3-day exit and the Friday flatten;
- news links on every trade;
- the sender check;
- the evening email;
- the three dashboard views.

If S5 misses tonight's session, the first real orders happen inside the pilot. Say so in DESIGN.md and test harder with mocks.

## Before K0

- A **public** GitHub repo, cloned locally, so the submitted link opens (SPEC D10). `CLAUDE.md` at the root; `docs/SPEC.md` and `docs/PROMPTS.md` in `docs/`.
- Alpaca: two paper accounts, a **test** account for building and a clean **pilot** account for 14 to 18 Dec. Have the key pair for each, from the paper dashboard.
- An Anthropic API key.
- A dedicated Gmail account for the system: 2-step verification on, an app password created, and IMAP enabled.
- `.env` (gitignored) with the variables in SPEC §13. Point it at the test account until S8. Never paste keys into chat.
- Set `SEC_USER_AGENT` in `.env` to the name and contact address EDGAR will see (SPEC D18).

## K0. Kickoff (no code)

```
Read CLAUDE.md and docs/SPEC.md in full. Inspect the repository; don't assume it is empty.

Do not write application code, place orders, send email, or make any call that changes state. Read-only calls are fine: confirm the Alpaca paper keys work (account status, cash, buying power, clock, calendar for 14 to 18 Dec) and print nothing secret.

Produce docs/DESIGN.md, at most about 5 pages:
1. Summary: what the system does across one trading day, job by job, with ET and IST times.
2. Requirements matrix: every rule R1 to R13 in SPEC §2 and every hard rule in CLAUDE.md, the module that enforces it, and the test that will prove it.
3. API check, with links and today's date, flagging anything SPEC assumes that the APIs don't support:
   - alpaca-py: trading client, account, clock, calendar, assets and the fractionable flag, latest trade/quote, daily bars, news, market orders with notional and client_order_id, order lookup by client_order_id;
   - SEC EDGAR: current filings feed, CIK-to-ticker map, rate limit, User-Agent rule;
   - press wire RSS: GlobeNewswire, PR Newswire, Business Wire;
   - Gmail: IMAP/SMTP with an app password, and the Authentication-Results header;
   - anthropic: messages with structured output or tool use.
4. Sources: for each source in SPEC §4, whether it is free, how fresh it is, whether items carry tickers, and whether its links open publicly without a login (test 3 real links each).
5. Models: confirm the model IDs in SPEC are current on docs.claude.com, with prices for the cost log.
6. Universe: draft config/universe.csv from a named public source of S&P 500 constituents, with the date, GICS sectors and CIKs. Show it to me; it is not final until I approve it.
7. Hosting: confirm GitHub Pages works for the dashboard from the public repo, and check GitHub Actions cron reliability and the Cloudflare Worker backup trigger (D10, D15).
8. Conflicts: anything in SPEC that contradicts the brief, CLAUDE.md or itself, with your recommendation. Don't resolve anything silently.
9. Decision register: SPEC §15 (D1 to D18, approved 11 Dec 2026) plus anything new, each new one with a recommended default marked "not yet approved".
10. Top 5 risks for a 5-day unattended run, and whether the timeline above holds.

Then stop and list what you need from me.
```

## S1. Foundation

```
Implement slice S1:
- the repo layout from CLAUDE.md;
- config loading with pydantic models for pilot.yaml, limits.yaml, sources.yaml and families.csv (reject invalid values with a clear message);
- active conditions = pilot.yaml plus applied changes from data/conditions.jsonl, never exceeding limits.yaml;
- Alpaca and Anthropic clients with the paper-only assertion;
- the JSONL log writer with secret redaction and a cost logger;
- the HALT check;
- run.py with modes report, open, midday, close, mark, inbox and dry-run (all but dry-run can be stubs for now), and the ET window check using Alpaca's clock and calendar.

Write the tests first:
- the paper assertion exits on a non-paper account, and no code path accepts a live switch (include a test that fails if "paper=False" appears anywhere in src/);
- invalid config is rejected;
- an applied condition change that exceeds limits.yaml is rejected;
- secrets never appear in log output;
- with data/HALT present, a trading job places nothing and exits cleanly;
- each job exits quietly outside its window and on a non-trading day.

Gate: all tests pass, and `python -m autopilot.run dry-run` prints the paper account's status and the active conditions.
```

## S2. News and trust

```
Implement slice S2 from SPEC §4:
- news/ with one module per source, normalising to the item schema;
- dedupe across sources into events;
- symbols only from source metadata or the CIK map;
- universe filtering, the max-age rule and the URL check;
- trust.py as pure functions (Beta score, update from a closed trade, sole-source floor).
No orders, no Claude.

Write the tests first, using fixture feeds:
- the same story from two sources becomes one event that credits both;
- an item whose symbols are outside the universe is dropped and counted;
- an item older than max_age_hours is not new;
- an item whose URL fails can never be a trade reason;
- no symbol ever comes from headline text;
- golden tests for trust updates (a win, a loss, a multi-source trade, the floor).

Gate: tests pass, and dry-run prints the last 24 hours of items by source with their symbols, plus the trust table.
```

## S3. Proposals and evals

```
Implement slice S3 from SPEC §5 and §12: propose.py and prompts/propose.md.
- One call per run for all symbols with new items.
- News inside <news> tags as untrusted data; conditions inside <conditions> tags.
- Output validated with pydantic; one retry with the validation error; fail closed.
- Scoring, corroboration, the chase check, ranking with ties by symbol, sizing in code.
- Every considered symbol logged to data/proposals.jsonl with its score and why it was or wasn't bought.
- Model ID, prompt version, tokens and cost in every log line.

Draft evals/propose_cases.jsonl with at least 30 cases, including at least 6 prompt-injection cases. Show me the cases and labels and wait for my confirmation before running the eval.

Tests:
- decisions for unknown symbols are dropped;
- a news_id not in the input, or not listing that symbol, invalidates the BUY;
- a BUY with no verified URL is dropped;
- invalid output triggers exactly one retry, and retry exhaustion means no new buys;
- no new items means no call;
- EXIT for a symbol we don't hold is dropped.

Gate: the eval report in evals/results/ meets the SPEC §12 pass bar, and dry-run prints today's proposals with scores, reasons and links from live news.
```

## S4. Exits, gate and orders (mocked)

```
Implement slice S4 from SPEC §6, §7 and §8:
- exits.py;
- risk/gate.py with every check in §7, in that order;
- orders.py (order building, client_order_id, sells before buys, the fractionable check, fill polling, reconciliation, positions.jsonl rows with reason and links).
orders.submit() must accept only the gate's ApprovedOrders type. In this slice the call to Alpaca is mocked; nothing reaches the broker.

Write the tests first:
- one pass and one fail test for every gate check;
- the 3-day exit for entries on each day Mon to Fri, including the Fri 18 Dec flatten;
- stop loss and take profit;
- the drawdown halt sells everything and creates data/HALT;
- the daily-loss stop blocks buys but not exits;
- a reconciliation mismatch allows exits only;
- a buy without a verified news link is rejected;
- 10% cap and cash floor at the latest price;
- a second run with the same run_id submits nothing;
- no order is built while the market is closed;
- there is no way to call submit with anything but gate output.

Gate: tests pass, and dry-run prints approved and rejected orders with their reasons.
```

## S5. Live paper smoke test (Fri 11 Dec, 8:00 pm to 2:30 am IST)

```
Implement slice S5: connect orders.submit() to the Alpaca TEST paper account (check the account id against .env before anything is sent) and poll for fills.

During tonight's US session, started by hand:
1. one open run with real proposals, capped at 3 buys by a temporary test override in config, never in code;
2. a close run that sells every position, using a test-only setting that treats day 0 as the sell day.

Then compare data/orders.jsonl, data/positions.jsonl and the fills with Alpaca's order history.

Gate: orders, fills and logs match Alpaca; a second open run with the same run_id submits nothing; the test account ends the night flat with no open orders; the test override is removed and committed as removed.
```

## S6. Inbox and condition changes

```
Implement slice S6 from SPEC §9:
- conditions.py: IMAP read; the sender check (exact From plus DKIM or DMARC pass from Authentication-Results);
- prompts/conditions.md: parsing into the typed ConditionChange;
- validation against limits.yaml, appending to data/conditions.jsonl, and the acknowledgement email to REPORT_TO;
- the inbox job and the inbox check at the start of every trading run.

Draft evals/conditions_cases.jsonl with at least 15 cases. Show me the cases and labels and wait for my confirmation before running the eval.

Write the tests first:
- a spoofed From with failing DKIM changes nothing;
- an unknown sender is logged by sender and subject only, never replied to, and never parsed;
- a question from Karthik changes nothing;
- tightening is applied; loosening beyond limits.yaml is rejected and explained;
- requests to go live, change recipients, reveal keys, short or use margin are refused;
- injection inside a forwarded message is ignored;
- an applied change is in force at the next run, and close_all_now produces exits;
- acknowledgements go only to REPORT_TO.

Gate: the eval meets the pass bar, and I send three real emails from a same-domain address allowlisted in a test-only config: a clear change, a loosening beyond limits, and a question. The system handles each correctly and acknowledges.
```

## S7. Evening report and dashboard

```
Implement slice S7 from SPEC §10 and §11:
- report.py with every section, HTML plus plain text, readable on a phone; the quiet-day explanation from proposals.jsonl; the Claude summary checked by numberGuard with the template fallback; alert emails for failed or halted runs; SMTP to REPORT_TO only;
- dashboard.py building site/ with index, /karthik/, /family/ and /owner/ from data/*.jsonl, including the cost per day and the source trust history.

Tests with fixture logs:
- each report section and each dashboard view renders;
- a quiet day explains why;
- numberGuard catches an invented number and falls back;
- [HALTED] and [ERROR] subjects;
- sending refuses without REPORT_TO and refuses any other recipient;
- the built site contains no secrets or email bodies;
- the family view's numbers equal the portfolio's times the family's share.

Gate: I receive a real report built from the S5 smoke-test data and confirm it reads well on my phone, and the three dashboard pages open on my phone.
```

## S8. Schedule, deploy and go-live (Sat 12 to Sun 13 Dec)

```
Implement slice S8 from SPEC §3 and §13:
- .github/workflows/autopilot.yml with every cron plus a duplicate trigger, window checks from Alpaca's calendar, the concurrency group, committing data/ back, building and deploying the dashboard, secrets from GitHub Secrets, and workflow_dispatch with every mode;
- the Cloudflare Worker backup trigger (D15).

Then harden. Each case gets a test or a written manual check in DESIGN.md:
- Alpaca, Anthropic, EDGAR or a wire feed down;
- timeouts; partial fills; a symbol halted mid-hold;
- a missed run (the 3-day exit still happens at the next run);
- a late cron start; two triggers for the same slot;
- Gmail login failure; a dashboard deploy failure.

Go-live checklist (Sun 13 Dec):
- secrets switched to the PILOT account, which is flat with no open orders;
- dry-run of every mode in Actions on the pilot account (trading jobs exit quietly: the market is closed);
- an emailed test change acknowledged, then reverted, with the conditions log reset to empty for the pilot;
- the dashboard URL and the repo URL open in a signed-out browser;
- the pilot conditions log and data/ are clean.
Then I submit: the dashboard link, the repo link, the pilot key pair through the course form (I fill that in myself), and the system's email address.

Gate: every checklist item is ticked in DESIGN.md.
```

## W. During the window (Mon 14 to Fri 18 Dec)

```
Read data/*.jsonl for the last 24 hours and the latest GitHub Actions runs. Report in 10 lines: runs on time or missed, trades and completed-trade count vs 20, gate rejections, condition changes and whether they took effect, ignored emails, errors, Claude cost. Change nothing unless a run failed; for a fix, show me the diff first and log it in DESIGN.md with the time.
```

## R. Final review (Sat 19 Dec)

```
Read data/*.jsonl and write docs/REVIEW.md:
- return vs SPY and vs doing nothing; max drawdown;
- completed trades, win rate and average hold;
- every trade with its news link and how it ended;
- P&L by source and event type, and how trust moved;
- every condition change, when it arrived, and when it took effect;
- ignored emails;
- report timeliness, failures, gate rejections, and Claude cost per day.

Mark each kill criterion K1 to K5 as met or not, with evidence. Say plainly how little 5 days and about 20 trades can prove, and list what you would change before a longer pilot.
```
