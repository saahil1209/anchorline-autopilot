"""Which job a cron expression starts (SPEC §3). The workflow and the Worker both use these exact expressions;
tests/test_trigger.py keeps them in step with each other and with the windows in config/pilot.yaml.

    python -m autopilot.trigger "45 14 * * 1-5"      # prints: open
"""
from __future__ import annotations

import sys

# December, EST (UTC-5). Each trading job has a primary trigger and a duplicate ten minutes later; the second is harmless
# because a job that already ran for its run_id does nothing (hard rule 6).
CRONS: dict[str, str] = {
    "30 13 * * 1-5": "report", "40 13 * * 1-5": "report",
    "45 14 * * 1-5": "open", "55 14 * * 1-5": "open",
    "30 17 * * 1-5": "midday", "40 17 * * 1-5": "midday",
    "25 20 * * 1-5": "close", "35 20 * * 1-5": "close",
    "15 21 * * 1-5": "mark", "25 21 * * 1-5": "mark",
    "5 * * * *": "inbox",
}
# The Cloudflare Worker fires the primaries (D21); GitHub's own schedule is the backup.
# Cloudflare counts weekdays differently from GitHub (1 is Sunday there, Monday here), so "1-5" would fire Sunday to Thursday
# and miss Friday. The Worker uses the named days, MON-FRI, which mean the same in both.
WORKER_CRONS: dict[str, str] = {
    "30 13 * * MON-FRI": "report", "45 14 * * MON-FRI": "open", "30 17 * * MON-FRI": "midday", "25 20 * * MON-FRI": "close", "15 21 * * MON-FRI": "mark",
}


def job_for_cron(expression: str) -> str | None:
    return CRONS.get(" ".join(expression.split()))


def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else argv
    print(job_for_cron(args[0]) or "" if args else "")


if __name__ == "__main__":
    main()
