"""Observabilidade + alertas externos + governor com chamadores reais.

Cobre: slot adaptativo (fila/espera/timeout sem trava, teto por
chamador, async), chamador real em serviço pesado, registro de alerta
deduplicado, e-mail para usaesuporte@gmail.com com status honesto
(sent/failed/not_configured), sanitização de segredo, avaliação de
sinais críticos (erro repetido/job/disco/GPU/RAM), health detalhado
OWNER, métricas/erros reais no Admin e ledger sem custo inventado
(sem preço oficial do GPT-6.3).
"""
import asyncio
import threading
import time
from datetime import datetime, timedelta, timezone

from app import db
from app.services import alerts, governor, observability
from app.services import jobs as jobs_service
from app.services.email import EmailError
from app.services.quotas import record_usage, used_today_kind
from tests.conftest import make_settings, register

SECRET = "sk-proj-SEGREDOQUEVAZARIA123456"


def _sender_ok(captured):
    def send(settings, to, subject, plain, html):
        captured.append({"to": to, "subject": subject,
                         "plain": plain, "html": html})
        return "op-1"
    return send


# ---------------------------------------------------------------- governor

def test_governor_slot_fila_espera_e_timeout_sem_trava(tmp_path):
    settings = make_settings(tmp_path)
    acquired_inside = {}

    def hold():
        with governor.slot("media", settings.data_dir, timeout=5,
                           caller="teste_hold", ceiling=1) as got:
            acquired_inside["hold"] = got
            time.sleep(0.6)

    thread = threading.Thread(target=hold)
    thread.start()
    time.sleep(0.15)
    measure = governor.measure(settings.data_dir)
    assert measure["in_use_by_caller"].get("teste_hold") == 1

    # Segundo chamador com teto 1 espera na fila (visível) e o timeout
    # NÃO trava: devolve False e o trabalho pode seguir.
    started = time.monotonic()
    with governor.slot("media", settings.data_dir, timeout=0.2,
                       caller="teste_espera", ceiling=1) as got:
        assert got is False
    assert time.monotonic() - started >= 0.2
    assert governor.measure(settings.data_dir)["slot_timeouts"].get(
        "teste_espera", 0) >= 1
    thread.join()
    assert acquired_inside["hold"] is True
    # Depois que libera, o slot volta a ser concedido.
    with governor.slot("media", settings.data_dir, timeout=2,
                       caller="teste_espera", ceiling=1) as got:
        assert got is True
        assert governor.measure(settings.data_dir)[
            "in_use_by_caller"].get("teste_espera") == 1


def test_governor_slot_reentrante_mesma_thread(tmp_path):
    # Router de vídeo segura media e o serviço pede media na mesma
    # thread: com teto 1, o slot interno não pode esperar a si mesmo.
    settings = make_settings(tmp_path)
    started = time.monotonic()
    with governor.slot("media", settings.data_dir, timeout=5,
                       caller="externo", ceiling=1):
        with governor.slot("media", settings.data_dir, timeout=5,
                           caller="interno", ceiling=1) as got:
            assert got is True
    assert time.monotonic() - started < 2


def test_governor_async_slot(tmp_path):
    settings = make_settings(tmp_path)

    async def run():
        async with governor.async_slot(
                "documents", settings.data_dir, timeout=2,
                caller="teste_async", ceiling=2) as got:
            assert got is True
            assert governor.measure(settings.data_dir)[
                "in_use_by_caller"].get("teste_async") == 1
    asyncio.run(run())


def test_governor_chamador_real_musica_e_cota_intacta(owner, monkeypatch):
    from app.routers import music as music_router
    original = music_router.music_service.compose
    seen = {}

    def compose_spy(**kwargs):
        seen.update(governor.measure(
            owner.app.state.settings.data_dir)["in_use_by_caller"])
        return original(**kwargs)

    monkeypatch.setattr(music_router.music_service, "compose", compose_spy)
    resp = owner.post("/api/v1/music/generate",
                      json={"style": "pop", "bars": 4})
    assert resp.status_code == 201, resp.text
    assert seen.get("music_generate", 0) >= 1  # slot real durante a síntese
    user = db.query_one("SELECT * FROM users ORDER BY id LIMIT 1")
    assert used_today_kind(user["id"], "music_generate") == 1  # cota normal


# ------------------------------------------------------------------ alertas

