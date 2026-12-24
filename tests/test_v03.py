"""Testes v0.3 backend: artefatos, checkpoints, histórico, anexos,
memórias, modos/modelos, usage real e conversas (renomear/arquivar/buscar).

Provedor de IA substituído SOMENTE aqui por dublê rotulado — nenhum teste
chama IA real.
"""
import json

from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import make_settings, register


def _two_users(tmp_path):
    app = create_app(make_settings(tmp_path))
    a, b = TestClient(app), TestClient(app)
    register(a, "a@exemplo.com", "Usuária A")
    register(b, "b@exemplo.com", "Usuário B")
    return a, b


def _ai_client(tmp_path, monkeypatch, *, usage=None, capture=None):
    """Cliente com provedor DUBLÊ que registra histórico/modo e emite usage."""
    from app.services import ai as ai_service

    async def fake_stream(settings, history, *, mode="balanced", on_usage=None):
        if capture is not None:
            capture["history"] = history
            capture["mode"] = mode
        yield "Resposta do dublê."
        if on_usage is not None:
            on_usage(usage)

    monkeypatch.setattr(ai_service, "stream_chat", fake_stream)
    settings = make_settings(
        tmp_path,
        azure_endpoint="https://exemplo.openai.azure.com",
        azure_deployment="deployment-teste", azure_api_key="chave-fake-teste",
    )
    client = TestClient(create_app(settings))
    register(client)
    return client


# ---------------------------------------------------------------- artefatos

def test_artefato_crud_versao_duplicar_download(owner):
    created = owner.post("/api/v1/artifacts", json={
        "name": "Roteiro", "type": "markdown", "content": "# v1",
    })
    assert created.status_code == 201, created.text
    artifact = created.json()["artifact"]
    assert artifact["version"] == 1 and artifact["content"] == "# v1"
    aid = artifact["id"]

    updated = owner.put(f"/api/v1/artifacts/{aid}", json={"content": "# v2"})
    assert updated.json()["artifact"]["version"] == 2
    assert updated.json()["artifact"]["content"] == "# v2"
    versions = owner.get(f"/api/v1/artifacts/{aid}/versions").json()["versions"]
    assert len(versions) == 1
    assert versions[0]["version"] == 1 and versions[0]["content"] == "# v1"

    listing = owner.get("/api/v1/artifacts").json()["artifacts"]
    assert [a["id"] for a in listing] == [aid]
    assert listing[0]["content_preview"] == "# v2"

    copy = owner.post(f"/api/v1/artifacts/{aid}/duplicate")
    assert copy.status_code == 201
    assert copy.json()["artifact"]["name"] == "Roteiro (cópia)"
    assert copy.json()["artifact"]["version"] == 1

    download = owner.get(f"/api/v1/artifacts/{aid}/download")
    assert download.status_code == 200
    assert download.content.decode() == "# v2"
    assert "Roteiro.md" in download.headers["content-disposition"]

    assert owner.delete(f"/api/v1/artifacts/{aid}").status_code == 200
    assert owner.get(f"/api/v1/artifacts/{aid}").status_code == 404


def test_artefato_isolamento_e_vinculos(tmp_path):
    a, b = _two_users(tmp_path)
    proj = a.post("/api/v1/projects", json={"name": "P da A"}).json()["project"]
    artifact = a.post("/api/v1/artifacts", json={
        "name": "Secreto", "content": "x", "project_id": proj["id"],
    }).json()["artifact"]
    assert artifact["project_id"] == proj["id"]
    assert b.get("/api/v1/artifacts").json()["artifacts"] == []
    assert b.get(f"/api/v1/artifacts/{artifact['id']}").status_code == 404
    assert b.put(f"/api/v1/artifacts/{artifact['id']}",
                 json={"content": "y"}).status_code == 404
    assert b.delete(f"/api/v1/artifacts/{artifact['id']}").status_code == 404
    assert b.post(f"/api/v1/artifacts/{artifact['id']}/duplicate").status_code == 404
    assert b.get(f"/api/v1/artifacts/{artifact['id']}/download").status_code == 404
    # Vincular a projeto de outro usuário é recusado
    assert b.post("/api/v1/artifacts", json={
        "name": "Invasão", "content": "x", "project_id": proj["id"],
    }).status_code == 404


