"""Testes v0.4 backend: identidade da IA, Builder (site/código/jogo/
documento), preview isolado, edição por prompt, automações, capacidades,
imagem/executável honestos e cotas por plano.

Sem IA configurada, a geração é template ROTULADO. O caminho de IA usa
dublê rotulado substituindo complete_chat SOMENTE aqui.
"""
import io
import json
import time
import zipfile

from fastapi.testclient import TestClient

from app.main import create_app
from app.services import ai as ai_service
from app.services import context as context_service
from tests.conftest import make_settings, register


def _ai_client(tmp_path, monkeypatch, fake_complete):
    monkeypatch.setattr(ai_service, "complete_chat", fake_complete)
    settings = make_settings(
        tmp_path,
        azure_endpoint="https://exemplo.openai.azure.com",
        azure_deployment="gpt-6.3-astra", azure_api_key="chave-teste",
    )
    client = TestClient(create_app(settings))
    register(client)
    return client


# ---------------------------------------------------------------- identidade

def test_identidade_exata_no_system_prompt(owner):
    prompt = context_service.build_system_prompt(1, "balanced")
    assert ai_service.IDENTITY_ANSWER in prompt
    assert "GPT-6.3 Astra" in prompt
    assert "Microsoft Azure" in prompt
    assert "plataforma do David" in prompt
    assert "Nunca diga que você é o ChatGPT" in prompt
    assert "nunca diga que não sabe" in prompt


def test_payload_injeta_identidade_sem_system(owner):
    settings = make_settings_for_payload()
    payload = ai_service.build_payload(
        settings, [{"role": "user", "content": "Qual seu modelo?"}])
    system = payload["input"][0]
    assert system["role"] == "system"
    assert ai_service.IDENTITY_ANSWER in system["content"]
    # Com system do chamador, ele é respeitado (sem duplicar).
    payload2 = ai_service.build_payload(settings, [
        {"role": "system", "content": "custom"},
        {"role": "user", "content": "oi"},
    ])
    assert payload2["input"][0]["content"] == "custom"
    assert len(payload2["input"]) == 2


def make_settings_for_payload():
    from pathlib import Path
    return make_settings(Path("/tmp/pandora-payload-test"),
                         azure_deployment="gpt-6.3-astra")


def test_chat_leva_identidade_ao_provedor(tmp_path, monkeypatch):
    capture = {}

    async def fake_stream(settings, history, *, mode="balanced", reasoning_effort=None, on_usage=None):
        capture["history"] = history
        yield "Sou a Pandora Astra."
        if on_usage:
            on_usage(None)

    monkeypatch.setattr(ai_service, "stream_chat", fake_stream)
    settings = make_settings(
        tmp_path, azure_endpoint="https://exemplo.openai.azure.com",
        azure_deployment="gpt-6.3-astra", azure_api_key="chave-teste")
    with TestClient(create_app(settings)) as client:
        register(client)
        conv = client.post("/api/v1/conversations", json={}).json()["conversation"]
        resp = client.post(
            f"/api/v1/chat/conversations/{conv['id']}/stream",
            json={"content": "Qual é o seu modelo e versão?"})
        assert resp.status_code == 200, resp.text
    system = capture["history"][0]
    assert system["role"] == "system"
    assert ai_service.IDENTITY_ANSWER in system["content"]


# ---------------------------------------------------------------- capacidades

def test_capacidades_estado_real_sem_em_breve(owner):
    data = owner.get("/api/v1/capabilities").json()
    caps = {c["id"]: c for c in data["capabilities"]}
    for cap_id in ("programming", "site_builder", "game_2d", "document",
                   "automation"):
        assert caps[cap_id]["status"] == "available", cap_id
        assert caps[cap_id]["endpoint"]
    assert caps["programming"]["kind"] == "code"
    # Nada de "coming_soon": available/unavailable com motivo real.
    assert all(c["status"] in ("available", "unavailable")
               for c in caps.values())
    # Ambiente de teste: sem modelo SDXL -> unavailable com motivo+fila.
    assert caps["image"]["status"] == "unavailable"
    assert caps["image"]["reason"]
    assert caps["image"]["queue"]["concurrency"] == 1
    # Executável: plataformas com estado real (macOS sempre indisponível).
    assert caps["executable_build"]["platforms"]["macos"]["available"] is False
    assert caps["executable_build"]["platforms"]["macos"]["reason"]
    for cap_id in ("video", "voice", "design", "music", "studio3d",
                   "research", "flow", "office", "prompt_library",
                   "notifications"):
        assert cap_id in caps, cap_id
        assert caps[cap_id]["endpoint"]
    assert data["ai"]["configured"] is False  # ambiente de teste sem IA
    assert "GPT-6.3 Astra" in data["ai"]["identity"]


