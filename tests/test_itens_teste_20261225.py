from pathlib import Path
R=Path(__file__).resolve().parents[1]
def txt(p): return (R/p).read_text()
def test_service_requires_description_and_lock():
 s=txt('frontend/app.js'); assert 'serviceDescriptionModal("game3d")' in s; assert 'servicesInFlight' in s
def test_project_index_preview():
 s=txt('frontend/app.js'); assert 'index\\.html' in s; assert 'showPreview();' in s
def test_canvas_fit_mobile():
 s=txt('frontend/assets/canvas-editor.js'); assert 'stageWrap' in s; assert 'innerWidth-520' not in s
def test_camera_and_home_attach():
 s=txt('frontend/app.js'); assert 'capture="environment"' in s; assert 'home-attach' in s
def test_artifact_media_players():
 s=txt('frontend/app.js'); assert '<audio controls' in s; assert '<video controls' in s
def test_marketplace_refetch():
 s=txt('frontend/app.js'); assert 'extensions/marketplace/catalog' in s
def test_i18n_protects_email():
 s=txt('frontend/i18n.js'); assert '[\\w.+-]+@' in s
def test_research_env_example():
 s=txt('.env.example'); assert 'PANDORA_WEB_SEARCH_PROVIDER=' in s
def test_local_ai_validation():
 s=txt('frontend/app.js'); assert 'Ex.: Meu Ollama' in s; assert 'localhost aponta' in s
