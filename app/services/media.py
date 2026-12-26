"""Mídia real (v0.7): voz (TTS), transcrição e vídeo slideshow.

Honestidade operacional — nada aqui simula resultado:

* TTS local de verdade, nesta ordem no modo ``auto`` (neural primeiro;
  a voz SAPI foi considerada básica/péssima pelo David em 2026-12-24):
  1. Kokoro-82M neural local via ``kokoro-onnx`` (vozes pt-BR
     ``pf_dora``/``pm_alex``/``pm_santa``; modelo Apache-2.0, pacote
     MIT). Arquivos descobertos em
     ``F:\\PandoraAstra\\toolchain\\tts\\kokoro`` (instalação:
     ``infrastructure/windows/Install-TtsNeural.ps1``).
  2. Piper neural local (voz pt-BR ``pt_BR-faber-medium``, reserva
     ``pt_BR-jeff-medium``; binário rhasspy/piper MIT, vozes do
     repositório rhasspy/piper-voices). Descoberto em
     ``F:\\PandoraAstra\\toolchain\\tts\\piper``.
  3. SAPI do Windows (System.Speech) — somente FALLBACK rotulado de
     qualidade básica quando nenhum neural está instalado ou quando o
     neural falha na execução (o motivo vai em ``fallback_reason``).
  ``edge-tts`` NÃO entra no ``auto``: ele envia o texto ao serviço online
  da Microsoft. Só é usado se ``PANDORA_TTS_PROVIDER=edge_tts`` for
  definido explicitamente; a resposta rotula ``local=false``.
  Sem provedor: ``MediaUnavailable`` (503) com o motivo e a instrução de
  fallback do frontend (speechSynthesis do navegador, rotulado).
  Capabilities e resultado da síntese declaram provedor, voz e
  qualidade reais (``neural-alta``/``neural``/``basica-fallback``).
* Transcrição: whisper.cpp (``whisper-cli`` + modelo) ou CLI
  ``openai-whisper`` se existirem na máquina. Na VM o whisper.cpp
  portátil vive em ``F:\\PandoraAstra\\toolchain\\whisper`` (binário +
  modelo ggml, descoberto automaticamente; env tem prioridade).
  Sem nenhum dos dois → 503 honesto, nenhum texto inventado.
* Vídeo: montagem real com ffmpeg (slideshow de imagens/texto com
  legendas queimadas, áudio opcional de artefato ou narração TTS),
  job assíncrono com marcos reais, cota reservada e reembolso em falha.
  Encoder: ``h264_nvenc`` (GPU NVIDIA) quando o ffmpeg o lista em
  ``-encoders`` (detecção com cache por binário); sem NVENC, ou se ele
  falhar na execução, remonta uma vez com ``libx264`` (CPU) e registra
  o motivo — resultado do job, ledger e capabilities declaram o encoder
  realmente usado (``video_encoder``/``encoder_hardware``/
  ``encoder_fallback_reason``), nunca presumem GPU.
  Na VM o ffmpeg existe fora do PATH
  (``F:\\Operacao_24x7\\tools\\ffmpeg\\bin\\ffmpeg.exe``); a descoberta
  aceita ``PANDORA_FFMPEG_PATH`` e esse caminho conhecido como fallback.

Configuração só por ambiente (não edita ``app/config.py``):
  PANDORA_TTS_PROVIDER=auto|kokoro|piper|sapi|edge_tts|none
  PANDORA_TTS_TOOLCHAIN_DIR (raiz da toolchain; padrão
  F:\\PandoraAstra\\toolchain\\tts), PANDORA_KOKORO_MODEL,
  PANDORA_KOKORO_VOICES, PANDORA_KOKORO_VOICE, PANDORA_SAPI_VOICE,
  PANDORA_PIPER_PATH, PANDORA_PIPER_MODEL, PANDORA_PIPER_VOICE,
  PANDORA_EDGE_TTS_PATH, PANDORA_EDGE_TTS_VOICE,
  PANDORA_WHISPER_PATH, PANDORA_WHISPER_MODEL, PANDORA_WHISPER_CLI_MODEL,
  PANDORA_FFMPEG_PATH, PANDORA_FFPROBE_PATH, PANDORA_MEDIA_FONT.
"""
from __future__ import annotations

import base64
import binascii
import importlib.util
import io
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import uuid
import wave
from pathlib import Path

from .. import db
from ..config import Settings
from ..security import now_iso
from . import jobs as jobs_service
from . import governor
from .quotas import check_storage_quota, record_usage

TTS_MAX_CHARS = 2000
VIDEO_MAX_SLIDES = 30
VIDEO_MAX_IMAGE_BYTES = 8 * 1024 * 1024
VIDEO_MAX_TOTAL_SECONDS = 600
VIDEO_FORMATS = {  # formato -> (largura, altura)
    "16:9": (1280, 720),
    "9:16": (720, 1280),
    "1:1": (1080, 1080),
    "16:9-hd": (1920, 1080),
    "9:16-hd": (1080, 1920),
}

# Caminho provado na VM Azure (somente leitura, 2026-12-23). O ambiente
# PANDORA_FFMPEG_PATH sempre tem prioridade; isto é só fallback de
# descoberta para o deploy funcionar sem ajuste manual de PATH.
_KNOWN_FFMPEG_PATHS = (
    r"F:\Operacao_24x7\tools\ffmpeg\bin\ffmpeg.exe",
    r"C:\ffmpeg\bin\ffmpeg.exe",
)
_KNOWN_FONT_PATHS = (
    r"C:\Windows\Fonts\arial.ttf",
    r"C:\Windows\Fonts\segoeui.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
)


class MediaUnavailable(Exception):
    """Capacidade indisponível neste ambiente (→ HTTP 503 honesto)."""


class MediaError(Exception):
    """Falha real de execução de um provedor disponível (→ HTTP 502)."""


class _EncoderExecutionError(MediaError):
    """O ffmpeg falhou codificando (segmento/montagem).

    Separada das demais MediaError (imagem corrompida, fonte, TTS) para
    o fallback NVENC→CPU só repetir o que trocar de encoder pode curar.
    """


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


# ---------------------------------------------------------------------------
# Descoberta de ferramentas (sem executar nada pesado)
# ---------------------------------------------------------------------------

def find_ffmpeg() -> str | None:
    configured = _env("PANDORA_FFMPEG_PATH")
    if configured:
        return configured if Path(configured).is_file() else None
    found = shutil.which("ffmpeg")
    if found:
        return found
    for candidate in _KNOWN_FFMPEG_PATHS:
        if Path(candidate).is_file():
            return candidate
    return None


def find_ffprobe(ffmpeg: str | None = None) -> str | None:
    configured = _env("PANDORA_FFPROBE_PATH")
    if configured:
        return configured if Path(configured).is_file() else None
    found = shutil.which("ffprobe")
    if found:
        return found
    if ffmpeg:
        sibling = Path(ffmpeg).with_name(
            "ffprobe.exe" if ffmpeg.lower().endswith(".exe") else "ffprobe")
        if sibling.is_file():
            return str(sibling)
    return None


# ---------------------------------------------------------------------------
# Encoder de vídeo: NVENC (GPU) quando o ffmpeg prova que tem, senão CPU
# ---------------------------------------------------------------------------

VIDEO_ENCODER_GPU = "h264_nvenc"
VIDEO_ENCODER_CPU = "libx264"

# Cache por caminho do binário: `ffmpeg -encoders` roda uma vez por
# processo/binário (capabilities e cada job reusam o resultado).
_ENCODER_CACHE: dict[str, dict] = {}
_ENCODER_CACHE_LOCK = threading.Lock()


def reset_video_encoder_cache() -> None:
    """Limpa o cache de detecção (testes e troca de binário)."""
    with _ENCODER_CACHE_LOCK:
        _ENCODER_CACHE.clear()


def _parse_encoder_names(output: str) -> set[str]:
    """Nomes da 2ª coluna de `ffmpeg -encoders` (só vídeo, flag V)."""
    names: set[str] = set()
    for line in (output or "").splitlines():
        parts = line.split()
        if len(parts) >= 2 and len(parts[0]) == 6 and parts[0].startswith("V"):
            names.add(parts[1])
    return names


def detect_video_encoder(ffmpeg: str | None = None) -> dict:
    """Encoder que será usado, provado por `ffmpeg -encoders` (cache).

    Retorna ``video_encoder``/``encoder_hardware``/
    ``encoder_fallback_reason``/``nvenc_available``. Sem ffmpeg, encoder
    ``None`` com o motivo — nunca declara GPU sem prova. Listado em
    ``-encoders`` ainda pode falhar na execução (driver/GPU ocupada);
    esse caso é tratado no retry de ``build_slideshow``.
    """
    ffmpeg = ffmpeg or find_ffmpeg()
    if not ffmpeg:
        return {
            "video_encoder": None, "encoder_hardware": None,
            "nvenc_available": False,
            "encoder_fallback_reason": (
                "ffmpeg não encontrado (defina PANDORA_FFMPEG_PATH); "
                "nenhum encoder de vídeo disponível."),
        }
    with _ENCODER_CACHE_LOCK:
        cached = _ENCODER_CACHE.get(ffmpeg)
    if cached is not None:
        return dict(cached)
    try:
        result = _run([ffmpeg, "-hide_banner", "-encoders"], timeout=30)
        if result.returncode != 0:
            raise MediaError(
                (result.stderr or result.stdout or "").strip()[-300:]
                or f"código {result.returncode}")
        names = _parse_encoder_names(result.stdout)
    except MediaError as exc:
        detected = {
            "video_encoder": VIDEO_ENCODER_CPU, "encoder_hardware": "cpu",
            "nvenc_available": False,
            "encoder_fallback_reason": (
                f"Não foi possível listar os encoders do ffmpeg "
                f"({exc}); usando {VIDEO_ENCODER_CPU} (CPU)."),
        }
    else:
        if VIDEO_ENCODER_GPU in names:
            detected = {
                "video_encoder": VIDEO_ENCODER_GPU,
                "encoder_hardware": "gpu", "nvenc_available": True,
                "encoder_fallback_reason": None,
            }
        else:
            detected = {
                "video_encoder": VIDEO_ENCODER_CPU,
                "encoder_hardware": "cpu", "nvenc_available": False,
                "encoder_fallback_reason": (
                    f"{VIDEO_ENCODER_GPU} não listado por "
                    f"`ffmpeg -encoders` neste servidor; usando "
                    f"{VIDEO_ENCODER_CPU} (CPU)."),
            }
    with _ENCODER_CACHE_LOCK:
        _ENCODER_CACHE[ffmpeg] = detected
    return dict(detected)


