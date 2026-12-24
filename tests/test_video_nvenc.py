"""Vídeo com GPU NVENC (v0.7.1): detecção, uso e fallback honesto.

Dublês ROTULADOS do ffmpeg: nenhum teste exige GPU local. O dublê
responde `ffmpeg -encoders` com uma lista controlada e "codifica"
escrevendo um MP4 mínimo (ftyp) no caminho de saída — prova quais
comandos seriam executados (encoder/preset/pix_fmt em segmentos e
montagem final), o retry CPU único e os campos de prova no resultado
do job, no ledger e nas capabilities. A codificação real na VM (A10)
é homologação do David, não deste teste.
"""
import json
import subprocess

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import create_app
from app.services import media as media_service
from tests.conftest import make_settings, register

ENCODERS_COM_NVENC = """Encoders:
 V..... = Video
 ------
 V....D libx264              libx264 H.264 / AVC (codec h264)
 V....D h264_nvenc           NVIDIA NVENC H.264 encoder (codec h264)
 A..... aac                  AAC (Advanced Audio Coding)
"""

ENCODERS_SEM_NVENC = """Encoders:
 V..... = Video
 ------
 V....D libx264              libx264 H.264 / AVC (codec h264)
 A..... aac                  AAC (Advanced Audio Coding)
"""

MP4_MINIMO = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64


class FakeFfmpeg:
    """Dublê do _run: -encoders controlado; encode grava MP4 mínimo."""

    def __init__(self, encoders_output, fail_encoders=()):
        self.encoders_output = encoders_output
        self.fail_encoders = set(fail_encoders)  # encoders que falham
        self.commands = []          # todos os comandos recebidos
        self.encode_commands = []   # só os de codificação

    def __call__(self, command, *, timeout, stdin_text=None, env=None):
        self.commands.append(list(command))
        if "-encoders" in command:
            return subprocess.CompletedProcess(
                command, 0, stdout=self.encoders_output, stderr="")
        self.encode_commands.append(list(command))
        encoder = command[command.index("-c:v") + 1]
        if encoder in self.fail_encoders:
            return subprocess.CompletedProcess(
                command, 1, stdout="",
                stderr=f"falha simulada do {encoder} (dublê)")
        from pathlib import Path
        Path(command[-1]).write_bytes(MP4_MINIMO)
        return subprocess.CompletedProcess(command, 0, stdout="",
                                           stderr="")

    @property
    def encoders_calls(self):
        return sum(1 for c in self.commands if "-encoders" in c)


@pytest.fixture(autouse=True)
def _sem_cache_entre_testes():
    media_service.reset_video_encoder_cache()
    yield
    media_service.reset_video_encoder_cache()


@pytest.fixture()
def fake_ffmpeg(monkeypatch):
    """Instala o dublê e devolve uma fábrica para configurá-lo."""
    monkeypatch.setattr(media_service, "find_ffmpeg",
                        lambda: "/fake/ffmpeg")
    monkeypatch.setattr(media_service, "find_ffprobe", lambda ffmpeg=None: None)
    monkeypatch.setattr(media_service.jobs_service, "update_job",
                        lambda *a, **k: None)

    def install(encoders_output=ENCODERS_COM_NVENC, fail_encoders=()):
        fake = FakeFfmpeg(encoders_output, fail_encoders)
        monkeypatch.setattr(media_service, "_run", fake)
        return fake

    return install


def _build(tmp_path):
    spec = {
        "format": "16:9",
        "slides": [{"seconds": 1.0}, {"seconds": 1.0}],
    }
    return media_service.build_slideshow(
        None, job_id=1, input_dir=tmp_path, spec=spec)


def _arg(command, flag):
    return command[command.index(flag) + 1]


# ---------------------------------------------------------------------------
# Detecção (ffmpeg -encoders, com cache)
# ---------------------------------------------------------------------------

def test_deteccao_nvenc_presente(fake_ffmpeg):
    fake_ffmpeg(ENCODERS_COM_NVENC)
    detected = media_service.detect_video_encoder("/fake/ffmpeg")
    assert detected["video_encoder"] == "h264_nvenc"
    assert detected["encoder_hardware"] == "gpu"
    assert detected["nvenc_available"] is True
    assert detected["encoder_fallback_reason"] is None


def test_deteccao_sem_nvenc_cai_para_cpu_com_motivo(fake_ffmpeg):
    fake_ffmpeg(ENCODERS_SEM_NVENC)
    detected = media_service.detect_video_encoder("/fake/ffmpeg")
    assert detected["video_encoder"] == "libx264"
    assert detected["encoder_hardware"] == "cpu"
    assert detected["nvenc_available"] is False
    assert "h264_nvenc" in detected["encoder_fallback_reason"]
    assert "libx264" in detected["encoder_fallback_reason"]


