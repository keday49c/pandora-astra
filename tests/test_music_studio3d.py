"""Música procedural + Estúdio 3D + colaboração base.

Os routers novos são incluídos manualmente no app de teste porque a
integração em app/main.py é de outra frente (ver docstrings dos routers).
"""
import base64
import io
import json
import wave
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import create_app
from app.routers import music as music_router
from app.routers import studio3d as studio_router
from app.services import music as music_service
from app.services import studio3d as studio_service
from tests.conftest import make_settings, register


@pytest.fixture()
def app(tmp_path):
    application = create_app(make_settings(tmp_path))
    application.include_router(music_router.router)
    application.include_router(studio_router.router)
    return application


@pytest.fixture()
def owner(app):
    with TestClient(app) as client:
        register(client, email="dono@exemplo.com", name="Dono")
        yield client


def make_user(app, email, name):
    client = TestClient(app)
    register(client, email=email, name=name)
    return client


# ---------------------------------------------------------------------------
# Música procedural (serviço)
# ---------------------------------------------------------------------------

def test_compose_wav_valido_deterministico_e_rotulado():
    result = music_service.compose(style="pop", bpm=120, scale="maior",
                                   root="C", bars=4, seed=42)
    assert result["label"].startswith("Composição procedural")
    assert "não é IA generativa" in result["label"]
    with wave.open(io.BytesIO(result["wav"]), "rb") as wav_file:
        assert wav_file.getnchannels() == 2
        assert wav_file.getsampwidth() == 2
        assert wav_file.getframerate() == music_service.SAMPLE_RATE
        duration = wav_file.getnframes() / wav_file.getframerate()
        frames = wav_file.readframes(wav_file.getnframes())
    assert 7.9 < duration < 8.4  # 4 compassos a 120 BPM = 8s + cauda
    assert any(frames)  # não é silêncio
    assert len(result["chords"]) == 4
    assert result["melody_note_count"] > 0
    again = music_service.compose(style="pop", bpm=120, scale="maior",
                                  root="C", bars=4, seed=42)
    assert again["wav"] == result["wav"]  # mesma semente, mesma música
    other = music_service.compose(style="pop", bpm=120, scale="maior",
                                  root="C", bars=4, seed=43)
    assert other["wav"] != result["wav"]


@pytest.mark.parametrize("style", list(music_service.STYLES))
def test_todos_os_estilos_geram_wav(style):
    result = music_service.compose(style=style, bars=2, seed=7)
    assert result["wav"][:4] == b"RIFF"
    assert result["duration_seconds"] > 0


def test_compose_rejeita_parametros_invalidos():
    with pytest.raises(ValueError):
        music_service.compose(style="inexistente")
    with pytest.raises(ValueError):
        music_service.compose(scale="inexistente")
    with pytest.raises(ValueError):
        music_service.compose(bpm=500)
    with pytest.raises(ValueError):  # 32 compassos a 40 BPM passa de 90s
        music_service.compose(bpm=40, bars=32)


# ---------------------------------------------------------------------------
# Música (API, cota/ledger, isolamento)
# ---------------------------------------------------------------------------

def test_api_musica_gera_lista_baixa_e_isola(app, owner):
    resp = owner.post("/api/v1/music/generate", json={
        "title": "Tema teste", "style": "lofi", "bpm": 80,
        "scale": "pentatonica_menor", "root": "A", "bars": 2, "seed": 11})
    assert resp.status_code == 201, resp.text
    track = resp.json()["track"]
    assert track["title"] == "Tema teste"
    assert "procedural" in resp.json()["label"]
    download = owner.get(track["download_url"])
    assert download.status_code == 200
    assert download.headers["content-type"].startswith("audio/wav")
    assert download.content[:4] == b"RIFF"
    listed = owner.get("/api/v1/music/tracks").json()
    assert [t["id"] for t in listed["tracks"]] == [track["id"]]
    ledger = db.query_one(
        "SELECT COUNT(*) AS c FROM usage_ledger WHERE kind = 'music_generate'")
    assert ledger["c"] == 1
    # Outro usuário sem convite não vê nem baixa (404, sem vazar).
    stranger = make_user(app, "estranho@exemplo.com", "Estranho")
    assert stranger.get(f"/api/v1/music/tracks/{track['id']}").status_code == 404
    assert stranger.get(track["download_url"]).status_code == 404
    assert stranger.get("/api/v1/music/tracks").json()["tracks"] == []


