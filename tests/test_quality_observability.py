"""Quality Engine + Performance Lab + Observability (seções 70/72/74).

Os routers/middleware ainda são montados aqui (integração em ``main.py``
é de outra frente, no mesmo padrão de flow/media/design). Nenhum dublê:
projeto real no banco, medição real via TestClient/ASGI, métricas reais
em memória.
"""
import io
import json
import logging

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.routers import quality as quality_router
from app.services import observability
from app.services import quality as quality_service
from tests.conftest import make_settings, register

GOOD_INDEX = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Loja Exemplo</title>
<link rel="stylesheet" href="styles.css">
</head>
<body>
<h1>Loja Exemplo</h1>
<img src="logo.png" alt="Logotipo da loja">
<a href="sobre.html">Sobre</a>
<script src="app.js"></script>
</body>
</html>
"""
GOOD_CSS = """body { color: #111111; background-color: #ffffff; }
@media (max-width: 600px) { body { font-size: 14px; } }
"""


def good_files():
    return [
        {"path": "index.html", "content": GOOD_INDEX},
        {"path": "styles.css", "content": GOOD_CSS},
        {"path": "sobre.html", "content": GOOD_INDEX.replace(
            'href="sobre.html"', 'href="index.html"')},
        {"path": "app.js", "content": "console.log('oi');\n"},
        {"path": "logo.png", "content": b"\x89PNG\r\n\x1a\n" + b"\x00" * 32},
    ]


def check_by_id(report, check_id):
    return next(c for c in report["checks"] if c["id"] == check_id)


@pytest.fixture(autouse=True)
def _reset_metrics():
    observability.reset_metrics()
    yield
    observability.reset_metrics()


@pytest.fixture()
def quality_client(tmp_path):
    app = create_app(make_settings(tmp_path))
    app.include_router(quality_router.router)
    app.include_router(quality_router.observability_router)
    app.add_middleware(observability.ObservabilityMiddleware)
    with TestClient(app, headers={"X-Requested-With": "PandoraAstra"}) as client:
        register(client)
        yield client


# ---------------------------------------------------------------------------
# Quality Engine (unidade)
# ---------------------------------------------------------------------------

def test_projeto_bom_passa_com_nota_alta():
    report = quality_service.evaluate_project(good_files(), project_id=7)
    assert report["overall_status"] == "PASS"
    assert report["score"] >= 90
    assert report["grade"] == "excelente"
    assert report["project_id"] == 7
    assert sum(quality_service.CHECK_WEIGHTS.values()) == 100
    assert {c["status"] for c in report["checks"]} <= {
        "PASS", "FAIL", "WARNING", "NOT_RUN"}
    assert check_by_id(report, "internal_links")["metrics"]["broken"] == 0
    assert check_by_id(report, "accessibility_contrast")["status"] == "PASS"


def test_projeto_quebrado_falha_e_nao_ecoa_segredo():
    segredo = "sk-proj-1234567890abcdefghijklmnop"
    files = [{
        "path": "index.html",
        "content": (
            "<html><head><title>X</title></head><body>"
            "<img src='foto.png'>"
            "<a href='nao-existe.html'>quebrado</a>"
            "<script>eval(location.hash)</script>"
            f"<script>const api_key = '{segredo}';</script>"
            "</body></html>"),
    }]
    report = quality_service.evaluate_project(files)
    assert report["overall_status"] == "FAIL"
    assert report["score"] < 60
    assert check_by_id(report, "accessibility_lang")["status"] == "FAIL"
    assert check_by_id(report, "responsive_viewport")["status"] == "FAIL"
    assert check_by_id(report, "accessibility_images_alt")["status"] == "FAIL"
    assert check_by_id(report, "internal_links")["status"] == "FAIL"
    assert check_by_id(
        report, "security_dangerous_patterns")["status"] == "FAIL"
    # O segredo encontrado nunca aparece no relatório.
    assert segredo not in json.dumps(report)


def test_projeto_vazio_e_not_run_fora_do_denominador():
    report = quality_service.evaluate_project([])
    assert report["overall_status"] == "FAIL"
    assert check_by_id(report, "files_present")["status"] == "FAIL"
    assert check_by_id(report, "size_budget")["status"] == "NOT_RUN"
    assert check_by_id(report, "accessibility_contrast")["status"] == "NOT_RUN"
    # Só files_present (5) + entry_point (10) avaliados, ambos FAIL -> 0.
    assert report["scoring"]["evaluated_weight"] == 15
    assert report["score"] == 0.0


def test_contraste_bom_ruim_e_ausente():
    def status_for(css):
        files = [{"path": "index.html", "content": GOOD_INDEX},
                 {"path": "styles.css", "content": css},
                 {"path": "sobre.html", "content": GOOD_INDEX},
                 {"path": "app.js", "content": ""},
                 {"path": "logo.png", "content": b"\x89PNG\x00"}]
        report = quality_service.evaluate_project(files)
        return check_by_id(report, "accessibility_contrast")

    assert status_for("p { color: #000; background: #fff; }")["status"] == "PASS"
    ruim = status_for("p { color: #777777; background-color: #888888; }")
    assert ruim["status"] == "FAIL"
    assert ruim["metrics"]["worst_ratio"] < 3.0
    assert status_for("p { color: #111111; }")["status"] == "NOT_RUN"


def test_links_relativos_subpasta_e_externos_ignorados():
    index = GOOD_INDEX.replace(
        '<a href="sobre.html">Sobre</a>',
        '<a href="paginas/sobre.html">Sobre</a>'
        '<a href="https://exemplo.com/x">Externo</a>'
        '<a href="#topo">Âncora</a><a href="mailto:a@b.com">Mail</a>')
    sobre = GOOD_INDEX.replace('href="styles.css"', 'href="../styles.css"') \
        .replace('href="sobre.html"', 'href="../index.html"') \
        .replace('src="logo.png"', 'src="../logo.png"') \
        .replace('src="app.js"', 'src="../app.js"')
    files = [{"path": "index.html", "content": index},
             {"path": "styles.css", "content": GOOD_CSS},
             {"path": "paginas/sobre.html", "content": sobre},
             {"path": "app.js", "content": "1;"},
             {"path": "logo.png", "content": b"\x89PNG\x00"}]
    report = quality_service.evaluate_project(files)
    links = check_by_id(report, "internal_links")
    assert links["status"] == "PASS", links["details"]


def test_alt_vazio_warning_e_caminho_duplicado_fail():
    files = good_files()
    files[0] = {"path": "index.html",
                "content": GOOD_INDEX.replace('alt="Logotipo da loja"', 'alt=""')}
    report = quality_service.evaluate_project(files)
    assert check_by_id(
        report, "accessibility_images_alt")["status"] == "WARNING"

    duplicado = quality_service.evaluate_project(
        good_files() + [{"path": "index.html", "content": GOOD_INDEX}])
    assert check_by_id(duplicado, "files_present")["status"] == "FAIL"

    inseguro = quality_service.evaluate_project(
        [{"path": "../fora.html", "content": GOOD_INDEX}])
    assert check_by_id(inseguro, "files_present")["status"] == "FAIL"


def test_tamanho_com_limiares_customizados():
    limits = quality_service.QualityThresholds(
        total_warn_bytes=10, total_fail_bytes=100,
        file_warn_bytes=10, file_fail_bytes=10_000,
        html_warn_bytes=10_000)
    report = quality_service.evaluate_project(good_files(), thresholds=limits)
    assert check_by_id(report, "size_budget")["status"] == "FAIL"


def test_recurso_externo_sem_integrity_warning_http_script_fail():
    cdn = GOOD_INDEX.replace(
        '<script src="app.js"></script>',
        '<script src="https://cdn.exemplo.com/lib.js"></script>')
    files = good_files()
    files[0] = {"path": "index.html", "content": cdn}
    report = quality_service.evaluate_project(files)
    assert check_by_id(
        report, "security_external_resources")["status"] == "WARNING"

    http = GOOD_INDEX.replace(
        '<script src="app.js"></script>',
        '<script src="http://cdn.exemplo.com/lib.js"></script>')
    files[0] = {"path": "index.html", "content": http}
    report = quality_service.evaluate_project(files)
    assert check_by_id(
        report, "security_external_resources")["status"] == "FAIL"


def test_catalogo_documenta_pesos_e_regras():
    catalog = quality_service.quality_checks_catalog()
    assert catalog["weights_total"] == 100
    assert len(catalog["checks"]) == len(quality_service.CHECK_WEIGHTS)
    assert "NOT_RUN" in catalog["scoring"]


# ---------------------------------------------------------------------------
# Performance Lab (unidade)
# ---------------------------------------------------------------------------

def test_percentil_e_measure_callable():
    assert observability.percentile([1, 2, 3, 4], 50) == 2.5
    assert observability.percentile([], 95) is None
    chamadas = {"n": 0}

    def fn():
        chamadas["n"] += 1
        if chamadas["n"] % 4 == 0:
            raise RuntimeError("falha proposital")

    stats = quality_service.measure_callable(fn, iterations=8, warmup=0)
    assert stats["count"] == 6
    assert stats["errors"] == 2
    assert stats["error_rate"] == 0.25
    assert stats["p95_ms"] is not None
    assert "falha proposital" in stats["first_error"]


class _FakeResponse:
    def __init__(self, status_code=200, content=b"{}"):
        self.status_code = status_code
        self.content = content


class _FakeClient:
    def __init__(self, statuses):
        self.statuses = statuses

    def request(self, method, path, headers=None):
        return _FakeResponse(self.statuses.get(path, 200))


def test_measure_endpoints_e_comparacao_baseline(tmp_path):
    client = _FakeClient({"/api/v1/projects": 500})
    report = quality_service.measure_endpoints(
        client, iterations=4, warmup=1)
    assert set(report["endpoints"]) == {
        "health_live", "projects_list", "capabilities"}
    assert report["endpoints"]["health_live"]["count"] == 4
    assert report["endpoints"]["health_live"]["p95_ms"] is not None
    assert report["endpoints"]["projects_list"]["errors"] == 4
    assert report["endpoints"]["projects_list"]["status_counts"] == {"500": 4}

    baseline = {
        "generated_at": "2026-12-23T00:00:00+00:00",
        "endpoints": {
            "health_live": {"p50_ms": 1.0, "p95_ms": 2.0, "error_rate": 0},
            "projects_list": {"p50_ms": 5.0, "p95_ms": 10.0, "error_rate": 0},
            "capabilities": {"p50_ms": 5.0, "p95_ms": 10.0, "error_rate": 0},
            "sumiu": {"p50_ms": 1.0, "p95_ms": 1.0, "error_rate": 0},
        },
    }
    current = {
        "endpoints": {
            "health_live": {"p50_ms": 1.1, "p95_ms": 2.2, "error_rate": 0},
            "projects_list": {"p50_ms": 9.0, "p95_ms": 30.0, "error_rate": 0},
            "capabilities": {"p50_ms": 6.0, "p95_ms": 13.0, "error_rate": 0},
        },
    }
    comparison = quality_service.compare_to_baseline(current, baseline)
    assert comparison["overall_status"] == "FAIL"
    assert comparison["endpoints"]["health_live"]["status"] == "PASS"
    assert comparison["endpoints"]["projects_list"]["status"] == "FAIL"
    assert comparison["endpoints"]["capabilities"]["status"] == "WARNING"
    assert comparison["endpoints"]["sumiu"]["status"] == "NOT_RUN"

    # Baseline salvo em JSON e em Markdown (JSON embutido) relê igual.
    json_path = quality_service.save_baseline(report, tmp_path / "base.json")
    assert quality_service.load_baseline(json_path)["endpoints"].keys() == \
        report["endpoints"].keys()
    markdown = quality_service.render_baseline_markdown(report)
    md_path = tmp_path / "PERFORMANCE_BASELINE.md"
    md_path.write_text(markdown, encoding="utf-8")
    assert "| health_live | GET | `/health/live` |" in markdown
    assert quality_service.load_baseline(md_path)["iterations"] == 4


# ---------------------------------------------------------------------------
# Observability (unidade)
# ---------------------------------------------------------------------------

def test_sanitize_remove_segredo_e_pii_preserva_contadores():
    dirty = {
        "password": "segredo123",
        "api_key": "sk-proj-1234567890abcdefghijklmnop",
        "email": "pessoa@exemplo.com",
        "token_count": 42,
        "mensagem": "Bearer abcdefghijklmnopqrstuvwxyz para a@b.com "
                    "cpf 123.456.789-00",
        "aninhado": {"authorization": "Bearer xyz", "ok": True},
    }
    clean = observability.sanitize(dirty)
    dumped = json.dumps(clean)
    assert "segredo123" not in dumped
    assert "pessoa@exemplo.com" not in dumped
    assert "123.456.789-00" not in dumped
    assert "abcdefghijklmnopqrstuvwxyz" not in dumped
    assert clean["token_count"] == 42
    assert clean["aninhado"]["ok"] is True
    assert clean["password"] == observability.REDACTED


def test_log_json_estruturado_com_request_id_e_redacao():
    stream = io.StringIO()
    logger = observability.configure_logging(logging.INFO, stream=stream)
    token = observability.set_request_id("reqteste1234")
    try:
        observability.log_event(
            "evento_teste", logger=logger, usuario_id=3,
            email="pessoa@exemplo.com", password="segredo123")
    finally:
        observability.reset_request_id(token)
    payload = json.loads(stream.getvalue().strip().splitlines()[-1])
    assert payload["event"] == "evento_teste"
    assert payload["request_id"] == "reqteste1234"
    assert payload["level"] == "INFO"
    assert payload["fields"]["usuario_id"] == 3
    assert payload["fields"]["email"] == observability.REDACTED
    assert "segredo123" not in stream.getvalue()


def test_metricas_contadores_latencia_erros_e_rota_normalizada():
    registry = observability.MetricsRegistry(max_errors=3)
    registry.record_request(method="GET", path="/api/v1/projects/42?x=1",
                            status=200, duration_ms=10, request_id="abc12345")
    registry.record_request(method="GET", path="/api/v1/projects/43",
                            status=500, duration_ms=30, request_id="abc12346")
    registry.incr("quality_evaluations_total", overall_status="PASS")
    snapshot = registry.snapshot()
    counters = snapshot["counters"]
    assert counters[
        "http_requests_total{method=GET,route=/api/v1/projects/{id},"
        "status_class=2xx}"] == 1
    assert counters["quality_evaluations_total{overall_status=PASS}"] == 1
    latency = snapshot["latencies"][
        "http_request_duration_ms{method=GET,route=/api/v1/projects/{id}}"]
    assert latency["count"] == 2
    assert latency["p50_ms"] == 20.0
    assert snapshot["recent_errors"][0]["status"] == 500
    assert "42" not in json.dumps(snapshot["recent_errors"])
    registry.reset()
    assert registry.snapshot()["counters"] == {}


# ---------------------------------------------------------------------------
# Rotas (integração real com o app)
# ---------------------------------------------------------------------------

def _create_good_project(client):
    created = client.post("/api/v1/projects", json={"name": "Loja"})
    assert created.status_code == 201, created.text
    project_id = created.json()["project"]["id"]
    for path, content in (("index.html", GOOD_INDEX),
                          ("styles.css", GOOD_CSS),
                          ("sobre.html", GOOD_INDEX),
                          ("app.js", "console.log('oi');")):
        saved = client.put(f"/api/v1/projects/{project_id}/files",
                           json={"path": path, "content": content})
        assert saved.status_code == 200, saved.text
    return project_id


def test_rotas_quality_projeto_real_e_catalogo(quality_client):
    catalog = quality_client.get("/api/v1/quality/checks")
    assert catalog.status_code == 200, catalog.text
    assert catalog.json()["weights_total"] == 100

    project_id = _create_good_project(quality_client)
    resp = quality_client.post(
        f"/api/v1/quality/projects/{project_id}/evaluate", json={})
    assert resp.status_code == 200, resp.text
    report = resp.json()["report"]
    # logo.png não foi salvo: link interno quebrado deve aparecer.
    assert check_by_id(report, "internal_links")["status"] == "FAIL"
    assert report["project_id"] == project_id

    inline = quality_client.post("/api/v1/quality/evaluate", json={
        "files": [{"path": f["path"],
                   "content": f["content"] if isinstance(f["content"], str)
                   else ""} for f in good_files()]})
    assert inline.status_code == 200, inline.text
    assert inline.json()["report"]["score"] is not None

    missing = quality_client.post(
        "/api/v1/quality/projects/999999/evaluate", json={})
    assert missing.status_code == 404


def test_observability_owner_middleware_e_alias(quality_client):
    _create_good_project(quality_client)
    resp = quality_client.get("/api/v1/quality/observability")
    assert resp.status_code == 200, resp.text
    snapshot = resp.json()["observability"]
    assert any(key.startswith("http_requests_total")
               for key in snapshot["counters"])
    assert any("route=/api/v1/projects" in key
               for key in snapshot["counters"])
    assert snapshot["recent_errors"] == []

    alias = quality_client.get("/api/v1/admin/observability")
    assert alias.status_code == 200, alias.text

    reset = quality_client.post("/api/v1/quality/observability/reset")
    assert reset.status_code == 200, reset.text
    assert reset.json()["ok"] is True


def test_middleware_registra_erro_5xx_sanitizado(tmp_path):
    app = create_app(make_settings(tmp_path))
    app.include_router(quality_router.router)
    app.add_middleware(observability.ObservabilityMiddleware)

    @app.get("/api/v1/boom-teste")
    def boom():
        raise RuntimeError(
            "falhou para pessoa@exemplo.com com password=segredo123")

    with TestClient(app, raise_server_exceptions=False) as client:
        register(client)
        resp = client.get("/api/v1/boom-teste")
        assert resp.status_code == 500
        # O 500 não tratado nasce no ServerErrorMiddleware (fora deste
        # middleware, que relança a exceção); o X-Request-Id dele vem do
        # exception handler genérico da integração em main.py. Resposta
        # normal sempre carrega o header:
        ok = client.get("/health/live")
        assert ok.headers.get("x-request-id")
        snapshot = client.get(
            "/api/v1/quality/observability").json()["observability"]
    errors = snapshot["recent_errors"]
    assert errors and errors[0]["error_type"] == "RuntimeError"
    dumped = json.dumps(snapshot)
    assert "pessoa@exemplo.com" not in dumped
    assert "segredo123" not in dumped


def test_performance_run_owner_mede_e_salva_baseline(quality_client):
    _create_good_project(quality_client)
    resp = quality_client.post("/api/v1/quality/performance/run", json={
        "iterations": 3, "warmup": 1, "compare": True,
        "save_baseline": True})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    endpoints = data["report"]["endpoints"]
    assert set(endpoints) == {"health_live", "projects_list", "capabilities"}
    for entry in endpoints.values():
        assert entry["count"] == 3, entry
        assert entry["errors"] == 0, entry
        assert entry["p50_ms"] is not None
        assert entry["p95_ms"] >= entry["p50_ms"]
    assert data["saved_to"] == "data_dir/performance_baseline.json"

    baseline = quality_client.get("/api/v1/quality/performance/baseline")
    assert baseline.status_code == 200, baseline.text
    assert baseline.json()["source"] == "data_dir/performance_baseline.json"
    assert baseline.json()["baseline"]["iterations"] == 3


def test_usuario_comum_nao_acessa_owner_nem_projeto_alheio(quality_client):
    project_id = _create_good_project(quality_client)
    quality_client.post("/api/v1/auth/logout")
    register(quality_client, email="outro@exemplo.com", name="Outro")

    assert quality_client.get(
        "/api/v1/quality/observability").status_code == 403
    assert quality_client.get(
        "/api/v1/admin/observability").status_code == 403
    assert quality_client.post(
        "/api/v1/quality/performance/run",
        json={"iterations": 1, "warmup": 0}).status_code == 403
    assert quality_client.get(
        "/api/v1/quality/performance/baseline").status_code == 403
    # Projeto de outro usuário: 404 (não vaza existência).
    assert quality_client.post(
        f"/api/v1/quality/projects/{project_id}/evaluate",
        json={}).status_code == 404
    # Mas pode avaliar arquivos próprios em memória e ver o catálogo.
    assert quality_client.get("/api/v1/quality/checks").status_code == 200


def test_sem_login_retorna_401(tmp_path):
    app = create_app(make_settings(tmp_path))
    app.include_router(quality_router.router)
    with TestClient(app) as client:
        assert client.get("/api/v1/quality/checks").status_code == 401
        assert client.post("/api/v1/quality/evaluate",
                           json={"files": []}).status_code == 401
        assert client.get("/api/v1/quality/observability").status_code == 401