def test_deteccao_com_cache(fake_ffmpeg):
    fake = fake_ffmpeg(ENCODERS_COM_NVENC)
    media_service.detect_video_encoder("/fake/ffmpeg")
    media_service.detect_video_encoder("/fake/ffmpeg")
    media_service.capabilities()
    assert fake.encoders_calls == 1  # -encoders roda uma vez só


def test_deteccao_sem_ffmpeg_nao_declara_encoder(monkeypatch):
    monkeypatch.setattr(media_service, "find_ffmpeg", lambda: None)
    detected = media_service.detect_video_encoder()
    assert detected["video_encoder"] is None
    assert detected["encoder_hardware"] is None
    assert detected["nvenc_available"] is False
    assert "ffmpeg" in detected["encoder_fallback_reason"]


def test_deteccao_encoders_falhando_cai_para_cpu_com_motivo(
        fake_ffmpeg, monkeypatch):
    fake_ffmpeg()

    def broken(command, *, timeout, stdin_text=None, env=None):
        raise media_service.MediaError("binário quebrado (dublê)")

    monkeypatch.setattr(media_service, "_run", broken)
    detected = media_service.detect_video_encoder("/fake/ffmpeg")
    assert detected["video_encoder"] == "libx264"
    assert detected["encoder_hardware"] == "cpu"
    assert "binário quebrado" in detected["encoder_fallback_reason"]


# ---------------------------------------------------------------------------
# Uso nos segmentos + montagem final
# ---------------------------------------------------------------------------

def test_slideshow_usa_nvenc_nos_segmentos_e_na_montagem(
        fake_ffmpeg, tmp_path):
    fake = fake_ffmpeg(ENCODERS_COM_NVENC)
    built = _build(tmp_path)
    # 2 segmentos + 1 montagem final, todos na GPU.
    assert len(fake.encode_commands) == 3
    for command in fake.encode_commands:
        assert _arg(command, "-c:v") == "h264_nvenc"
        assert _arg(command, "-preset") == "p4"
        assert _arg(command, "-rc") == "vbr"
        assert _arg(command, "-cq") == "21"
        assert _arg(command, "-pix_fmt") == "yuv420p"
    assert built["video_encoder"] == "h264_nvenc"
    assert built["encoder_hardware"] == "gpu"
    assert built["encoder_fallback_reason"] is None


def test_slideshow_sem_nvenc_usa_libx264_com_motivo(fake_ffmpeg, tmp_path):
    fake = fake_ffmpeg(ENCODERS_SEM_NVENC)
    built = _build(tmp_path)
    assert len(fake.encode_commands) == 3
    for command in fake.encode_commands:
        assert _arg(command, "-c:v") == "libx264"
        assert _arg(command, "-preset") == "veryfast"
        assert _arg(command, "-crf") == "20"
        assert _arg(command, "-pix_fmt") == "yuv420p"
    assert built["video_encoder"] == "libx264"
    assert built["encoder_hardware"] == "cpu"
    assert "h264_nvenc" in built["encoder_fallback_reason"]


# ---------------------------------------------------------------------------
# Fallback quando o NVENC falha na execução
# ---------------------------------------------------------------------------

def test_nvenc_falha_na_execucao_remonta_em_cpu_uma_vez(
        fake_ffmpeg, tmp_path):
    fake = fake_ffmpeg(ENCODERS_COM_NVENC, fail_encoders={"h264_nvenc"})
    built = _build(tmp_path)
    encoders_usados = [_arg(c, "-c:v") for c in fake.encode_commands]
    # 1 tentativa GPU (1º segmento) + remontagem CPU completa (2+1).
    assert encoders_usados == ["h264_nvenc", "libx264", "libx264",
                               "libx264"]
    assert built["video_encoder"] == "libx264"
    assert built["encoder_hardware"] == "cpu"
    assert "h264_nvenc" in built["encoder_fallback_reason"]
    assert "falha simulada do h264_nvenc" in (
        built["encoder_fallback_reason"])


def test_cpu_falhando_nao_tem_segundo_retry(fake_ffmpeg, tmp_path):
    fake = fake_ffmpeg(ENCODERS_SEM_NVENC, fail_encoders={"libx264"})
    with pytest.raises(media_service.MediaError):
        _build(tmp_path)
    assert len(fake.encode_commands) == 1  # falhou no 1º segmento, parou


