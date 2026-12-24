import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import run_memorybench

TOKEN = run_memorybench.configure_environment(
    tempfile.mkdtemp(prefix="memorybench_test_")
)

from brain.database import Base, engine


@pytest.fixture(autouse=True)
def clean_database():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield
    Base.metadata.drop_all(engine)


@pytest.fixture
def token():
    return TOKEN
