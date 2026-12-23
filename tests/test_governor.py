from app.services.governor import adaptive_limits, measure


def test_tetos_adaptativos_sem_trava():
    cheio = adaptive_limits(18, 0.96, {"name": "A10"})
    assert cheio["pressure"] == "baixa"
    assert cheio["limits"]["chat"] == 18
    assert cheio["limits"]["render"] == 2
    apertado = adaptive_limits(18, 0.10, None)
    assert apertado["pressure"] == "alta"
    assert apertado["limits"]["chat"] >= 2  # nunca zero: sem trava global
    assert all(v >= 1 for v in apertado["limits"].values())


def test_measure_retorna_numeros_reais(tmp_path):
    m = measure(tmp_path)
    assert m["cpu_logical"] >= 1
    assert m["ram_total_bytes"] > 0
    assert m["disk"]["total_bytes"] > 0
    assert m["cache_budget_bytes"] >= 0
    assert set(m["concurrency_limits"]) == {
        "chat", "documents", "media", "render", "indexing"}


def test_admin_resources_somente_owner(client):
    from tests.conftest import register
    register(client)  # primeiro cadastro = OWNER
    resp = client.get("/api/v1/admin/resources")
    assert resp.status_code == 200, resp.text
    assert resp.json()["cpu_logical"] >= 1
    client.post("/api/v1/auth/logout")
    register(client, email="outro@exemplo.com", name="Outro")
    assert client.get("/api/v1/admin/resources").status_code == 403