def test_nvenc_e_cpu_falhando_erro_menciona_os_dois(fake_ffmpeg, tmp_path):
    fake_ffmpeg(ENCODERS_COM_NVENC,
                fail_encoders={"h264_nvenc", "libx264"})
    with pytest.raises(media_service.MediaError) as excinfo:
        _build(tmp_path)
    assert "libx264" in str(excinfo.value)
    assert "h264_nvenc" in str(excinfo.value)


def test_falha_que_nao_e_de_encoder_nao_remonta(fake_ffmpeg, tmp_path,
                                                monkeypatch):
    """Narração sem TTS não é culpa do encoder: sem retry em CPU."""
    fake = fake_ffmpeg(ENCODERS_COM_NVENC)

    def sem_tts(text):
        raise media_service.MediaUnavailable("TTS indisponível (dublê)")

    monkeypatch.setattr(media_service, "synthesize_tts", sem_tts)
    spec = {"format": "16:9", "slides": [{"seconds": 1.0}],
            "narration_text": "narra aí"}
    with pytest.raises(media_service.MediaUnavailable):
        media_service.build_slideshow(
            None, job_id=1, input_dir=tmp_path, spec=spec)
    # Só o segmento GPU; nenhuma remontagem CPU foi tentada.
    assert [_arg(c, "-c:v") for c in fake.encode_commands] == [
        "h264_nvenc"]


# ---------------------------------------------------------------------------
# Capabilities + prova no job/ledger
# ---------------------------------------------------------------------------

def test_capabilities_declaram_encoder_detectado(fake_ffmpeg):
    fake_ffmpeg(ENCODERS_COM_NVENC)
    video = media_service.capabilities()["video"]
    assert video["video_encoder"] == "h264_nvenc"
    assert video["encoder_hardware"] == "gpu"
    assert video["nvenc_available"] is True
    assert video["encoder_fallback_reason"] is None


def test_capabilities_sem_nvenc_declaram_cpu_e_motivo(fake_ffmpeg):
    fake_ffmpeg(ENCODERS_SEM_NVENC)
    video = media_service.capabilities()["video"]
    assert video["video_encoder"] == "libx264"
    assert video["encoder_hardware"] == "cpu"
    assert video["nvenc_available"] is False
    assert "h264_nvenc" in video["encoder_fallback_reason"]


def test_job_e_ledger_provam_encoder_usado(tmp_path, monkeypatch):
    """execute_video_job grava os campos no resultado e no ledger."""
    settings = make_settings(tmp_path)
    with TestClient(create_app(settings)) as client:
        register(client)
    user = db.query_one("SELECT * FROM users ORDER BY id LIMIT 1")
    workspace = db.query_one(
        "SELECT * FROM workspaces WHERE owner_id = ?", (user["id"],))
    input_dir = tmp_path / "job-input"
    input_dir.mkdir()
    (input_dir / "spec.json").write_text(
        json.dumps({"title": "Prova NVENC", "format": "16:9",
                    "slides": [{"seconds": 1.0}]}), encoding="utf-8")
    job_id = media_service.jobs_service.create_job(
        user["id"], workspace["id"], "media_video", status="running")

    def fake_build(settings_, *, job_id, input_dir, spec):
        return {
            "mp4": MP4_MINIMO, "size_bytes": len(MP4_MINIMO),
            "duration_seconds": 1.0, "streams": None, "slides": 1,
            "format": "16:9", "width": 1280, "height": 720,
            "audio_source": "silent", "provider": "ffmpeg",
            "video_encoder": "libx264", "encoder_hardware": "cpu",
            "encoder_fallback_reason": "motivo de prova (dublê)",
        }

    monkeypatch.setattr(media_service, "build_slideshow", fake_build)
    media_service.execute_video_job(settings, job_id, {
        "user_id": user["id"], "workspace_id": workspace["id"],
        "input_dir": str(input_dir)})

    job = db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))
    assert job["status"] == "completed"
    result = json.loads(job["result"])
    assert result["video_encoder"] == "libx264"
    assert result["encoder_hardware"] == "cpu"
    assert result["encoder_fallback_reason"] == "motivo de prova (dublê)"

    ledger = db.query_all(
        "SELECT * FROM usage_ledger WHERE kind = 'media_video_done'")
    assert len(ledger) == 1
    metadata = json.loads(ledger[0]["metadata"])
    assert metadata["video_encoder"] == "libx264"
    assert metadata["encoder_hardware"] == "cpu"
    assert metadata["encoder_fallback_reason"] == "motivo de prova (dublê)"