def test_api_musica_cota_diaria_do_plano_free(app, owner):
    # Usuário comum Free = 5/dia por kind (OWNER tem Business); 6ª é 429.
    owner = make_user(app, "comum@exemplo.com", "Comum")
    for seed in range(5):
        resp = owner.post("/api/v1/music/generate",
                          json={"bars": 2, "bpm": 180, "seed": seed})
        assert resp.status_code == 201, resp.text
    resp = owner.post("/api/v1/music/generate",
                      json={"bars": 2, "bpm": 180, "seed": 99})
    assert resp.status_code == 429
    assert "Cota diária" in resp.json()["error"]["message"]


# ---------------------------------------------------------------------------
# Estúdio 3D (serviço: validação + exportação)
# ---------------------------------------------------------------------------

def test_export_obj_valido():
    obj = studio_service.export_obj(studio_service.default_scene())
    vertices = [l for l in obj.splitlines() if l.startswith("v ")]
    normals = [l for l in obj.splitlines() if l.startswith("vn ")]
    faces = [l for l in obj.splitlines() if l.startswith("f ")]
    assert len(vertices) == len(normals) > 0
    assert faces
    for face in faces:  # índices dentro do intervalo de vértices
        for token in face.split()[1:]:
            index = int(token.split("//")[0])
            assert 1 <= index <= len(vertices)
    assert "# material color=#8366ff" in obj


def test_export_gltf_valido():
    gltf = studio_service.export_gltf(studio_service.default_scene())
    assert gltf["asset"]["version"] == "2.0"
    assert len(gltf["meshes"]) == 3
    assert len(gltf["materials"]) == 3
    uri = gltf["buffers"][0]["uri"]
    assert uri.startswith("data:application/octet-stream;base64,")
    buffer = base64.b64decode(uri.split(",", 1)[1])
    assert len(buffer) == gltf["buffers"][0]["byteLength"]
    for view in gltf["bufferViews"]:
        assert view["byteOffset"] + view["byteLength"] <= len(buffer)
    for accessor in gltf["accessors"]:
        assert accessor["count"] > 0
    position = gltf["accessors"][0]
    assert position["type"] == "VEC3" and "min" in position
    # Luz direcional vira KHR_lights_punctual; ambiente não entra no glTF.
    lights = gltf["extensions"]["KHR_lights_punctual"]["lights"]
    assert [light["type"] for light in lights] == ["directional"]
    json.dumps(gltf)  # serializável


def test_normalize_scene_rejeita_e_limita():
    with pytest.raises(ValueError):
        studio_service.normalize_scene({"objects": [{"type": "nave"}]})
    with pytest.raises(ValueError):
        studio_service.normalize_scene(
            {"objects": [{"type": "box"}] * (studio_service.MAX_OBJECTS + 1)})
    scene = studio_service.normalize_scene({"objects": [{
        "type": "box", "position": [9999, "x", None],
        "material": {"color": "vermelho", "opacity": 5}}]})
    obj = scene["objects"][0]
    assert obj["position"][0] == 100  # clamp
    assert obj["material"]["color"] == "#8366ff"  # cor inválida -> padrão
    assert obj["material"]["opacity"] == 1


# ---------------------------------------------------------------------------
# Estúdio 3D (API) + colaboração (fluxo completo)
# ---------------------------------------------------------------------------

def _create_scene(client, name="Cena do dono"):
    scene = studio_service.default_scene()
    scene["name"] = name
    resp = client.post("/api/v1/studio3d/scenes", json={"scene": scene})
    assert resp.status_code == 201, resp.text
    return resp.json()["scene"]


