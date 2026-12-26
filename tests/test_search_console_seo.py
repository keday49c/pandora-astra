"""Search Console/SEO: sitemap, robots, GameVerse e EN indexáveis."""


def test_sitemap_inclui_gameverse_pt_en_e_principais(client):
    body = client.get("/sitemap.xml").text
    for url in (
        "https://astra.lamayoai.com/",
        "https://astra.lamayoai.com/en",
        "https://astra.lamayoai.com/planos",
        "https://astra.lamayoai.com/en/planos",
        "https://astra.lamayoai.com/gameverse",
        "https://astra.lamayoai.com/en/gameverse",
        "https://astra.lamayoai.com/baixar",
        "https://astra.lamayoai.com/en/baixar",
    ):
        assert f"<loc>{url}</loc>" in body


def test_robots_aponta_sitemap_e_bloqueia_privado_pt_en(client):
    body = client.get("/robots.txt").text
    assert "Sitemap: https://astra.lamayoai.com/sitemap.xml" in body
    for path in ("/api/", "/admin", "/en/admin", "/perfil", "/en/perfil"):
        assert f"Disallow: {path}" in body


def test_gameverse_en_canonical_hreflang_robots(client):
    resp = client.get("/en/gameverse")
    assert resp.status_code == 200
    assert '<html lang="en"' in resp.text
    assert 'rel="canonical" href="https://astra.lamayoai.com/en/gameverse"' in resp.text
    assert 'hreflang="pt-BR" href="https://astra.lamayoai.com/gameverse"' in resp.text
    assert 'hreflang="en" href="https://astra.lamayoai.com/en/gameverse"' in resp.text
    assert 'name="robots" content="index,follow' in resp.text
    assert "AI-commented live gameplay" in resp.text


def test_baixar_en_canonical_e_titulo(client):
    resp = client.get("/en/baixar")
    assert resp.status_code == 200
    assert "<title>Download for Windows — Pandora Astra</title>" in resp.text
    assert 'rel="canonical" href="https://astra.lamayoai.com/en/baixar"' in resp.text


def test_home_sem_token_nao_inventa_verificacao(client):
    assert "google-site-verification" not in client.get("/").text