def _encoder_args(encoder: str, *, high_bitrate: bool = False) -> list[str]:
    """Argumentos de encode H.264 por encoder (qualidade equivalente).

    ``high_bitrate`` (vídeo IA 1080p): CQ/CRF mais baixo + teto de
    bitrate alto — arquivo maior, sem borrão de compressão em cena
    detalhada. O padrão segue o histórico (testes NVENC o provam).
    """
    if encoder == VIDEO_ENCODER_GPU:
        if high_bitrate:
            return ["-c:v", VIDEO_ENCODER_GPU, "-preset", "p5",
                    "-rc", "vbr", "-cq", "18", "-b:v", "0",
                    "-maxrate", "20M", "-bufsize", "40M",
                    "-profile:v", "high", "-pix_fmt", "yuv420p"]
        # p4 = preset equilibrado do NVENC; VBR com CQ 21 ≈ CRF 20 do x264.
        return ["-c:v", VIDEO_ENCODER_GPU, "-preset", "p4",
                "-rc", "vbr", "-cq", "21", "-b:v", "0",
                "-pix_fmt", "yuv420p"]
    if high_bitrate:
        return ["-c:v", VIDEO_ENCODER_CPU, "-preset", "medium",
                "-crf", "18", "-maxrate", "20M", "-bufsize", "40M",
                "-profile:v", "high", "-pix_fmt", "yuv420p"]
    return ["-c:v", VIDEO_ENCODER_CPU, "-preset", "veryfast",
            "-crf", "20", "-pix_fmt", "yuv420p"]


def encoder_args(encoder: str, *, high_bitrate: bool = False) -> list[str]:
    """Forma pública p/ o pipeline de vídeo IA (services/video_ai.py)."""
    return _encoder_args(encoder, high_bitrate=high_bitrate)


# Cache de filtros por binário, igual ao de encoders: um ffmpeg portátil
# sem libfreetype NÃO tem drawtext e todo slide legendado falhava (a UI
# sempre manda legenda) — capabilities/montagem precisam saber antes.
_FILTER_CACHE: dict[str, set[str]] = {}


def reset_video_filter_cache() -> None:
    with _ENCODER_CACHE_LOCK:
        _FILTER_CACHE.clear()


def detect_filters(ffmpeg: str | None = None) -> set[str]:
    """Filtros que o ffmpeg lista em `-filters` (cache; vazio se falhar)."""
    ffmpeg = ffmpeg or find_ffmpeg()
    if not ffmpeg:
        return set()
    with _ENCODER_CACHE_LOCK:
        cached = _FILTER_CACHE.get(ffmpeg)
    if cached is not None:
        return set(cached)
    names: set[str] = set()
    try:
        result = _run([ffmpeg, "-hide_banner", "-filters"], timeout=30)
        for line in (result.stdout or "").splitlines():
            parts = line.split()
            if len(parts) > 2 and "->" in parts[2]:
                names.add(parts[1])
    except Exception:
        # Detecção nunca derruba capabilities/montagem: sem prova de
        # filtro, o caminho Pillow/concat rotulado assume.
        names = set()
    with _ENCODER_CACHE_LOCK:
        _FILTER_CACHE[ffmpeg] = names
    return set(names)


def find_font() -> str | None:
    configured = _env("PANDORA_MEDIA_FONT")
    if configured:
        return configured if Path(configured).is_file() else None
    for candidate in _KNOWN_FONT_PATHS:
        if Path(candidate).is_file():
            return candidate
    return None


def _sapi_available() -> bool:
    return sys.platform.startswith("win")


# ---------------------------------------------------------------------------
# TTS neural local: Kokoro (prioritário) > Piper > SAPI (fallback básico)
# ---------------------------------------------------------------------------
# Toolchain instalada na VM por infrastructure/windows/Install-TtsNeural.ps1:
#   F:\PandoraAstra\toolchain\tts\kokoro\kokoro-v1.0.onnx + voices-v1.0.bin
#   F:\PandoraAstra\toolchain\tts\piper\piper.exe
#   F:\PandoraAstra\toolchain\tts\piper\voices\pt_BR-faber-medium.onnx(.json)
# Env explícito sempre tem prioridade; caminho explícito quebrado é
# indisponível honesto (não cai silenciosamente para outro arquivo).
TTS_FALLBACK_CHAIN = ("kokoro", "piper", "chatterbox", "sapi")
TTS_QUALITY = {
    "chatterbox": "neural-premium",
    "kokoro": "neural-alta",
    "piper": "neural",
    "sapi": "basica-fallback",
    "edge_tts": "neural-online",
}
TTS_QUALITY_LABEL = {
    "chatterbox": "Neural premium local (Chatterbox Multilingual V3, MIT)",
    "kokoro": "Neural local de alta qualidade (Kokoro-82M)",
    "piper": "Neural local (Piper, voz pt-BR)",
    "sapi": "Básica (SAPI do Windows — fallback de qualidade inferior)",
    "edge_tts": "Neural online (Microsoft; o texto sai do servidor)",
}
TTS_INSTALL_HINT = (
    "Instale a voz premium com "
    "infrastructure/windows/Install-VoicePremium.ps1 na VM "
    "(Chatterbox V3 MIT em F:\\PandoraAstra\\voice-venv; Kokoro/"
    "Piper seguem como fallback rotulado)."
)
# Vozes pt-BR do Kokoro-82M v1.0 (VOICES.md oficial): 1 feminina, 2 masculinas.
KOKORO_PT_BR_VOICES = ("pf_dora", "pm_alex", "pm_santa")
KOKORO_DEFAULT_VOICE = "pf_dora"
_KOKORO_LANG_BY_PREFIX = {
    "p": "pt-br", "a": "en-us", "b": "en-gb", "e": "es", "f": "fr-fr",
    "h": "hi", "i": "it", "j": "ja", "z": "zh",
}
_KOKORO_MODEL_NAMES = (
    "kokoro-v1.0.onnx", "kokoro-v1.0.fp16.onnx", "kokoro-v1.0.int8.onnx",
)
_KOKORO_VOICES_NAMES = ("voices-v1.0.bin",)
_PIPER_MODEL_NAMES = (
    "pt_BR-faber-medium.onnx", "pt_BR-jeff-medium.onnx",
    "pt_BR-cadu-medium.onnx",
)


def _tts_toolchain_dir() -> Path:
    return Path(_env("PANDORA_TTS_TOOLCHAIN_DIR")
                or r"F:\PandoraAstra\toolchain\tts")


def _first_existing(candidates) -> str:
    return next((str(c) for c in candidates if Path(c).is_file()), "")


def _kokoro_package_available() -> bool:
    """Pacote kokoro-onnx importável (sem carregar o modelo de ~310 MB)."""
    try:
        return importlib.util.find_spec("kokoro_onnx") is not None
    except (ImportError, ValueError):
        return False


def _kokoro_files() -> tuple[str, str] | None:
    """(modelo .onnx, voices .bin) por env ou descoberta na toolchain."""
    configured_model = _env("PANDORA_KOKORO_MODEL")
    configured_voices = _env("PANDORA_KOKORO_VOICES")
    if configured_model or configured_voices:
        if (configured_model and configured_voices
                and Path(configured_model).is_file()
                and Path(configured_voices).is_file()):
            return configured_model, configured_voices
        return None
    root = _tts_toolchain_dir()
    model = _first_existing(
        [root / "kokoro" / name for name in _KOKORO_MODEL_NAMES]
        + [root / name for name in _KOKORO_MODEL_NAMES])
    voices = _first_existing(
        [root / "kokoro" / name for name in _KOKORO_VOICES_NAMES]
        + [root / name for name in _KOKORO_VOICES_NAMES])
    if model and voices:
        return model, voices
    return None


def _kokoro() -> tuple[str, str] | None:
    files = _kokoro_files()
    if files and _kokoro_package_available():
        return files
    return None


def _kokoro_unavailable_reason() -> str:
    if _env("PANDORA_KOKORO_MODEL") or _env("PANDORA_KOKORO_VOICES"):
        if not _kokoro_files():
            return ("Kokoro configurado por ambiente, mas "
                    "PANDORA_KOKORO_MODEL/PANDORA_KOKORO_VOICES não "
                    "apontam para arquivos existentes (os dois são "
                    "obrigatórios).")
    elif not _kokoro_files():
        return ("Arquivos do Kokoro não encontrados em "
                f"{_tts_toolchain_dir()}\\kokoro "
                "(kokoro-v1.0.onnx + voices-v1.0.bin). "
                + TTS_INSTALL_HINT)
    if not _kokoro_package_available():
        return ("Pacote kokoro-onnx não instalado no Python do servidor "
                "(pip install kokoro-onnx). " + TTS_INSTALL_HINT)
    return "Kokoro indisponível neste servidor."


def _piper_discovered() -> tuple[str, str] | None:
    root = _tts_toolchain_dir()
    binary = _first_existing([
        root / "piper" / "piper.exe",
        root / "piper" / "piper" / "piper.exe",
        root / "piper.exe",
        root / "piper" / "piper",
    ]) or shutil.which("piper") or ""
    model_candidates = []
    for name in _PIPER_MODEL_NAMES:
        model_candidates += [
            root / "piper" / "voices" / name,
            root / "piper" / name,
            root / "voices" / name,
            root / name,
        ]
    # Modelo descoberto só vale com o .onnx.json ao lado: sem ele o
    # binário do Piper falha na execução (capability não pode mentir).
    model = next(
        (str(c) for c in model_candidates
         if c.is_file() and Path(str(c) + ".json").is_file()), "")
    if binary and model:
        return binary, model
    return None


def _piper() -> tuple[str, str] | None:
    configured_binary = _env("PANDORA_PIPER_PATH")
    configured_model = _env("PANDORA_PIPER_MODEL")
    if configured_binary or configured_model:
        binary = configured_binary or shutil.which("piper") or ""
        if (binary and configured_model
                and Path(binary).is_file()
                and Path(configured_model).is_file()):
            return binary, configured_model
        return None
    return _piper_discovered()


def _piper_unavailable_reason() -> str:
    if _env("PANDORA_PIPER_PATH") or _env("PANDORA_PIPER_MODEL"):
        return ("Piper configurado por ambiente, mas "
                "PANDORA_PIPER_PATH/PANDORA_PIPER_MODEL não apontam "
                "para binário + modelo .onnx existentes.")
    return ("Piper não encontrado em "
            f"{_tts_toolchain_dir()}\\piper "
            "(piper.exe + voices\\pt_BR-faber-medium.onnx/.json). "
            + TTS_INSTALL_HINT)



def _chatterbox_python() -> str:
    configured = _env("PANDORA_VOICE_PYTHON")
    if configured:
        return configured if Path(configured).is_file() else ""
    candidate = r"F:\PandoraAstra\voice-venv\Scripts\python.exe"
    return candidate if Path(candidate).is_file() else ""


