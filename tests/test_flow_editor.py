"""Editor visual de Flow: layout/conexões persistidos e ordem real.

O editor (frontend) salva ``id``/``x``/``y`` por nó e ``edges`` na
definição. Estes testes provam que o backend: preserva o layout,
executa na ordem das conexões (não na ordem da lista), rejeita ciclo
e conexão inválida, mantém fluxos antigos sem metadados válidos e
continua aplicando a cota ``flow_run``. Também conferem que a SPA
entrega o editor (arrastar/conectar/salvar/carregar/executar) sem
prometer nó que o backend não tem (ex.: imagem).
"""
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import create_app
from app.services.flow import FlowError, validate_definition
from tests.conftest import make_settings, register

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def editor_client(tmp_path):
    # create_app já registra o router de flows (app/main.py).
    with TestClient(create_app(make_settings(tmp_path)),
                    headers={"X-Requested-With": "PandoraAstra"}) as client:
        register(client)
        yield client


def _poll(client, url, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = client.get(url).json()
        if data["status"] in ("completed", "failed"):
            return data
        time.sleep(0.05)
    raise AssertionError("fluxo não terminou")


def _editor_definition():
    """Como o editor salva: lista fora de ordem, edges mandam."""
    return {
        "schedule": "manual",
        "edges": [{"from": "inicio", "to": "cond"},
                  {"from": "cond", "to": "fim"}],
        "nodes": [
            {"id": "fim", "type": "document", "name": "Fim",
             "title": "Saída", "template": "Final: {{steps.1}}",
             "x": 620.5, "y": 80},
            {"id": "inicio", "type": "document", "name": "Início",
             "title": "Entrada", "template": "Pedido: {{input}}",
             "x": 40, "y": 80},
            {"id": "cond", "type": "condition_contains",
             "name": "Tem relatório?", "text": "{{previous}}",
             "contains": "relatório", "on_false": "stop",
             "x": 330, "y": 80},
        ],
    }


def test_editor_salva_layout_e_ordena_pelas_conexoes(editor_client):
    resp = editor_client.post("/api/v1/flows", json={
        "name": "Fluxo do editor", "definition": _editor_definition()})
    assert resp.status_code == 201, resp.text
    flow = resp.json()
    assert [n["id"] for n in flow["definition"]["nodes"]] == [
        "inicio", "cond", "fim"]
    assert flow["definition"]["edges"] == _editor_definition()["edges"]
    pos = {n["id"]: (n["x"], n["y"])
           for n in flow["definition"]["nodes"]}
    assert pos == {"inicio": (40.0, 80.0), "cond": (330.0, 80.0),
                   "fim": (620.5, 80.0)}

    # Carregar de novo (o que o editor faz) preserva tudo.
    loaded = editor_client.get(f"/api/v1/flows/{flow['id']}").json()
    assert loaded["definition"] == flow["definition"]
    listed = editor_client.get("/api/v1/flows").json()["flows"]
    assert [f["id"] for f in listed] == [flow["id"]]


def test_editor_executa_na_ordem_das_conexoes_com_cota(editor_client):
    flow = editor_client.post("/api/v1/flows", json={
        "name": "Executa", "definition": _editor_definition()}).json()
    resp = editor_client.post(f"/api/v1/flows/{flow['id']}/run",
                              json={"input": "relatório mensal"})
    assert resp.status_code == 202, resp.text
    done = _poll(editor_client, resp.json()["poll_url"])
    assert done["status"] == "completed", done
    steps = done["result"]["steps"]
    assert [s["name"] for s in steps] == ["Início", "Tem relatório?",
                                          "Fim"]
    assert [s["status"] for s in steps] == ["completed"] * 3
    assert "Pedido: relatório mensal" in steps[2]["output"]
    runs = db.query_all(
        "SELECT * FROM usage_ledger WHERE kind = 'flow_run'")
    assert len(runs) == 1  # cota do plano continua valendo


def test_editor_atualiza_e_exclui(editor_client):
    flow = editor_client.post("/api/v1/flows", json={
        "name": "Antes", "definition": _editor_definition()}).json()
    definition = _editor_definition()
    definition["nodes"][1]["x"] = 120  # arrastou o nó "inicio"
    resp = editor_client.put(f"/api/v1/flows/{flow['id']}", json={
        "name": "Depois", "definition": definition})
    assert resp.status_code == 200, resp.text
    assert resp.json()["name"] == "Depois"
    moved = [n for n in resp.json()["definition"]["nodes"]
             if n["id"] == "inicio"][0]
    assert moved["x"] == 120.0
    assert editor_client.delete(
        f"/api/v1/flows/{flow['id']}").json()["deleted"] is True
    assert editor_client.get(
        f"/api/v1/flows/{flow['id']}").status_code == 404


def test_editor_rejeita_ciclo_e_conexoes_invalidas(editor_client):
    base = _editor_definition()
    cyclic = {**base, "edges": base["edges"] +
              [{"from": "fim", "to": "inicio"}]}
    resp = editor_client.post("/api/v1/flows", json={
        "name": "Ciclo", "definition": cyclic})
    assert resp.status_code == 422
    assert "ciclo" in resp.json()["error"]["message"]

    for edges, trecho in [
            ([{"from": "inicio", "to": "fantasma"}], "ids de nós"),
            ([{"from": "inicio", "to": "inicio"}], "nele mesmo"),
            ([{"from": "inicio", "to": "cond"},
              {"from": "inicio", "to": "cond"}], "duplicada")]:
        resp = editor_client.post("/api/v1/flows", json={
            "name": "Inválido",
            "definition": {**base, "edges": edges}})
        assert resp.status_code == 422, edges
        assert trecho in resp.json()["error"]["message"]


def test_editor_rejeita_id_e_posicao_invalidos():
    node = {"type": "wait", "seconds": 1}
    for extra in ({"id": "com espaço"}, {"id": "x" * 65},
                  {"x": -1}, {"y": 99999}, {"x": "40"}, {"x": True}):
        with pytest.raises(FlowError):
            validate_definition({"nodes": [{**node, **extra}]})
    with pytest.raises(FlowError, match="duplicado"):
        validate_definition({"nodes": [{**node, "id": "a"},
                                       {**node, "id": "a"}]})


def test_fluxo_antigo_sem_metadados_continua_valido(editor_client):
    # Formato pré-editor (sem id/x/y/edges): ganha ids, ordem da lista.
    flow = editor_client.post("/api/v1/flows", json={
        "name": "Antigo",
        "definition": {"nodes": [
            {"type": "document", "title": "Um", "template": "primeiro"},
            {"type": "wait", "seconds": 0},
        ]}}).json()
    nodes = flow["definition"]["nodes"]
    assert [n["id"] for n in nodes] == ["n1", "n2"]
    assert flow["definition"]["edges"] == []
    done = _poll(editor_client, editor_client.post(
        f"/api/v1/flows/{flow['id']}/run", json={}).json()["poll_url"])
    assert done["status"] == "completed"


def test_node_types_descreve_editor_sem_promessa_falsa(editor_client):
    data = editor_client.get("/api/v1/flows/node-types").json()
    types = {t["type"] for t in data["node_types"]}
    assert types == {"ai_prompt", "document", "automation",
                     "condition_contains", "wait"}
    assert "edges" in data["editor"]["edges"]
    assert "sequencial" in data["editor"]["execution"]
    assert data["editor"]["max_nodes"] == 50


def test_frontend_entrega_editor_visual():
    js = (ROOT / "frontend" / "app.js").read_text(encoding="utf-8")
    css = (ROOT / "frontend" / "styles.css").read_text(encoding="utf-8")
    # Canvas, paleta, inspetor e ações do editor.
    for marker in ('id="fe-canvas"', 'id="fe-palette"',
                   'id="fe-inspector"', 'id="fe-save"', 'id="fe-load"',
                   'id="fe-run"', 'id="fe-saved"', "fe-port-out",
                   "feStartConnect", "pointerdown", "pointermove",
                   "feWouldCycle", "feDeleteSelection"):
        assert marker in js, marker
    # Salvar/carregar/executar pelos endpoints reais existentes.
    for marker in ("${API}/flows/${fe.id}", "${API}/flows/${id}",
                   "${API}/flows/${saved.id}/run",
                   "${API}/flows/node-types", "${API}/automations"):
        assert marker in js, marker
    # Só nós que o backend executa; nada de nó de imagem prometido.
    for node_type in ("ai_prompt", "document", "automation",
                      "condition_contains", "wait"):
        assert node_type in js
    assert 'data-fe-add="image"' not in js
    # Tema claro/escuro pelos tokens + responsivo.
    assert ".fe-node{" in css and "var(--panel)" in css
    assert "@media(max-width:820px)" in css
    assert ".flow-editor-panel{grid-column:1/-1}" in css
