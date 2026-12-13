"""SPEC §11: index plus three views from data/*.jsonl, static, no secrets, no email details."""
import re

import pytest

from autopilot.dashboard import SiteError, build_site
from autopilot.halt import create_halt
from report_helpers import AS_OF, URL_E, make_pilot, put, utc

EQUITY = 100400.0


@pytest.fixture
def site(project, tmp_path):
    cfg, d = make_pilot(project)
    out = tmp_path / "site"
    build_site(cfg, d, out, now=AS_OF, secrets=("SECRET-KEY-VALUE-123",))
    return cfg, d, out, {p: (out / p).read_text() for p in ("index.html", "karthik/index.html", "family/index.html", "owner/index.html")}


def text(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


def test_all_four_pages_exist_and_show_last_updated_in_both_zones(site):
    _, _, _, pages = site
    for name, html in pages.items():
        assert "Last updated" in html and "IST" in html and " ET" in html, name
        assert "<script" not in html and 'name="viewport"' in html, name
    for link in ("karthik/", "family/", "owner/"):
        assert f'href="{link}"' in pages["index.html"]


def test_karthik_sees_trades_with_reasons_sources_scores_and_pnl(site):
    t = text(site[3]["karthik/index.html"])
    assert "AAA" in t and "take_profit" in t and "raised guidance" in t and "score 0.80" in t and "$300.00" in t and "+6.00%" in t
    assert f'href="{URL_E}"' in site[3]["karthik/index.html"] and "Echo Health wins FDA approval" in t and "regulatory approval" in t


def test_karthik_sees_rejected_candidates_trust_conditions_cost_and_run_health(site):
    html = site[3]["karthik/index.html"]
    t = text(html)
    assert "FFF" in t and "chase" in t                                                  # rejected candidate with its reason
    assert "prnewswire" in t and "<svg" in html                                         # trust history and the equity curve
    assert "max_weight = 0.08" in t and "avoid banks" in t
    assert "2 email from example.com, ignored" in t
    assert "propose" in t and "$0.0123" in t                                            # cost per day by call type
    assert "open" in t and "mark" in t                                                  # run health
    assert "1 of 20" in t


def test_no_secrets_email_subjects_or_sender_addresses_anywhere(site):
    blob = " ".join(site[3].values())
    for forbidden in ("SECRET-SUBJECT", "stranger", "@example.com", "AIza"):
        assert forbidden not in blob


def test_the_build_refuses_to_publish_a_secret(project, tmp_path):
    cfg, d = make_pilot(project)
    put(d, "news", utc(15, 18, 0), id="x:1", source="prnewswire", symbols=["AAA"], headline="leak SECRET-KEY-VALUE-123", url="https://example.com/x", url_ok=True)
    put(d, "trades", utc(15, 21, 30), trade_id="t2", symbol="AAA", sector="s", qty=1.0, entry_price=1.0, exit_price=1.0, entry_time=utc(14, 14, 52).isoformat(),
        exit_time=utc(15, 20, 26).isoformat(), entry_date="2026-12-14", exit_date="2026-12-15", rule="r", pnl_usd=0.0, pnl_pct=0.0, spy_pct=0.0, win=False,
        reason="r", score=0.5, citations=[{"source": "prnewswire", "url": "https://example.com/x", "headline": ""}])
    with pytest.raises(SiteError):
        build_site(cfg, d, tmp_path / "site", now=AS_OF, secrets=("SECRET-KEY-VALUE-123",))


def test_the_family_view_is_the_portfolio_times_the_share(site):
    cfg, _, _, pages = site
    share = next(f.share for f in cfg.families if f.id == "A")
    t = text(pages["family/index.html"])
    assert f"${EQUITY * share:,.2f}" in t                                              # the family's value
    assert f"${(EQUITY - 100000) * share:,.2f}" in t and "+0.40%" in t                   # P&L in $ and %
    assert f"${300 * share:,.2f}" in t                                                 # the closed trade, scaled
    assert "pro-rata share of one pooled paper portfolio" in t
    for internal in ("score", "gemini", "prompt", "cost"):
        assert internal not in t.lower()


def test_the_owner_view_is_one_screen_of_headline_numbers(site):
    t = text(site[3]["owner/index.html"])
    assert "$100,400.00" in t and "+0.40%" in t and "SPY" in t and "+0.50%" in t
    assert "1 of 20" in t and "100%" in t and "AAA" in t                                # win rate, best and worst trade
    assert "Trading" in t or "Quiet" in t


def test_owner_status_says_halted_when_halted(project, tmp_path):
    cfg, d = make_pilot(project)
    create_halt(d, "drawdown")
    build_site(cfg, d, tmp_path / "site", now=AS_OF)
    t = text((tmp_path / "site" / "owner" / "index.html").read_text())
    assert "Halted" in t and "drawdown" in t


def test_before_the_pilot_starts_every_page_still_builds(project, tmp_path):
    from autopilot.config import load_config
    cfg = load_config(project)
    build_site(cfg, project / "data", tmp_path / "site", now=AS_OF)
    assert "No trades yet" in text((tmp_path / "site" / "karthik" / "index.html").read_text())