def _chatterbox() -> str:
    """Python do worker Chatterbox se instalado E provado (READY.json
    do Install-VoicePremium.ps1); sem prova, não é anunciado."""
    python = _chatterbox_python()
    if not python:
        return ""
    ready = _tts_toolchain_dir() / "chatterbox" / "READY.json"
    worker = Path(__file__).resolve().parent.parent / "voice_worker.py"
    return python if ready.is_file() and worker.is_file() else ""


def _chatterbox_unavailable_reason() -> str:
    return ("Chatterbox premium não instalado/provado na VM "
            "(F:\\PandoraAstra\\voice-venv + toolchain\\tts\\"
            "chatterbox\\READY.json). Instale com "
            "infrastructure/windows/Install-VoicePremium.ps1.")


def tts_providers_detected() -> list[str]:
    """Provedores locais detectados, na ordem da cadeia ``auto``."""
    detected = []
    if _kokoro():
        detected.append("kokoro")
    if _piper():
        detected.append("piper")
    if _chatterbox():
        detected.append("chatterbox")
    if _sapi_available():
        detected.append("sapi")
    return detected


def _tts_default_voice(provider: str | None) -> str | None:
    if provider == "chatterbox":
        return _env("PANDORA_CHATTERBOX_VOICE") or "narrador-premium-ptbr"
    if provider == "kokoro":
        return _kokoro_voice_and_lang("", "pt-BR")[0]
    if provider == "piper":
        found = _piper()
        return Path(found[1]).stem if found else None
    if provider == "sapi":
        return _env("PANDORA_SAPI_VOICE") or "pt-BR (SAPI)"
    if provider == "edge_tts":
        return _env("PANDORA_EDGE_TTS_VOICE") or "pt-BR-FranciscaNeural"
    return None


def _edge_tts_binary() -> str | None:
    configured = _env("PANDORA_EDGE_TTS_PATH")
    if configured:
        return configured if Path(configured).is_file() else None
    return shutil.which("edge-tts")


# Toolchain portátil instalada na VM (2026-12-23): whisper.cpp CPU x64
# + modelo ggml multilingue. Env sempre tem prioridade; isto é só
# descoberta, igual ao ffmpeg conhecido acima.
_KNOWN_WHISPER_BINARIES = (
    r"F:\PandoraAstra\toolchain\whisper\Release\whisper-cli.exe",
    r"F:\PandoraAstra\toolchain\whisper\whisper-cli.exe",
)
_KNOWN_WHISPER_MODELS = (
    r"F:\PandoraAstra\toolchain\whisper\models\ggml-small-q5_1.bin",
    r"F:\PandoraAstra\toolchain\whisper\ggml-small-q5_1.bin",
    r"F:\PandoraAstra\toolchain\whisper\models\ggml-base.bin",
    r"F:\PandoraAstra\toolchain\whisper\ggml-base.bin",
)


def _whisper_cpp() -> tuple[str, str] | None:
    configured_binary = _env("PANDORA_WHISPER_PATH")
    configured_model = _env("PANDORA_WHISPER_MODEL")
    if configured_binary or configured_model:
        # Configuração explícita manda: se apontar para caminho
        # inexistente, indisponível honesto (sem cair p/ outro binário).
        if (configured_binary and configured_model
                and Path(configured_binary).is_file()
                and Path(configured_model).is_file()):
            return configured_binary, configured_model
        return None
    binary = shutil.which("whisper-cli") or next(
        (c for c in _KNOWN_WHISPER_BINARIES if Path(c).is_file()), "")
    model = next(
        (c for c in _KNOWN_WHISPER_MODELS if Path(c).is_file()), "")
    if binary and model:
        return binary, model
    return None


def _whisper_cli() -> str | None:
    # CLI do openai-whisper chama-se "whisper". Se PANDORA_WHISPER_PATH foi
    # definido mas não existe, não cai para outro binário sem avisar.
    if _env("PANDORA_WHISPER_PATH"):
        return None
    return shutil.which("whisper")


def tts_provider() -> tuple[str | None, str]:
    """(provedor efetivo ou None, motivo quando indisponível).

    ``auto`` = somente provedores locais, nesta ordem:
    kokoro (neural) > piper (neural) > sapi (fallback básico rotulado).
    Nunca rede sem opt-in explícito (edge_tts).
    """
    mode = (_env("PANDORA_TTS_PROVIDER") or "auto").lower()
    if mode == "none":
        return None, ("TTS do servidor desligado "
                      "(PANDORA_TTS_PROVIDER=none). O frontend deve usar "
                      "speechSynthesis do navegador, rotulado como voz "
                      "do navegador.")
    if mode == "chatterbox":
        if _chatterbox():
            return "chatterbox", ""
        return None, _chatterbox_unavailable_reason()
    if mode == "kokoro":
        if _kokoro():
            return "kokoro", ""
        return None, _kokoro_unavailable_reason()
    if mode == "piper":
        if _piper():
            return "piper", ""
        return None, _piper_unavailable_reason()
    if mode == "sapi":
        if _sapi_available():
            return "sapi", ""
        return None, "SAPI só existe no Windows e este servidor não é Windows."
    if mode == "edge_tts":
        if _edge_tts_binary():
            return "edge_tts", ""
        return None, "edge-tts não encontrado (PANDORA_EDGE_TTS_PATH/PATH)."
    if mode != "auto":
        return None, (f"PANDORA_TTS_PROVIDER inválido: {mode!r} "
                      "(use auto|chatterbox|kokoro|piper|sapi|edge_tts|none).")
    detected = tts_providers_detected()
    if detected:
        return detected[0], ""
    return None, (
        "Nenhum TTS local disponível neste servidor (sem Kokoro, sem "
        "Piper e sem SAPI/Windows). " + TTS_INSTALL_HINT + " Ou defina "
        "PANDORA_TTS_PROVIDER=edge_tts ciente de que o texto vai ao "
        "serviço online da Microsoft. Enquanto isso, o frontend deve "
        "usar speechSynthesis do navegador, rotulado como voz do "
        "navegador."
    )


def transcribe_provider() -> tuple[str | None, str]:
    if _whisper_cpp():
        return "whisper_cpp", ""
    if _whisper_cli():
        return "whisper_cli", ""
    return None, (
        "Transcrição local indisponível: não há whisper.cpp "
        "(PANDORA_WHISPER_PATH + PANDORA_WHISPER_MODEL) nem CLI "
        "openai-whisper nesta máquina. Instale um deles na VM para "
        "ativar; nenhum texto é inventado enquanto isso."
    )


def capabilities() -> dict:
    """Estado real das capacidades de mídia (o frontend liga/desliga)."""
    provider, reason = tts_provider()
    t_provider, t_reason = transcribe_provider()
    ffmpeg = find_ffmpeg()
    encoder = detect_video_encoder(ffmpeg)
    detected = tts_providers_detected()
    neural = [p for p in detected if p in ("chatterbox", "kokoro", "piper")]
    if provider == "sapi":
        quality_note = (
            "Somente o fallback básico SAPI está ativo: nenhum TTS "
            "neural local foi detectado. " + TTS_INSTALL_HINT)
    elif provider == "piper":
        quality_note = (
            "Piper neural ativo; Kokoro (qualidade superior) não "
            "detectado. " + _kokoro_unavailable_reason())
    elif provider == "chatterbox":
        quality_note = ("Chatterbox Multilingual V3 premium ativo "
                        "(MIT, pt-BR, GPU local); Kokoro é o fallback "
                        "rotulado.")
    elif provider == "kokoro":
        quality_note = (
            "Kokoro-82M pf_dora ativo, mesmo modelo/voz padrão da Pandora One (vozes pt-BR: "
            + ", ".join(KOKORO_PT_BR_VOICES) + ").")
    else:
        quality_note = reason or None
    return {
        "tts": {
            "available": provider is not None,
            "provider": provider,
            "local": provider in TTS_FALLBACK_CHAIN,
            # Qualidade honesta do provedor efetivo: SAPI nunca é
            # apresentado como neural.
            "quality": TTS_QUALITY.get(provider) if provider else None,
            "quality_label": (TTS_QUALITY_LABEL.get(provider)
                              if provider else None),
            "quality_note": quality_note,
            "voice": _tts_default_voice(provider),
            "neural_available": bool(neural),
            "providers_detected": detected,
            "fallback_chain": list(TTS_FALLBACK_CHAIN),
            "install_hint": None if "chatterbox" in detected
                            else TTS_INSTALL_HINT,
            # Worker residente Chatterbox: estado real (lazy start,
            # restarts, idle, último erro/métricas), sem presumir GPU.
            "resident_worker": (chatterbox_resident_status()
                                if "chatterbox" in detected else None),
            "endpoint": "/api/v1/media/tts",
            "reason": reason or None,
            "browser_fallback": (
                "speechSynthesis (voz do navegador do usuário, rotular "
                "como tal) quando available=false."
            ),
        },
        "transcribe": {
            "available": t_provider is not None,
            "provider": t_provider,
            "local": t_provider is not None,
            "endpoint": "/api/v1/media/transcribe",
            "reason": t_reason or None,
        },
        "video": {
            "available": ffmpeg is not None,
            "provider": "ffmpeg" if ffmpeg else None,
            "local": ffmpeg is not None,
            "endpoint": "/api/v1/media/video",
            "formats": sorted(VIDEO_FORMATS),
            "reason": None if ffmpeg else (
                "ffmpeg não encontrado (defina PANDORA_FFMPEG_PATH). "
                "Sem ffmpeg nenhum vídeo é montado nem simulado."
            ),
            # Encoder provado por `ffmpeg -encoders` (cache): GPU só é
            # declarada quando h264_nvenc está listado de verdade.
            "video_encoder": encoder["video_encoder"],
            "encoder_hardware": encoder["encoder_hardware"],
            "nvenc_available": encoder["nvenc_available"],
            "encoder_fallback_reason": encoder["encoder_fallback_reason"],
            "caption_font_found": find_font() is not None,
            # Filtros provados por `ffmpeg -filters`: sem drawtext a
            # legenda vai via Pillow; sem xfade/zoompan o vídeo IA
            # monta por concat, rotulado — nunca presumido.
            "drawtext_available": "drawtext" in detect_filters(ffmpeg),
            "xfade_available": "xfade" in detect_filters(ffmpeg),
            "zoompan_available": "zoompan" in detect_filters(ffmpeg),
            "caption_renderer": (
                "pillow" if find_font() else
                "ffmpeg-drawtext" if "drawtext" in detect_filters(ffmpeg)
                else None),
            "ai_endpoint": "/api/v1/media/video-ai",
        },
    }