# ---------------------------------------------------------------- checkpoints

def test_checkpoint_criar_listar_resumo_restaurar(owner):
    pid = owner.post("/api/v1/projects", json={"name": "Site"}).json()["project"]["id"]
    owner.put(f"/api/v1/projects/{pid}/files",
              json={"path": "index.html", "content": "<h1>v1</h1>"})
    owner.put(f"/api/v1/projects/{pid}/files",
              json={"path": "css/estilo.css", "content": "body{}"})

    created = owner.post(f"/api/v1/projects/{pid}/checkpoints",
                         json={"name": "antes do redesign", "message": "v1 estável"})
    assert created.status_code == 201, created.text
    checkpoint = created.json()["checkpoint"]
    assert checkpoint["file_count"] == 2
    assert checkpoint["total_bytes"] == len("<h1>v1</h1>") + len("body{}")
    cid = checkpoint["id"]

    detail = owner.get(f"/api/v1/projects/{pid}/checkpoints/{cid}").json()["checkpoint"]
    assert sorted(f["path"] for f in detail["files"]) == ["css/estilo.css", "index.html"]
    assert len(owner.get(f"/api/v1/projects/{pid}/checkpoints").json()["checkpoints"]) == 1

    # Mexe no projeto: altera um arquivo, apaga outro, cria um novo
    files = owner.get(f"/api/v1/projects/{pid}").json()["files"]
    css_id = [f for f in files if f["path"] == "css/estilo.css"][0]["id"]
    owner.put(f"/api/v1/projects/{pid}/files",
              json={"path": "index.html", "content": "<h1>v2 quebrada</h1>"})
    owner.delete(f"/api/v1/projects/{pid}/files/{css_id}")
    owner.put(f"/api/v1/projects/{pid}/files",
              json={"path": "extra.txt", "content": "novo"})

    restored = owner.post(f"/api/v1/projects/{pid}/checkpoints/{cid}/restore")
    assert restored.status_code == 200, restored.text
    body = restored.json()
    assert body["restored_checkpoint_id"] == cid
    # Checkpoint automático pré-restauração criado
    assert body["pre_restore_checkpoint"]["name"].startswith("Pré-restauração")
    assert len(owner.get(f"/api/v1/projects/{pid}/checkpoints").json()["checkpoints"]) == 2

    files = owner.get(f"/api/v1/projects/{pid}").json()["files"]
    assert sorted(f["path"] for f in files) == ["css/estilo.css", "index.html"]
    index_id = [f for f in files if f["path"] == "index.html"][0]["id"]
    content = owner.get(f"/api/v1/projects/{pid}/files/{index_id}").json()["file"]
    assert content["content"] == "<h1>v1</h1>"


def test_checkpoint_isolamento(tmp_path):
    a, b = _two_users(tmp_path)
    pid = a.post("/api/v1/projects", json={"name": "P"}).json()["project"]["id"]
    a.put(f"/api/v1/projects/{pid}/files", json={"path": "a.txt", "content": "1"})
    cid = a.post(f"/api/v1/projects/{pid}/checkpoints", json={}).json()["checkpoint"]["id"]
    assert b.get(f"/api/v1/projects/{pid}/checkpoints").status_code == 404
    assert b.get(f"/api/v1/projects/{pid}/checkpoints/{cid}").status_code == 404
    assert b.post(f"/api/v1/projects/{pid}/checkpoints/{cid}/restore").status_code == 404
    assert b.post(f"/api/v1/projects/{pid}/checkpoints", json={}).status_code == 404


# ------------------------------------------------------------ histórico arquivo

