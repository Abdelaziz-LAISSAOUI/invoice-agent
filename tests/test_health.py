import pytest
from fastapi.testclient import TestClient

from app.core import db
from app.main import app

client = TestClient(app)


def test_health_ok_when_database_reachable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(db, "database_is_reachable", lambda: True)
    monkeypatch.delenv("RENDER_GIT_COMMIT", raising=False)
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok", "commit": None}


def test_health_degraded_when_database_down(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(db, "database_is_reachable", lambda: False)
    monkeypatch.setenv("RENDER_GIT_COMMIT", "a64549d0123456789")
    response = client.get("/health")
    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "database": "unreachable", "commit": "a64549d"}