def test_alerta_dedup_email_sent_e_sem_segredo(owner, tmp_path):
    settings = make_settings(tmp_path)
    captured = []
    now = datetime.now(timezone.utc)
    first = alerts.record_alert(
        "job_failed", "Job falhando: builder",
        f"falhou com token {SECRET} e contato alguem@exemplo.com",
        severity="alta", context={"job_kind": "builder",
                                  "api_key": SECRET},
        dedup_key="job_failed:builder:teste", now=now)
    assert first["email_status"] == "pending"
    assert SECRET not in first["message"]
    assert first["context"]["api_key"] == observability.REDACTED

    dispatch = alerts.dispatch_pending(
        settings, sender=_sender_ok(captured), now=now)
    assert dispatch["sent"] == 1
    assert captured[0]["to"] == "usaesuporte@gmail.com"
    assert SECRET not in captured[0]["plain"]
    assert SECRET not in captured[0]["html"]
    assert "alguem@exemplo.com" not in captured[0]["plain"]

    # Recorrência dentro do cooldown: agrega, não reenvia.
    again = alerts.record_alert(
        "job_failed", "Job falhando: builder", "falhou de novo",
        severity="alta", dedup_key="job_failed:builder:teste",
        now=now + timedelta(minutes=10))
    assert again["occurrences"] == 2
    assert again["deduplicated"] is True
    assert again["email_status"] == "sent"
    dispatch = alerts.dispatch_pending(
        settings, sender=_sender_ok(captured),
        now=now + timedelta(minutes=10))
    assert dispatch["sent"] == 0 and len(captured) == 1

    # Depois do cooldown, recorrência renotifica.
    later = now + timedelta(hours=2)
    alerts.record_alert(
        "job_failed", "Job falhando: builder", "falhou outra vez",
        severity="alta", dedup_key="job_failed:builder:teste", now=later)
    dispatch = alerts.dispatch_pending(
        settings, sender=_sender_ok(captured), now=later)
    assert dispatch["sent"] == 1 and len(captured) == 2
    summary = alerts.summary()
    assert summary["active"] == 1
    assert summary["by_email_status"]["sent"] == 1


def test_alerta_email_not_configured_e_failed_com_retry(owner, tmp_path):
    settings = make_settings(tmp_path)  # sem endpoint/remetente Azure
    now = datetime.now(timezone.utc)
    alerts.record_alert("disk_low", "Disco baixo", "pouco espaço",
                        severity="critica", dedup_key="disk_low_teste",
                        now=now)
    dispatch = alerts.dispatch_pending(settings, now=now)  # rota real
    assert dispatch["not_configured"] == 1
    assert dispatch["email_configured"] is False
    row = alerts.list_alerts()[0]
    assert row["email_status"] == "not_configured"
    assert row["email_attempts"] == 1
    # Retry imediato é pulado pelo cooldown (sem flood de tentativas).
    dispatch = alerts.dispatch_pending(settings, now=now)
    assert dispatch["skipped_cooldown"] == 1

    def failing_sender(*args):
        raise EmailError("provedor fora")

    later = now + timedelta(hours=2)
    dispatch = alerts.dispatch_pending(
        settings, sender=failing_sender, now=later)
    assert dispatch["failed"] == 1
    assert alerts.list_alerts()[0]["email_status"] == "failed"

    captured = []
    dispatch = alerts.dispatch_pending(
        settings, sender=_sender_ok(captured),
        now=later + timedelta(hours=2))
    assert dispatch["sent"] == 1
    assert alerts.list_alerts()[0]["email_status"] == "sent"


def test_job_falhando_registra_alerta_uma_vez(owner):
    user = db.query_one("SELECT * FROM users ORDER BY id LIMIT 1")
    workspace_id = db.query_one(
        "SELECT id FROM workspaces ORDER BY id LIMIT 1")["id"]
    job_id = jobs_service.create_job(
        user["id"], workspace_id, "builder_generation", status="running")
    assert jobs_service.finish_job(
        job_id, "failed", "erro", error=f"boom {SECRET}") is True
    # Segundo encerramento não duplica (job já terminal).
    assert jobs_service.finish_job(job_id, "failed", "erro") is False
    registered = [a for a in alerts.list_alerts()
                  if a["kind"] == "job_failed"]
    assert len(registered) == 1
    assert registered[0]["occurrences"] == 1
    assert registered[0]["email_status"] == "pending"
    assert SECRET not in registered[0]["message"]
    assert registered[0]["context"]["job_id"] == job_id