def test_historico_de_arquivo_e_restauracao(owner):
    pid = owner.post("/api/v1/projects", json={"name": "Docs"}).json()["project"]["id"]
    owner.put(f"/api/v1/projects/{pid}/files",
              json={"path": "nota.md", "content": "versão um"})
    owner.put(f"/api/v1/projects/{pid}/files",
              json={"path": "nota.md", "content": "versão dois"})
    owner.put(f"/api/v1/projects/{pid}/files",
              json={"path": "nota.md", "content": "versão três"})
    file_id = owner.get(f"/api/v1/projects/{pid}").json()["files"][0]["id"]

    versions = owner.get(
        f"/api/v1/projects/{pid}/files/{file_id}/versions").json()["versions"]
    assert [v["content"] for v in versions] == ["versão dois", "versão um"]
    # Alias /history responde o mesmo
    assert owner.get(
        f"/api/v1/projects/{pid}/files/{file_id}/history"
    ).json()["versions"] == versions

    oldest = versions[-1]
    restored = owner.post(
        f"/api/v1/projects/{pid}/files/{file_id}/versions/{oldest['id']}/restore")
    assert restored.status_code == 200, restored.text
    assert restored.json()["file"]["content"] == "versão um"
    # A versão que estava vigente ("três") também entrou no histórico
    contents = [v["content"] for v in owner.get(
        f"/api/v1/projects/{pid}/files/{file_id}/versions").json()["versions"]]
    assert "versão três" in contents


# ------------------------------------------------------------------- anexos

def test_anexo_texto_entra_no_contexto_e_e_consumido(tmp_path, monkeypatch):
    capture = {}
    client = _ai_client(tmp_path, monkeypatch, capture=capture)
    conv = client.post("/api/v1/conversations", json={}).json()["conversation"]

    up = client.post(
        f"/api/v1/conversations/{conv['id']}/attachments",
        files={"file": ("dados.csv", b"nome,valor\nteste,42\n", "text/csv")},
    )
    assert up.status_code == 201, up.text
    attachment = up.json()["attachment"]
    assert attachment["has_extracted_text"] is True
    assert attachment["consumed_at"] is None

    resp = client.post(f"/api/v1/chat/conversations/{conv['id']}/stream",
                       json={"content": "Resuma o anexo"})
    assert resp.status_code == 200, resp.text
    sent = capture["history"][-1]["content"]
    assert "Resuma o anexo" in sent
    assert "[Anexo enviado pelo usuário: dados.csv" in sent
    assert "teste,42" in sent
    # Mensagem persistida continua sendo só o texto do usuário
    detail = client.get(f"/api/v1/conversations/{conv['id']}").json()
    assert detail["messages"][0]["content"] == "Resuma o anexo"
    assert detail["attachments"][0]["consumed_at"] is not None

    # Segunda mensagem não repete o anexo já consumido
    client.post(f"/api/v1/chat/conversations/{conv['id']}/stream",
                json={"content": "E agora?"})
    assert "dados.csv" not in capture["history"][-1]["content"]

    assert client.delete(
        f"/api/v1/conversations/{conv['id']}/attachments/{attachment['id']}"
    ).status_code == 200
    assert client.get(
        f"/api/v1/conversations/{conv['id']}/attachments").json()["attachments"] == []


def test_anexo_imagem_real_vai_para_visao_e_tipos_recusados(tmp_path, monkeypatch):
    # Atualizado na frente voz/câmera/anexos: magic bytes conferidos no
    # upload (PNG falso é recusado) e imagem real vai como input_image
    # para análise visual — não é mais "binário sem análise".
    capture = {}
    client = _ai_client(tmp_path, monkeypatch, capture=capture)
    conv = client.post("/api/v1/conversations", json={}).json()["conversation"]

    fake = client.post(
        f"/api/v1/conversations/{conv['id']}/attachments",
        files={"file": ("foto.png", b"\x89PNG-fake", "image/png")},
    )
    assert fake.status_code == 422

    png_real = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    up = client.post(
        f"/api/v1/conversations/{conv['id']}/attachments",
        files={"file": ("foto.png", png_real, "image/png")},
    )
    assert up.status_code == 201
    assert up.json()["attachment"]["has_extracted_text"] is False

    bad = client.post(
        f"/api/v1/conversations/{conv['id']}/attachments",
        files={"file": ("malware.exe", b"MZ", "application/octet-stream")},
    )
    assert bad.status_code == 422

    client.post(f"/api/v1/chat/conversations/{conv['id']}/stream",
                json={"content": "O que tem na foto?"})
    sent = capture["history"][-1]["content"]
    assert isinstance(sent, list)
    assert "foto.png" in sent[0]["text"]
    assert sent[1]["type"] == "input_image"
    assert sent[1]["image_url"].startswith("data:image/png;base64,")