def test_api_cena_crud_export_e_isolamento(app, owner):
    created = _create_scene(owner)
    scene_id = created["id"]
    assert owner.get(f"/api/v1/studio3d/scenes/{scene_id}").status_code == 200
    gltf = owner.get(f"/api/v1/studio3d/scenes/{scene_id}/export?format=gltf")
    assert gltf.status_code == 200
    assert json.loads(gltf.text)["asset"]["version"] == "2.0"
    obj = owner.get(f"/api/v1/studio3d/scenes/{scene_id}/export?format=obj")
    assert obj.status_code == 200 and "\nf " in obj.text
    bad = owner.get(f"/api/v1/studio3d/scenes/{scene_id}/export?format=stl")
    assert bad.status_code == 422
    ledger = db.query_one(
        "SELECT COUNT(*) AS c FROM usage_ledger"
        " WHERE kind = 'studio3d_export'")
    assert ledger["c"] == 2
    stranger = make_user(app, "fora@exemplo.com", "Fora")
    assert stranger.get(f"/api/v1/studio3d/scenes/{scene_id}").status_code == 404
    assert stranger.get(
        f"/api/v1/studio3d/scenes/{scene_id}/export").status_code == 404
    assert owner.delete(f"/api/v1/studio3d/scenes/{scene_id}").status_code == 200
    assert owner.get(f"/api/v1/studio3d/scenes/{scene_id}").status_code == 404


def test_colaboracao_fluxo_convite_viewer_editor_revogar(app, owner):
    scene = _create_scene(owner)
    track = owner.post("/api/v1/music/generate",
                       json={"bars": 2, "bpm": 160, "seed": 5}).json()["track"]

    # Convite viewer (e-mail não configurado em teste: honesto, com link).
    resp = owner.post("/api/v1/collaboration/invites", json={
        "email": "viewer@exemplo.com", "role": "viewer"})
    assert resp.status_code == 201, resp.text
    invite = resp.json()["invite"]
    assert invite["status"] == "pending"
    assert invite["email_status"] == "not_configured"
    assert invite["token"] and invite["invite_link"].endswith(invite["token"])
    # Duplicado pendente e auto-convite são recusados.
    assert owner.post("/api/v1/collaboration/invites", json={
        "email": "viewer@exemplo.com"}).status_code == 409
    assert owner.post("/api/v1/collaboration/invites", json={
        "email": "dono@exemplo.com"}).status_code == 409

    viewer = make_user(app, "viewer@exemplo.com", "Viewer")
    # Antes de aceitar: sem acesso; convite aparece em "mine".
    assert viewer.get(f"/api/v1/studio3d/scenes/{scene['id']}").status_code == 404
    mine = viewer.get("/api/v1/collaboration/invites/mine").json()["invites"]
    assert [i["id"] for i in mine] == [invite["id"]]
    # Outra conta não aceita convite de terceiro, nem com o token.
    intruder = make_user(app, "intruso@exemplo.com", "Intruso")
    assert intruder.post("/api/v1/collaboration/invites/accept-by-token",
                         json={"token": invite["token"]}).status_code == 403

    accepted = viewer.post(
        f"/api/v1/collaboration/invites/{invite['id']}/accept", json={})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["role"] == "viewer"
    # Viewer lê cena/faixa compartilhadas e baixa, mas não edita nem exclui.
    got = viewer.get(f"/api/v1/studio3d/scenes/{scene['id']}").json()["scene"]
    assert got["access_role"] == "viewer"
    assert viewer.get(track["download_url"]).status_code == 200
    shared = viewer.get("/api/v1/studio3d/scenes").json()["shared_scenes"]
    assert [s["id"] for s in shared] == [scene["id"]]
    edited = studio_service.default_scene()
    assert viewer.put(f"/api/v1/studio3d/scenes/{scene['id']}",
                      json={"scene": edited}).status_code == 403
    assert viewer.delete(f"/api/v1/studio3d/scenes/{scene['id']}").status_code == 403
    assert viewer.patch(f"/api/v1/music/tracks/{track['id']}",
                        json={"title": "Novo"}).status_code == 403
    # Viewer não gerencia colaboradores.
    assert viewer.post("/api/v1/collaboration/invites", json={
        "email": "x@exemplo.com", "workspace_id": scene["workspace_id"]}
    ).status_code == 404

    # Editor aceita pelo token e consegue editar (mas não excluir).
    invite2 = owner.post("/api/v1/collaboration/invites", json={
        "email": "editor@exemplo.com", "role": "editor"}).json()["invite"]
    editor = make_user(app, "editor@exemplo.com", "Editor")
    assert editor.post("/api/v1/collaboration/invites/accept-by-token",
                       json={"token": invite2["token"]}).status_code == 200
    edited["name"] = "Cena editada pelo editor"
    resp = editor.put(f"/api/v1/studio3d/scenes/{scene['id']}",
                      json={"scene": edited})
    assert resp.status_code == 200, resp.text
    assert resp.json()["scene"]["name"] == "Cena editada pelo editor"
    assert editor.patch(f"/api/v1/music/tracks/{track['id']}",
                        json={"title": "Renomeada"}).status_code == 200
    assert editor.delete(f"/api/v1/music/tracks/{track['id']}").status_code == 403

    # Membros listados; revogar o viewer corta o acesso na hora.
    members = owner.get("/api/v1/collaboration/members").json()
    assert members["owner"]["email"] == "dono@exemplo.com"
    by_email = {m["email"]: m for m in members["members"]}
    assert set(by_email) == {"viewer@exemplo.com", "editor@exemplo.com"}
    assert owner.delete(
        f"/api/v1/collaboration/members/{by_email['viewer@exemplo.com']['id']}"
    ).status_code == 200
    assert viewer.get(f"/api/v1/studio3d/scenes/{scene['id']}").status_code == 404
    assert viewer.get("/api/v1/collaboration/shared").json()["shared"] == []