# ---------------------------------------------------------------------------
# Armazenamento de artefatos de mídia (tabela artifacts existente)
# ---------------------------------------------------------------------------

def save_media_artifact(settings: Settings, user, workspace_id: int,
                        artifact_type: str, name: str, data: bytes,
                        extension: str) -> tuple[int, Path]:
    check_storage_quota(user, len(data))
    relative = Path("media") / str(user["id"]) / f"{uuid.uuid4().hex}.{extension}"
    target = settings.storage_dir / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    now = now_iso()
    artifact_id = db.execute(
        "INSERT INTO artifacts"
        " (workspace_id, owner_id, project_id, conversation_id, type, name,"
        "  content, storage_path, version, created_at, updated_at, size_bytes)"
        " VALUES (?, ?, NULL, NULL, ?, ?, NULL, ?, 1, ?, ?, ?)",
        (workspace_id, user["id"], artifact_type, name,
         relative.as_posix(), now, now, len(data)),
    )
    return artifact_id, target


def resolve_storage_path(settings: Settings, storage_path: str) -> Path | None:
    """Resolve storage_path garantindo que fica dentro de storage_dir."""
    if not storage_path:
        return None
    base = settings.storage_dir.resolve()
    candidate = (base / storage_path).resolve()
    if base not in candidate.parents and candidate != base:
        return None
    return candidate if candidate.is_file() else None


def wav_duration_seconds(data: bytes) -> float | None:
    try:
        import io
        with wave.open(io.BytesIO(data), "rb") as wav:
            return round(wav.getnframes() / float(wav.getframerate()), 3)
    except Exception:
        return None


def _check_wav(data: bytes, provider: str) -> bytes:
    if len(data) < 44 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise MediaError(f"TTS ({provider}) não gerou um WAV válido.")
    return data


def _run(command: list[str], *, timeout: int, stdin_text: str | None = None,
         env: dict | None = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            command, input=stdin_text,
            stdin=None if stdin_text is not None else subprocess.DEVNULL,
            capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout, env=env,
        )
    except subprocess.TimeoutExpired as exc:
        raise MediaError(f"Comando excedeu {timeout}s: {Path(command[0]).name}") from exc
    except OSError as exc:
        raise MediaError(f"Não foi possível executar {command[0]}: {exc}") from exc


# ---------------------------------------------------------------------------
# TTS
# ---------------------------------------------------------------------------

