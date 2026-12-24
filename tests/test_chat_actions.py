"""Botões básicos do chat (David 2026-12-24): gostei/não gostei salvo
no banco (+ admin/qualidade), regenerar, editar e reenviar, parar
geração, ouvir (TTS existente com cota), compartilhar/copiar/ditado e
contador de uso no frontend.

A IA é dublê rotulado (stream_chat) só nestes testes; cota, ledger,
persistência e truncamento são os reais.
"""
import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app
from app.services import ai as ai_service
from tests.conftest import make_settings, register

ROOT = Path(__file__).resolve().parent.parent
APP_JS = (ROOT / "frontend" / "app.js").read_text(encoding="utf-8")
STYLES = (ROOT / "frontend" / "styles.css").read_text(encoding="utf-8")


def _client(tmp_path, monkeypatch, replies=("Resposta um.",)):
    queue = list(replies)

    async def fake_stream(settings, history, *, mode="balanced",
                          reasoning_effort=None, on_usage=None):
        text = queue.pop(0) if queue else "Resposta extra."
        for delta in (text if isinstance(text, (list, tuple)) else [text]):
            yield delta
        if on_usage:
            on_usage({"input_tokens": 3, "output_tokens": 2, "total_tokens": 5})

    monkeypatch.setattr(ai_service, "stream_chat", fake_stream)
    settings = make_settings(
        tmp_path, azure_endpoint="https://exemplo.openai.azure.com",
        azure_deployment="gpt-6.3-astra", azure_api_key="teste")
    client = TestClient(create_app(settings),
                        headers={"X-Requested-With": "PandoraAstra"})
    register(client)  # primeiro usuário = OWNER
    return client


def _conversation_with_answer(client, text="Oi, Astra"):
    conv = client.post("/api/v1/conversations", json={}).json()["conversation"]
    resp = client.post(f"/api/v1/chat/conversations/{conv['id']}/stream",
                       json={"content": text})
    assert resp.status_code == 200, resp.text
    events = [json.loads(line[6:]) for line in resp.text.splitlines()
              if line.startswith("data: ")]
    completed = [e for e in events if e.get("message_id")][0]
    return conv["id"], completed


def _messages(client, conv_id):
    return client.get(f"/api/v1/conversations/{conv_id}").json()["messages"]