def test_anexo_isolamento_e_limite(tmp_path):
    a, b = _two_users(tmp_path)
    conv = a.post("/api/v1/conversations", json={}).json()["conversation"]
    up = a.post(f"/api/v1/conversations/{conv['id']}/attachments",
                files={"file": ("nota.txt", b"segredo", "text/plain")})
    aid = up.json()["attachment"]["id"]
    assert b.get(f"/api/v1/conversations/{conv['id']}/attachments").status_code == 404
    assert b.delete(
        f"/api/v1/conversations/{conv['id']}/attachments/{aid}").status_code == 404
    assert b.post(f"/api/v1/conversations/{conv['id']}/attachments",
                  files={"file": ("x.txt", b"y", "text/plain")}).status_code == 404


# ------------------------------------------------------------------ memórias

def test_memoria_crud_toggle_e_injecao_no_prompt(tmp_path, monkeypatch):
    capture = {}
    client = _ai_client(tmp_path, monkeypatch, capture=capture)

    created = client.post("/api/v1/memories",
                          json={"content": "Prefiro respostas em português."})
    assert created.status_code == 201, created.text
    memory = created.json()["memory"]
    assert memory["enabled"] is True
    client.post("/api/v1/memories",
                json={"content": "Memória desligada.", "enabled": False})

    conv = client.post("/api/v1/conversations", json={}).json()["conversation"]
    client.post(f"/api/v1/chat/conversations/{conv['id']}/stream",
                json={"content": "Oi"})
    system = capture["history"][0]
    assert system["role"] == "system"
    assert "Prefiro respostas em português." in system["content"]
    assert "Memória desligada." not in system["content"]

    toggled = client.post(f"/api/v1/memories/{memory['id']}/toggle")
    assert toggled.json()["memory"]["enabled"] is False
    client.post(f"/api/v1/chat/conversations/{conv['id']}/stream",
                json={"content": "Oi de novo"})
    assert "Prefiro respostas" not in capture["history"][0]["content"]

    patched = client.patch(f"/api/v1/memories/{memory['id']}",
                           json={"content": "Prefiro respostas curtas.",
                                 "enabled": True})
    assert patched.json()["memory"]["content"] == "Prefiro respostas curtas."
    assert len(client.get("/api/v1/memories").json()["memories"]) == 2
    assert client.delete(f"/api/v1/memories/{memory['id']}").status_code == 200
    assert client.get(f"/api/v1/memories/{memory['id']}").status_code == 404


def test_memoria_isolamento(tmp_path):
    a, b = _two_users(tmp_path)
    memory = a.post("/api/v1/memories", json={"content": "Da A"}).json()["memory"]
    assert b.get("/api/v1/memories").json()["memories"] == []
    assert b.patch(f"/api/v1/memories/{memory['id']}",
                   json={"enabled": False}).status_code == 404
    assert b.delete(f"/api/v1/memories/{memory['id']}").status_code == 404


# -------------------------------------------------------------- modos/modelos

def test_modelos_sem_provedor_honesto(owner):
    data = owner.get("/api/v1/models").json()
    assert data["configured"] is False
    assert data["deployment"] is None
    assert data["default_mode"] == "balanced"
    assert [m["id"] for m in data["modes"]] == [
        "flash", "economy", "balanced", "pro", "ultra", "auto"]
    by_id = {m["id"]: m for m in data["modes"]}
    assert by_id["flash"]["max_output_tokens"] < by_id["balanced"]["max_output_tokens"]
    assert by_id["auto"]["max_output_tokens"] is None