_SAPI_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$voice = $env:PANDORA_SAPI_VOICE_NAME
if ($voice) {
  $s.SelectVoice($voice)
} else {
  try {
    $culture = [System.Globalization.CultureInfo]::GetCultureInfo($env:PANDORA_SAPI_CULTURE)
    $s.SelectVoiceByHints([System.Speech.Synthesis.VoiceGender]::Female,
      [System.Speech.Synthesis.VoiceAge]::Adult, 0, $culture)
  } catch { }
}
$s.Rate = [int]$env:PANDORA_SAPI_RATE
$text = Get-Content -LiteralPath $env:PANDORA_TTS_TEXT_FILE -Raw -Encoding UTF8
Write-Output $s.Voice.Name
$s.SetOutputToWaveFile($env:PANDORA_TTS_OUT_FILE)
$s.Speak($text)
$s.Dispose()
"""


def _kokoro_voice_and_lang(voice: str, lang: str) -> tuple[str, str]:
    """Voz/idioma do Kokoro. Nome de voz de outro provedor (ex.: SAPI)
    é ignorado e cai na voz pt-BR padrão, nunca quebra a síntese."""
    for candidate in (voice, _env("PANDORA_KOKORO_VOICE")):
        candidate = (candidate or "").strip()
        match = re.fullmatch(r"([a-z])[fm]_[a-z]+", candidate)
        if match and match.group(1) in _KOKORO_LANG_BY_PREFIX:
            return candidate, _KOKORO_LANG_BY_PREFIX[match.group(1)]
    normalized = (lang or "pt-BR").lower()
    if normalized.startswith("en-gb"):
        return "bf_emma", "en-gb"
    if normalized.startswith("en"):
        return "af_heart", "en-us"
    return KOKORO_DEFAULT_VOICE, "pt-br"


def _chunk_text_for_tts(text: str, max_chars: int = 280) -> list[str]:
    """Fatias por frase: o Kokoro tem limite de fonemas por chamada."""
    sentences = [s.strip() for s in
                 re.split(r"(?<=[.!?…])\s+", text.strip()) if s.strip()]
    pieces: list[str] = []
    for sentence in sentences or [text.strip()]:
        rest = sentence
        while len(rest) > max_chars:  # frase gigante: corta por palavra
            cut = rest.rfind(" ", 0, max_chars + 1)
            if cut <= 0:
                cut = max_chars
            pieces.append(rest[:cut].strip())
            rest = rest[cut:].strip()
        if rest:
            pieces.append(rest)
    chunks: list[str] = []
    current = ""
    for piece in pieces:
        if current and len(current) + 1 + len(piece) > max_chars:
            chunks.append(current)
            current = piece
        else:
            current = f"{current} {piece}".strip()
    if current:
        chunks.append(current)
    return chunks or [text.strip()]


def _samples_to_pcm16(samples) -> bytes:
    """Amostras float [-1, 1] (numpy ou lista) → PCM16 mono."""
    try:  # caminho rápido numpy sem importar numpy (duck typing)
        clipped = samples.clip(-1.0, 1.0)  # type: ignore[attr-defined]
        return (clipped * 32767).astype("<i2").tobytes()
    except Exception:
        pass
    import array
    pcm = array.array("h")
    for value in samples:
        pcm.append(int(max(-1.0, min(1.0, float(value))) * 32767))
    if sys.byteorder == "big":
        pcm.byteswap()
    return pcm.tobytes()


# Motor Kokoro carregado uma vez por processo (modelo ~310 MB): a
# primeira síntese paga o carregamento, as seguintes reusam. A síntese
# é serializada porque a thread-safety do kokoro-onnx não é garantida.
_KOKORO_ENGINE: dict = {"key": None, "engine": None}
_KOKORO_ENGINE_LOCK = threading.Lock()
_KOKORO_SYNTH_LOCK = threading.Lock()


def reset_kokoro_engine_cache() -> None:
    """Descarta o motor em cache (testes e troca de modelo)."""
    with _KOKORO_ENGINE_LOCK:
        _KOKORO_ENGINE.update({"key": None, "engine": None})


def _get_kokoro_engine(model: str, voices: str):
    key = (model, voices)
    with _KOKORO_ENGINE_LOCK:
        if _KOKORO_ENGINE["key"] == key and _KOKORO_ENGINE["engine"]:
            return _KOKORO_ENGINE["engine"]
        try:
            from kokoro_onnx import Kokoro
        except Exception as exc:
            raise MediaUnavailable(
                "Pacote kokoro-onnx não importável neste Python: "
                f"{exc}. " + TTS_INSTALL_HINT) from exc
        try:
            engine = Kokoro(model, voices)
        except Exception as exc:
            raise MediaError(
                f"Kokoro falhou ao carregar o modelo {model}: {exc}"
            ) from exc
        _KOKORO_ENGINE.update({"key": key, "engine": engine})
        return engine


def _tts_kokoro(text: str, voice: str, rate: int,
                lang: str) -> tuple[bytes, str]:
    found = _kokoro()
    if not found:
        raise MediaUnavailable(_kokoro_unavailable_reason())
    model, voices = found
    used_voice, kokoro_lang = _kokoro_voice_and_lang(voice, lang)
    speed = max(0.5, min(2.0, 1.0 + rate * 0.1))
    engine = _get_kokoro_engine(model, voices)
    segments: list[bytes] = []
    sample_rate = 24000
    with _KOKORO_SYNTH_LOCK:
        for chunk in _chunk_text_for_tts(text):
            try:
                samples, rate_hz = engine.create(
                    chunk, voice=used_voice, speed=speed,
                    lang=kokoro_lang)
            except Exception as exc:
                raise MediaError(
                    f"Kokoro falhou ao sintetizar: {exc}") from exc
            sample_rate = int(rate_hz) or sample_rate
            pcm = _samples_to_pcm16(samples)
            if not pcm:
                raise MediaError("Kokoro não gerou amostras de áudio.")
            if segments:  # respiro curto entre frases fatiadas
                segments.append(b"\x00\x00" * int(sample_rate * 0.12))
            segments.append(pcm)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(b"".join(segments))
    return _check_wav(buffer.getvalue(), "kokoro"), used_voice



# Voz clara (David 2026-12-24): exaggeration 0.35 + cfg 0.5 +
# temperatura 0.6 em TODOS os estilos = dicção inteligível pt-BR.
# Estilo muda o texto/roteiro, não os parâmetros acústicos.
_CHATTERBOX_EXAGGERATION = 0.35
_CHATTERBOX_CFG = 0.5
_CHATTERBOX_TEMPERATURE = 0.6
_CHATTERBOX_STYLES = {
    "jornal": (_CHATTERBOX_EXAGGERATION, _CHATTERBOX_CFG),
    "sensacionalista": (_CHATTERBOX_EXAGGERATION, _CHATTERBOX_CFG),
    "documentario": (_CHATTERBOX_EXAGGERATION, _CHATTERBOX_CFG),
    "esportivo": (_CHATTERBOX_EXAGGERATION, _CHATTERBOX_CFG),
    "humor": (_CHATTERBOX_EXAGGERATION, _CHATTERBOX_CFG),
    "roast": (_CHATTERBOX_EXAGGERATION, _CHATTERBOX_CFG),
    "copilot": (_CHATTERBOX_EXAGGERATION, _CHATTERBOX_CFG),
    "calmo": (_CHATTERBOX_EXAGGERATION, _CHATTERBOX_CFG),
}

# Worker residente (app/voice_worker.py --serve): o modelo fica na VRAM
# entre sínteses em vez de recarregar a cada pedido. Lazy start (só
# sobe na 1ª síntese), lock serializa a GPU, morte/erro fatal reinicia
# e repete o pedido UMA vez, timeout mata p/ o próximo pedido subir
# limpo. Sem trava global: idle unload alto e configurável
# (PANDORA_CHATTERBOX_IDLE_SECONDS, padrão 1800s; 0 = nunca descarrega).
# PANDORA_CHATTERBOX_RESIDENT=0 volta ao one-shot por síntese;
# PANDORA_CHATTERBOX_TIMEOUT_SECONDS (padrão 900) limita cada pedido;
# PANDORA_CHATTERBOX_DEVICE (padrão cuda). Cota/ledger inalterados:
# quem cobra/reembolsa segue sendo o chamador, como antes.
_CHATTERBOX_DEFAULT_IDLE_SECONDS = 1800.0
_CHATTERBOX_DEFAULT_TIMEOUT_SECONDS = 900.0
_CHATTERBOX_START_TIMEOUT_SECONDS = 30.0
_CHATTERBOX_LOCK = threading.Lock()
_CHATTERBOX_WORKER: dict = {
    "proc": None, "events": None, "key": None, "stderr_tail": [],
    "last_used": 0.0, "starts": 0, "restarts": 0,
    "last_mode": None, "last_error": None, "last_metrics": None,
}


class _ChatterboxSpawnError(Exception):
    """O residente nem subiu (Popen falhou): degrada p/ one-shot, que
    é o mesmo motor/parâmetros e falha honestamente se o exe quebrou."""


class _ChatterboxResidentError(Exception):
    """Falha do residente; ``retryable`` = vale reiniciar e repetir o
    pedido uma vez (morte/EOF/erro fatal). Timeout não repete."""

    def __init__(self, message: str, *, retryable: bool = True):
        super().__init__(message)
        self.retryable = retryable


def _chatterbox_idle_seconds() -> float:
    raw = _env("PANDORA_CHATTERBOX_IDLE_SECONDS")
    if not raw:
        return _CHATTERBOX_DEFAULT_IDLE_SECONDS
    try:
        return max(0.0, float(raw))
    except ValueError:
        return _CHATTERBOX_DEFAULT_IDLE_SECONDS


def _chatterbox_timeout_seconds() -> float:
    raw = _env("PANDORA_CHATTERBOX_TIMEOUT_SECONDS")
    if not raw:
        return _CHATTERBOX_DEFAULT_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except ValueError:
        return _CHATTERBOX_DEFAULT_TIMEOUT_SECONDS
    return value if value > 0 else _CHATTERBOX_DEFAULT_TIMEOUT_SECONDS


def _chatterbox_resident_enabled() -> bool:
    return (_env("PANDORA_CHATTERBOX_RESIDENT") or "1").lower() not in (
        "0", "false", "no", "off")


def _chatterbox_device() -> str:
    return _env("PANDORA_CHATTERBOX_DEVICE") or "cuda"


def chatterbox_resident_status() -> dict:
    """Estado real do worker residente (capabilities/diagnóstico).

    Leitura sem lock de propósito: capabilities não pode esperar uma
    síntese em andamento só para responder o estado.
    """
    proc = _CHATTERBOX_WORKER.get("proc")
    return {
        "enabled": _chatterbox_resident_enabled(),
        "running": proc is not None and proc.poll() is None,
        "starts": _CHATTERBOX_WORKER["starts"],
        "restarts": _CHATTERBOX_WORKER["restarts"],
        "idle_seconds": _chatterbox_idle_seconds(),
        "timeout_seconds": _chatterbox_timeout_seconds(),
        "device": _chatterbox_device(),
        "last_mode": _CHATTERBOX_WORKER["last_mode"],
        "last_error": _CHATTERBOX_WORKER["last_error"],
        "last_metrics": _CHATTERBOX_WORKER["last_metrics"],
        "params": {"exaggeration": _CHATTERBOX_EXAGGERATION,
                   "cfg": _CHATTERBOX_CFG,
                   "temperature": _CHATTERBOX_TEMPERATURE},
    }


def _kill_chatterbox_worker_locked(*, graceful: bool = False) -> None:
    proc = _CHATTERBOX_WORKER.get("proc")
    _CHATTERBOX_WORKER.update(proc=None, events=None, key=None)
    if proc is None or proc.poll() is not None:
        return
    if graceful:
        try:
            assert proc.stdin is not None
            proc.stdin.write(json.dumps(
                {"command": "shutdown"}) + "\n")
            proc.stdin.flush()
            proc.wait(timeout=5)
            return
        except Exception:
            pass
    try:
        proc.kill()
        proc.wait(timeout=10)
    except Exception:
        pass


def reset_chatterbox_worker() -> None:
    """Encerra o worker residente (testes/manutenção); a próxima
    síntese sobe um novo (lazy start)."""
    with _CHATTERBOX_LOCK:
        _kill_chatterbox_worker_locked(graceful=True)


def _ensure_chatterbox_worker_locked(python: str, worker: Path):
    """Processo residente vivo ou recém-subido (lock já adquirido)."""
    idle = _chatterbox_idle_seconds()
    device = _chatterbox_device()
    key = (python, str(worker), idle, device)
    proc = _CHATTERBOX_WORKER.get("proc")
    if proc is not None and proc.poll() is None \
            and _CHATTERBOX_WORKER.get("key") == key:
        return proc
    replacing = proc is not None or _CHATTERBOX_WORKER["starts"] > 0
    _kill_chatterbox_worker_locked()
    command = [python, "-u", str(worker), "--serve", "--device", device,
               "--idle-seconds", str(idle)]
    try:
        proc = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8",
            errors="replace", bufsize=1,
            env={**os.environ, "PYTHONUNBUFFERED": "1",
                 "PYTHONIOENCODING": "utf-8"})
    except OSError as exc:
        _CHATTERBOX_WORKER["last_error"] = f"spawn residente: {exc}"
        raise _ChatterboxSpawnError(str(exc)) from exc
    events: queue.Queue = queue.Queue()
    tail: list[str] = []

    def _reader() -> None:
        assert proc.stdout is not None
        while True:  # readline: sem read-ahead em pipe (Windows)
            line = proc.stdout.readline()
            if not line:
                break
            events.put(line.strip())
        events.put(None)  # EOF

    def _stderr_reader() -> None:
        assert proc.stderr is not None
        while True:
            line = proc.stderr.readline()
            if not line:
                break
            tail.append(line.strip())
            del tail[:-20]

    threading.Thread(target=_reader, daemon=True,
                     name="voice-worker-events").start()
    threading.Thread(target=_stderr_reader, daemon=True,
                     name="voice-worker-stderr").start()
    _CHATTERBOX_WORKER.update(proc=proc, events=events, key=key,
                              stderr_tail=tail)
    _CHATTERBOX_WORKER["starts"] += 1
    if replacing:
        _CHATTERBOX_WORKER["restarts"] += 1
    # Handshake: o worker anuncia "ready" antes de carregar o modelo;
    # sem isso (EOF/lixo/timeout) é falha de subida, não de síntese.
    deadline = time.time() + _CHATTERBOX_START_TIMEOUT_SECONDS
    while True:
        remaining = deadline - time.time()
        if remaining <= 0:
            _kill_chatterbox_worker_locked()
            raise _ChatterboxResidentError(
                "worker residente não anunciou ready em "
                f"{_CHATTERBOX_START_TIMEOUT_SECONDS:.0f}s: "
                + " | ".join(tail[-3:]))
        try:
            line = events.get(timeout=remaining)
        except queue.Empty:
            continue
        if line is None:
            detail = " | ".join(tail[-3:])
            _kill_chatterbox_worker_locked()
            raise _ChatterboxResidentError(
                "worker residente encerrou na subida (EOF)"
                + (f": {detail}" if detail else ""))
        try:
            event = json.loads(line)
        except ValueError:
            continue  # print de biblioteca fora do protocolo
        if event.get("event") == "ready":
            return proc


def _chatterbox_resident_once(python: str, worker: Path, *,
                              payload: dict, out_file: Path) -> dict:
    """Um pedido no residente; levanta _ChatterboxResidentError em
    morte/EOF/erro/timeout (worker limpo p/ restart). Lock adquirido."""
    proc = _ensure_chatterbox_worker_locked(python, worker)
    events = _CHATTERBOX_WORKER["events"]
    request_id = uuid.uuid4().hex
    payload = {**payload, "request_id": request_id}
    try:
        assert proc.stdin is not None
        proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        proc.stdin.flush()
    except (BrokenPipeError, OSError) as exc:
        _kill_chatterbox_worker_locked()
        raise _ChatterboxResidentError(
            f"worker residente morreu ao receber o pedido: {exc}") from exc
    timeout = _chatterbox_timeout_seconds()
    deadline = time.time() + timeout
    while True:
        remaining = deadline - time.time()
        if remaining <= 0:
            # Timeout não repete o pedido (dobraria a espera); mata o
            # worker p/ a próxima síntese subir limpa.
            _kill_chatterbox_worker_locked()
            raise _ChatterboxResidentError(
                f"síntese excedeu {timeout:.0f}s e o worker residente "
                "foi reiniciado", retryable=False)
        try:
            line = events.get(timeout=min(remaining, 5.0))
        except queue.Empty:
            if proc.poll() is not None:
                detail = " | ".join(
                    _CHATTERBOX_WORKER["stderr_tail"][-3:])
                _kill_chatterbox_worker_locked()
                raise _ChatterboxResidentError(
                    "worker residente encerrou no meio da síntese"
                    + (f": {detail}" if detail else ""))
            continue
        if line is None:
            detail = " | ".join(_CHATTERBOX_WORKER["stderr_tail"][-3:])
            _kill_chatterbox_worker_locked()
            raise _ChatterboxResidentError(
                "worker residente encerrou (EOF) no meio da síntese"
                + (f": {detail}" if detail else ""))
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("request_id") != request_id:
            continue  # ready/unloaded/evento antigo: não é este pedido
        kind = event.get("event")
        if kind == "done" and event.get("ok"):
            if not out_file.is_file():
                _kill_chatterbox_worker_locked()
                raise _ChatterboxResidentError(
                    "worker residente respondeu done sem gerar o WAV")
            _CHATTERBOX_WORKER.update(
                last_used=time.time(), last_mode="resident",
                last_error=None,
                last_metrics={name: event.get(name) for name in (
                    "device", "model_reused", "load_seconds",
                    "generation_seconds", "peak_vram_mb", "syntheses",
                    "reference_used")})
            return event
        if kind == "error":
            message = str(event.get("error") or "erro sem detalhe")
            if event.get("fatal"):
                _kill_chatterbox_worker_locked()
                raise _ChatterboxResidentError(message)
            # Validação (ex.: texto vazio): repetir não cura e o
            # modelo residente segue vivo.
            raise MediaError(f"Chatterbox falhou: {message}")
        # loading/loaded: progresso interno, segue esperando o done.


def _tts_chatterbox_oneshot(python: str, worker: Path, *, text: str,
                            lang_id: str, reference: str,
                            exaggeration: float, cfg: float) -> bytes:
    """One-shot por síntese (legado): smoke, residente desligado por
    env ou degradação quando o residente nem consegue subir."""
    with tempfile.TemporaryDirectory(prefix="pandora-voz-") as tmp:
        text_file = Path(tmp) / "texto.txt"
        out_file = Path(tmp) / "voz.wav"
        text_file.write_text(text, encoding="utf-8")
        command = [python, str(worker), "--text-file", str(text_file),
                   "--out", str(out_file), "--lang", lang_id,
                   "--exaggeration", str(exaggeration),
                   "--cfg", str(cfg),
                   "--temperature", str(_CHATTERBOX_TEMPERATURE),
                   "--device", _chatterbox_device()]
        if Path(reference).is_file():
            command += ["--reference", reference]
        result = _run(command, timeout=max(
            1, int(_chatterbox_timeout_seconds())))
        if result.returncode != 0 or not out_file.is_file():
            raise MediaError("Chatterbox falhou: "
                             + (result.stderr or result.stdout or "")[-400:])
        return _check_wav(out_file.read_bytes(), "chatterbox")


def _tts_chatterbox(text: str, voice: str, rate: int,
                    lang: str) -> tuple[bytes, str]:
    python = _chatterbox()
    if not python:
        raise MediaUnavailable(_chatterbox_unavailable_reason())
    worker = Path(__file__).resolve().parent.parent / "voice_worker.py"
    style = (voice or "").strip().lower()
    exaggeration, cfg = _CHATTERBOX_STYLES.get(
        style, (_CHATTERBOX_EXAGGERATION, _CHATTERBOX_CFG))
    reference = _env("PANDORA_CHATTERBOX_REFERENCE") or str(
        _tts_toolchain_dir() / "chatterbox" / "referencia-ptbr.wav")
    lang_id = (lang or "pt-BR").lower().split("-")[0]
    if lang_id not in ("pt", "en", "es", "fr", "de", "it"):
        lang_id = "pt"
    label = f"chatterbox-v3-{style or 'premium'}-{lang_id}"
    # Lock serializa a GPU: residente, restart e one-shot nunca rodam
    # duas sínteses Chatterbox ao mesmo tempo.
    with _CHATTERBOX_LOCK:
        if not _chatterbox_resident_enabled():
            data = _tts_chatterbox_oneshot(
                python, worker, text=text, lang_id=lang_id,
                reference=reference, exaggeration=exaggeration, cfg=cfg)
            _CHATTERBOX_WORKER.update(last_mode="oneshot",
                                      last_error=None)
            return data, label
        payload = {
            "command": "synthesize", "text": text, "lang": lang_id,
            "reference": reference if Path(reference).is_file() else "",
            "exaggeration": exaggeration, "cfg": cfg,
            "temperature": _CHATTERBOX_TEMPERATURE,
        }
        last_failure: _ChatterboxResidentError | None = None
        # Restart automático: morte/EOF/erro fatal repete o pedido uma
        # vez num worker novo; a 2ª falha vira MediaError e a cadeia
        # rotulada (kokoro > piper > sapi) assume, como antes.
        for _attempt in range(2):
            try:
                with tempfile.TemporaryDirectory(
                        prefix="pandora-voz-") as tmp:
                    out_file = Path(tmp) / "voz.wav"
                    _chatterbox_resident_once(
                        python, worker,
                        payload={**payload, "out": str(out_file)},
                        out_file=out_file)
                    return (_check_wav(out_file.read_bytes(),
                                       "chatterbox"), label)
            except _ChatterboxSpawnError as exc:
                _CHATTERBOX_WORKER.update(
                    last_mode="oneshot-fallback-spawn",
                    last_error=f"spawn residente: {exc}")
                data = _tts_chatterbox_oneshot(
                    python, worker, text=text, lang_id=lang_id,
                    reference=reference, exaggeration=exaggeration,
                    cfg=cfg)
                return data, label
            except _ChatterboxResidentError as exc:
                last_failure = exc
                if not exc.retryable:
                    break
        _CHATTERBOX_WORKER["last_error"] = str(last_failure)
        raise MediaError(f"Chatterbox falhou: {last_failure}")


def _tts_sapi(text: str, voice: str, rate: int, lang: str) -> tuple[bytes, str]:
    with tempfile.TemporaryDirectory(prefix="pandora-tts-") as tmp:
        text_file = Path(tmp) / "texto.txt"
        out_file = Path(tmp) / "voz.wav"
        text_file.write_text(text, encoding="utf-8")
        env = dict(os.environ)
        env.update({
            "PANDORA_TTS_TEXT_FILE": str(text_file),
            "PANDORA_TTS_OUT_FILE": str(out_file),
            "PANDORA_SAPI_VOICE_NAME": voice or _env("PANDORA_SAPI_VOICE"),
            "PANDORA_SAPI_CULTURE": lang or "pt-BR",
            "PANDORA_SAPI_RATE": str(max(-10, min(10, rate))),
        })
        powershell = shutil.which("powershell") or "powershell.exe"
        result = _run(
            [powershell, "-NoProfile", "-NonInteractive", "-Command",
             _SAPI_SCRIPT],
            timeout=120, env=env)
        if result.returncode != 0 or not out_file.is_file():
            raise MediaError(
                "SAPI falhou ao sintetizar: "
                + (result.stderr or result.stdout or "")[-400:])
        used_voice = (result.stdout or "").strip().splitlines()
        return (_check_wav(out_file.read_bytes(), "sapi"),
                used_voice[-1] if used_voice else (voice or lang))


def _piper_model_for_voice(model: str, voice: str) -> str:
    """Voz pedida (``jeff`` ou ``pt_BR-jeff-medium``) se o modelo irmão
    existir ao lado do padrão; senão o modelo padrão, sem inventar."""
    candidate = (voice or _env("PANDORA_PIPER_VOICE") or "").strip()
    if not candidate or candidate == Path(model).stem:
        return model
    names = [candidate] if candidate.endswith(".onnx") else [
        f"{candidate}.onnx", f"pt_BR-{candidate}-medium.onnx"]
    for name in names:
        sibling = Path(model).with_name(Path(name).name)
        if sibling.is_file() and Path(str(sibling) + ".json").is_file():
            return str(sibling)
    return model


def _tts_piper(text: str, voice: str, rate: int, lang: str) -> tuple[bytes, str]:
    found = _piper()
    if not found:
        raise MediaUnavailable(_piper_unavailable_reason())
    binary, model = found
    model = _piper_model_for_voice(model, voice)
    # rate -10..10 (escala SAPI) → --length-scale do Piper (inverso).
    length_scale = round(max(0.5, min(2.0, 1.0 / (1.0 + rate * 0.1))), 3)
    command = [binary, "--model", model,
               "--length-scale", str(length_scale)]
    espeak_data = Path(binary).parent / "espeak-ng-data"
    if espeak_data.is_dir():
        command += ["--espeak_data", str(espeak_data)]
    with tempfile.TemporaryDirectory(prefix="pandora-tts-") as tmp:
        out_file = Path(tmp) / "voz.wav"
        result = _run([*command, "--output_file", str(out_file)],
                      timeout=180, stdin_text=text)
        if result.returncode != 0 or not out_file.is_file():
            raise MediaError("Piper falhou: "
                             + (result.stderr or "")[-400:])
        return _check_wav(out_file.read_bytes(), "piper"), Path(model).stem


def _tts_edge(text: str, voice: str, rate: int, lang: str) -> tuple[bytes, str]:
    binary = _edge_tts_binary()
    if not binary:
        raise MediaUnavailable(tts_provider()[1])
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise MediaUnavailable(
            "edge-tts gera MP3 e não há ffmpeg para converter para WAV "
            "(defina PANDORA_FFMPEG_PATH).")
    used_voice = voice or _env("PANDORA_EDGE_TTS_VOICE") or "pt-BR-FranciscaNeural"
    with tempfile.TemporaryDirectory(prefix="pandora-tts-") as tmp:
        text_file = Path(tmp) / "texto.txt"
        mp3_file = Path(tmp) / "voz.mp3"
        wav_file = Path(tmp) / "voz.wav"
        text_file.write_text(text, encoding="utf-8")
        result = _run(
            [binary, "--voice", used_voice, f"--rate={rate * 10:+d}%",
             "--file", str(text_file), "--write-media", str(mp3_file)],
            timeout=180)
        if result.returncode != 0 or not mp3_file.is_file():
            raise MediaError("edge-tts falhou: "
                             + (result.stderr or result.stdout or "")[-400:])
        convert = _run(
            [ffmpeg, "-y", "-i", str(mp3_file), "-ar", "22050", "-ac", "1",
             str(wav_file)], timeout=120)
        if convert.returncode != 0 or not wav_file.is_file():
            raise MediaError("ffmpeg falhou ao converter MP3→WAV: "
                             + (convert.stderr or "")[-400:])
        return _check_wav(wav_file.read_bytes(), "edge_tts"), used_voice


def synthesize_tts(text: str, *, voice: str = "", rate: int = 0,
                   lang: str = "pt-BR") -> dict:
    """Sintetiza WAV real. Retorna bytes + provedor/voz/qualidade.

    No modo ``auto`` a cadeia é kokoro > piper > sapi: se o neural
    prioritário falhar na execução, tenta o próximo e rotula o motivo
    em ``fallback_reason`` (nunca entrega SAPI fingindo ser neural).
    Provedor explícito não tem fallback: falha é erro honesto.
    """
    clean = (text or "").strip()
    if not clean:
        raise MediaError("Texto vazio para sintetizar.")
    if len(clean) > TTS_MAX_CHARS:
        raise MediaError(f"Texto acima de {TTS_MAX_CHARS} caracteres.")
    provider, reason = tts_provider()
    if provider is None:
        raise MediaUnavailable(reason)
    mode = (_env("PANDORA_TTS_PROVIDER") or "auto").lower()
    if mode == "auto":
        chain = tts_providers_detected()
    else:
        chain = [provider]
    functions = {"chatterbox": _tts_chatterbox, "kokoro": _tts_kokoro, "piper": _tts_piper,
                 "sapi": _tts_sapi, "edge_tts": _tts_edge}
    failures: list[str] = []
    for candidate in chain:
        try:
            data, used_voice = functions[candidate](
                clean, voice, rate, lang)
        except (MediaError, MediaUnavailable) as exc:
            failures.append(f"{candidate}: {exc}")
            if mode != "auto":
                raise
            continue
        fallback_reason = None
        if mode == "auto" and candidate != chain[0]:
            if failures:
                fallback_reason = (
                    "Provedor prioritário falhou e foi usado fallback "
                    f"rotulado ({candidate}): " + " | ".join(failures))
            else:
                fallback_reason = (
                    "TTS prioritário Kokoro pf_dora (padrão Pandora One) não detectado; "
                    f"usado {candidate} ({TTS_QUALITY_LABEL[candidate]}). "
                    + TTS_INSTALL_HINT)
        return {
            "wav": data, "provider": candidate,
            "local": candidate in TTS_FALLBACK_CHAIN,
            "voice": used_voice,
            "quality": TTS_QUALITY[candidate],
            "quality_label": TTS_QUALITY_LABEL[candidate],
            "fallback_reason": fallback_reason,
            "attempted_providers": chain[:chain.index(candidate) + 1],
            "duration_seconds": wav_duration_seconds(data),
        }
    raise MediaError(
        "Todos os provedores de TTS detectados falharam: "
        + " | ".join(failures))


# ---------------------------------------------------------------------------
# Transcrição (whisper local)
# ---------------------------------------------------------------------------

def _to_wav_16k(source: Path, target: Path) -> Path:
    # whisper.cpp exige WAV 16 kHz mono 16-bit. Um WAV de outra taxa
    # (ex.: TTS SAPI a 22050 Hz) precisa converter igual a não-WAV.
    if source.suffix.lower() == ".wav":
        try:
            with wave.open(str(source), "rb") as wav:
                if (wav.getframerate() == 16000 and wav.getnchannels() == 1
                        and wav.getsampwidth() == 2):
                    return source
        except Exception:
            pass  # ilegível p/ stdlib: ffmpeg decide ou falha honesto
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise MediaUnavailable(
            "Áudio fora de WAV 16 kHz mono precisa de ffmpeg para "
            "converter (defina PANDORA_FFMPEG_PATH) ou envie um WAV "
            "16 kHz mono.")
    result = _run([ffmpeg, "-y", "-i", str(source), "-ar", "16000",
                   "-ac", "1", str(target)], timeout=300)
    if result.returncode != 0 or not target.is_file():
        raise MediaError("ffmpeg falhou ao converter o áudio: "
                         + (result.stderr or "")[-400:])
    return target


def transcribe_audio(data: bytes, filename: str, *,
                     lang: str = "pt") -> dict:
    """Transcreve com whisper local real ou levanta MediaUnavailable."""
    provider, reason = transcribe_provider()
    if provider is None:
        raise MediaUnavailable(reason)
    if not data:
        raise MediaError("Arquivo de áudio vazio.")
    suffix = Path(filename or "audio.wav").suffix.lower() or ".wav"
    if suffix not in (".wav", ".mp3", ".m4a", ".ogg", ".webm", ".flac"):
        raise MediaError(f"Formato de áudio não aceito: {suffix}")
    with tempfile.TemporaryDirectory(prefix="pandora-stt-") as tmp:
        tmp_dir = Path(tmp)
        source = tmp_dir / f"audio{suffix}"
        source.write_bytes(data)
        if provider == "whisper_cpp":
            binary, model = _whisper_cpp()  # type: ignore[misc]
            wav = _to_wav_16k(source, tmp_dir / "audio16k.wav")
            prefix = tmp_dir / "transcricao"
            result = _run(
                [binary, "-m", model, "-f", str(wav), "-l", lang or "pt",
                 "-t", "8", "-otxt", "-of", str(prefix),
                 "--no-timestamps"],
                timeout=1800)
            txt = prefix.with_suffix(".txt")
            if result.returncode != 0 or not txt.is_file():
                raise MediaError("whisper.cpp falhou: "
                                 + (result.stderr or result.stdout or "")[-400:])
            text = txt.read_text(encoding="utf-8", errors="replace").strip()
        else:
            binary = _whisper_cli()
            model = _env("PANDORA_WHISPER_CLI_MODEL") or "base"
            result = _run(
                [binary, str(source), "--model", model, "--language",
                 lang or "pt", "--output_format", "txt", "--output_dir",
                 str(tmp_dir), "--fp16", "False"],
                timeout=1800)
            txt = tmp_dir / f"{source.stem}.txt"
            if result.returncode != 0 or not txt.is_file():
                raise MediaError("openai-whisper falhou: "
                                 + (result.stderr or result.stdout or "")[-400:])
            text = txt.read_text(encoding="utf-8", errors="replace").strip()
    return {"text": text, "provider": provider, "local": True,
            "language": lang or "pt"}


# ---------------------------------------------------------------------------
# Vídeo slideshow com ffmpeg (job assíncrono)
# ---------------------------------------------------------------------------

_IMAGE_MAGIC = (
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"\xff\xd8\xff", "jpg"),
    (b"GIF87a", "gif"),
    (b"GIF89a", "gif"),
)


def decode_slide_image(image_base64: str) -> tuple[bytes, str]:
    raw = image_base64.split(",", 1)[-1] if image_base64.startswith("data:") \
        else image_base64
    try:
        data = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise MediaError("Imagem do slide não é base64 válido.") from exc
    if not data or len(data) > VIDEO_MAX_IMAGE_BYTES:
        raise MediaError(
            f"Imagem do slide vazia ou acima de "
            f"{VIDEO_MAX_IMAGE_BYTES // (1024 * 1024)} MB.")
    for magic, ext in _IMAGE_MAGIC:
        if data.startswith(magic):
            return data, ext
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return data, "webp"
    raise MediaError("Imagem do slide deve ser PNG, JPEG, GIF ou WebP.")


def _escape_filter_path(path: str) -> str:
    # Caminhos em filtros ffmpeg: ':' e '\' precisam de escape.
    return path.replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def _wrap_caption(caption: str, width: int) -> str:
    chars = max(24, width // 26)
    lines: list[str] = []
    for paragraph in caption.strip().splitlines() or [""]:
        lines.extend(textwrap.wrap(paragraph, width=chars) or [""])
    return "\n".join(lines[:6])


def render_caption_png(source: Path | None, caption: str, width: int,
                       height: int, background: str,
                       target: Path) -> Path | None:
    """Slide/cena já com legenda queimada via Pillow (PNG WxH).

    Causa provável de "vídeo não gera" (2026-12-24): a legenda dependia
    do filtro drawtext do ffmpeg (libfreetype) + escape de caminho de
    fonte do Windows; build portátil sem freetype = todo vídeo da UI
    (que sempre manda legenda) falhava no encode, inclusive no retry
    CPU. Pillow está nos requirements e renderiza igual em qualquer
    máquina: cover-crop da imagem (ou fundo sólido) + faixa inferior
    translúcida com o texto. Retorna None (sem fingir) se Pillow/fonte
    faltarem — quem chama decide o fallback rotulado.
    """
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return None
    font_path = find_font()
    if not font_path:
        return None
    try:
        if source is not None:
            with Image.open(source) as opened:
                image = opened.convert("RGB")
            scale = max(width / image.width, height / image.height)
            resized = image.resize(
                (max(width, round(image.width * scale)),
                 max(height, round(image.height * scale))),
                Image.LANCZOS)
            left = (resized.width - width) // 2
            top = (resized.height - height) // 2
            canvas = resized.crop((left, top, left + width, top + height))
        else:
            hex_color = (background or "0x101828").lower().removeprefix("0x")
            rgb = tuple(int(hex_color[i:i + 2], 16) for i in (0, 2, 4)) \
                if len(hex_color) == 6 else (16, 24, 40)
            canvas = Image.new("RGB", (width, height), rgb)
        text = _wrap_caption(caption, width).strip()
        if text:
            fontsize = max(28, width // 34)
            font = ImageFont.truetype(font_path, fontsize)
            draw = ImageDraw.Draw(canvas, "RGBA")
            lines = text.splitlines()
            line_height = int(fontsize * 1.25)
            pad = max(18, width // 60)
            box_height = line_height * len(lines) + pad * 2
            box_top = height - box_height - max(24, height // 30)
            draw.rounded_rectangle(
                [pad, box_top, width - pad, box_top + box_height],
                radius=18, fill=(0, 0, 0, 150))
            y = box_top + pad
            for line in lines:
                text_width = draw.textlength(line, font=font)
                draw.text(((width - text_width) / 2, y), line, font=font,
                          fill=(255, 255, 255, 255),
                          stroke_width=2, stroke_fill=(0, 0, 0, 160))
                y += line_height
        target.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(target, format="PNG")
        return target
    except Exception:
        return None


def probe_video(ffprobe: str | None, path: Path) -> dict:
    """Forma pública p/ o pipeline de vídeo IA."""
    return _probe_video(ffprobe, path)


def _probe_video(ffprobe: str | None, path: Path) -> dict:
    if not ffprobe:
        return {"duration_seconds": None, "streams": None}
    result = _run(
        [ffprobe, "-v", "error", "-show_entries",
         "format=duration:stream=codec_type,codec_name,width,height",
         "-of", "json", str(path)], timeout=60)
    if result.returncode != 0:
        return {"duration_seconds": None, "streams": None}
    try:
        data = json.loads(result.stdout)
    except ValueError:
        return {"duration_seconds": None, "streams": None}
    duration = (data.get("format") or {}).get("duration")
    return {
        "duration_seconds": round(float(duration), 3) if duration else None,
        "streams": data.get("streams"),
    }


def _check_image_decodable(ffmpeg: str, image: Path, index: int) -> None:
    """Imagem corrompida faz o ffmpeg travar em loop: prova antes."""
    ffprobe = find_ffprobe(ffmpeg)
    if not ffprobe:
        return
    result = _run(
        [ffprobe, "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height", "-of", "csv=p=0",
         str(image)], timeout=30)
    dims = (result.stdout or "").strip()
    if result.returncode != 0 or not dims or ",0" in dims:
        raise MediaError(
            f"Imagem do slide {index + 1} inválida ou corrompida.")


def _run_encode(command: list[str], *, timeout: int):
    """Roda um encode do ffmpeg rotulando a falha como de encoder."""
    try:
        return _run(command, timeout=timeout)
    except MediaError as exc:
        raise _EncoderExecutionError(str(exc)) from exc


def build_slideshow(settings: Settings, *, job_id: int, input_dir: Path,
                    spec: dict) -> dict:
    """Monta o MP4 de verdade. Levanta MediaUnavailable/MediaError.

    Usa ``h264_nvenc`` (GPU) quando detectado; sem NVENC, ou se ele
    falhar codificando, remonta uma única vez com ``libx264`` (CPU).
    O retorno prova o encoder usado: ``video_encoder``,
    ``encoder_hardware`` e ``encoder_fallback_reason`` (motivo honesto
    do CPU, ``None`` quando a GPU codificou).
    """
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise MediaUnavailable(capabilities()["video"]["reason"])
    detected = detect_video_encoder(ffmpeg)
    encoder = detected["video_encoder"]
    try:
        built = _build_slideshow_with_encoder(
            settings, job_id=job_id, input_dir=input_dir, spec=spec,
            ffmpeg=ffmpeg, encoder=encoder)
    except _EncoderExecutionError as gpu_exc:
        if encoder != VIDEO_ENCODER_GPU:
            raise
        # NVENC listado mas falhou na execução (driver, GPU ocupada,
        # sessão esgotada): uma remontagem completa em CPU, registrada.
        jobs_service.update_job(
            job_id, status="running", progress=10,
            stage=f"{VIDEO_ENCODER_GPU} falhou; remontando com "
                  f"{VIDEO_ENCODER_CPU} (CPU)")
        try:
            built = _build_slideshow_with_encoder(
                settings, job_id=job_id, input_dir=input_dir, spec=spec,
                ffmpeg=ffmpeg, encoder=VIDEO_ENCODER_CPU)
        except MediaError as cpu_exc:
            raise MediaError(
                f"{cpu_exc} (após falha do {VIDEO_ENCODER_GPU}: "
                f"{gpu_exc})") from cpu_exc
        built.update({
            "video_encoder": VIDEO_ENCODER_CPU,
            "encoder_hardware": "cpu",
            "encoder_fallback_reason": (
                f"{VIDEO_ENCODER_GPU} detectado, mas falhou na "
                f"execução ({str(gpu_exc)[:300]}); vídeo remontado "
                f"com {VIDEO_ENCODER_CPU} (CPU)."),
        })
        return built
    built.update({
        "video_encoder": encoder,
        "encoder_hardware": detected["encoder_hardware"],
        "encoder_fallback_reason": detected["encoder_fallback_reason"],
    })
    return built


def _build_slideshow_with_encoder(settings: Settings, *, job_id: int,
                                  input_dir: Path, spec: dict,
                                  ffmpeg: str, encoder: str) -> dict:
    """Montagem completa (segmentos + final) com um encoder só."""
    encoder_args = _encoder_args(encoder)
    slides = [dict(s) for s in spec["slides"]]  # cópia: retry não acumula
    width, height = VIDEO_FORMATS[spec["format"]]
    font = find_font()
    work = input_dir / "work"
    work.mkdir(parents=True, exist_ok=True)

    # Áudio ANTES dos segmentos: narração pedida sem TTS falha rápido
    # (sem gastar encode) e a duração real da voz estende o último
    # slide — antes a narração longa era cortada em silêncio no -t.
    audio_path: Path | None = None
    audio_source = None
    audio_seconds = None
    if spec.get("audio_file"):
        audio_path = input_dir / spec["audio_file"]
        audio_source = "artifact"
        audio_seconds = _probe_video(
            find_ffprobe(ffmpeg), audio_path)["duration_seconds"]
    elif (spec.get("narration_text") or "").strip():
        # Narração pedida e TTS indisponível = falha honesta + reembolso,
        # nunca vídeo mudo fingindo que narrou.
        jobs_service.update_job(job_id, status="running", progress=8,
                                stage="Sintetizando a narração")
        narration = synthesize_tts(spec["narration_text"])
        audio_path = work / "narracao.wav"
        audio_path.write_bytes(narration["wav"])
        audio_source = f"tts:{narration['provider']}"
        audio_seconds = narration.get("duration_seconds")
    total_seconds = sum(float(s["seconds"]) for s in slides)
    if audio_seconds and audio_seconds > total_seconds and slides:
        extra = min(audio_seconds - total_seconds,
                    VIDEO_MAX_TOTAL_SECONDS - total_seconds)
        if extra > 0:
            slides[-1]["seconds"] = float(slides[-1]["seconds"]) + extra
            total_seconds += extra

    caption_renderer = None
    captions_burned = False
    caption_fallback_reason = None
    segments: list[Path] = []
    for index, slide in enumerate(slides):
        jobs_service.update_job(
            job_id, status="running",
            progress=10 + int(60 * index / max(1, len(slides))),
            stage=f"Montando slide {index + 1}/{len(slides)}")
        seconds = float(slide["seconds"])
        segment = work / f"segmento-{index:03d}.mp4"
        filters = [
            f"scale={width}:{height}:force_original_aspect_ratio=decrease",
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2",
            "setsar=1", "fps=30", "format=yuv420p",
        ]
        caption = (slide.get("caption") or "").strip()
        image_name = slide.get("image_file")
        source_image = input_dir / image_name if image_name else None
        if source_image is not None:
            _check_image_decodable(ffmpeg, source_image, index)
        rendered = None
        if caption:
            # Legenda via Pillow primeiro: independe de drawtext/
            # libfreetype e do escape de caminho de fonte no Windows
            # (causa provável de todo vídeo legendado falhar na VM).
            rendered = render_caption_png(
                source_image, caption, width, height,
                slide.get("background") or "0x101828",
                work / f"slide-{index:03d}.png")
            if rendered is not None:
                caption_renderer = caption_renderer or "pillow"
                captions_burned = True
            elif font and "drawtext" in detect_filters(ffmpeg):
                caption_file = work / f"legenda-{index:03d}.txt"
                caption_file.write_text(_wrap_caption(caption, width),
                                        encoding="utf-8")
                fontsize = max(28, width // 34)
                filters.append(
                    "drawtext=fontfile='{font}':textfile='{text}':"
                    "expansion=none:fontsize={size}:fontcolor=white:"
                    "borderw=2:bordercolor=black@0.6:box=1:"
                    "boxcolor=black@0.55:boxborderw=14:line_spacing=8:"
                    "x=(w-text_w)/2:y=h-text_h-48".format(
                        font=_escape_filter_path(font),
                        text=_escape_filter_path(str(caption_file)),
                        size=fontsize))
                caption_renderer = caption_renderer or "ffmpeg-drawtext"
                captions_burned = True
            else:
                # Sem Pillow/fonte e sem drawtext: o vídeo sai SEM
                # legenda queimada, declarado no resultado — nunca
                # falha o vídeo inteiro nem finge que legendou.
                caption_fallback_reason = (
                    "Legenda não queimada: sem Pillow/fonte e o ffmpeg "
                    "não lista o filtro drawtext (libfreetype). Defina "
                    "PANDORA_MEDIA_FONT e instale Pillow, ou use um "
                    "ffmpeg com libfreetype.")
        if rendered is not None:
            command = [ffmpeg, "-y", "-loop", "1", "-t", str(seconds),
                       "-i", str(rendered)]
        elif source_image is not None:
            command = [ffmpeg, "-y", "-loop", "1", "-t", str(seconds),
                       "-i", str(source_image)]
        else:
            color = slide.get("background") or "0x101828"
            command = [ffmpeg, "-y", "-f", "lavfi", "-i",
                       f"color=c={color}:s={width}x{height}:r=30:"
                       f"d={seconds}"]
        command += ["-vf", ",".join(filters), "-t", str(seconds),
                    "-an", *encoder_args, str(segment)]
        result = _run_encode(
            command, timeout=min(600, 120 + int(seconds * 10)))
        if result.returncode != 0 or not segment.is_file():
            raise _EncoderExecutionError(
                f"ffmpeg ({encoder}) falhou no slide {index + 1}: "
                + (result.stderr or "")[-500:])
        segments.append(segment)

    jobs_service.update_job(job_id, status="running", progress=75,
                            stage="Juntando slides e áudio")
    concat_list = work / "concat.txt"
    concat_list.write_text(
        "".join(f"file '{seg.as_posix()}'\n" for seg in segments),
        encoding="utf-8")
    output = work / "video.mp4"

    command = [ffmpeg, "-y", "-f", "concat", "-safe", "0",
               "-i", str(concat_list)]
    if audio_path is not None:
        command += ["-i", str(audio_path)]
    else:
        command += ["-f", "lavfi", "-i",
                    "anullsrc=channel_layout=stereo:sample_rate=44100"]
        audio_source = "silent"
    command += [
        "-filter_complex", "[1:a]apad[aout]",
        "-map", "0:v", "-map", "[aout]",
        "-t", str(total_seconds),
        *encoder_args, "-r", "30",
        "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2",
        "-movflags", "+faststart", str(output),
    ]
    result = _run_encode(command, timeout=1200)
    if result.returncode != 0 or not output.is_file() \
            or output.stat().st_size == 0:
        raise _EncoderExecutionError(
            f"ffmpeg ({encoder}) falhou na montagem final: "
            + (result.stderr or "")[-500:])
    data = output.read_bytes()
    if data[4:8] != b"ftyp":
        raise _EncoderExecutionError(
            f"Saída do ffmpeg ({encoder}) não é um MP4 válido "
            "(sem ftyp).")
    probe = _probe_video(find_ffprobe(ffmpeg), output)
    return {
        "mp4": data, "size_bytes": len(data),
        "duration_seconds": probe["duration_seconds"],
        "streams": probe["streams"], "slides": len(slides),
        "format": spec["format"], "width": width, "height": height,
        "audio_source": audio_source, "provider": "ffmpeg",
        "captions_burned": captions_burned,
        "caption_renderer": caption_renderer,
        "caption_fallback_reason": caption_fallback_reason,
    }


def execute_video_job(settings: Settings, job_id: int, payload: dict) -> None:
    """Executa o job de vídeo (thread do router). Reembolsa em falha."""
    user_id = payload["user_id"]
    workspace_id = payload["workspace_id"]
    input_dir = Path(payload["input_dir"])
    try:
        user = db.query_one("SELECT * FROM users WHERE id = ?", (user_id,))
        if user is None:
            raise MediaError("Usuário do job não existe mais.")
        spec = json.loads((input_dir / "spec.json").read_text("utf-8"))
        with governor.slot("media", settings.data_dir, timeout=120,
                           caller="media_video_render", ceiling=3):
            built = build_slideshow(settings, job_id=job_id,
                                    input_dir=input_dir, spec=spec)
        jobs_service.update_job(job_id, status="running", progress=92,
                                stage="Salvando o vídeo")
        title = spec.get("title") or "Vídeo Pandora Astra"
        artifact_id, _ = save_media_artifact(
            settings, user, workspace_id, "video", f"{title}.mp4",
            built.pop("mp4"), "mp4")
        result = {
            "artifact_id": artifact_id,
            "download_url": f"/api/v1/media/download/{artifact_id}",
            "title": title, **built,
        }
        if jobs_service.finish_job(job_id, "completed",
                                   f"Vídeo pronto: {title}", result=result):
            record_usage(user_id, workspace_id, "media_video_done", 0,
                         {"job_id": job_id, "artifact_id": artifact_id,
                          "size_bytes": built["size_bytes"],
                          "duration_seconds": built["duration_seconds"],
                          "audio_source": built["audio_source"],
                          # Prova do encoder realmente usado (GPU/CPU e
                          # motivo do fallback, quando houve).
                          "video_encoder": built["video_encoder"],
                          "encoder_hardware": built["encoder_hardware"],
                          "encoder_fallback_reason":
                              built["encoder_fallback_reason"]})
    except Exception as exc:  # falha real → status + reembolso único
        if jobs_service.finish_job(job_id, "failed", str(exc)[:300],
                                   error=str(exc)[:500]):
            record_usage(user_id, workspace_id, "media_video_refund", -1,
                         {"job_id": job_id, "reason": str(exc)[:200]})
    finally:
        shutil.rmtree(input_dir, ignore_errors=True)