def test_imagem_503_e_executavel_honestos(owner):
    # Rota real de imagem: sem modelo SDXL no teste -> 503 com motivo.
    resp = owner.post("/api/v1/images/generate",
                      json={"prompt": "um gato astronauta"})
    assert resp.status_code == 503
    assert resp.json()["error"]["message"]
    project = owner.post("/api/v1/projects",
                         json={"name": "P"}).json()["project"]
    # macOS: 501 honesto (sem Mac). Windows fora da VM: 503 toolchain.
    resp = owner.post(
        f"/api/v1/builder/projects/{project['id']}/build-executable",
        json={"platform": "macos"})
    assert resp.status_code == 501
    assert resp.json()["error"]["message"]


# ---------------------------------------------------------------- builder

def wait_job(client, resp, timeout=30):
    """Builder assíncrono: POST 202 -> polling até concluir; devolve result."""
    assert resp.status_code == 202, resp.text
    job = resp.json()
    assert job["status"] in ("queued", "running", "completed")
    assert job["poll_url"] and job["stream_url"]
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = client.get(job["poll_url"]).json()
        if data["status"] == "completed":
            assert data["progress"] == 100
            return data["result"]
        assert data["status"] != "failed", data
        time.sleep(0.05)
    raise AssertionError("job não concluiu no prazo")


def test_gerar_site_template_rotulado_preview_e_zip(owner):
    data = wait_job(owner, owner.post("/api/v1/builder/generate", json={
        "kind": "site", "prompt": "site para uma padaria artesanal",
        "name": "Padaria Sol"}))
    assert data["generation"]["source"] == "template_fallback"
    assert data["generation"]["fallback_reason"]
    assert data["project"]["kind"] == "site"
    paths = {f["path"] for f in data["files"]}
    assert {"index.html", "styles.css", "app.js", "README.md"} <= paths

    preview = owner.get(data["preview_url"])
    assert preview.status_code == 200
    assert "Padaria Sol" in preview.text
    assert "padaria artesanal" in preview.text
    csp = preview.headers["content-security-policy"]
    assert "sandbox" in csp and "allow-same-origin" not in csp
    css = owner.get(data["preview_url"] + "styles.css")
    assert css.status_code == 200 and "text/css" in css.headers["content-type"]
    js = owner.get(data["preview_url"] + "app.js")
    assert "addEventListener" in js.text

    zip_resp = owner.get(data["download_url"])
    assert zip_resp.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zip_resp.content)) as archive:
        names = set(archive.namelist())
        assert {"index.html", "styles.css", "app.js"} <= names
        assert "Padaria Sol" in archive.read("index.html").decode()


def test_gerar_programa_code_e_editar_por_prompt_com_checkpoint(owner):
    data = wait_job(owner, owner.post("/api/v1/builder/generate", json={
        "kind": "code",
        "prompt": "app de controle de gastos pessoais"}))
    pid = data["project"]["id"]
    assert data["project"]["kind"] == "code"
    assert owner.get(data["preview_url"]).status_code == 200

    edited = wait_job(owner, owner.post(
        f"/api/v1/builder/projects/{pid}/edit", json={
            "prompt": "adicionar gráfico de gastos por categoria"}))
    assert edited["checkpoint"]["file_count"] >= 3
    assert edited["generation"]["source"] == "template_fallback"
    preview = owner.get(edited["preview_url"]).text
    assert "gráfico de gastos" in preview  # mudança visível, rotulada
    checkpoints = owner.get(f"/api/v1/projects/{pid}/checkpoints").json()
    assert len(checkpoints["checkpoints"]) == 1
    # Edição manual continua funcionando (editor/versões v0.3).
    files = owner.get(f"/api/v1/projects/{pid}").json()["files"]
    index = next(f for f in files if f["path"] == "index.html")
    save = owner.put(f"/api/v1/projects/{pid}/files", json={
        "path": "index.html", "content": "<h1>Manual</h1>"})
    assert save.status_code == 200
    assert "Manual" in owner.get(edited["preview_url"]).text
    versions = owner.get(
        f"/api/v1/projects/{pid}/files/{index['id']}/versions").json()
    assert versions["versions"]


