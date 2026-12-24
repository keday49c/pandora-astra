"""Mídia v0.7: TTS, transcrição e vídeo slideshow.

Real onde dá: o vídeo é montado de verdade com o ffmpeg desta máquina
(ignorado com motivo se não houver ffmpeg/fonte). Dublês ROTULADOS só
onde o provedor é externo ou ausente neste ambiente (SAPI é Windows;
whisper não está instalado aqui) — o dublê prova rota/cota/artefato,
nunca é apresentado como síntese/transcrição real.
"""
import base64
import io
import shutil
import time
import wave

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import create_app
from app.routers import media as media_router
from app.services import media as media_service
from tests.conftest import make_settings, register


@pytest.fixture()
def media_client(tmp_path):
    """App real + router de mídia (main.py é de outra frente)."""
    app = create_app(make_settings(tmp_path))
    app.include_router(media_router.router)
    with TestClient(app) as client:
        register(client)
        yield client


def _poll(client, url, timeout=120):
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = client.get(url).json()
        if data["status"] in ("completed", "failed"):
            return data
        time.sleep(0.1)
    raise AssertionError("job de mídia não terminou")


def _ledger(kind):
    return db.query_all(
        "SELECT * FROM usage_ledger WHERE kind = ? ORDER BY id", (kind,))


requires_ffmpeg = pytest.mark.skipif(
    media_service.find_ffmpeg() is None or media_service.find_font() is None,
    reason="sem ffmpeg/fonte nesta máquina: vídeo responde 503 honesto")


def _real_wav_bytes(seconds=0.25, rate=22050):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(b"\x00\x00" * int(rate * seconds))
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# Capacidades / honestidade
# ---------------------------------------------------------------------------

def test_capabilities_honesto_sem_provedor(media_client, monkeypatch):
    monkeypatch.setenv("PANDORA_TTS_PROVIDER", "none")
    monkeypatch.setenv("PANDORA_WHISPER_PATH", "/nao/existe/whisper-cli")
    monkeypatch.delenv("PANDORA_WHISPER_MODEL", raising=False)
    caps = media_client.get("/api/v1/media/capabilities").json()
    assert caps["tts"]["available"] is False
    assert "speechSynthesis" in caps["tts"]["browser_fallback"]
    assert caps["transcribe"]["available"] is False
    assert "whisper" in caps["transcribe"]["reason"]
    # Vídeo reflete o ffmpeg real desta máquina, sem inventar.
    assert caps["video"]["available"] is (shutil.which("ffmpeg") is not None)


def test_tts_503_honesto_e_reembolso(media_client, monkeypatch):
    monkeypatch.setenv("PANDORA_TTS_PROVIDER", "none")
    resp = media_client.post("/api/v1/media/tts",
                             json={"text": "Olá, eu sou a Pandora Astra."})
    assert resp.status_code == 503
    assert "speechSynthesis" in resp.json()["error"]["message"]
    assert len(_ledger("media_tts")) == 1
    assert len(_ledger("media_tts_refund")) == 1  # cota devolvida


def test_tts_sucesso_com_duble_rotulado(media_client, monkeypatch):
    """DUBLÊ: substitui o provedor (SAPI/Windows) por WAV gerado via
    stdlib; prova rota, headers, artefato, download e ledger."""
    def fake_synthesize(text, *, voice="", rate=0, lang="pt-BR"):
        return {"wav": _real_wav_bytes(), "provider": "duble-teste",
                "local": True, "voice": "voz-de-teste",
                "duration_seconds": 0.25}

    monkeypatch.setattr(media_service, "synthesize_tts", fake_synthesize)
    resp = media_client.post("/api/v1/media/tts",
                             json={"text": "Teste de voz."})
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("audio/wav")
    assert resp.headers["x-tts-provider"] == "duble-teste"
    assert resp.content[:4] == b"RIFF" and resp.content[8:12] == b"WAVE"
    artifact_id = resp.headers["x-artifact-id"]
    download = media_client.get(f"/api/v1/media/download/{artifact_id}")
    assert download.status_code == 200
    assert download.content == resp.content
    assert len(_ledger("media_tts")) == 1
    assert len(_ledger("media_tts_refund")) == 0


