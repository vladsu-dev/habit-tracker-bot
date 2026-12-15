from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app.database import get_session
from app.main import app


@pytest.mark.parametrize("endpoint", ["/auth/login", "/auth/register"])
def test_invalid_credentials_never_appear_in_validation_response(endpoint, monkeypatch):
    monkeypatch.setenv("BOT_SERVICE_KEY", "test-key")
    with TestClient(app) as client:
        password = "example-password-for-tests"
        response = client.post(
            endpoint, json={"password": password}, headers={"X-Bot-Key": "test-key"}
        )
    assert response.status_code == 422
    assert password not in response.text


def test_health_reflects_database_availability(monkeypatch):
    session = Mock()
    monkeypatch.setitem(app.dependency_overrides, get_session, lambda: session)
    with TestClient(app) as client:
        assert client.get("/health").json() == {"status": "ok"}
        session.execute.side_effect = OperationalError(None, None, Exception("private"))
        response = client.get("/health")
        assert response.status_code == 503
        assert "private" not in response.text
