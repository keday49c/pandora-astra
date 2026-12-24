"""Modo visitante: chat direto, limite de 5, anti-abuso e migração."""
from fastapi.testclient import TestClient

from app.main import create_app
from app.services import ai as ai_service
from tests.conftest import make_settings, register


def _client(tmp_path, monkeypatch):
    async def fake_stream(settings, history, mode="balanced", on_usage=None):
        for delta in ["Olá", ", visitante!"]:
            yield delta
        if on_usage is not None:
            on_usage(None)

    monkeypatch.setattr(ai_service, "stream_chat", fake_stream)
    settings = make_settings(
        tmp_path,
        azure_endpoint="https://exemplo.openai.azure.com",
        azure_deployment="deployment-teste", azure_api_key="chave-teste",
    )
    return TestClient(create_app(settings),
                      headers={"X-Requested-With": "PandoraAstra"})


def test_visitante_abre_chat_e_estoura_limite(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as c:
        status = c.get("/api/v1/guest/status").json()
        assert status["limit"] == 5 and status["remaining"] == 5
        for i in range(5):
            resp = c.post("/api/v1/guest/chat/stream",
                          json={"content": f"mensagem {i}", "mode": "ultra"})
            assert resp.status_code == 200, resp.text
            assert "Olá" in resp.text
            assert '"mode": "balanced"' in resp.text  # ultra rebaixado
        status = c.get("/api/v1/guest/status").json()
        assert status["used"] == 5 and status["remaining"] == 0
        assert len(status["messages"]) == 10
        resp = c.post("/api/v1/guest/chat/stream", json={"content": "mais uma"})
        assert resp.status_code == 429
        assert "cadastro" in resp.json()["error"]["message"].lower()


def test_visitante_sem_acesso_a_dados_de_usuario(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as c:
        c.get("/api/v1/guest/status")
        assert c.get("/api/v1/conversations").status_code == 401
        assert c.get("/api/v1/projects").status_code == 401
        assert c.get("/api/v1/admin/overview").status_code in (401, 403, 404)


def test_conversa_visitante_migra_ao_cadastrar(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as c:
        c.post("/api/v1/guest/chat/stream", json={"content": "ideia de site"})
        resp = register(c, email="novo@exemplo.com", name="Novo")
        conv_id = resp.json()["guest_conversation_id"]
        assert conv_id
        detail = c.get(f"/api/v1/conversations/{conv_id}").json()
        contents = [m["content"] for m in detail["messages"]]
        assert "ideia de site" in contents
        assert any("visitante" in text for text in contents)