def test_transcribe_503_sem_whisper_e_reembolso(media_client, monkeypatch):
    monkeypatch.setenv("PANDORA_WHISPER_PATH", "/nao/existe/whisper-cli")
    monkeypatch.delenv("PANDORA_WHISPER_MODEL", raising=False)
    resp = media_client.post(
        "/api/v1/media/transcribe",
        files={"file": ("audio.wav", _real_wav_bytes(), "audio/wav")})
    assert resp.status_code == 503
    assert "whisper" in resp.json()["error"]["message"]
    assert len(_ledger("media_transcribe_refund")) == 1


def test_whisper_descoberta_toolchain_e_env_explicito(tmp_path, monkeypatch):
    """Toolchain portátil é descoberta sem env; env explícito quebrado
    continua indisponível honesto (não cai para outro binário)."""
    binary = tmp_path / "whisper-cli.exe"
    model = tmp_path / "ggml-small-q5_1.bin"
    binary.write_bytes(b"MZ")
    model.write_bytes(b"ggml")
    monkeypatch.delenv("PANDORA_WHISPER_PATH", raising=False)
    monkeypatch.delenv("PANDORA_WHISPER_MODEL", raising=False)
    monkeypatch.setattr(media_service, "_KNOWN_WHISPER_BINARIES",
                        (str(binary),))
    monkeypatch.setattr(media_service, "_KNOWN_WHISPER_MODELS",
                        (str(model),))
    assert media_service._whisper_cpp() == (str(binary), str(model))
    assert media_service.transcribe_provider()[0] == "whisper_cpp"
    monkeypatch.setenv("PANDORA_WHISPER_PATH", "/nao/existe/whisper-cli")
    assert media_service._whisper_cpp() is None


@requires_ffmpeg
def test_wav_fora_de_16k_e_convertido(tmp_path):
    """WAV 22050 Hz (ex.: TTS SAPI) não vai direto ao whisper.cpp."""
    source = tmp_path / "audio.wav"
    source.write_bytes(_real_wav_bytes(rate=22050))
    converted = media_service._to_wav_16k(source, tmp_path / "audio16k.wav")
    assert converted != source
    with wave.open(str(converted), "rb") as wav:
        assert wav.getframerate() == 16000
        assert wav.getnchannels() == 1
    source16 = tmp_path / "audio16.wav"
    source16.write_bytes(_real_wav_bytes(rate=16000))
    assert media_service._to_wav_16k(
        source16, tmp_path / "out.wav") == source16


def test_transcribe_sucesso_com_duble_rotulado(media_client, monkeypatch):
    """DUBLÊ: whisper ausente aqui; prova rota/artefato/ledger."""
    monkeypatch.setattr(
        media_service, "transcribe_audio",
        lambda data, filename, lang="pt": {
            "text": "texto transcrito pelo dublê de teste",
            "provider": "duble-teste", "local": True, "language": lang})
    resp = media_client.post(
        "/api/v1/media/transcribe",
        files={"file": ("audio.wav", _real_wav_bytes(), "audio/wav")})
    assert resp.status_code == 200
    body = resp.json()
    assert body["provider"] == "duble-teste"
    assert body["artifact_id"]
    assert len(_ledger("media_transcribe")) == 1


# ---------------------------------------------------------------------------
# Vídeo real com ffmpeg
# ---------------------------------------------------------------------------