# ---------------------------------------------------------------- feedback
def test_feedback_like_dislike_troca_e_remove(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    conv_id, completed = _conversation_with_answer(client)
    mid = completed["message_id"]
    url = f"/api/v1/conversations/{conv_id}/messages/{mid}/feedback"

    assert client.post(url, json={"rating": "like"}).json()["feedback"] == "like"
    msgs = _messages(client, conv_id)
    assert msgs[-1]["feedback"] == "like"

    resp = client.post(url, json={"rating": "dislike", "reason": "incompleta"})
    assert resp.json() == {"feedback": "dislike", "reason": "incompleta",
                           "message_id": mid}
    msgs = _messages(client, conv_id)
    assert msgs[-1]["feedback"] == "dislike"
    assert msgs[-1]["feedback_reason"] == "incompleta"

    assert client.post(url, json={"rating": None}).json()["feedback"] is None
    assert _messages(client, conv_id)[-1]["feedback"] is None


def test_feedback_regras_e_posse(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    conv_id, completed = _conversation_with_answer(client)
    user_mid = completed["user_message_id"]
    # Feedback em mensagem do usuário: 422.
    resp = client.post(
        f"/api/v1/conversations/{conv_id}/messages/{user_mid}/feedback",
        json={"rating": "like"})
    assert resp.status_code == 422
    # Rating inválido: 422 (padrão do modelo).
    resp = client.post(
        f"/api/v1/conversations/{conv_id}/messages/{completed['message_id']}/feedback",
        json={"rating": "amei"})
    assert resp.status_code == 422
    # Outro usuário não vota na conversa alheia (404, sem vazar existência).
    client.post("/api/v1/auth/logout")
    register(client, email="outra@exemplo.com", name="Outra")
    resp = client.post(
        f"/api/v1/conversations/{conv_id}/messages/{completed['message_id']}/feedback",
        json={"rating": "like"})
    assert resp.status_code == 404


def test_feedback_admin_qualidade(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch, replies=("Boa.", "Ruim."))
    conv_id, completed = _conversation_with_answer(client)
    client.post(
        f"/api/v1/conversations/{conv_id}/messages/{completed['message_id']}/feedback",
        json={"rating": "dislike", "reason": "errou o fato"})
    data = client.get("/api/v1/admin/message-feedback").json()
    assert data["totals"]["total"] == 1
    assert data["totals"]["dislikes"] == 1
    assert data["totals"]["like_rate"] == 0
    assert data["items"][0]["reason"] == "errou o fato"
    assert data["items"][0]["message_excerpt"] == "Boa."
    assert data["by_mode"][0]["dislikes"] == 1
    # Filtro e validação.
    assert client.get(
        "/api/v1/admin/message-feedback?rating=like").json()["items"] == []
    assert client.get(
        "/api/v1/admin/message-feedback?rating=x").status_code == 422
    # Não-OWNER: 403.
    client.post("/api/v1/auth/logout")
    register(client, email="comum@exemplo.com", name="Comum")
    assert client.get("/api/v1/admin/message-feedback").status_code == 403


# ---------------------------------------------------------------- regenerar
def test_regenerar_ultima_resposta_consome_cota(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch,
                     replies=("Primeira versão.", "Segunda versão."))
    conv_id, completed = _conversation_with_answer(client)
    client.post(
        f"/api/v1/conversations/{conv_id}/messages/{completed['message_id']}/feedback",
        json={"rating": "like"})
    resp = client.post(
        f"/api/v1/chat/conversations/{conv_id}/messages/"
        f"{completed['message_id']}/regenerate/stream", json={})
    assert resp.status_code == 200, resp.text
    msgs = _messages(client, conv_id)
    assert [m["content"] for m in msgs] == ["Oi, Astra", "Segunda versão."]
    assert msgs[-1]["id"] != completed["message_id"]
    assert msgs[-1]["feedback"] is None  # voto da versão antiga não migra
    usage = client.get("/api/v1/usage").json()
    assert usage["ai_messages_today"] == 2  # envio + regeneração


def test_regenerar_so_ultima_e_so_assistant(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch, replies=("Um.", "Dois."))
    conv_id, first = _conversation_with_answer(client, "primeira")
    _conversation_with_answer2 = client.post(
        f"/api/v1/chat/conversations/{conv_id}/stream",
        json={"content": "segunda"})
    assert _conversation_with_answer2.status_code == 200
    # Resposta do meio: 422 e nada é apagado.
    resp = client.post(
        f"/api/v1/chat/conversations/{conv_id}/messages/"
        f"{first['message_id']}/regenerate/stream", json={})
    assert resp.status_code == 422
    assert len(_messages(client, conv_id)) == 4
    # Mensagem do usuário: 422.
    resp = client.post(
        f"/api/v1/chat/conversations/{conv_id}/messages/"
        f"{first['user_message_id']}/regenerate/stream", json={})
    assert resp.status_code == 422


# ---------------------------------------------------------------- editar
def test_editar_e_reenviar_trunca_seguintes(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch,
                     replies=("Resp A.", "Resp B.", "Resp editada."))
    conv_id, first = _conversation_with_answer(client, "pergunta original")
    client.post(f"/api/v1/chat/conversations/{conv_id}/stream",
                json={"content": "segunda pergunta"})
    assert len(_messages(client, conv_id)) == 4
    resp = client.post(
        f"/api/v1/chat/conversations/{conv_id}/messages/"
        f"{first['user_message_id']}/edit/stream",
        json={"content": "pergunta corrigida"})
    assert resp.status_code == 200, resp.text
    msgs = _messages(client, conv_id)
    assert [m["content"] for m in msgs] == ["pergunta corrigida", "Resp editada."]
    assert msgs[0]["edited_at"]
    assert client.get("/api/v1/usage").json()["ai_messages_today"] == 3


def test_editar_assistant_recusado(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    conv_id, completed = _conversation_with_answer(client)
    resp = client.post(
        f"/api/v1/chat/conversations/{conv_id}/messages/"
        f"{completed['message_id']}/edit/stream", json={"content": "x"})
    assert resp.status_code == 422
    assert len(_messages(client, conv_id)) == 2


def test_cota_estourada_nao_apaga_historico(tmp_path, monkeypatch):
    """Free = 5/dia: na 6ª geração (regenerar) 429 sem apagar a resposta.
    Usuário comum (OWNER tem cota Business desde 2026-12-24)."""
    client = _client(tmp_path, monkeypatch,
                     replies=tuple(f"R{i}." for i in range(6)))
    client.post("/api/v1/auth/logout")
    register(client, email="comum@exemplo.com", name="Comum")
    conv_id, completed = _conversation_with_answer(client, "m1")
    for i in range(2, 6):
        resp = client.post(f"/api/v1/chat/conversations/{conv_id}/stream",
                           json={"content": f"m{i}"})
        assert resp.status_code == 200
    last_id = _messages(client, conv_id)[-1]["id"]
    resp = client.post(
        f"/api/v1/chat/conversations/{conv_id}/messages/{last_id}"
        "/regenerate/stream", json={})
    assert resp.status_code == 429
    msgs = _messages(client, conv_id)
    assert len(msgs) == 10 and msgs[-1]["content"] == "R4."


# ---------------------------------------------------------------- parar
def test_parar_geracao_salva_parcial_e_cancela_job(tmp_path, monkeypatch):
    """Desconexão no meio do stream: parcial salvo, job cancelled,
    sem alerta de falha; cota conta (texto foi gerado)."""
    import asyncio

    from app import db
    from app.routers import conversations as conv_router

    client = _client(tmp_path, monkeypatch,
                     replies=("Resposta um.", ["Parte 1 ", "parte 2 ", "parte 3"]))
    conv_id, _ = _conversation_with_answer(client)

    class FakeRequest:
        app = None

        def __init__(self, settings):
            self._settings = settings
            self.calls = 0

        async def is_disconnected(self):
            self.calls += 1
            return self.calls > 1  # desconecta após o 1º delta

    # Exercita _stream_response direto com request dublê rotulado
    # (get_settings lê request.app.state.settings).
    settings = client.app.state.settings

    async def run():
        user = db.query_one("SELECT * FROM users ORDER BY id LIMIT 1")
        from app.deps import workspace_of
        from app.services import jobs as jobs_service
        job_id = jobs_service.create_job(
            user["id"], workspace_of(user), "ai_chat", detail="teste parar")
        # get_settings lê request.app.state.settings
        class App:
            pass
        req = FakeRequest(settings)
        req.app = App()
        req.app.state = client.app.state
        history = [{"role": "system", "content": "s"},
                   {"role": "user", "content": "oi"}]
        resp = conv_router._stream_response(
            req, user, conv_id, "balanced", history, [], job_id, None, "send")
        chunks = []
        async for chunk in resp.body_iterator:
            chunks.append(chunk)
        return job_id, "".join(
            c.decode() if isinstance(c, bytes) else c for c in chunks)

    job_id, body = asyncio.run(run())
    assert "response.delta" in body
    msgs = _messages(client, conv_id)
    assert msgs[-1]["role"] == "assistant"  # parcial salvo
    assert msgs[-1]["content"] == "Parte 1 parte 2 "
    job = [j for j in client.get("/api/v1/jobs").json()["jobs"]
           if j["id"] == job_id][0]
    assert job["status"] == "cancelled"
    assert job["stage"] == "Cancelado"


# ---------------------------------------------------------------- frontend
def test_frontend_botoes_do_chat():
    for action in ("like", "dislike", "listen", "share", "copy",
                   "regenerate", "edit"):
        assert f'data-msg-action="{action}"' in APP_JS or \
            f'msgActionBtn("{action}"' in APP_JS, action
    # Feedback vai para a rota real; ouvir usa o TTS com cota existente.
    assert "/feedback`" in APP_JS
    assert '`${API}/media/tts`' in APP_JS
    # Compartilhar: Web Share com fallback clipboard; copiar idem.
    assert "navigator.share" in APP_JS
    assert "navigator.clipboard.writeText" in APP_JS
    # Parar geração: AbortController + botão visível durante o stream.
    assert "new AbortController()" in APP_JS
    assert 'id="chat-stop"' in APP_JS
    assert "state.chatAbort?.abort()" in APP_JS
    # Regenerar/editar nas rotas reais.
    assert "/regenerate/stream" in APP_JS
    assert "/edit/stream" in APP_JS
    # Ditado Web Speech com fallback honesto.
    assert "SpeechRecognition" in APP_JS
    assert "não é suportado neste navegador" in APP_JS
    # Contador de uso discreto + caracteres.
    assert 'id="chat-usage"' in APP_JS and "loadChatUsage" in APP_JS
    assert 'id="chat-char-count"' in APP_JS
    # Anexar melhorado: arrastar e colar.
    assert '"drop"' in APP_JS and '"paste"' in APP_JS
    # Acessibilidade dos botões.
    assert "aria-pressed" in APP_JS and "aria-label" in APP_JS
    # Estilos claro/escuro por variáveis + foco visível + toque mobile.
    assert ".msg-actions" in STYLES
    assert ".msg-action-btn:focus-visible" in STYLES
    assert "is-last-assistant" in STYLES
