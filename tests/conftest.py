from __future__ import annotations

import json
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from finops_copilot.copilot import Copilot
from finops_copilot.ingest import ingest_path
from finops_copilot.planning import RulePlanner, TemplateComposer
from finops_copilot.sample_data import generate
from finops_copilot.store import Store


@pytest.fixture(scope="session")
def sample_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    d = tmp_path_factory.mktemp("sample")
    generate(d)
    return d


@pytest.fixture(scope="session")
def truth(sample_dir: Path) -> dict[str, Any]:
    return json.loads((sample_dir / "truth.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def ingested_db(sample_dir: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("db") / "base.duckdb"
    s = Store(path)
    ingest_path(s, sample_dir)
    s.close()
    return path


@pytest.fixture
def store(ingested_db: Path, tmp_path: Path) -> Iterator[Store]:
    """A fresh copy of the ingested database for each test (tests may post adjustments)."""
    copy = tmp_path / "test.duckdb"
    shutil.copyfile(ingested_db, copy)
    s = Store(copy)
    yield s
    s.close()


@pytest.fixture
def copilot(store: Store) -> Copilot:
    return Copilot(store, RulePlanner(store), TemplateComposer())