@requires_ffmpeg
def test_video_slideshow_real_com_legendas(media_client):
    # PNG 16x16 válido gerado via stdlib (zlib+struct), sem depender
    # de base64 decorado.
    import struct
    import zlib

    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    raw = b"".join(b"\x00" + b"\x20\x60\xc0" * 16 for _ in range(16))
    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", 16, 16, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw))
           + chunk(b"IEND", b""))
    png_1x1 = base64.b64encode(png).decode()
    resp = media_client.post("/api/v1/media/video", json={
        "title": "Vídeo de prova",
        "format": "16:9",
        "slides": [
            {"caption": "Pandora Astra: 100% real, sem simulação!",
             "seconds": 1.5, "image_base64": png_1x1},
            {"caption": "Segundo slide só com texto e legenda.",
             "seconds": 1.5},
        ],
    })
    assert resp.status_code == 202, resp.text
    done = _poll(media_client, resp.json()["poll_url"])
    assert done["status"] == "completed", done
    result = done["result"]
    assert result["provider"] == "ffmpeg"
    assert result["slides"] == 2
    assert result["audio_source"] == "silent"
    assert result["size_bytes"] > 10_000
    if result["duration_seconds"] is not None:
        assert 2.5 <= result["duration_seconds"] <= 3.6
    download = media_client.get(result["download_url"])
    assert download.status_code == 200
    assert download.content[4:8] == b"ftyp"  # MP4 de verdade
    assert len(download.content) == result["size_bytes"]
    assert len(_ledger("media_video")) == 1
    assert len(_ledger("media_video_refund")) == 0


@requires_ffmpeg
def test_video_narracao_sem_tts_falha_e_reembolsa(media_client, monkeypatch):
    monkeypatch.setenv("PANDORA_TTS_PROVIDER", "none")
    resp = media_client.post("/api/v1/media/video", json={
        "title": "Sem narração possível",
        "slides": [{"caption": "Slide", "seconds": 1.0}],
        "narration_text": "Narração que não pode ser sintetizada aqui.",
    })
    assert resp.status_code == 202
    done = _poll(media_client, resp.json()["poll_url"])
    assert done["status"] == "failed"
    assert "TTS" in (done["error"] or "") or "speechSynthesis" in (
        done["error"] or "")
    # O reembolso é gravado logo após o status terminal: aguarda o ledger.
    deadline = time.time() + 10
    while time.time() < deadline and len(_ledger("media_video_refund")) != 1:
        time.sleep(0.05)
    assert len(_ledger("media_video_refund")) == 1


def test_video_503_sem_ffmpeg(media_client, monkeypatch):
    monkeypatch.setenv("PANDORA_FFMPEG_PATH", "/nao/existe/ffmpeg")
    resp = media_client.post("/api/v1/media/video", json={
        "slides": [{"caption": "Slide", "seconds": 1.0}]})
    assert resp.status_code == 503
    assert "ffmpeg" in resp.json()["error"]["message"]
    assert len(_ledger("media_video")) == 0  # nem reservou cota


def test_video_validacoes(media_client):
    resp = media_client.post("/api/v1/media/video", json={
        "format": "4:3", "slides": [{"caption": "x", "seconds": 1}]})
    assert resp.status_code in (422, 503)  # 503 se a máquina não tem ffmpeg
    if media_service.find_ffmpeg():
        resp = media_client.post("/api/v1/media/video", json={
            "slides": [{"caption": "x", "seconds": 1,
                        "image_base64": "!!!nao-e-base64!!!"}]})
        assert resp.status_code == 422


def test_media_exige_autenticacao(tmp_path):
    app = create_app(make_settings(tmp_path))
    app.include_router(media_router.router)
    with TestClient(app) as client:
        assert client.get("/api/v1/media/capabilities").status_code == 401
        assert client.post("/api/v1/media/tts",
                           json={"text": "oi"}).status_code == 401


@requires_ffmpeg
def test_video_imagem_corrompida_falha_rapido_e_reembolsa(media_client):
    # PNG com assinatura válida mas IDAT corrompido: sem o probe, o
    # ffmpeg trava em loop; com ele, falha honesta + reembolso.
    corrupt = base64.b64encode(
        b"\x89PNG\r\n\x1a\n" + b"\x00" * 64).decode()
    resp = media_client.post("/api/v1/media/video", json={
        "slides": [{"caption": "x", "seconds": 1.0,
                    "image_base64": corrupt}]})
    assert resp.status_code == 202
    done = _poll(media_client, resp.json()["poll_url"], timeout=60)
    assert done["status"] == "failed"
    assert "corrompida" in (done["error"] or "")
    assert len(_ledger("media_video_refund")) == 1
