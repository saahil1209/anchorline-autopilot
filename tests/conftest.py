import shutil

import pytest

from fakes import REPO


@pytest.fixture
def project(tmp_path):
    """A temp project root holding a copy of the real config files (no universe draft)."""
    shutil.copytree(REPO / "config", tmp_path / "config", ignore=shutil.ignore_patterns("universe*"))
    (tmp_path / "data").mkdir()
    return tmp_path
