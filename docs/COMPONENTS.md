# Components map

How the pilot is put together, written 13 Dec 2026 from the code as committed. For why each choice was made, see `SPEC.md` (the D-numbers) and `DESIGN.md`.

## 1. The system in one picture

```mermaid
flowchart LR
  subgraph trig[Triggers]
    W[Cloudflare Worker<br/>5 crons, primary]
    G[GitHub schedule<br/>duplicates and hourly inbox, backup]
  end
  subgraph run[One GitHub Actions run: python -m autopilot.run JOB]
    R[run.py<br/>slot check, paper check, run_id]
    IN[inbox.py<br/>sender check, parse, apply]
    NW[news/<br/>SEC, PR Newswire, Alpaca, Fed]
    PR[propose.py<br/>Gemini proposals, scoring]
    EX[exits.py<br/>3-day, stop, take profit]
    GT[risk/gate.py<br/>final say]
    OR[orders.py<br/>submit, fills, reconcile]
    MK[mark.py<br/>close trades, trust]
    RP[report.py<br/>email, numberGuard]
    DB[dashboard.py<br/>static site]
  end
  W --> R
  G --> R
  R --> IN --> NW --> PR --> GT
  EX --> GT
  GT --> OR
  R --> MK --> RP
  MK --> DB
  subgraph ext[Outside]
    AL[(Alpaca paper)]
    GM[(Gemini REST)]
    GL[(Gmail IMAP and SMTP)]
    PG[(GitHub Pages)]
  end
  OR <--> AL
  PR --> GM
  RP --> GM
  IN <--> GL
  RP --> GL
  DB --> PG
  subgraph store[data/*.jsonl, committed back after every run]
    D[(runs, news, proposals, gate, orders,<br/>positions, equity, trust, trades, marks,<br/>inbox, conditions, reports, costs)]
  end
  run -.-> D
```

Every box reads or writes the logs only through `logs.py`, which redacts secrets. The report and dashboard are built from `data/`, never from memory (hard rule 9).

## 2. Back-end components

| Layer | Module | Does | Depends on |
|---|---|---|---|
| Trigger | `worker/src/index.js` | Five crons call `workflow_dispatch` (three attempts) | GitHub API, `GITHUB_TOKEN` Worker secret |
| Trigger | `trigger.py`, `.github/workflows/autopilot.yml` | The one list of cron expressions; the workflow runs the job, commits `data/`, builds and deploys the site | `schedule.py` windows |
| Entry | `run.py` | Slot check, paper-only check, `run_id`, halt switch, alert emails | `clients.py`, `schedule.py`, `halt.py` |
| Entry | `jobs.py`, `trading.py` | The open, midday and close pipeline: news, proposals, exits, gate, orders | everything below |
| Safety | `clients.py` | `TradingClient(paper=True)`, `assert_paper`, pinned account number | alpaca-py |
| Safety | `risk/gate.py` | Deterministic checks; the only object `orders.submit()` takes | `config.py`, `sizing.py` |
| Safety | `halt.py` | `data/HALT` file, `[HALTED]` email prefix | none |
| Config | `config.py`, `config/pilot.yaml`, `limits.yaml`, `sources.yaml`, `universe.csv`, `families.csv` | Typed pilot numbers, email ceilings, news sources, the tradable universe | pydantic |
| News | `news/sec.py`, `prnewswire.py`, `alpaca_news.py`, `fed.py` | Fetch and normalise items | httpx, feedparser |
| News | `news/collect.py`, `store.py`, `sweep.py`, `item.py` | Merge, dedupe, check links, hourly PR Newswire sweep | news sources |
| Decide | `propose.py`, `llm.py`, `prompts/propose.md` | Gemini proposals, validated output, scores, retries, cost logging | Gemini REST |
| Decide | `exits.py`, `sizing.py`, `trust.py` | Sell rules, position sizes, source trust (Beta) | `config.py`, logs |
| Execute | `orders.py`, `broker.py`, `market_data.py` | Build and submit approved orders, wait for fills, reconcile | Alpaca |
| Email in | `inbox.py`, `mailbox.py`, `prompts/conditions.md` | Read unseen mail from the conditions sender, exact-From and DKIM/DMARC check, parse, validate, apply, acknowledge | Gmail IMAP, Gemini |
| Learn and close | `mark.py`, `ledger.py` | Close trades, SPY over the hold, trust updates, marks, equity row | logs |
| Out | `report_data.py`, `numberguard.py`, `report.py` | Compute every number, check the written summary against them, send the evening email, alerts | `ledger.py`, Gemini, SMTP |
| Out | `dashboard.py`, `charts.py`, `fmt.py`, `templates/` | Build the static site, refuse to write a page with a secret | `ledger.py` |
| Evals | `evals.py`, `evals_conditions.py`, `evals/*.jsonl` | Run labelled cases against the real model | Gemini |
| Dev | `smoke.py` | The one-order live smoke test (Mon 14 Dec) | Alpaca |

## 3. Front-end components

Everything is server-rendered Jinja2. There is no JavaScript, and charts are inline SVG from `charts.py`.

| Component | File | Used on | Shows |
|---|---|---|---|
| Base layout | `base.html.j2` | every page | nav, title, "last updated", paper-money notice, all CSS |
| Halt banner | inside each page | Karthik, owner | the halt reason when `data/HALT` exists |
| Stat card and grid | `owner.html.j2`, `family.html.j2` | owner, family | equity, return, SPY, trades, win rate |
| Trade card | `karthik.html.j2` | Karthik | symbol, score, P&L, reason, cited links |
| Line chart (SVG) | `charts.py` | Karthik, family, owner | equity against SPY, source trust |
| Table | `karthik.html.j2` | Karthik | candidates not bought, Claude cost per day, conditions |
| Report email | `report.html.j2`, `report.txt.j2` | the evening email | the day, trades, old trades, alerts, conditions |

| Page | Route | Audience | Builder |
|---|---|---|---|
| Home | `/` | everyone | `index.html.j2` |
| Karthik | `/karthik/` | Karthik: every trade and reason, cost per day, trust, conditions | `dashboard._karthik` |
| Family | `/family/` | one representative family's share | `dashboard._family` |
| Owner | `/owner/` | Mr Anand: portfolio at a glance | `dashboard._owner` |

## 4. Data streams (`data/*.jsonl`)

| Stream | Written by | Read by |
|---|---|---|
| `runs` | `run.py` | report, alerts, slot check |
| `news` | `jobs.py`, `sweep.py` | proposals, report, dashboard |
| `proposals` | `propose.py` | report, dashboard |
| `gate`, `orders`, `positions` | gate, `orders.py` | exits, report, dashboard |
| `equity` | every trading run | charts, report |
| `trades`, `marks`, `trust` | `mark.py` | dashboard, proposals (trust weights) |
| `inbox`, `conditions` | `inbox.py` | active conditions, report |
| `reports` | `report.py` | numberGuard audit |
| `costs` | `llm.py` | Karthik's cost table |

## 5. Trust boundaries

- News and email are data. News enters prompts inside `<news>` tags. Mail is read only if it is from `CONDITIONS_FROM`, unseen, and passes the exact-From and DKIM/DMARC check.
- Claude proposes and parses; code sizes, exits and gates. Claude cannot set sizes, exits or limits.
- Secrets exist only in GitHub Secrets, the Worker secret and the local `.env`. The redactor and the dashboard build both refuse to write a secret.
- Mail goes only to `REPORT_TO`.