def test_colaboracao_recusar_revogar_expirar_e_projeto(app, owner):
    # Recusar.
    invite = owner.post("/api/v1/collaboration/invites", json={
        "email": "recusa@exemplo.com"}).json()["invite"]
    guest = make_user(app, "recusa@exemplo.com", "Recusa")
    assert guest.post(
        f"/api/v1/collaboration/invites/{invite['id']}/decline",
        json={}).json()["status"] == "declined"
    assert guest.get("/api/v1/collaboration/invites/mine").json()["invites"] == []

    # Revogar convite pendente pelo dono.
    invite = owner.post("/api/v1/collaboration/invites", json={
        "email": "revogado@exemplo.com"}).json()["invite"]
    assert owner.delete(
        f"/api/v1/collaboration/invites/{invite['id']}").status_code == 200
    guest2 = make_user(app, "revogado@exemplo.com", "Revogado")
    assert guest2.post(
        f"/api/v1/collaboration/invites/{invite['id']}/accept",
        json={}).status_code == 409

    # Expirado não aceita (410).
    invite = owner.post("/api/v1/collaboration/invites", json={
        "email": "expirado@exemplo.com"}).json()["invite"]
    db.execute("UPDATE collab_invites SET expires_at = '2000-01-01T00:00:00+00:00'"
               " WHERE id = ?", (invite["id"],))
    guest3 = make_user(app, "expirado@exemplo.com", "Expirado")
    assert guest3.post(
        f"/api/v1/collaboration/invites/{invite['id']}/accept",
        json={}).status_code == 410

    # Convite de projeto: acesso só ao que está ligado ao projeto.
    project = owner.post("/api/v1/projects",
                         json={"name": "Projeto compartilhado"}
                         ).json()["project"]
    scene = studio_service.default_scene()
    linked = owner.post("/api/v1/studio3d/scenes", json={
        "scene": scene, "project_id": project["id"]}).json()["scene"]
    unlinked = _create_scene(owner, name="Cena fora do projeto")
    invite = owner.post("/api/v1/collaboration/invites", json={
        "email": "projeto@exemplo.com", "role": "editor",
        "project_id": project["id"]}).json()["invite"]
    assert invite["project_id"] == project["id"]
    member = make_user(app, "projeto@exemplo.com", "Membro Projeto")
    assert member.post(
        f"/api/v1/collaboration/invites/{invite['id']}/accept",
        json={}).status_code == 200
    assert member.get(
        f"/api/v1/studio3d/scenes/{linked['id']}").status_code == 200
    assert member.get(
        f"/api/v1/studio3d/scenes/{unlinked['id']}").status_code == 404


def test_pagina_estudio_3d_standalone():
    page = (Path(__file__).resolve().parent.parent
            / "frontend" / "assets" / "estudio-3d.html").read_text(
                encoding="utf-8")
    assert "three@0.160.0" in page and "OrbitControls" in page
    assert "/api/v1/studio3d/scenes" in page
    assert "/api/v1/studio3d/export" in page
    assert "/api/v1/collaboration/invites" in page
    for label in ("Cubo", "Esfera", "Cilindro", "Cone", "Toro", "Plano",
                  "Salvar na minha conta", "Exportar GLTF", "Exportar OBJ"):
        assert label in page
