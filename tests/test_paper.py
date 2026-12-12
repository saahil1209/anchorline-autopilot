"""Hard rule 1: paper only. No code path, env var, argument or email may switch to live."""
import ast
import re

import pytest

from autopilot.clients import NotPaperAccount, assert_paper, make_anthropic_client, make_trading_client
from autopilot.config import ConfigError
from autopilot.run import build_parser
from fakes import LIVE_URL, PAPER_URL, REPO, FakeTradingClient

SRC = REPO / "src"
PY_FILES = sorted(SRC.rglob("*.py"))


def _check(client):
    assert_paper(client, client.get_account())


def test_paper_client_is_accepted():
    _check(FakeTradingClient())


def test_live_host_exits():
    with pytest.raises(NotPaperAccount) as excinfo:
        _check(FakeTradingClient(base_url=LIVE_URL))
    assert isinstance(excinfo.value, SystemExit)


def test_account_number_without_paper_prefix_exits():
    with pytest.raises(NotPaperAccount):
        _check(FakeTradingClient(account_number="123456789"))


def test_client_with_unknown_base_url_exits():
    client = FakeTradingClient()
    del client._base_url
    with pytest.raises(NotPaperAccount):
        _check(client)


def test_real_client_is_built_for_the_paper_host():
    client = make_trading_client({"ALPACA_API_KEY": "k", "ALPACA_SECRET_KEY": "s"})
    base = getattr(client._base_url, "value", client._base_url)
    assert str(base).rstrip("/") == PAPER_URL


def test_broker_url_override_in_env_exits():
    env = {"ALPACA_API_KEY": "k", "ALPACA_SECRET_KEY": "s", "APCA_API_BASE_URL": LIVE_URL}
    with pytest.raises(NotPaperAccount):
        make_trading_client(env)


@pytest.mark.parametrize("flag", ["ALPACA_PAPER", "PAPER", "ALPACA_LIVE", "LIVE_TRADING"])
def test_other_env_flags_cannot_switch_to_live(flag):
    env = {"ALPACA_API_KEY": "k", "ALPACA_SECRET_KEY": "s", flag: "false"}
    client = make_trading_client(env)
    assert str(getattr(client._base_url, "value", client._base_url)).rstrip("/") == PAPER_URL


def test_missing_keys_name_the_variables_not_the_values():
    with pytest.raises(ConfigError, match="ALPACA_SECRET_KEY"):
        make_trading_client({"ALPACA_API_KEY": "k"})
    with pytest.raises(ConfigError, match="ANTHROPIC_API_KEY"):
        make_anthropic_client({})


def test_anthropic_client_builds_without_network():
    assert make_anthropic_client({"ANTHROPIC_API_KEY": "sk-ant-test"}) is not None


@pytest.mark.parametrize("pattern", [r"paper\s*=\s*False", r"url_override", r"TRADING_LIVE", r"(?<!paper-)api\.alpaca\.markets"])
def test_live_switch_text_never_appears_in_src(pattern):
    hits = [str(p.relative_to(REPO)) for p in PY_FILES if re.search(pattern, p.read_text())]
    assert hits == []


def test_every_paper_keyword_is_literally_true_and_trading_client_sets_it():
    seen_trading_client = False
    for path in PY_FILES:
        for node in ast.walk(ast.parse(path.read_text())):
            if not isinstance(node, ast.Call):
                continue
            keywords = {k.arg: k.value for k in node.keywords}
            name = getattr(node.func, "id", getattr(node.func, "attr", ""))
            if "paper" in keywords:
                value = keywords["paper"]
                assert isinstance(value, ast.Constant) and value.value is True, f"{path}: paper must be the literal True"
            if name == "TradingClient":
                seen_trading_client = True
                assert "paper" in keywords, f"{path}: TradingClient must pass paper=True"
    assert seen_trading_client


@pytest.mark.parametrize("argv", [["--live"], ["dry-run", "--paper", "false"], ["dry-run", "--live"], ["live"]])
def test_command_line_has_no_way_to_go_live(argv):
    with pytest.raises(SystemExit) as excinfo:
        build_parser().parse_args(argv)
    assert excinfo.value.code == 2
