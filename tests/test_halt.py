"""The halt switch: with data/HALT present, a trading job places nothing and exits cleanly."""
import pytest

from autopilot.halt import create_halt, halt_reason, is_halted
from autopilot.run import run
from fakes import MON, MON_CLOSE, MON_MIDDAY, MON_OPEN, FakeTradingClient, env_with_secrets


def test_halt_file_helpers(tmp_path):
    assert not is_halted(tmp_path)
    assert halt_reason(tmp_path) is None
    create_halt(tmp_path, "drawdown 10.4% below peak")
    assert is_halted(tmp_path)
    assert halt_reason(tmp_path) == "drawdown 10.4% below peak"


@pytest.mark.parametrize("job,now", [("open", MON_OPEN), ("midday", MON_MIDDAY), ("close", MON_CLOSE)])
def test_trading_jobs_place_nothing_when_halted(project, job, now):
    create_halt(project / "data", "test halt")
    client = FakeTradingClient(trading_days={MON})
    result = run(job, root=project, env=env_with_secrets(), now=now, trading_client=client)
    assert result.status == "halted"
    assert result.exit_code == 0
    assert client.calls == []