def test_avaliacao_sinais_criticos(owner, tmp_path):
    settings = make_settings(tmp_path)
    user = db.query_one("SELECT * FROM users ORDER BY id LIMIT 1")
    workspace_id = db.query_one(
        "SELECT id FROM workspaces ORDER BY id LIMIT 1")["id"]
    for _ in range(3):
        job_id = jobs_service.create_job(
            user["id"], workspace_id, "media_video", status="running")
        jobs_service.finish_job(job_id, "failed", "ffmpeg caiu",
                                error="ffmpeg caiu")
    snapshot = {
        "counters": {
            "http_requests_total{method=GET,route=/x,status_class=2xx}": 80,
            "http_requests_total{method=GET,route=/x,status_class=5xx}": 20,
        },
        "latencies": {},
        "recent_errors": [
            {"error_type": "ProviderError", "route": "/api/v1/chat",
             "status": 500, "message": "x"} for _ in range(3)],
    }
    resources = {
        "disk": {"total_bytes": 100 * 1024**3,
                 "free_bytes": 2 * 1024**3, "used_bytes": 98 * 1024**3},
        "gpu": {"name": "A10", "vram_total_mb": 24576,
                "vram_used_mb": 24000, "util_percent": 99},
        "ram_free_ratio": 0.05, "ram_free_bytes": 1,
        "ram_total_bytes": 20, "pressure": "alta",
    }
    captured = []
    result = alerts.evaluate_and_notify(
        settings, resources=resources, snapshot=snapshot,
        sender=_sender_ok(captured))
    kinds = {a["kind"] for a in result["recorded"]}
    assert {"error_rate_5xx", "repeated_error", "job_failures_repeated",
            "disk_low", "gpu_vram_high", "memory_pressure"} <= kinds
    assert result["failed_jobs_last_hour"] >= 3
    assert result["dispatch"]["sent"] >= 5  # alta/crítica notificam
    assert all(c["to"] == "usaesuporte@gmail.com" for c in captured)
    assert result["healthy"] is False


# ------------------------------------------------------- Admin/observabilidade

def test_admin_health_alertas_e_metricas_reais(owner, client):
    observability.reset_metrics()
    owner.get("/api/v1/plans")
    owner.get("/api/v1/usage")

    health = owner.get("/api/v1/admin/health/detailed")
    assert health.status_code == 200, health.text
    body = health.json()
    assert body["checks"]["database"] is True
    assert body["email"]["alert_recipient"] == "usaesuporte@gmail.com"
    assert body["email"]["status"] in ("configured", "not_configured")
    assert body["observability"]["requests_total"] >= 2
    assert "in_use_by_caller" in body["resources"]
    assert "waiting_by_caller" in body["resources"]
    assert body["cost"]["status"] == "not_estimated_no_official_price"
    assert body["cost"]["amount"] is None

    overview = owner.get("/api/v1/admin/overview").json()
    assert overview["observability"]["requests_total"] >= 2
    assert "recent_errors" in overview["observability"]
    assert overview["alerts"]["recipient"] == "usaesuporte@gmail.com"

    system = owner.get("/api/v1/admin/system").json()
    assert system["health_detailed"]["checks"]["database"] is True
    assert system["observability"]["counters"]

    check = owner.post("/api/v1/admin/alerts/check")
    assert check.status_code == 200, check.text
    assert check.json()["recipient"] == "usaesuporte@gmail.com"
    assert "dispatch" in check.json()

    listed = owner.get("/api/v1/admin/alerts").json()
    assert "summary" in listed and "alerts" in listed
    if listed["alerts"]:
        alert_id = listed["alerts"][0]["id"]
        resolved = owner.post(f"/api/v1/admin/alerts/{alert_id}/resolve")
        assert resolved.status_code == 200
        assert resolved.json()["alert"]["status"] == "resolved"
    assert owner.post("/api/v1/admin/alerts/999999/resolve").status_code == 404

    # Não-OWNER não vê health detalhado nem alertas.
    register(client, email="outro@exemplo.com", name="Outro")
    assert client.get("/api/v1/admin/health/detailed").status_code == 403
    assert client.get("/api/v1/admin/alerts").status_code == 403
    assert client.post("/api/v1/admin/alerts/check").status_code == 403
    assert client.get("/api/v1/admin/overview").status_code == 403


def test_ledger_custo_nao_estimado_sem_preco_oficial(owner):
    user = db.query_one("SELECT * FROM users ORDER BY id LIMIT 1")
    workspace_id = db.query_one(
        "SELECT id FROM workspaces ORDER BY id LIMIT 1")["id"]
    record_usage(user["id"], workspace_id, "ai_usage", 150, {
        "usage": {"input_tokens": 100, "output_tokens": 50,
                  "total_tokens": 150}})

    usage = owner.get("/api/v1/admin/usage").json()
    assert usage["tokens"]["total_tokens"] == 150  # token real
    assert usage["cost"]["amount"] is None
    assert usage["cost"]["currency"] is None
    assert usage["cost"]["is_estimate"] is False
    assert usage["cost"]["official_price_published"] is False
    assert "não estimado" in usage["tokens"]["cost_note"]
    assert "estimativa" in usage["tokens"]["cost_note"]

    mine = owner.get("/api/v1/usage").json()
    assert mine["tokens"]["total_tokens"] == 150
    assert mine["tokens"]["cost"]["status"] == \
        "not_estimated_no_official_price"
    assert mine["tokens"]["cost"]["amount"] is None
