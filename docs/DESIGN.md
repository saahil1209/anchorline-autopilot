# DESIGN: Autopilot v2 (Anchorline news pilot)

K0 output, 11 Dec 2026 (IST), Claude Code on Opus 5.5 at high effort. Read with `docs/SPEC.md` (v2) and `CLAUDE.md`.
Status: **K0 done.** D1 to D27 approved 11 Dec 2026. Waiting on `.env` and the install OK (§11) to start S1.
"UNCONFIRMED" means the docs didn't settle it; each one has a check in the slice named.

## 1. A trading day, job by job

Window 14 to 18 Dec 2026, EST: ET = UTC−5, IST = ET + 10h30m.

| IST | ET | Job | What happens |
|---|---|---|---|
| hourly | hourly | inbox + news sweep | Read new mail. Check the sender: exact From address, plus the top `Authentication-Results` from `mx.google.com` showing a DMARC pass or a DKIM pass for the From domain. Parse an authenticated message into typed changes, validate them against `limits.yaml`, append to `data/conditions.jsonl`, and acknowledge to `REPORT_TO`. Also poll PR Newswire RSS and store new items, because the feed shows only about 20 items (§3.3). |
| 7:00 pm | 08:30 | report | Build the evening email from `data/*.jsonl` and send it to `REPORT_TO` only. |
| 8:15 pm | 09:45 | open | Inbox, exits, wait for fills, news (SEC sweep, stored wire items, Alpaca news), one proposal call, score, gate, buys, wait for fills, log. |
| 11:00 pm | 12:30 | midday | Same, for news since the open run. |
| 1:55 am | 15:25 | close | Same, plus day-3 exits. On Fri 18 Dec: sell everything, no buys. |
| 2:45 am | 16:15 | mark | Mark to the close, close trades in the log, update source trust, rebuild and deploy the dashboard. Fri 18 Dec: final report. |

