"""Agentes/Flow v0.9: motor sequencial real, etapas, cota e reembolso.

Documento/condição/espera/automação rodam de verdade. O nó de IA usa
DUBLÊ ROTULADO de ``complete_chat`` (provedor externo Azure) e também
é testado sem IA configurada, onde deve falhar honestamente.
"""
import time

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import create_app
from app.routers import flow as flow_router
from app.services import ai as ai_service
from tests.conftest import make_settings, register


@pytest.fixture()
def flow_client(tmp_path):
    app = create_app(make_settings(tmp_path))
    app.include_router(flow_router.router)
    with TestClient(app) as client:
        register(client)
        yield client


def _poll(client, url, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = client.get(url).json()
        if data["status"] in ("completed", "failed"):
            return data
        time.sleep(0.05)
    raise AssertionError("fluxo não terminou")


def _ledger(kind):
    return db.query_all(
        "SELECT * FROM usage_ledger WHERE kind = ? ORDER BY id", (kind,))


def _create(client, definition, name="Fluxo de prova"):
    resp = client.post("/api/v1/flows",
                       json={"name": name, "definition": definition})
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_fluxo_documento_condicao_documento_real(flow_client):
    flow = _create(flow_client, {"nodes": [
        {"type": "document", "title": "Entrada",
         "template": "Pedido recebido: {{input}}"},
        {"type": "condition_contains", "contains": "relatório",
         "on_false": "stop"},
        {"type": "document", "title": "Saída",
         "template": "Confirmado a partir de: {{steps.1}}"},
    ]})
    resp = flow_client.post(f"/api/v1/flows/{flow['id']}/run",
                            json={"input": "gerar relatório mensal"})
    assert resp.status_code == 202
    done = _poll(flow_client, resp.json()["poll_url"])
    assert done["status"] == "completed", done
    steps = done["result"]["steps"]
    assert [s["status"] for s in steps] == ["completed"] * 3
    assert steps[1]["output"] == "true"
    assert "gerar relatório mensal" in steps[2]["output"]
    assert steps[0]["artifact_id"] and steps[2]["artifact_id"]
    assert len(_ledger("flow_run")) == 1
    assert len(_ledger("flow_run_refund")) == 0


def test_condicao_falsa_para_e_marca_skipped(flow_client):
    flow = _create(flow_client, {"nodes": [
        {"type": "document", "title": "Base", "template": "texto simples"},
        {"type": "condition_contains", "contains": "inexistente"},
        {"type": "document", "title": "Nunca", "template": "não roda"},
    ]})
    done = _poll(flow_client, flow_client.post(
        f"/api/v1/flows/{flow['id']}/run", json={}).json()["poll_url"])
    assert done["status"] == "completed"
    steps = done["result"]["steps"]
    assert [s["status"] for s in steps] == [
        "completed", "completed", "skipped"]
    assert steps[1]["output"] == "false"
    assert "não atendida" in done["result"]["stopped_reason"]


def test_condicao_skip_next_e_espera_real(flow_client):
    flow = _create(flow_client, {"nodes": [
        {"type": "document", "title": "Base", "template": "abc"},
        {"type": "condition_contains", "contains": "zzz",
         "on_false": "skip_next"},
        {"type": "document", "title": "Pulada", "template": "não roda"},
        {"type": "wait", "seconds": 0.2},
        {"type": "document", "title": "Final",
         "template": "depois da espera: {{previous}}"},
    ]})
    started = time.time()
    done = _poll(flow_client, flow_client.post(
        f"/api/v1/flows/{flow['id']}/run", json={}).json()["poll_url"])
    assert time.time() - started >= 0.2  # espera real, não fingida
    steps = done["result"]["steps"]
    assert [s["status"] for s in steps] == [
        "completed", "completed", "skipped", "completed", "completed"]
    assert "Aguardou 0.2s" in steps[4]["output"]


def test_no_ia_sem_configuracao_falha_e_reembolsa(flow_client):
    flow = _create(flow_client, {"nodes": [
        {"type": "ai_prompt", "prompt": "Resuma: {{input}}"},
    ]})
    done = _poll(flow_client, flow_client.post(
        f"/api/v1/flows/{flow['id']}/run",
        json={"input": "texto"}).json()["poll_url"])
    assert done["status"] == "failed"
    assert "IA não configurada" in done["error"]
    assert done["result"]["steps"][0]["status"] == "failed"
    assert len(_ledger("flow_run")) == 1
    assert len(_ledger("flow_run_refund")) == 1


def test_no_ia_com_duble_rotulado_e_cota_ia(flow_client, monkeypatch):
    """DUBLÊ do provedor Azure: prova nó, template e ledger de IA."""
    async def fake_complete(settings, history, *, mode="balanced"):
        assert "relatório" in history[-1]["content"]
        return "Resumo gerado pelo dublê de teste.", {
            "input_tokens": 10, "output_tokens": 5, "total_tokens": 15}

    monkeypatch.setattr(ai_service, "complete_chat", fake_complete)
    flow = _create(flow_client, {"nodes": [
        {"type": "ai_prompt", "prompt": "Resuma o relatório: {{input}}"},
        {"type": "document", "title": "Resumo",
         "template": "# Resumo\n\n{{previous}}"},
    ]})
    done = _poll(flow_client, flow_client.post(
        f"/api/v1/flows/{flow['id']}/run",
        json={"input": "dados do mês"}).json()["poll_url"])
    assert done["status"] == "completed", done
    assert "dublê de teste" in done["result"]["output"]
    assert len(_ledger("ai_message")) == 1
    usage = _ledger("ai_usage")
    assert len(usage) == 1 and usage[0]["quantity"] == 15


def test_no_automacao_real(flow_client):
    artifact = flow_client.post("/api/v1/artifacts", json={
        "name": "Documento fonte", "type": "document",
        "content": "# Vendas\n\nAs vendas cresceram no trimestre. "
                   "O relatório detalha cada região e cada produto "
                   "vendido pela equipe comercial da empresa."}).json()
    automation = flow_client.post("/api/v1/automations", json={
        "name": "Resumo semanal", "artifact_id": artifact["artifact"]["id"],
        "schedule": "manual"})
    assert automation.status_code in (200, 201), automation.text
    flow = _create(flow_client, {"nodes": [
        {"type": "automation",
         "automation_id": automation.json()["automation"]["id"]},
    ]})
    done = _poll(flow_client, flow_client.post(
        f"/api/v1/flows/{flow['id']}/run", json={}).json()["poll_url"])
    assert done["status"] == "completed", done
    step = done["result"]["steps"][0]
    assert step["artifact_id"]
    assert step["detail"]["source"] in ("ai", "extractive")
    assert len(_ledger("automation_run")) == 1


def test_validacao_e_isolamento(flow_client, tmp_path):
    resp = flow_client.post("/api/v1/flows", json={
        "name": "Inválido",
        "definition": {"nodes": [{"type": "magia"}]}})
    assert resp.status_code == 422
    resp = flow_client.post("/api/v1/flows", json={
        "name": "Inválido", "definition": {"nodes": []}})
    assert resp.status_code == 422

    flow = _create(flow_client, {"nodes": [
        {"type": "document", "title": "Privado", "template": "segredo"}]})
    other = TestClient(flow_client.app)
    register(other, "outra@exemplo.com", "Outra")
    assert other.get(f"/api/v1/flows/{flow['id']}").status_code == 404
    assert other.post(f"/api/v1/flows/{flow['id']}/run",
                      json={}).status_code == 404


def test_cota_flow_run_429(tmp_path):
    app = create_app(make_settings(tmp_path, daily_ai_override=1))
    app.include_router(flow_router.router)
    with TestClient(app) as client:
        register(client)
        flow = _create(client, {"nodes": [
            {"type": "document", "title": "Doc", "template": "oi"}]})
        first = client.post(f"/api/v1/flows/{flow['id']}/run", json={})
        assert first.status_code == 202
        _poll(client, first.json()["poll_url"])
        second = client.post(f"/api/v1/flows/{flow['id']}/run", json={})
        assert second.status_code == 429


def test_agendamento_run_due(flow_client):
    flow = _create(flow_client, {
        "schedule": "daily",
        "next_run_at": "2020-01-01T00:00:00+00:00",
        "nodes": [{"type": "document", "title": "Diário",
                   "template": "rodou pelo agendamento"}]})
    resp = flow_client.post("/api/v1/flows/run-due")
    assert resp.status_code == 200
    results = resp.json()["results"]
    assert len(results) == 1 and results[0]["flow_id"] == flow["id"]
    done = _poll(flow_client,
                 f"/api/v1/flows/runs/{results[0]['job_id']}")
    assert done["status"] == "completed"
    refreshed = flow_client.get(f"/api/v1/flows/{flow['id']}").json()
    assert refreshed["definition"]["next_run_at"] > "2020-01-01"
    assert refreshed["definition"]["last_run_at"]
