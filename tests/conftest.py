import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402


def make_settings(tmp_path, **overrides) -> Settings:
    base = dict(
        host="127.0.0.1", port=8123,
        data_dir=tmp_path / "data", storage_dir=tmp_path / "data" / "storage",
        max_upload_bytes=1024 * 1024, session_ttl_hours=24, cookie_secure=False,
        azure_endpoint="", azure_deployment="", azure_api_key="",
        azure_use_managed_identity=False, azure_api_version="",
        mercadopago_token="", stripe_secret_key="", daily_ai_override=None,
    )
    base.update(overrides)
    return Settings(**base)


@pytest.fixture(autouse=True)
def reset_rate_limits():
    from app.routers import auth as auth_router
    auth_router._auth_hits.clear()
    auth_router._forgot_hits.clear()
    yield


@pytest.fixture()
def client(tmp_path):
    with TestClient(create_app(make_settings(tmp_path)), headers={"X-Requested-With": "PandoraAstra"}) as c:
        yield c


def register(client, email="dono@exemplo.com", name="Dono", password="senha-forte-1"):
    resp = client.post("/api/v1/auth/register",
                       json={"name": name, "email": email, "password": password, "accept_terms": True})
    assert resp.status_code == 201, resp.text
    return resp


@pytest.fixture()
def owner(client):
    register(client)
    return client