def test_modo_persiste_na_conversa_e_mensagens(tmp_path, monkeypatch):
    capture = {}
    client = _ai_client(tmp_path, monkeypatch, capture=capture)
    assert client.get("/api/v1/models").json()["configured"] is True
    assert client.get("/api/v1/models").json()["deployment"] == "deployment-teste"

    conv = client.post("/api/v1/conversations", json={}).json()["conversation"]
    assert conv["mode"] == "balanced"
    resp = client.post(f"/api/v1/chat/conversations/{conv['id']}/stream",
                       json={"content": "Oi", "mode": "flash"})
    assert resp.status_code == 200, resp.text
    assert capture["mode"] == "flash"
    assert '"mode": "flash"' in resp.text

    detail = client.get(f"/api/v1/conversations/{conv['id']}").json()
    assert detail["conversation"]["mode"] == "flash"
    assert [m["mode"] for m in detail["messages"]] == ["flash", "flash"]

    # Sem mode na próxima mensagem, mantém o modo da conversa
    client.post(f"/api/v1/chat/conversations/{conv['id']}/stream",
                json={"content": "Continua"})
    assert capture["mode"] == "flash"

    bad = client.post(f"/api/v1/chat/conversations/{conv['id']}/stream",
                      json={"content": "Oi", "mode": "turbo-inventado"})
    assert bad.status_code == 422


# ---------------------------------------------------------------------- usage

def test_usage_real_do_provedor_no_ledger(tmp_path, monkeypatch):
    usage = {"input_tokens": 120, "output_tokens": 30, "total_tokens": 150}
    client = _ai_client(tmp_path, monkeypatch, usage=usage)
    conv = client.post("/api/v1/conversations", json={}).json()["conversation"]
    resp = client.post(f"/api/v1/chat/conversations/{conv['id']}/stream",
                       json={"content": "Oi", "mode": "pro"})
    assert resp.status_code == 200, resp.text
    completed = [line for line in resp.text.splitlines()
                 if line.startswith("data:")][-1]
    assert json.loads(completed[5:])["usage"] == usage

    data = client.get("/api/v1/usage").json()
    assert data["tokens"]["input_tokens"] == 120
    assert data["tokens"]["output_tokens"] == 30
    assert data["tokens"]["total_tokens"] == 150
    assert data["tokens"]["total_tokens_today"] == 150
    assert data["tokens"]["responses_with_usage"] == 1
    ledger_usage = [e for e in data["ledger"] if e["kind"] == "ai_usage"]
    assert ledger_usage[0]["quantity"] == 150
    assert json.loads(ledger_usage[0]["metadata"])["usage"] == usage


def test_usage_ausente_registra_null(tmp_path, monkeypatch):
    client = _ai_client(tmp_path, monkeypatch, usage=None)
    conv = client.post("/api/v1/conversations", json={}).json()["conversation"]
    client.post(f"/api/v1/chat/conversations/{conv['id']}/stream",
                json={"content": "Oi"})
    data = client.get("/api/v1/usage").json()
    assert data["tokens"]["total_tokens"] == 0
    assert data["tokens"]["responses_without_usage"] == 1
    ledger_usage = [e for e in data["ledger"] if e["kind"] == "ai_usage"]
    assert ledger_usage[0]["quantity"] == 0
    assert json.loads(ledger_usage[0]["metadata"])["usage"] is None


# ----------------------------------------------------------------- conversas

def test_conversa_renomear_arquivar_buscar(owner):
    c1 = owner.post("/api/v1/conversations",
                    json={"title": "Plano de marketing"}).json()["conversation"]
    c2 = owner.post("/api/v1/conversations",
                    json={"title": "Receitas"}).json()["conversation"]

    renamed = owner.patch(f"/api/v1/conversations/{c2['id']}",
                          json={"title": "Receitas da vovó"})
    assert renamed.json()["conversation"]["title"] == "Receitas da vovó"

    found = owner.get("/api/v1/conversations", params={"q": "marketing"})
    assert [c["id"] for c in found.json()["conversations"]] == [c1["id"]]

    owner.patch(f"/api/v1/conversations/{c1['id']}", json={"archived": True})
    active = owner.get("/api/v1/conversations").json()["conversations"]
    assert [c["id"] for c in active] == [c2["id"]]
    archived = owner.get("/api/v1/conversations",
                         params={"archived": "true"}).json()["conversations"]
    assert [c["id"] for c in archived] == [c1["id"]]
    assert archived[0]["archived"] is True

    owner.patch(f"/api/v1/conversations/{c1['id']}", json={"archived": False})
    assert len(owner.get("/api/v1/conversations").json()["conversations"]) == 2