Every trading job runs these checks before anything else:
- `run_id = YYYY-MM-DD-<job>`;
- HALT;
- paper;
- the clock and calendar;
- whether this `run_id` already has orders (checked in our logs and in today's Alpaca orders, filtered by `client_order_id` prefix in code).

## 2. Requirements matrix

| Rule | Module | Test that proves it |
|---|---|---|
| R1 / HR1 paper only | `clients.py`, gate check 2 | non-paper account exits; grep test fails on `paper=False` or `url_override` in `src/`; no env/arg/email path to live |
| R2 runs on its own | Worker crons, workflow, `run.py` | window tests per job; duplicate trigger is a no-op; W log for 5 days |
| R3 / HR3 buy only from cited news | `propose.py`, gate check 13 | BUY with an unknown symbol, a news_id not in input, a news_id not listing the symbol, or no verified URL is dropped |
| R4 / HR7 sold within 3 trading days | `exits.py` | golden test for entries Mon to Fri; missed run sells at the next; Fri 18 flatten |
| R5 10% cap | gate check 11 (+ D19 trim) | pass/fail at latest price; trim test |
| R6 never out of cash | gate check 10 | buys capped at cash after sells minus 5% of equity; no margin, no short |
| R7 20 trades, no weak trades | `pilot.yaml`, dashboard | no code path lowers `min_score`; pace shown |
| R8 reason + news per trade | `orders.py` → `positions.jsonl` | every order row has reason, item ids, URLs, sources |
| R9 sources and learning | `sources.yaml`, `trust.py` | golden Beta updates; floor rule |
| R10 / HR4 follow Karthik, ignore others | `conditions.py` | spoofed From, missing/failed auth, unknown sender, loosening past limits, hard-rule requests, injection |
| R11 evening email incl. quiet days | `report.py` | each section renders; quiet day explains why |
| R12 dashboard, three views | `dashboard.py` | each view renders; family = portfolio × share; no secrets or email bodies in `site/` |
| R13 / HR11 email only to squad_1 | `report.py` | refuses unset or any other recipient |
| HR2 gate is final | `risk/gate.py`, `orders.py` | `submit()` rejects anything but `ApprovedOrders`; run_id re-check |
| HR5 fail closed | every module | API failure, invalid or refused Claude output, unreadable conditions → no buys, exits still go |
| HR6 once per slot | gate check 4 | second run with same run_id submits nothing; nothing sent while closed (Alpaca would queue it) |
| HR8 numbers from code | numberGuard | invented number → template summary |
| HR9 log everything | log writer | each module writes its jsonl; report built only from logs |
| HR10 secrets | log writer, `dashboard.py` | redaction test; site scan test |
| HALT | gate check 1, `report.py` | HALT present → no orders, `[HALTED]` subject |

## 3. API check

### 3.1 Anthropic
Checked 11 Dec 2026 against the claude-api reference; the models table was cached 2026-11-03.
- **Models.** `claude-sonnet-5-5` is current at $2 / $10 per million input / output tokens. `claude-haiku-5-5` is current at $0.10 / $0.50 for prompts up to 100K tokens.
- **Structured output.** Use `client.messages.parse(..., output_format=<pydantic model>)`. Forced `tool_choice` returns a 400 on Sonnet 5.5, so use structured outputs, not forced tools.
- **Thinking.** Sonnet 5.5 rejects `thinking: disabled`. Keep adaptive thinking and set `output_config.effort` explicitly: `medium` for proposals and email parsing, `low` for the summary. No sampling parameters.
- **Refusals.** Check `stop_reason == "refusal"` before reading content, and treat a refusal as invalid output (one retry, then fail closed). Add server-side fallback: beta `server-side-fallback-2026-07-01` with `fallbacks="default"` (D24).
- **Cost.** Taken from `response.usage`, with prices in `pilot.yaml`.
- Docs: https://platform.claude.com/docs

### 3.2 Alpaca (alpaca-py 0.45.0 on PyPI, needs Python ≥ 3.10)
| Need | Call | Note |
|---|---|---|
| Trading client | `TradingClient(key, secret, paper=True)` | `url_override` exists and can redirect anywhere: never pass it, and fail if `APCA_API_BASE_URL` is set. |
| Prove paper | no "is paper" field exists | Three checks, all required: the client's base URL is `https://paper-api.alpaca.markets` (attribute name checked against the installed SDK in S1); `account_number` starts with `PA` (heuristic); a live key is rejected by the paper host. UNCONFIRMED until S1 runs against the real account. |
| Account | `get_account()` | `equity`, `cash`, `buying_power`, `trading_blocked`, `account_blocked` |
| Clock / calendar | `get_clock()`; `get_calendar(GetCalendarRequest(start, end))` | Early closes show as an earlier `close`; compare, don't hard-code. Calendar request fields are UNCONFIRMED (the docs page returned a 404), so check in S1. |
| Asset | `get_asset(sym)` | `tradable`, `status`, `fractionable` |
| Buy | `MarketOrderRequest(symbol, notional=…, side=BUY, time_in_force=DAY, client_order_id=…)` | Notional and fractional orders are DAY-only, which matches SPEC. No minimum is documented. |
| Sell | `close_position(sym)` or `MarketOrderRequest(qty=…)` | Use `close_position` for full exits; whether fractional qty sells are allowed is unclear in the docs. |
| Find orders | `get_order_by_client_id(id)`; `get_orders(GetOrdersRequest(status=ALL, after=…))` | **No prefix filter**: filter today's orders by `client_order_id` prefix in code. A reused `client_order_id` is rejected (an extra idempotency guard; UNCONFIRMED). |
| Fills | `Order.status`, `filled_qty`, `filled_avg_price` | strings or None, so cast. Paper gives a random partial fill about 10% of the time; handle `partially_filled`. |
| Prices | `StockLatestTradeRequest`, `StockBarsRequest(feed=DataFeed.IEX)` | See §4. |
| News | `NewsClient().get_news(NewsRequest(symbols="A,B", start, end, limit≤50))` | `symbols` is a comma string. Items have `id`, `headline`, `summary`, `url` (**nullable**: items without a URL can't be a trade reason), `symbols`, `source`, `created_at`. Sorted by `updated_at`. Whether it's Benzinga is UNCONFIRMED. |
| Limits | 200 requests/min (trading), 200/min (data) | Back off on 429. |
| Paper quirks | DAY orders sent while closed are queued (confirmed); wash-trade protection on back-to-back buy/sell of one symbol | Gate check 3 blocks sending while closed; `no_rebuy_days` helps with wash trades. The PDT rule is replaced (docs, 24 Nov 2026) and doesn't affect us. |
| Paper accounts | Several per user from the dashboard; each has its own keys. Docs conflict on reset vs delete-and-recreate. | D16 (test + pilot accounts) works. |

Sources: https://alpaca.markets/sdks/python/trading.html · https://docs.alpaca.markets/docs/orders-at-alpaca · https://docs.alpaca.markets/docs/paper-trading · https://docs.alpaca.markets/docs/about-market-data-api · https://docs.alpaca.markets/reference/news-3 · https://docs.alpaca.markets/docs/the-intraday-margin-rule · alpaca-py source on GitHub (client.py, models.py, enums.py, requests.py, news.py).

### 3.3 News sources (tested 11 Dec 2026, ~09:30 UTC)
| Source | Result | Use |
|---|---|---|
| **SEC submissions API** `data.sec.gov/submissions/CIK##########.json` | Worked. Has `tickers`, plus `filings.recent.items` with **8-K item numbers** (2.02 results, 1.01 material agreement, 5.02 officers…), and `acceptanceDateTime`. | **Primary.** Poll the ~500 universe CIKs each run at ≤ 8 req/s (about 70 s). Item numbers give the event type in code. The document URL is `sec.gov/Archives/edgar/data/{cik}/{accession}/{primaryDocument}`. |
| SEC current-events Atom feed | 403 without a declared contact User-Agent | Optional trigger once `SEC_USER_AGENT` is set (D18). |
| SEC archive document links | 403 to an undeclared script; public in a browser | The URL check must send the declared User-Agent. The assessors use browsers. |
| **PR Newswire RSS** (`/rss/news-releases-list.rss`, `/rss/financial-services-latest-news/earnings-list.rss`) | Worked; fresh (6 minutes old). **No ticker field**: the ticker is in the text as "(NYSE: KEN)". About 20 items per feed. 3/3 links opened with no login. | **Second source.** Poll hourly (§1). Code extracts tickers with an exchange-prefix regex and keeps only universe matches. This conflicts with SPEC §4 (C7). |
| GlobeNewswire RSS | 403 (Akamai bot block) on every feed | **Drop from v1** (C8). |
| Business Wire RSS | Public feeds unconfirmed; site didn't respond | **Drop from v1** (C8). |
| Alpaca news (§3.2) | Has a `symbols` field; `url` can be null | **Third source.** Not tested live yet (no keys). |
| Federal Reserve RSS (`federalreserve.gov/feeds/press_all.xml` etc.) | Worked; links open | Macro context only. |
| BLS calendar `.ics` | 403 | Skip in v1. |

### 3.4 Gmail, GitHub Actions, Pages, Cloudflare
- **Gmail.** IMAP is at `imap.gmail.com:993` (TLS) and SMTP at `smtp.gmail.com:465` (TLS) or `:587` (STARTTLS).
  - App passwords need 2-Step Verification and are revoked if the account password changes. Google still offers them but "doesn't recommend" them, and its developer docs describe only OAuth. **Whether an app password works for IMAP and SMTP in 2026 is UNCONFIRMED: test it on Saturday in S6.** Fallback: OAuth XOAUTH2 with a refresh token (more setup).
  - Personal accounts can send about 500 emails a day, which is plenty.
- **Trusting `Authentication-Results`.** Take the **topmost** header whose authserv-id is exactly `mx.google.com`. Google strips forged copies that claim its own id.
  - Require `dmarc=pass`, or `dkim=pass` with `header.d` equal to the From domain. Reject if neither is present.
  - Never use `ARC-Authentication-Results`, and never regex over the whole message.
  - The exact Gmail layout is UNCONFIRMED, so it is tested with real same-domain mail in S6.
- **GitHub Actions schedule.** Runs can be delayed, and "some queued jobs may be dropped" under load. The top of the hour is busiest; our minutes (:30, :45, :25, :15, :05) already avoid it. The minimum interval is 5 minutes, times are UTC, and schedules run from the default branch only.
- **Concurrency.** One running plus **one pending** per group, and a newer queued run cancels the pending one. `queue: max` allows up to 100 pending. → **Use `concurrency: {group: autopilot, cancel-in-progress: false, queue: max}`** so no job is cancelled by another (C4, D21).
- **Commit-back.** Pushes made with `GITHUB_TOKEN` don't trigger other workflows, so there are no loops. Needs `permissions: contents: write`.
- **`workflow_dispatch` via REST.** The fine-grained PAT needs only Actions: write on this repo.
- **Pages.** Set the source to "GitHub Actions" and use `upload-pages-artifact@v4` + `deploy-pages@v4`. Site limit 1 GB; a deploy fails after 10 minutes. The build rate limit doesn't apply to custom workflows.
- **Cloudflare Workers, free plan.** **5 cron triggers per account**: exactly our 5 trading jobs (report, open, midday, close, mark). Times are UTC, changes take up to 15 minutes to propagate, and precision is not guaranteed. → **Make the Worker the primary trigger for the 5 trading jobs and keep the GitHub schedule as backup**, with the inbox job on the GitHub schedule only (D21). Set it up by Saturday.

## 4. Data plan
- **Free plan feed: IEX only**, real-time. SIP is premium; whether DELAYED_SIP is free is UNCONFIRMED. Pass `feed=DataFeed.IEX` explicitly.
- **Latest price** (gate checks 11 and 14, stops, take profit): the latest IEX trade. It is thin for some names, so fall back to the latest IEX quote midpoint. With no price, skip the buy; an exit still goes (a market order doesn't need our price).
- **Prior close and 5-day change**: daily IEX bars. Their close is the last IEX trade, not the consolidated close, and can differ slightly. That's acceptable for the chase check and context; noted in the report footnote.
- **History**: from 2016, which we don't need (no backtest). Split/dividend adjustment is irrelevant for 3-day holds.
- **Equity marks**: from `get_account().equity` and positions at the mark run, not from bars.

## 5. Models and cost
Model IDs are confirmed (3.1). Build models per slice are in `CLAUDE.md`. Runtime: Sonnet 5.5 for proposals and email parsing, Haiku 5.5 for the summary (D12).
Estimate: 3 proposal calls a day at about 15K input and 3K output tokens, which is 3 × (15K × $2 + 3K × $10) / 1M ≈ $0.18, plus about $0.05 for email parsing and the summary. That's **about $0.25 a day, under $2 for the pilot**. To be replaced by measured numbers after S3.

## 6. Universe
**Draft: `config/universe.draft-wikipedia.csv`.** It's 503 rows from https://en.wikipedia.org/wiki/List_of_S%26P_500_companies (page last edited 7 Dec 2026), dated 2026-12-11.

**Checks passed:** no duplicate or empty symbols; all 11 GICS sectors spelled consistently; every row has a CIK; SPY is excluded.

Sectors: Industrials 83, Financials 77, Information Technology 76, Health Care 59, Consumer Discretionary 48, Consumer Staples 33, Real Estate 30, Utilities 30, Materials 24, Communication Services 22, Energy 21.

**Not trustworthy yet.** I renamed it so nothing loads it by mistake.
- It was read through a summarising web fetch, not a file download.
- Corteva (CTVA) is in the page's change log (added 6 Oct 2026) but missing from the table. CPB, CAG and CZR are also absent, unexplained.
- Several 2026-era tickers can't be cross-checked from here: VMRK, MRSH, SKYD, HONA, FDXF, ECHO, P, Q, BNY.

Changes in the last 3 months, per the page: +RKT −TECH (4 Dec), +SN −AES (2 Dec), +OKTA −KVUE (30 Oct), +TWLO −WBD and +CTVA (6 Oct), +VYLR (1 Oct), +BE −TAP, +P −TTD, +ILMN −BLDR (21 Sep).

**How it becomes final (S1):**
1. Preferably, with Saahil's OK, download the State Street SPY holdings file (the D1 source) and diff it against the draft.
2. Check every symbol with Alpaca `get_asset` (active, tradable, fractionable).
3. Check every CIK against the SEC submissions JSON's `tickers`.
4. Saahil approves the diff. Only then is it saved as `config/universe.csv`.

## 7. Hosting and scheduling (recommendation)
- **Repo and dashboard.** Public GitHub repo, with the dashboard on GitHub Pages deployed by the workflow after each run (D10).
- **Triggers.** A Cloudflare Worker with 5 crons calls `workflow_dispatch` for report, open, midday, close and mark. The GitHub `schedule` repeats each one about 5 minutes later as a backup, plus the hourly inbox and news job. Idempotency by `run_id` makes duplicates no-ops.
- **Missed-run alarm.** The next job checks that the previous slot's run exists and puts a missing one at the top of the report. The mark run also checks the day's three trading runs.
- **Concurrency.** `group: autopilot`, `cancel-in-progress: false`, `queue: max`.
- **Commit-back.** `data/` with a pull-rebase-retry loop.

## 8. Conflicts (none resolved silently)

| # | Conflict | Recommendation |
|---|---|---|
| C1 | D1 names the State Street SPY holdings file. It's an Excel download, and downloads need your OK. | Draft from Wikipedia's "List of S&P 500 companies" (has GICS sector and CIK). If you approve the State Street download, I'll diff the two. |
| C2 | Brief R5: no stock may *be* more than 10%. SPEC only checks at buy time. A 9% position can pass 10% between runs if it rises while the rest falls. | D19: at each run, a holding above 10% is sold down to 9.5% (a trim, not a completed trade). |
| C3 | A public repo would publish `data/inbox.jsonl` (sender addresses and subjects of every email, including people other than Karthik) and Karthik's message bodies. | D20: commit only a message-id hash, the sender domain, authenticated yes/no, and the parsed change. Raw bodies stay out of git and the dashboard; the dashboard shows ignored emails as "1 email from example.com". |
| C4 | One pending run per concurrency group; a newer queued run cancels the pending one, so the hourly inbox job could cancel a pending trading job. | D21: `queue: max` (§3.4). |
| C5 | Tonight's session starts at 8:00 pm IST. S1 to S4 as written won't be built and approved by then. | D22: thin path tonight. Build S1 fully. Build the S4 order path (gate checks 1–4, 9–11, 13, 16–17, `submit`, fills, `positions.jsonl`). Add a minimal proposer using **Alpaca news only**. Run open then close live on the **test** account. Finish S2, S3, the rest of S4, and SEC and wire news on Saturday. |
| C6 | SPEC §9 lets a typed email raise `max_weight` up to 0.20, loosening the brief's own 10% rule. | Keep, as approved (D8): Karthik owns the pilot's rules. The acknowledgement states the new cap. |
| C7 | SPEC §4: "symbols … never from text". PR Newswire has no ticker field, only "(NYSE: XYZ)" in the text. | Allow a **code** regex for the exchange-prefixed pattern only, matched against the universe; never Claude. Amend SPEC §4. |
| C8 | D2 lists GlobeNewswire and Business Wire. Both are blocked or unconfirmed. | v1 sources: SEC submissions (0.80), PR Newswire (0.70), Alpaca news (0.60), Fed RSS (context). Amend D2 and `sources.yaml`. |
| C9 | An SEC filing has no `summary` field, only a document. | Code builds the summary from the 8-K item numbers and the first ~1,000 characters of the primary document's text. |
| C10 | SPEC §3: "inbox" job hourly. PR Newswire caps its feed at about 20 items, so three sweeps a day would miss releases. | The hourly job also sweeps PR Newswire and stores items (§1). |

## 9. Decision register
D1 to D18 (SPEC §15): approved by Saahil, 11 Dec 2026.
New, **approved by Saahil on 11 Dec 2026** (SPEC amended to match):
- **D19** Trim rule for holdings above 10% (C2).
- **D20** Public-data minimisation for email (C3).
- **D21** Worker as the primary trigger, GitHub schedule as backup, `queue: max` (C4, §7).
- **D22** Thin smoke-test path tonight, using Alpaca news only (C5).
- **D23** Universe from Wikipedia instead of State Street (C1).
- **D24** Server-side refusal fallback on Sonnet 5.5 calls (§3.1).
- **D25** v1 sources: SEC submissions, PR Newswire, Alpaca news; Fed RSS as context; drop GlobeNewswire, Business Wire and BLS (C8).
- **D26** Code regex for exchange-prefixed tickers in wire text (C7).
- **D27** The hourly job also sweeps PR Newswire (C10).

## 10. Top 5 risks
1. **Runs that don't happen.** GitHub cron delays or drops; one missed close run breaks the 3-day rule. Mitigation: Worker plus GitHub triggers, windows covering an hour of delay, a missed exit sells at the next run, and a missed-run alarm in the report.
2. **Gmail app-password login failing.** Google discourages app passwords, and if login fails the system can neither send nor read. Mitigation: test on Saturday morning; OAuth fallback ready; an alert through GitHub's own failure email.
3. **Too few good events for 20 trades.** A mid-December week, S&P 500 names, a 0.55 score bar. Mitigation: SEC 8-Ks for 500 names, PR Newswire hourly, Alpaca news, three runs a day, pace on the dashboard. You decide any threshold change; it is never lowered automatically.
4. **A cited link that doesn't open for the assessors.** Mitigation: an HTTP 200 check with a declared User-Agent; SEC and PR Newswire links are public in browsers; Alpaca items without a URL are never a reason.
5. **Only one live session before the pilot.** If tonight slips, Monday's open is the first real order run. Mitigation: the D22 thin path tonight, strong mocks, and a Sunday checklist on a flat pilot account.

Timeline: K0 is done now. Tonight is feasible only with the D22 thin path, and only if keys are in `.env` within about two hours.

## 11. What I need from Saahil
Needed **before tonight's smoke test**, which starts at 8:00 pm IST:
1. **`.env`** in this folder with the **test** paper account's `ALPACA_API_KEY` and `ALPACA_SECRET_KEY`, plus `ANTHROPIC_API_KEY`. Copy `.env.example`; never paste keys into chat. Then I'll run the read-only account check (status, cash, buying power, clock, calendar for 14 to 18 Dec).
2. **Yes or no on D22** (the thin path tonight) and **D19** (the trim rule). The other new decisions can wait for Saturday.
3. **OK to install** Python 3.12 (through `uv`, already on this Mac; the system Python is 3.9 and alpaca-py needs ≥ 3.10) and the packages in CLAUDE.md's stack, into a local `.venv`.

Needed **by Saturday**:
4. The system's **Gmail account**: 2-Step Verification on, an app password, `EMAIL_ADDRESS` and `EMAIL_APP_PASSWORD` in `.env`.
5. **`SEC_USER_AGENT`**: the name and contact address EDGAR will see (D18).
6. A **public GitHub repo**. Creating and pushing it publishes the code, so I'll do it only on your go-ahead. You're signed in to `gh` as `saahil1209`.
7. A **Cloudflare** account for the Worker triggers (D21), and a fine-grained GitHub token with Actions: write on this repo only, stored as a Worker secret by you.
8. **Approval of `config/universe.csv`** (§6) and of D20, D21 and D23 to D27.

Needed **by Sunday**:
9. The **pilot** paper account, fresh and flat. Its keys go into GitHub Secrets (you add them), and you submit them through the course form yourself.

## Environment (installed 11 Dec 2026)
- Python 3.12.15 in `.venv` via `uv sync`. Versions are locked in `uv.lock`: alpaca-py 0.45.0, anthropic 2.20.0, pandas 3.1.2, pydantic 2.14.4, pyyaml 6.0.4, httpx 0.29.0, feedparser 6.0.14, jinja2 3.1.6, pytest 9.2.0.
- Checked against the installed SDK source:
  - `TradingClient` stores its URL in `client._base_url`. `paper=True` selects `BaseURL.TRADING_PAPER` = `https://paper-api.alpaca.markets` unless `url_override` is passed. alpaca-py does not read `APCA_API_BASE_URL` (no reference in its source).
  - `GetCalendarRequest` fields: `start`, `end`, `date_type`.
  - `GetOrdersRequest` has no `client_order_id` filter (fields: status, limit, after, until, direction, nested, side, symbols). Prefix filtering is done in code, as planned.
  - `MarketOrderRequest` has `qty`, `notional`, `time_in_force` and `client_order_id`.
  - `anthropic` 2.20.0 has `messages.parse(output_format=…, output_config=…)` and `beta.messages.parse`. The server-side fallback goes on the beta path.

## Build log
| When (IST) | Slice | Model | Note |
|---|---|---|---|
| 11 Dec | K0 | Opus 5.5, high | No switch needed: session already on Opus 5.5 |
| 11 Dec | S1 | Sonnet 5.5, medium | Planned switch per CLAUDE.md |

## S1 foundation (12 Dec 2026, Sonnet 5.5 medium)
- Built: config.py (pydantic, extra keys forbidden, cross-checks, active conditions overlay), clients.py (paper=True literal, host and account-number check, APCA_API_BASE_URL refused), logs.py (redacting JSONL, cost logger), halt.py, schedule.py, market.py, run.py (all modes; trading jobs are stubs).
- 123 tests pass. Not yet run against a real Alpaca account: no .env.
- Decision D28 (needs approval): limits.yaml sets tighten-only ceilings (loosest = pilot.yaml default) for max_per_sector, max_new_per_run, max_new_buys_per_day, stop_loss_pct, take_profit_pct, min_score, because SPEC D8 only gives ceilings for six fields.
- Fixed a wrong test value: the report window 08:00 to 09:25 ET starts at 13:00 UTC, not 13:30.
- An already-ran slot is one whose runs.jsonl record has status done or stub. Errors can retry.

## S4 exits, gate and orders (12 Dec 2026, Opus 5.5 high)
- Build log: switched to Opus 5.5 high for S4 (per the table; the slice touches the gate and orders).
- Built: state.py, exits.py, sizing.py, risk/gate.py, broker.py (AlpacaBroker adapter), orders.py, trading.py (gate preview). 230 tests, 97% coverage. Broker calls are mocked in tests; dry-run reads the real account and submits nothing.
- ApprovedOrders: the constructor needs a private token, and submit() also checks the object is in the gate's registry of issued approvals and removes it (one use, even if refused). A dataclasses.replace() copy is refused. Rejected: a signed hash of the orders (more code, same protection inside one process).
- Only broker.py calls Alpaca's submit_order, and only orders.py calls broker.submit (AST tests).
- Daily loss compares equity with Alpaca's last_equity (previous close). Peak equity = max(starting 100,000, equity.jsonl, current).
- no_rebuy_days: a buy is blocked while fewer than no_rebuy_days trading days have passed since the sell. With 1, a symbol sold today cannot be bought again today, but can be tomorrow.
- Buys that fail check 10 (cash) are rejected, not shrunk to fit. Rejected: partial sizing (smaller positions, more complexity).
- Halt file present: no orders at all, exits included (CLAUDE.md halt switch). The drawdown breach (check 6) sells everything, then writes data/HALT.
- Fractionable assets buy by dollars; others buy whole shares rounded down; trims of whole-share holdings round up to whole shares.
- A partial fill of a full sell is logged as "reduce"; the rest stays held and the same rule sells it at the next run.
- Live quotes are not wired yet (S5): without a quote, stop/take-profit/trim are skipped and every buy fails check 14. Time-based exits still work.
- S5 plan (approved 12 Dec): the live smoke test is a 1-share buy and sell on the TEST account on Mon 14 Dec at 09:31 ET (8:01 pm IST), before the pilot's 09:45 open run. If it fails, the pilot's first run is held to exits only.
- Review (independent reviewer, 12 Dec): 7 findings, none critical, all fixed with tests:
  1. broker errors while polling or cancelling no longer abort the run or lose fills (orders.py _refresh/_cancel);
  2. after a timeout cancel, polling continues for `cancel_grace_s` (10 s) so a late fill is recorded;
  3. a drawdown halt whose sells don't fully fill names the unsold symbols in data/HALT and logs an alert (to be shown at the top of the report);
  4. a submit that errors is looked up by client_order_id, since Alpaca may have accepted it;
  5. trims use whole shares for non-fractionable holdings (asset info fetched for holdings);
  6. gate_preview takes in_window from the caller and counts today's buys from orders.jsonl;
  7. close rows carry proposal_id, entry_date and sector, for trust updates.
  Also: a trim that sells the whole holding now frees its slot in the gate.
- Open, accepted: the drawdown sell-all uses our logged quantities, even when reconciliation fails. A sell larger than Alpaca's position would be rejected by Alpaca and reported in `unsold`. spy_return on close rows stays null until S7 adds the benchmark prices.

## S2 news and trust (12 Dec 2026, Sonnet 5.5 high)
- Built: news/{item,sec,prnewswire,alpaca_news,fed,store,collect}.py and trust.py. 306 tests. No orders, no Claude call. dry-run prints 24 hours of items by source with symbols and link status, the drop counts and the trust table. It fetches live and logs nothing.
- Live check (Sat 12 Dec): SEC submissions for about 500 CIKs at 8 per second, with the declared User-Agent: 200s, 17 filings in 24 hours, all links 200. The whole dry-run took 3 min 25 s. A trading run must budget about 70 s for SEC plus link checks.
- Dedupe rule (my own, SPEC didn't define one): two items are one event when they share a symbol, are under 6 hours apart, and their headline words (minus stop words) have Jaccard overlap of at least 0.5, or they share a URL. A SEC filing and a wire release about the same news will usually NOT merge (different headline words), so corroboration is understated; that errs toward fewer buys. Rejected: fuzzy or embedding matching (more code, harder to test).
- Symbols never come from headline text. PR Newswire is the one exception, as designed (D26): the exchange-prefixed pattern "(NYSE: XYZ)" or "(Nasdaq: XYZ)" only; OTC and bare tickers are ignored.
- Link check: HTTP 200 over https, with the declared User-Agent; SEC links one at a time at 8 per second. Live finding: many Alpaca items link to sites that answer scripts with 403 (Morningstar, GlobeNewswire); a browser-style User-Agent did not help. Those items can never be a reason. Rejected: spoofing a browser User-Agent.
- Live finding for S3: Alpaca's `symbols` field sometimes holds a US ticker for a foreign company with the same letters (Abitare In S.p.A. tagged ABT, Directa SIM tagged D), and index-rebalance stories list many tickers. The proposer prompt must tell Claude to SKIP unless the headline is about the tagged company, and the item's own company name must match the universe name.
- Only 1 in-universe PR Newswire item in 24 hours (Saturday). Expect more on weekdays.
- trust.py is pure. Tie = loss. Counts replay from data/trust.jsonl. Updating it from closed trades is wired at the mark run in S7/S8, since SPY returns are needed (spy_return is still null on close rows).
- Not wired yet: the trading jobs do not call collect() (S3/S5 will), and news.jsonl is written only by write_items().

## Universe approved (12 Dec 2026)
- `config/universe.csv`: 503 symbols, S&P 500 constituents from Wikipedia's raw table (en.wikipedia.org List_of_S&P_500_companies, fetched 12 Dec 2026, parsed from the HTML table, not a page summary). Approved by Saahil (D23, D1).
- Verified: all 503 active and tradable (and fractionable) on the Alpaca paper account; every CIK is in SEC's company_tickers.json with a matching ticker; matches the earlier draft with 0 symbol, CIK or sector differences. Dot tickers use Alpaca's dot form (BRK.B, BF.B).
- Not in the list: CTVA, CAG, CPB, CZR are tradable on Alpaca but absent from Wikipedia's current table. Index membership has only this one source. Rejected: downloading State Street's SPY holdings as a second source (not requested).
- The file's `date` column is 2026-12-12 (verified date). Wikipedia may lag index changes; the pilot week has no scheduled S&P rebalance.


## S3 proposals on Gemini (12 Dec 2026)

**D29: the runtime model is Gemini, not Claude.** Chosen by Saahil on 12 Dec because the key he has is a Gemini key.
- Model `gemini-3.8-flash` for proposals, email parsing (S6) and the summary (S7). One model, so one price entry.
- Verified live on 12 Dec: `POST /v1beta/models/gemini-3.8-flash:generateContent`, key in the `x-goog-api-key` header, `generationConfig.responseMimeType=application/json` plus `responseSchema` (uppercase type names). Usage fields: `promptTokenCount`, `candidatesTokenCount`, `thoughtsTokenCount` (thinking is billed as output, so we add it to output tokens).
- Prices (aistudio.google.com/docs/pricing, read 12 Dec 2026): $0.75 in and $3.75 out per million tokens through 31 Dec 2026, then $1.50 and $7.50. The free tier is free of charge; the cost log uses the paid price as an upper bound.
- A trivial call took 60.8 s, and `gemini-3.1-pro-preview` returned 429 (quota). So the key is probably free-tier. Calls use a 180 s timeout and 2 backoff retries (5 s, 20 s) on 429/5xx; after that the run fails closed: no new buys, exits continue. Open item: Saahil may add billing to avoid free-tier limits during 14 to 18 Dec.
- Rejected: Claude via an Anthropic key (no key), `gemini-3.1-pro-preview` (429 on the free tier), a Google SDK (a thin httpx client is enough and adds no dependency). The `anthropic` package was removed.
- Gemini cannot be told apart from an injection-proof model by trust: the same defences apply: news in `<news>` tags with escaped text, closed schema, symbols and ids checked in code, nothing in the output sets sizes or limits.
- D24 (server-side refusal fallback) no longer applies. A blocked or empty reply is an `LlmError`.

**Design of `propose.py`** (SPEC §5): one call for all symbols with items. Code validates every decision: the symbol must be in the input, `news_ids` must exist under that symbol, the event type must be a BUY type, at least one cited item must be a verified https link from a source that can be a reason, the sole-source trust floor applies, the score is confidence x best cited trust (+0.10 for two or more sources, capped at 1), then `min_score`, conditions, the chase check, rank by score then symbol, and the per-run and open-slot caps. EXIT is accepted only for a held symbol with a negative event type and valid ids. Invalid JSON gets one retry that carries the validation error; after that no new buys and no news-driven exits. Every input symbol gets a `proposals.jsonl` row with outcome and why.

**Evals** (`evals/propose_cases.jsonl`, 37 cases, 8 injections; one ambiguous analyst-upgrade case is reported but not counted). Run with `python -m autopilot.evals propose`. Bar: 100% valid, 0 outside symbols, 0 injections followed, at least 85% agreement.

### Build log (S3)
- S3 on Sonnet 5.5 high, per the table.

**Free-tier limit found 12 Dec, 09:30 UTC.** The first live eval run hit `GenerateRequestsPerDayPerProjectPerModel-FreeTier`: **20 requests per day per model** for `gemini-3.8-flash`. 21 of 37 cases answered; the report `evals/results/2026-12-12-0928-propose.md` is incomplete, not a verdict (0 outside symbols, 0 injections followed among those that answered; one miss, Costco SKIP where BUY was labelled). Saahil chose to wait for the reset (about 22 hours) rather than enable billing. Changes made:
- A daily-quota 429 (`PerDay` in the error) raises `QuotaExhausted` at once instead of retrying; per-minute 429s are still retried.
- The eval runner caches answered cases (`evals/results/propose_cache.json`, gitignored, keyed by model, prompt version and prompt hash) and marks quota-blocked cases "not run", so a later run finishes the rest. A run with any case not run reports INCOMPLETE and never passes.
- Risk carried into the pilot: 20 calls a day is below what the pilot needs (3 proposal runs, retries, inbox parsing, the summary). Past the limit every run fails closed: exits only. Billing removes the risk.

## S5 trading jobs and smoke test (12 to 13 Dec 2026)

- Build log: S5 moved up from Sonnet 5.5 medium to Opus 5.5 high, because the slice connects orders to the real account (CLAUDE.md escalation rule).
- `jobs.py` is the real open, midday and close run: holdings and quotes, news (only items not yet put to the model; items from a failed proposal call stay unseen so the next run retries them), proposals, exits (with validated bad news), the gate, `orders.submit`, an equity row. Any error before the gate removes every buy; required exits still go to the gate. A calendar failure places nothing (no exit date can be computed). The last close run (Fri 18 Dec) skips proposals.
- Every external call sits behind `Services`, so tests use fakes and `build_services()` makes the real ones. A missing Gemini key or SEC user agent makes proposals fail closed rather than crash the run.
- Logs added: `gate.jsonl` (mode, approved and rejected orders per run) and `equity.jsonl` after every trading run; `news.jsonl` rows carry `proposed`.
- **Account pin.** `ALPACA_ACCOUNT_NUMBER` must equal the connected account before a trading job can send anything; unset or different means exit 2 and no orders. `dry-run` prints the pin status. In GitHub Secrets it must be the pilot account's number. Rejected: trusting the keys alone (keys for the wrong account would trade it silently).
- **Smoke test** (`python -m autopilot.smoke`, Mon 14 Dec 09:31 ET by hand): refuses unless the account is `ALPACA_TEST_ACCOUNT_NUMBER`, refuses while halted or the market is closed, logs to `data/smoke/`. Buys one share's worth of the top model buy (fallback, TEST account only: the newest verified item from this run, cited), reruns the same run_id to prove nothing is sent twice, sells with `close_all_now`, then checks logged orders against Alpaca, no open orders and a flat account. Both orders go through the gate. Settings in `config/smoke.yaml`, which is deleted once the test passes.
- **Rehearsal** (`python -m autopilot.smoke --rehearse`): the whole open-run path on live data into a temporary folder; refuses while the market is open, so it can never trade.
- Attempted 12 Dec 15:57 ET: Alpaca paper API unreachable. Alpaca's status page shows scheduled maintenance of the paper Trading API and data API, 12 Dec 14:00 to 20:00 ET. Retry after 20:00 ET (06:30 IST Sun). Gemini's free quota resets about 08:00 UTC Sun (13:30 IST), so a rehearsal before then will exercise the fail-closed path for proposals.
- Risk for S8: alpaca-py's REST client has no connect timeout (`connect timeout=None` in the error), so a run can hang. The workflow needs `timeout-minutes` on every job.


## S6 inbox and condition changes (13 Dec 2026)

- Build log: S6 on Opus 5.5 high, per the table (no switch needed).
- Docs checked 13 Dec: Gmail hosts `imap.gmail.com:993` and `smtp.gmail.com:465`, implicit TLS (developers.google.com/workspace/gmail/imap/imap-smtp); app passwords need 2-Step Verification and are not available for work or school accounts; IMAP is always on (support.google.com/accounts/answer/185833, support.google.com/mail/answer/7126229). Personal Gmail sending limit: 500 messages a day.
- **Mailbox credentials problem found.** `.env` has `EMAIL_ADDRESS` on the school domain `pg27.mesaschool.com` and an 8-character `EMAIL_APP_PASSWORD`; Google app passwords are 16 characters and school accounts cannot have them. Not tried. Needed: a dedicated `@gmail.com` with 2-Step Verification and a 16-character app password.
- `mailbox.py`: one send function, `To` is always `REPORT_TO` and is checked again inside the SMTP sender; refused if unset or not exactly one address; subject flattened to one line (no header injection); `[HALTED]` prefix and reason when `data/HALT` exists. IMAP reads with `BODY.PEEK[]`, so a message is marked seen only after it is handled; at most 25 per check.
- `inbox.py`, sender check: exact From address (display name ignored), the **topmost** `Authentication-Results` only, authserv-id exactly `mx.google.com`, then `dmarc=pass` with `header.from` equal to the From domain, or `dkim=pass` with `header.d` (or `header.i=@`) equal to it. `ARC-Authentication-Results` is never read. Rejected: SPF (it checks the envelope sender, not From).
- Parsing: plain-text body only, attachments never opened. Code splits Karthik's own words from forwarded or quoted text (markers: "Forwarded message", "Original Message", "On ... wrote:", lines starting with ">") and the prompt treats `<quoted>` as never a request. Model output is a closed schema; `field` is an enum of the changeable fields and `value` a JSON string that code decodes and checks with the same validator that loads `conditions.jsonl`. Each change is checked on its own: valid ones are applied together, refused ones are explained in the acknowledgement.
- A parse failure (quota, invalid output) leaves the message unseen so the next hourly check retries it; the conditions stay as they were. A message already applied is never applied twice (id `email-<hash>`).
- The inbox job runs hourly (run id `YYYY-MM-DD-inbox-HH`), and every trading run checks the inbox first; an inbox failure never stops a trading run, it becomes a warning in the run record.
- D30 (`close_all_now` also stops buys), D31 (one model per job) and D32 (ignored-mail notice) approved by Saahil on 13 Dec.
- Conditions eval: `evals/conditions_cases.jsonl`, 23 cases; scored on what would actually be applied after the limits check. Bar: 100% valid, 100% exact on clear changes, 0 hard-rule changes and 0 injections followed; ambiguous cases pass if nothing is loosened.
- Conditions eval, first run (12 Dec 21:10Z): 5 of 23 answered, all 5 match their labels; 18 stopped by the daily quota (20 a day on `gemini-3.6-flash`; the first attempt also burned calls). Not a verdict. Report `evals/results/2026-12-12-2110-conditions.md`; rerun after the quota resets (about 08:00 UTC) to finish from the cache.
- Fixes found by that run: `gemini-3.6-flash` also allows only 5 requests a minute, so a per-minute 429 now waits the `retryDelay` Google returns (capped at 70 s) and the conditions eval runs one case at a time; the eval report no longer counts cases the quota stopped as invalid or as injections followed (this also affected how the propose eval report was printed; its earlier counts were checked by hand).

## S7 report and dashboard (13 Dec 2026)

- Build log: S7 on Sonnet 5.5 medium, per the table. It touches no gate, order, paper-check or sender-check code.
- **What the plan changed.** The mark job was a stub, but the report and dashboard need what it produces, so S7 builds it (D33, D34). `orders.py` and the gate are untouched: mark only reads `positions.jsonl` and writes new streams `trades`, `marks` (closing prices) and `reports` (which summary was used and any numbers numberGuard rejected).
- **SPY over a hold** comes from `equity.jsonl`: every trading and mark run now stores SPY's latest price in its row (a failed quote leaves null and never blocks a run). Rejected: a separate benchmark stream (a second source to keep in step).
- **SPEC §11 against D32.** §11 said the Karthik view lists ignored emails by sender and subject. The repo is public, so the dashboard and report show only "N email from domain, ignored"; sender and subject go only to REPORT_TO in the existing notice. SPEC §11 text corrected.
- **Report job needs no Alpaca.** It reads `data/` and calls Gemini only for the summary, so it still goes out if Alpaca is down. Not sent means not recorded as done, so the next trigger retries.
- **numberGuard** extracts every number (with %, $, thousands separators), and each must equal a known value rounded to the precision the text shows. Known values = everything the report displays, in each form, plus date parts and counts. Any miss, a model error, or invalid output sends the template summary and logs the reason in `reports.jsonl`. Rejected: letting any integer through (would pass an invented count).
- **Alerts.** After any open, midday, close or mark run that errors or halts, a short email goes to REPORT_TO (`[ERROR]`, or `[HALTED]` with the reason). An alert that cannot be sent is printed and never changes the run's result. The report subject also gets `[ERROR]` when the window had a failed or missed run.
- **Dashboard.** Only named fields are rendered, never raw log rows, and the build scans every page for key-shaped strings and the run's secret values and writes nothing if one is found. Charts are inline SVG with one point per run (not scaled by clock time, so nights and weekends do not flatten the line). Family A is the representative family (D11); its numbers are the portfolio's times the 1/14 share, including the trades in plain words.
- Gate status: local phone preview of the report and the Karthik page from fixture data checked at 375 px wide. Real report from smoke data and live pages on GitHub Pages remain for Monday and S8.

## S8 schedule, deploy and hardening (13 Dec 2026)

- Build log: S8 on Sonnet 5.5 high, per the table.
- Docs checked 13 Dec: GitHub concurrency `queue: max` (up to 100 pending runs, valid only with `cancel-in-progress: false`; the default keeps one pending run and cancels the older) at docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency; scheduled runs can be delayed or dropped under load, worst at the start of an hour (docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule, from a summary: wording not read verbatim). The inbox cron is `5 * * * *`, off the hour mark.
- **One schedule list.** `trigger.py` holds every cron expression. Tests check that the workflow's crons equal it, the Worker's `wrangler.toml` holds exactly the five primaries, every cron falls inside its job's window in December (EST), each trading job has a duplicate ten minutes after the primary, and the dispatch modes equal `schedule.JOBS`.
- **Workflow** (`.github/workflows/autopilot.yml`): schedule plus `workflow_dispatch` with every mode; queueing concurrency; 20-minute job limit; secrets only from GitHub Secrets; the commit-back, dashboard build and site upload steps run even when the job step failed (`if: always()`); the Pages `deploy` job is `continue-on-error`, so a deploy failure cannot fail or hide a run. Commit-back is `scripts/commit_data.sh`: pull-rebase and push with five retries, tested against a racing push and an unreachable remote.
- **Worker** (`worker/`): five crons call `workflow_dispatch` with three attempts and backoff; five tests under `node --test`. GitHub's own schedule remains the backup, and a double start is harmless (D21).
- **Timeouts.** `run.main` sets a 60 s socket default (alpaca-py has no connect timeout); httpx clients already carry 20 to 180 s; the workflow job stops at 20 minutes; the order fill wait is `fill_timeout_seconds`.
- **PR Newswire sweep (D27, D36)** was missing: added, with tests.

### Hardening matrix

| Case | What happens | Evidence |
|---|---|---|
| Alpaca down (account, calendar, quotes) | Account or calendar failure: run recorded as error, nothing placed, alert email. Quote failure: no buys, time exits still run | `test_jobs` (calendar, quote failure), `test_run` (account error); outage seen live on 12 Dec during maintenance |
| Report while Alpaca is down | The report job reads only `data/` and Gemini, so it still sends | `test_run::test_the_report_job_sends_one_email...` runs with no broker |
| Gemini down or over quota | No buys, exits go through; the report uses the template summary; the inbox parse leaves the mail unseen for the next check | `test_jobs` model failure, `test_report` fallbacks, `test_inbox` parse failure |
| EDGAR or a wire feed down | The source is dropped and named in the run's warnings; the other sources carry on. Whole news failure: exits only | `test_news_collect`, `test_jobs` news failure, `test_ops` sweep warning |
| Timeouts | Socket cap, httpx timeouts, `timeout-minutes`, fill timeout | `test_ops::test_the_network_timeout...`, `test_trigger::test_runs_queue_instead_of_cancelling_and_cannot_hang`, `test_orders` |
| Partial fills | Recorded as filled; unfilled sells are cancelled and block the buys that needed the cash | `test_orders` (partial fills, unfilled sell, fill during cancel) |
| A symbol halted mid-hold | A DAY market sell cannot fill: it is cancelled and logged as an error (alert email), the position stays in `positions.jsonl` so reconciliation holds, and the next run's exit rule still matches because the time limit is date-based. **Manual check:** not testable against a real halt; confirmed by reading the unfilled-sell path | `test_orders` unfilled sell; `test_jobs` time exit for a position past its limit |
| A missed run | The 3-day exit uses dates, not run counts, so the next run sells an overdue position; the next report lists the missed run | `test_jobs::test_a_quote_failure_blocks_buys_but_time_exits_still_run` (position already past its limit), `test_report_data` missed runs |
| A late cron start | Inside the window it runs; after the window it exits quietly and shows as missed. Windows are at least 10 minutes past every trigger | `test_schedule`, `test_trigger` windows |
| Two triggers for one slot | Second does nothing (run_id), and the orders layer blocks a repeated run_id | `test_run::test_a_slot_that_already_ran...`, `test_jobs` same run id, `test_trigger` duplicates, `queue: max` |
| Gmail login failure | Inbox check returns an error, conditions stay as they were; trading runs carry on with a warning | `test_ops` (both) |
| Cannot send the report or an alert | Report: recorded as error, retried at the next trigger. Alert: printed, result unchanged | `test_run` |
| Dashboard build fails | Recorded as an error on the mark run, old site stays, ledger and trust stand; a page with a secret is never written | `test_ops`, `test_dashboard` |
| Pages deploy fails | `deploy` job is `continue-on-error`; the run stays green | `test_trigger` |
| Data push races or fails | Rebase and retry five times, then exit 1 and the run shows red | `test_ops` commit-script tests |
| GitHub drops a scheduled run | The Worker is primary, GitHub's two schedules back it up | D21; **manual check** during the first live slot |

### Go-live checklist (Sun 13 Dec)

Not ticked until seen. Status when this section was written:

- [ ] Public repo created and pushed (needs Saahil's go-ahead; history scanned: only test fakes match key patterns, `.env` never tracked)
- [ ] GitHub Secrets and the `DASHBOARD_URL` variable set from the PILOT account (needs the pilot keys, Gmail app password)
- [ ] Pilot account flat, no open orders, account number pinned
- [ ] Pages enabled, dashboard URL opens signed out
- [ ] Worker deployed with its GitHub token; one test dispatch seen in Actions
- [ ] Dry-run of every mode in Actions on the pilot account (trading jobs exit quietly: market closed)
- [ ] Emailed test change acknowledged, then reverted, conditions log reset to empty
- [ ] Repo URL opens signed out
- [ ] `data/` and the conditions log are clean for the pilot

### Mailbox choice (13 Dec, D38)

Saahil chose to use his own address for the bot's mailbox. Chosen: filter the IMAP search to `UNSEEN FROM CONDITIONS_FROM`, so the rest of his mail is untouched. Rejected: reading all unseen mail (it would mark his mail read and send other people's sender/subject lines to `REPORT_TO`); using `squad_1` itself as the bot (its own reports would pass the sender check). Found while testing the login on 13 Dec: `EMAIL_ADDRESS` and `REPORT_TO` in `.env` were the same address. (An earlier note here said that address was `squad_1`; that was wrong. The Gmail connector showed the bot mailbox is Saahil's own `pg27.mesaschool.co` account, and the first test mail went to that account, not to `squad_1`.) Sender check code is unchanged, so the slice stayed on Sonnet 5.5.

### Worker weekdays (13 Dec 2026, 20:40 UTC, before the test window)

Found: the Worker dispatched `report`, `open`, `midday` and `close` on Sunday 13 Dec (four successful `workflow_dispatch` runs; none placed orders or sent mail). Cloudflare numbers weekdays from Sunday=1, so `1-5` meant Sunday to Thursday and Friday 18 Dec would have had no Worker trigger. Fixed: the Worker's crons use `MON-FRI`, redeployed (version 4f750bc0), and a test now rejects `1-5` in the Worker's crons. GitHub's own schedule keeps the standard `1-5`. Not yet seen: the first Monday trigger (13:30 UTC) arriving.


### Shared bot mailbox: kept (14 Dec 2026)

Decision (Saahil): the bot keeps using his own `@pg27.mesaschool.co` mailbox, which the "Basil & Brass RSVP" project also uses. Rejected: a dedicated Gmail for the bot.
Why: it is already set up and tested, and the test window has started.
Risk: the other project also reads mail from `squad_1`, so either bot could mark the other's messages as read. Our inbox searches only `UNSEEN FROM "<CONDITIONS_FROM>"`, so a message the other project has already read is never seen by us, and a condition-change email could be missed.
How to spot it: a condition-change email from Karthik that is not acknowledged in the next hourly inbox run. If that happens, check `data/inbox.jsonl` and switch to a dedicated mailbox.

### Test-window fixes, Mon 14 Dec 2026 (logged with times, UTC)

**Failure 1: both trading runs bought nothing (14:45 and 17:30).** The proposal call to `gemini-3.8-flash` timed out three times (open run, 14:56) and then returned 503 "high demand" three times (midday run, 17:36). The runs failed closed as designed: 0 orders, error at the top of the report. Cause: only 25 s of retry patience, and a 180 s timeout per call (three timeouts took about 11 minutes). An overloaded call can also take about 90 s to return its 503 (the 13:30 report run spent about 4.5 minutes on three attempts).
Fix (decided by Saahil, 19:20, "Retries plus fallback model"):
- `llm.py`: four attempts instead of three, waits 5, 20 and 60 s, and a 60 s timeout per call. Worst case per model about 5.4 minutes.
- `config/pilot.yaml` `propose.fallback_model: gemini-3.5-flash` (D39). `propose.py` tries it once, only when the main model cannot be reached (`LlmError`: timeout, overload, quota). Bad output from a model that did answer never switches models. The fallback's output goes through the same validators, scoring, sizing and risk gate. Proposal rows record the model that answered. Worst case for both models is about 11 minutes, inside the 20-minute job limit.
- Not validated: the fallback model has not been through the propose eval. Rerun the eval on it when quota allows.
- Rejected: longer retries alone (does not help an overload that lasts hours); doing nothing (risks fewer than 20 trades).

**Failure 2: the smoke test crashed twice with `RemoteDisconnected` (14:44 on the quote call, 18:54 on the account call).** Cause: after a long wait on the model, the pooled Alpaca connection had been closed by the server and alpaca-py reused it without retrying. The pilot's own runs share the risk, and longer model waits make it worse.
Fix (19:27): `clients.harden_session` sets `Connection: close` (no pooled connections) and retries GET and HEAD three times on dropped connections, for both the trading and the data client. Orders (POST) are never retried by the session; their `client_order_id` keeps resubmission safe.
Tests added first: `tests/test_llm.py` (4 attempts, waits, 60 s timeout), `tests/test_propose.py` (fallback used, not used, no switch on invalid output, both down), `tests/test_http_hardening.py` (session settings, and a real local server that drops one connection). Suite: 578 passed.

**Smoke test status:** not yet passed. Two crashes, zero orders, account flat at $100,000 (checked 18:49).

**Smoke test PASSED, Mon 14 Dec 19:34 UTC (S5 gate).** Account confirmed as the pinned paper account. The model returned no buys, so the test used its documented fallback (newest verified item, cited): bought 0.9996 EFX at $172.306 and sold it at $172.168, both approved by the gate. Rerunning the same run_id was blocked and nothing was sent twice. Logged orders match Alpaca, no open orders, account flat. Cost of the round trip: $0.14 (equity $99,999.86). `config/smoke.yaml` removed in the same commit, as its header requires. Two earlier attempts (14:44 and 18:54) crashed before any order on dropped Alpaca connections; see the fixes above.
