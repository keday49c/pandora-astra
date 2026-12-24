"""OpenHands (Frente C): sessões/chat próprios sobre o motor Builder.

Cobre: criar sessão → descrever → job com progresso → arquivos/árvore
→ preview/ZIP → checkpoint + edição por prompt → terminal seguro
(somente leitura) → cota do plano (mesma do Builder, com reembolso)
→ isolamento entre usuários → excluir sessão mantém o projeto →
presença na lateral/home/mobile e capability.
"""
import time

from fastapi.testclient import TestClient

from app import db
from app.main import create_app
from app.routers import openhands as openhands_router
from app.services import builder as builder_service
from tests.conftest import make_settings, register


def _poll(client, url, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = client.get(url).json()
        if data["status"] in ("completed", "failed"):
            return data
        time.sleep(0.05)
    raise AssertionError("job OpenHands não terminou")


def _new_session(client, **kwargs):
    resp = client.post("/api/v1/openhands/sessions", json=kwargs)
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_fluxo_completo_gerar_preview_zip_e_editar_com_checkpoint(owner):
    detail = _new_session(owner, title="Loja da Ana", kind="code")
    session = detail["session"]
    assert session["project_id"] is None
    assert detail["quota"]["daily_limit"] == 3000  # OWNER = Business
    assert set(detail["executable_platforms"]) == {
        "windows", "android", "macos"}
    assert detail["machine"]["cpu_logical"] >= 1
    assert "note" in detail["machine"]

    resp = owner.post(
        f"/api/v1/openhands/sessions/{session['id']}/messages",
        json={"prompt": "um sistema de agendamento para barbearia"})
    assert resp.status_code == 202, resp.text
    job = resp.json()
    assert job["session_id"] == session["id"]
    assert job["poll_url"].startswith("/api/v1/openhands/jobs/")
    done = _poll(owner, job["poll_url"])
    assert done["status"] == "completed" and done["progress"] == 100
    project_id = done["result"]["project"]["id"]
    assert done["result"]["preview_url"] == \
        f"/api/v1/projects/{project_id}/preview/"
    assert done["result"]["download_url"].endswith("/download.zip")

    detail = owner.get(
        f"/api/v1/openhands/sessions/{session['id']}").json()
    assert detail["session"]["project_id"] == project_id
    assert detail["session"]["status"] == "idle"
    roles = [m["role"] for m in detail["messages"]]
    assert roles == ["user", "assistant"]
    assert "Arquivos:" in detail["messages"][1]["content"]
    paths = [f["path"] for f in detail["files"]["files"]]
    assert "index.html" in paths and detail["files"]["tree"]
    assert detail["events"], "log de eventos da sessão"
    assert detail["quota"]["used_today"] == 1

    preview = owner.get(done["result"]["preview_url"])
    assert preview.status_code == 200
    assert "sandbox" in preview.headers["content-security-policy"]
    zip_resp = owner.get(done["result"]["download_url"])
    assert zip_resp.status_code == 200
    assert zip_resp.content[:2] == b"PK"

    # Edição por prompt: checkpoint automático ANTES + cota soma.
    resp = owner.post(
        f"/api/v1/openhands/sessions/{session['id']}/messages",
        json={"prompt": "adicione uma seção de preços"})
    assert resp.status_code == 202, resp.text
    done2 = _poll(owner, resp.json()["poll_url"])
    assert done2["status"] == "completed"
    assert done2["result"]["checkpoint"]["id"]
    detail = owner.get(
        f"/api/v1/openhands/sessions/{session['id']}").json()
    assert detail["checkpoints"], "checkpoint da edição listado"
    assert "antes da edição" in detail["checkpoints"][0]["name"]
    assert detail["quota"]["used_today"] == 2
    assert [m["role"] for m in detail["messages"]] == [
        "user", "assistant", "user", "assistant"]


def test_terminal_seguro_somente_leitura(owner):
    detail = _new_session(owner, title="Terminal", kind="site")
    sid = detail["session"]["id"]
    ok = owner.post(f"/api/v1/openhands/sessions/{sid}/terminal",
                    json={"command": "help"})
    assert ok.status_code == 200 and ok.json()["ok"] is True
    assert "ls" in ok.json()["output"]
    for command in ("rm -rf /", "python -c 'import os'", "cat /etc/passwd",
                    "curl http://exemplo.com", "powershell"):
        resp = owner.post(f"/api/v1/openhands/sessions/{sid}/terminal",
                          json={"command": command})
        assert resp.status_code == 200
        assert resp.json()["ok"] is False, command
        assert "não é executado" in resp.json()["output"]
    cota = owner.post(f"/api/v1/openhands/sessions/{sid}/terminal",
                      json={"command": "cota"}).json()
    assert cota["ok"] is True and "0 de 3000" in cota["output"]  # OWNER


def test_cota_do_plano_429_sem_criar_job(owner):
    # Usuário comum Free (OWNER tem cota Business desde 2026-12-24).
    owner.post("/api/v1/auth/logout")
    register(owner, email="comum@exemplo.com", name="Comum")
    detail = _new_session(owner, title="Cota", kind="code")
    sid = detail["session"]["id"]
    user = db.query_one("SELECT * FROM users WHERE email=?", ("comum@exemplo.com",))
    ws = db.query_one("SELECT id FROM workspaces WHERE owner_id=?", (user["id"],))["id"]
    from app.services.quotas import record_usage
    for _ in range(5):  # Free: 5/dia
        record_usage(user["id"], ws, "builder_generation", 1, {})
    resp = owner.post(f"/api/v1/openhands/sessions/{sid}/messages",
                      json={"prompt": "um site qualquer para testar"})
    assert resp.status_code == 429
    detail = owner.get(f"/api/v1/openhands/sessions/{sid}").json()
    assert detail["messages"] == [] and detail["jobs"] == []
    assert detail["quota"]["remaining_today"] == 0


def test_falha_reembolsa_cota_e_avisa_no_chat(owner, monkeypatch):
    async def boom(settings, kind, prompt, name="", current_files=None):
        raise RuntimeError("provedor explodiu (teste openhands)")

    monkeypatch.setattr(builder_service, "generate", boom)
    detail = _new_session(owner, title="Falha", kind="code")
    sid = detail["session"]["id"]
    resp = owner.post(f"/api/v1/openhands/sessions/{sid}/messages",
                      json={"prompt": "um programa que vai falhar"})
    done = _poll(owner, resp.json()["poll_url"])
    assert done["status"] == "failed"
    detail = owner.get(f"/api/v1/openhands/sessions/{sid}").json()
    assert detail["quota"]["used_today"] == 0  # reembolsado
    assert detail["session"]["status"] == "idle"
    assert "reembolsada" in detail["messages"][-1]["content"]


def test_isolamento_entre_usuarios_e_sessao_em_projeto_existente(tmp_path):
    app = create_app(make_settings(tmp_path))
    a, b = TestClient(app), TestClient(app)
    register(a, "a@exemplo.com", "A")
    register(b, "b@exemplo.com", "B")
    detail = _new_session(a, title="Privada", kind="code")
    sid = detail["session"]["id"]
    assert b.get(f"/api/v1/openhands/sessions/{sid}").status_code == 404
    assert b.post(f"/api/v1/openhands/sessions/{sid}/messages",
                  json={"prompt": "invadir a sessão alheia"}
                  ).status_code == 404
    assert b.delete(f"/api/v1/openhands/sessions/{sid}").status_code == 404
    assert b.get("/api/v1/openhands/sessions").json()["sessions"] == []

    # Continuar projeto existente: sessão nasce ligada, edição direta.
    project = a.post("/api/v1/projects",
                     json={"name": "Projeto antigo"}).json()["project"]
    a.put(f"/api/v1/projects/{project['id']}/files",
          json={"path": "index.html",
                "content": "<html><body>oi</body></html>"})
    detail = _new_session(a, project_id=project["id"])
    assert detail["session"]["project_id"] == project["id"]
    assert detail["session"]["title"] == "Projeto antigo"
    assert [f["path"] for f in detail["files"]["files"]] == ["index.html"]
    # Projeto de outro usuário não pode ser anexado.
    assert b.post("/api/v1/openhands/sessions",
                  json={"project_id": project["id"]}).status_code == 404


def test_excluir_sessao_mantem_projeto(owner):
    detail = _new_session(owner, title="Apagar sessão", kind="site")
    sid = detail["session"]["id"]
    resp = owner.post(f"/api/v1/openhands/sessions/{sid}/messages",
                      json={"prompt": "site para uma padaria"})
    done = _poll(owner, resp.json()["poll_url"])
    project_id = done["result"]["project"]["id"]
    deleted = owner.delete(f"/api/v1/openhands/sessions/{sid}")
    assert deleted.status_code == 200
    assert deleted.json()["project_kept"] is True
    assert owner.get(f"/api/v1/openhands/sessions/{sid}").status_code == 404
    assert owner.get(f"/api/v1/projects/{project_id}").status_code == 200


def test_uma_geracao_por_sessao_409(owner):
    detail = _new_session(owner, title="Ocupada", kind="code")
    sid = detail["session"]["id"]
    user = db.query_one("SELECT * FROM users")
    ws = db.query_one("SELECT id FROM workspaces")["id"]
    from app.services import jobs as jobs_service
    job_id = jobs_service.create_job(
        user["id"], ws, "openhands_generate", status="running",
        payload={"session_id": sid})
    db.execute(
        "UPDATE openhands_sessions SET status = 'running',"
        " last_job_id = ? WHERE id = ?", (job_id, sid))
    resp = owner.post(f"/api/v1/openhands/sessions/{sid}/messages",
                      json={"prompt": "outra geração ao mesmo tempo"})
    assert resp.status_code == 409


def test_resume_orfao_reembolsa_e_destrava_sessao(tmp_path):
    settings = make_settings(tmp_path)
    with TestClient(create_app(settings)) as client:
        register(client)
        detail = _new_session(client, title="Órfã", kind="code")
        sid = detail["session"]["id"]
        user = db.query_one("SELECT * FROM users")
        ws = db.query_one("SELECT id FROM workspaces")["id"]
        from app.services import jobs as jobs_service
        from app.services.quotas import record_usage, used_today_kind
        orphan = jobs_service.create_job(
            user["id"], ws, "openhands_generate", status="running",
            payload={"user_id": user["id"], "workspace_id": ws,
                     "session_id": sid, "kind": "code",
                     "prompt": "órfão", "name": "", "project_id": None})
        record_usage(user["id"], ws, "builder_generation", 1,
                     {"job_id": orphan})
        db.execute(
            "UPDATE openhands_sessions SET status = 'running',"
            " last_job_id = ? WHERE id = ?", (orphan, sid))
        outcome = openhands_router.resume_pending_jobs(settings)
        assert outcome == {"resumed": 0, "refunded": 1}
        assert used_today_kind(user["id"], "builder_generation") == 0
        detail = client.get(f"/api/v1/openhands/sessions/{sid}").json()
        assert detail["session"]["status"] == "idle"


def test_capability_e_presenca_lateral_home_mobile(owner):
    caps = owner.get("/api/v1/capabilities").json()["capabilities"]
    oh = next(c for c in caps if c["id"] == "openhands")
    assert oh["status"] == "available"
    assert oh["endpoint"] == "/api/v1/openhands/sessions"

    index = owner.get("/").text
    assert 'data-view="openhands"' in index          # lateral + mobile
    assert index.count('data-view="openhands"') >= 2
    assert "/openhands.css" in index and "/openhands.js" in index

    app_js = owner.get("/app.js").text
    assert "data-openhands" in app_js                 # card na home
    assert "renderOpenHands" in app_js                # rota da view

    oh_js = owner.get("/openhands.js")
    assert oh_js.status_code == 200
    for marker in ("renderOpenHands", "oh-composer", "oh-terminal",
                   "data-oh-build", "oh-preview", "checkpoints",
                   "/openhands/sessions"):
        assert marker in oh_js.text, marker
    oh_css = owner.get("/openhands.css")
    assert oh_css.status_code == 200 and ".oh-hero" in oh_css.text
