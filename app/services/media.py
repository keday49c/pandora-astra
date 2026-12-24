"""Mídia real (v0.7): voz (TTS), transcrição e vídeo slideshow.

Honestidade operacional — nada aqui simula resultado:

* TTS local de verdade, nesta ordem no modo ``auto``:
  1. SAPI do Windows (System.Speech) quando rodando no Windows — na VM
     Azure há voz pt-BR instalada (Microsoft Maria Desktop, provado por
     enumeração somente leitura em 2026-12-23). Gera WAV local, sem rede.
  2. Piper (binário + modelo .onnx configurados por ambiente).
  ``edge-tts`` NÃO entra no ``auto``: ele envia o texto ao serviço online
  da Microsoft. Só é usado se ``PANDORA_TTS_PROVIDER=edge_tts`` for
  definido explicitamente; a resposta rotula ``local=false``.
  Sem provedor: ``MediaUnavailable`` (503) com o motivo e a instrução de
  fallback do frontend (speechSynthesis do navegador, rotulado).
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
  PANDORA_TTS_PROVIDER=auto|sapi|piper|edge_tts|none
  PANDORA_SAPI_VOICE, PANDORA_PIPER_PATH, PANDORA_PIPER_MODEL,
  PANDORA_EDGE_TTS_PATH, PANDORA_EDGE_TTS_VOICE,
  PANDORA_WHISPER_PATH, PANDORA_WHISPER_MODEL, PANDORA_WHISPER_CLI_MODEL,
  PANDORA_FFMPEG_PATH, PANDORA_FFPROBE_PATH, PANDORA_MEDIA_FONT.
"""
from __future__ import annotations

import base64
import binascii
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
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


def _encoder_args(encoder: str) -> list[str]:
    """Argumentos de encode H.264 por encoder (qualidade equivalente)."""
    if encoder == VIDEO_ENCODER_GPU:
        # p4 = preset equilibrado do NVENC; VBR com CQ 21 ≈ CRF 20 do x264.
        return ["-c:v", VIDEO_ENCODER_GPU, "-preset", "p4",
                "-rc", "vbr", "-cq", "21", "-b:v", "0",
                "-pix_fmt", "yuv420p"]
    return ["-c:v", VIDEO_ENCODER_CPU, "-preset", "veryfast",
            "-crf", "20", "-pix_fmt", "yuv420p"]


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


def _piper() -> tuple[str, str] | None:
    binary = _env("PANDORA_PIPER_PATH") or shutil.which("piper") or ""
    model = _env("PANDORA_PIPER_MODEL")
    if binary and model and Path(binary).is_file() and Path(model).is_file():
        return binary, model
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
    """(provedor efetivo ou None, motivo quando indisponível)."""
    mode = (_env("PANDORA_TTS_PROVIDER") or "auto").lower()
    if mode == "none":
        return None, ("TTS do servidor desligado "
                      "(PANDORA_TTS_PROVIDER=none). O frontend deve usar "
                      "speechSynthesis do navegador, rotulado como voz "
                      "do navegador.")
    if mode == "sapi":
        if _sapi_available():
            return "sapi", ""
        return None, "SAPI só existe no Windows e este servidor não é Windows."
    if mode == "piper":
        if _piper():
            return "piper", ""
        return None, ("Piper não configurado: defina PANDORA_PIPER_PATH e "
                      "PANDORA_PIPER_MODEL (modelo .onnx) existentes.")
    if mode == "edge_tts":
        if _edge_tts_binary():
            return "edge_tts", ""
        return None, "edge-tts não encontrado (PANDORA_EDGE_TTS_PATH/PATH)."
    if mode != "auto":
        return None, f"PANDORA_TTS_PROVIDER inválido: {mode!r}."
    # auto = somente provedores locais, nunca rede sem opt-in explícito.
    if _sapi_available():
        return "sapi", ""
    if _piper():
        return "piper", ""
    return None, (
        "Nenhum TTS local disponível neste servidor (sem SAPI/Windows e "
        "sem Piper configurado). Instale o Piper + voz pt-BR ou defina "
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
    return {
        "tts": {
            "available": provider is not None,
            "provider": provider,
            "local": provider in ("sapi", "piper"),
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
        "  content, storage_path, version, created_at, updated_at)"
        " VALUES (?, ?, NULL, NULL, ?, ?, NULL, ?, 1, ?, ?)",
        (workspace_id, user["id"], artifact_type, name,
         relative.as_posix(), now, now),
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


def _tts_piper(text: str, voice: str, rate: int, lang: str) -> tuple[bytes, str]:
    found = _piper()
    if not found:
        raise MediaUnavailable(tts_provider()[1])
    binary, model = found
    with tempfile.TemporaryDirectory(prefix="pandora-tts-") as tmp:
        out_file = Path(tmp) / "voz.wav"
        result = _run([binary, "--model", model, "--output_file",
                       str(out_file)], timeout=180, stdin_text=text)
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
    """Sintetiza WAV real. Retorna bytes + provedor/voz/local."""
    clean = (text or "").strip()
    if not clean:
        raise MediaError("Texto vazio para sintetizar.")
    if len(clean) > TTS_MAX_CHARS:
        raise MediaError(f"Texto acima de {TTS_MAX_CHARS} caracteres.")
    provider, reason = tts_provider()
    if provider is None:
        raise MediaUnavailable(reason)
    fn = {"sapi": _tts_sapi, "piper": _tts_piper,
          "edge_tts": _tts_edge}[provider]
    data, used_voice = fn(clean, voice, rate, lang)
    return {
        "wav": data, "provider": provider,
        "local": provider in ("sapi", "piper"), "voice": used_voice,
        "duration_seconds": wav_duration_seconds(data),
    }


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
    slides = spec["slides"]
    width, height = VIDEO_FORMATS[spec["format"]]
    total_seconds = sum(float(s["seconds"]) for s in slides)
    font = find_font()
    has_caption = any((s.get("caption") or "").strip() for s in slides)
    if has_caption and not font:
        raise MediaError(
            "Há legendas mas nenhuma fonte foi encontrada para o ffmpeg "
            "(defina PANDORA_MEDIA_FONT com um .ttf).")

    work = input_dir / "work"
    work.mkdir(parents=True, exist_ok=True)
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
        if caption:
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
        image_name = slide.get("image_file")
        if image_name:
            _check_image_decodable(ffmpeg, input_dir / image_name, index)
            command = [ffmpeg, "-y", "-loop", "1", "-t", str(seconds),
                       "-i", str(input_dir / image_name)]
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

    audio_path: Path | None = None
    audio_source = None
    if spec.get("audio_file"):
        audio_path = input_dir / spec["audio_file"]
        audio_source = "artifact"
    elif (spec.get("narration_text") or "").strip():
        # Narração pedida e TTS indisponível = falha honesta + reembolso,
        # nunca vídeo mudo fingindo que narrou.
        narration = synthesize_tts(spec["narration_text"])
        audio_path = work / "narracao.wav"
        audio_path.write_bytes(narration["wav"])
        audio_source = f"tts:{narration['provider']}"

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