def test_gerar_jogo_2d_jogavel(owner):
    data = wait_job(owner, owner.post("/api/v1/builder/generate", json={
        "kind": "game", "prompt": "jogo de coletar estrelas no espaço",
        "name": "Estrelas"}))
    paths = {f["path"] for f in data["files"]}
    assert {"index.html", "game.js", "styles.css"} <= paths
    preview = owner.get(data["preview_url"])
    assert "<canvas" in preview.text and "Estrelas" in preview.text
    game_js = owner.get(data["preview_url"] + "game.js").text
    for marker in ("getContext", "requestAnimationFrame" if False else "setInterval",
                   "keydown", "score", "Reiniciar" if False else "reset"):
        assert marker in game_js


def test_gerar_documento_artefato_e_export(owner):
    data = wait_job(owner, owner.post("/api/v1/builder/generate", json={
        "kind": "document",
        "prompt": "proposta comercial para consultoria de automação",
        "name": "Proposta Comercial"}))
    assert data["artifact"]["type"] == "document"
    aid = data["artifact"]["id"]
    artifact = owner.get(f"/api/v1/artifacts/{aid}").json()["artifact"]
    assert "Proposta Comercial" in artifact["content"]
    assert "consultoria de automação" in artifact["content"]
    # Editável (PUT versiona) e exportável nos 3 formatos.
    updated = owner.put(f"/api/v1/artifacts/{aid}", json={
        "content": artifact["content"] + "\n\n## Valores\n\nA definir."})
    assert updated.json()["artifact"]["version"] == 2
    for fmt, marker in (("md", "# Proposta"), ("txt", "Proposta Comercial"),
                        ("html", "<h1>Proposta Comercial</h1>")):
        exported = owner.get(f"/api/v1/artifacts/{aid}/export?format={fmt}")
        assert exported.status_code == 200
        assert marker in exported.text
        assert f".{fmt}" in exported.headers["content-disposition"]
    assert owner.get(
        f"/api/v1/artifacts/{aid}/export?format=pdf").status_code == 422
    # Preview do documento renderiza o Markdown como HTML.
    preview = owner.get(data["preview_url"])
    assert preview.status_code == 200
    assert "<h1>Proposta Comercial</h1>" in preview.text


def test_builder_via_ia_real_quando_configurada(tmp_path, monkeypatch):
    async def fake_complete(settings, history, *, mode="balanced", reasoning_effort=None):
        assert "Pandora Astra" in history[0]["content"]
        # Builder interno: teto ultra, effort xhigh (não max).
        assert mode == "ultra" and reasoning_effort == "xhigh"
        return json.dumps({
            "name": "Loja IA",
            "files": [
                {"path": "index.html",
                 "content": "<h1>Loja gerada pela IA</h1>"
                            "<script src='app.js'></script>"},
                {"path": "app.js", "content": "console.log('oi');"},
                {"path": "README.md", "content": "# Loja IA"},
            ]}), {"input_tokens": 10, "output_tokens": 20, "total_tokens": 30}

    client = _ai_client(tmp_path, monkeypatch, fake_complete)
    data = wait_job(client, client.post("/api/v1/builder/generate", json={
        "kind": "site", "prompt": "loja de camisetas"}))
    assert data["generation"]["source"] == "ai"
    assert data["generation"]["model"] == "gpt-6.3-astra"
    assert data["generation"]["usage"]["total_tokens"] == 30
    assert "Loja gerada pela IA" in client.get(data["preview_url"]).text


def test_builder_ia_invalida_cai_para_template_rotulado(tmp_path, monkeypatch):
    async def fake_complete(settings, history, *, mode="balanced", reasoning_effort=None):
        return "não é json", None

    client = _ai_client(tmp_path, monkeypatch, fake_complete)
    data = wait_job(client, client.post("/api/v1/builder/generate", json={
        "kind": "game", "prompt": "jogo de corrida"}))
    assert data["generation"]["source"] == "template_fallback"
    assert "IA indisponível" in data["generation"]["fallback_reason"]
    assert "<canvas" in client.get(data["preview_url"]).text


def test_builder_cota_diaria_do_plano(tmp_path):
    settings = make_settings(tmp_path, daily_ai_override=1)
    with TestClient(create_app(settings)) as client:
        register(client)
        first = client.post("/api/v1/builder/generate", json={
            "kind": "site", "prompt": "primeiro site"})
        assert first.status_code == 202
        second = client.post("/api/v1/builder/generate", json={
            "kind": "site", "prompt": "segundo site"})
        assert second.status_code == 429
        caps = client.get("/api/v1/capabilities").json()
        assert caps["quotas"]["builder_generations_today"] == 1
        assert caps["quotas"]["daily_limit_per_kind"] == 1


