import pytest
from fastapi.testclient import TestClient

from memweave.api.app import create_app
from memweave.config import Settings


@pytest.fixture
def api(tmp_path):
    settings = Settings(
        sqlite_path=tmp_path / "memweave.db",
        qdrant_path=tmp_path / "qdrant",
        auto_consolidate=False,
    )
    with TestClient(create_app(settings)) as client:
        yield client