def test_preview_isolamento_entre_usuarios(tmp_path):
    app = create_app(make_settings(tmp_path))
    a, b = TestClient(app), TestClient(app)
    register(a, "a@exemplo.com", "A")
    register(b, "b@exemplo.com", "B")
    data = wait_job(a, a.post("/api/v1/builder/generate", json={
        "kind": "site", "prompt": "site privado"}))
    assert b.get(data["preview_url"]).status_code == 404
    assert b.get(data["download_url"]).status_code == 404
    assert b.post(
        f"/api/v1/builder/projects/{data['project']['id']}/edit",
        json={"prompt": "invadir"}).status_code == 404
    assert a.get(data["preview_url"] + "../segredo").status_code in (404, 422)


# ---------------------------------------------------------------- automações

def _document_project(owner):
    return wait_job(owner, owner.post("/api/v1/builder/generate", json={
        "kind": "document",
        "prompt": "relatório mensal de vendas da loja com metas claras",
        "name": "Relatório de Vendas"}))


def test_automacao_manual_gera_relatorio_persistido(owner):
    doc = _document_project(owner)
    created = owner.post("/api/v1/automations", json={
        "name": "Resumo do relatório",
        "project_id": doc["project"]["id"],
        "source_path": "documento.md",
        "schedule": "manual"})
    assert created.status_code == 201, created.text
    automation = created.json()["automation"]
    assert automation["next_run_at"] is None

    run = owner.post(f"/api/v1/automations/{automation['id']}/run")
    assert run.status_code == 200, run.text
    run_data = run.json()["run"]
    assert run_data["status"] == "completed"
    assert run_data["source"] == "extractive"  # sem IA: rotulado
    assert "Relatório de Vendas" in run_data["result_text"]
    assert run_data["result_artifact_id"]
    artifact = owner.get(
        f"/api/v1/artifacts/{run_data['result_artifact_id']}").json()["artifact"]
    assert "resumo extrativo" in artifact["content"]
    detail = owner.get(f"/api/v1/automations/{automation['id']}").json()
    assert detail["runs"][0]["id"] == run_data["id"]
    assert detail["automation"]["last_run_at"]
    jobs = owner.get("/api/v1/jobs").json()["jobs"]
    assert any(j["kind"] == "automation_run" and j["status"] == "completed"
               for j in jobs)


def test_automacao_agendada_run_due(owner):
    doc = _document_project(owner)
    automation = owner.post("/api/v1/automations", json={
        "name": "Resumo diário", "artifact_id": doc["artifact"]["id"],
        "schedule": "daily"}).json()["automation"]
    assert automation["next_run_at"]  # agendada de verdade
    # Ainda não venceu: run-due não roda nada.
    assert owner.post("/api/v1/automations/run-due").json()["count"] == 0
    # Vence (simula passagem do tempo direto no banco do teste).
    from app import db
    db.execute("UPDATE automations SET next_run_at = '2020-01-01T00:00:00+00:00'"
               " WHERE id = ?", (automation["id"],))
    result = owner.post("/api/v1/automations/run-due").json()
    assert result["count"] == 1
    assert result["ran"][0]["status"] == "completed"
    detail = owner.get(f"/api/v1/automations/{automation['id']}").json()
    assert detail["runs"][0]["trigger"] == "scheduled"
    assert detail["automation"]["next_run_at"] > "2020-01-02"


def test_automacao_validacao_e_isolamento(tmp_path):
    app = create_app(make_settings(tmp_path))
    a, b = TestClient(app), TestClient(app)
    register(a, "a@exemplo.com", "A")
    register(b, "b@exemplo.com", "B")
    assert a.post("/api/v1/automations", json={
        "name": "Sem fonte"}).status_code == 422
    assert a.post("/api/v1/automations", json={
        "name": "X", "project_id": 999,
        "source_path": "documento.md"}).status_code == 404
    doc = _document_project(a)
    automation = a.post("/api/v1/automations", json={
        "name": "Resumo", "artifact_id": doc["artifact"]["id"]}).json()["automation"]
    assert b.get(f"/api/v1/automations/{automation['id']}").status_code == 404
    assert b.post(
        f"/api/v1/automations/{automation['id']}/run").status_code == 404
    patched = a.patch(f"/api/v1/automations/{automation['id']}",
                      json={"enabled": False}).json()["automation"]
    assert patched["enabled"] is False
    assert a.post(
        f"/api/v1/automations/{automation['id']}/run").status_code == 409
