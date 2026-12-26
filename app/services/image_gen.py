"""Geração de imagem local SDXL na GPU A10 da VM (Pandora Astra v0.6).

Provado na VM em 2026-12-23 (STATUS.md): SDXL-base-1.0 em F:\\GaiaModels
(somente leitura), torch/diffusers instalados, 1024x1024 com load ~7,3s +
geração ~9,4s, pico de VRAM ~10,73 GB, custo marginal ~R$0 (sem
deployment de imagem no Azure; FLUX/DALL·E custariam ~R$0,23-0,25/img).

Desenho (mesmo padrão do Builder assíncrono v0.4.1):
- POST enfileira job persistido (kind='image_generation') e responde 202;
  progresso por marcos REAIS: 0 na fila → 10 preparando → 20 carregando
  modelo → 25..90 pelos steps reais do SDXL → 95 gravando → 100 pronto.
- Fila de GPU: 1 geração por vez (semáforo próprio) + slot 'render' do
  Resource Governor para contabilidade/proteção do interativo. Dentro
  da geração, BATCH de verdade (cenas do vídeo IA numa chamada só do
  pipeline; CUDA OOM divide o batch e registra).
- Worker persistente (app/image_worker.py --serve): SDXL fp16 residente
  na VRAM da A10 (24 GB) e pesos no page cache da RAM — sem reload de
  ~7,3s por imagem, sem trava de RAM/VRAM (David, 2026-12-24).
  Timeout/crash mata e respawna o filho sem derrubar a API; idle
  unload só se PANDORA_IMAGE_WORKER_IDLE_SECONDS > 0 (padrão: residente).
- Resolução alta: hires img2img SDXL 1,5x no worker (detalhe real,
  rotulado); Lanczos configurável é só o fallback rotulado.
- Cada resultado traz os números medidos: VRAM pico/reservada/total,
  RAM do worker, batch, model_cached, load/generation seconds.
- Cota diária por plano (kind 'image_generation' no ledger), reservada
  ao enfileirar e reembolsada UMA vez em falha
  ('image_generation_refund'), igual ao Builder.
- Modelo/GPU indisponível = 503 honesto ANTES de reservar cota/criar
  job. NUNCA imagem falsa, placeholder ou template disfarçado.

Configuração por ambiente (lida a cada chamada; config.py não foi
tocado nesta frente — o coordenador pode promover p/ Settings depois):
- PANDORA_IMAGE_ENABLED=1            (0 desliga com 503 honesto)
- PANDORA_IMAGE_MODEL_DIR=F:\\GaiaModels\\SDXL-base-1.0
                                     (confirmar a pasta exata na VM)
- PANDORA_IMAGE_PYTHON=<python>      (o que tem torch/diffusers;
                                      padrão: o Python do servidor)
- PANDORA_IMAGE_TIMEOUT_SECONDS=300
- PANDORA_IMAGE_GPU_WAIT_SECONDS=120 (espera máx. na fila p/ uso
                                     embutido, ex. capa de jogo;
                                     além disso, fallback do chamador)
- PANDORA_IMAGE_DAILY_LIMIT=N        (override operacional/teste)
- PANDORA_IMAGE_VAE_FP32=1           (só se a prova mostrar NaN/preto)
- PANDORA_IMAGE_BATCH_MAX=8          (teto do batch; OOM divide)
- PANDORA_IMAGE_HIRES=1              (0 desliga o hires img2img 1,5x)
- PANDORA_IMAGE_HIRES_FACTOR=1.5     (1,0..2,0)
- PANDORA_IMAGE_UPSCALE_FACTOR=2     (Lanczos fallback, 1..4)
- PANDORA_IMAGE_WORKER_PERSISTENT=1  (0 = processo por geração)
- PANDORA_IMAGE_WORKER_IDLE_SECONDS=0 (0 = modelo sempre residente)

Motores (2026-12-24, seleção por modo; um residente por vez no worker):
- mode=speed   -> FLUX.2 Klein 4B (black-forest-labs/FLUX.2-klein-4B,
  Flux2KleinPipeline bf16, 4 steps) em
  F:\\PandoraAstra\\models\\FLUX.2-klein-4B
  (PANDORA_IMAGE_FLUX_DIR). Também edita (multi-referência).
- mode=quality -> Qwen-Image-2512 FP8 (Qwen/Qwen-Image-2512 oficial
  BF16 safetensors; transformer FP8 weight-only torchao no load,
  QwenImagePipeline, 50 steps/true_cfg 4) em
  F:\\PandoraAstra\\models\\Qwen-Image-2512 (PANDORA_IMAGE_QWEN_DIR).
- mode=edit    -> Qwen-Image-Edit-2511 FP8 (Qwen/Qwen-Image-Edit-2511,
  QwenImageEditPlusPipeline, 40 steps/true_cfg 4) em
  F:\\PandoraAstra\\models\\Qwen-Image-Edit-2511
  (PANDORA_IMAGE_QWEN_EDIT_DIR). Exige imagem de entrada.
- mode=auto    -> edit se houver imagem de entrada, senão quality.
- Fallback ROTULADO (PANDORA_IMAGE_FALLBACK=1): quality -> FLUX ->
  SDXL; speed -> SDXL; edit -> FLUX -> SDXL img2img. O resultado
  declara requested_engine/engine/fallback_reason; nunca finge o
  motor pedido. Sem nenhum motor: 503 honesto, sem cota/job.
- Venv isolado dos motores: F:\\PandoraAstra\\image-venv
  (PANDORA_IMAGE_ENGINES_PYTHON; PANDORA_IMAGE_PYTHON tem prioridade).
  Instalador: infrastructure/windows/Install-ImageModels.ps1.
- FP8 de terceiros pré-quantizado foi rejeitado (exige pickle
  use_safetensors=False); pesos só oficiais safetensors, FP8 local.
  Na A10 (Ampere sm_86, sem FP8 tensor cores) FP8 economiza VRAM e
  dequantiza p/ bf16: qualidade máxima, velocidade sem promessa FP8.
- Cota: mesmo ledger/cota diária p/ todos os motores e edição;
  Free = amostra (5/dia, mesma qualidade, limite de quantidade).
"""
from __future__ import annotations

import json
import os
import queue
import random
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from .. import db
from ..config import Settings
from . import governor
from . import jobs as jobs_service
from .quotas import (
    QuotaExceeded,
    daily_ai_limit,
    plan_for_user,
    record_usage,
    storage_used_bytes,
    used_today_kind, effective_plan_id)

KIND = "image_generation"
MODEL_NAME = "SDXL-base-1.0 (local, GPU A10)"
# Negativo forte (2026-12-24, David: "imagem não ultra-realista"): o
# anterior era curto e deixava passar mão deformada, pele plástica,
# CGI/cartoon em pedido realista e artefato de compressão.
DEFAULT_NEGATIVE = (
    "blurry, low quality, low-res, deformed, distorted, disfigured, "
    "bad anatomy, extra fingers, missing fingers, fused fingers, "
    "extra limbs, mutated hands, poorly drawn face, asymmetrical eyes, "
    "plastic skin, waxy skin, CGI, 3d render, cartoon, illustration, "
    "painting, drawing, anime, oversaturated, overexposed, underexposed, "
    "grainy, noisy, jpeg artifacts, watermark, text, letters, logo, "
    "signature, frame, border, duplicate, cropped, out of frame"
)
# Qualidade padrão (David: GPT-6.3 + GPU no máximo, sem output básico).
# Steps 38/guidance 6.5: SDXL-base rende detalhe sem "queimar" como
# guidance 7+ em 28 steps. Pedido explícito do usuário continua valendo.
DEFAULT_STEPS = 38
DEFAULT_GUIDANCE = 6.5
# Preset fotográfico anexado ao prompt final (dirigido ou não) quando o
# pedido é realista e o prompt ainda não traz termos de fotorrealismo.
PHOTO_PRESET = (
    "ultra-realistic photograph, photorealistic, shot on a full-frame "
    "DSLR with an 85mm lens, natural skin texture with visible pores, "
    "sharp focus, intricate detail, cinematic lighting, soft shadows, "
    "rich color grading, 8k uhd, masterpiece"
)
# Pedido estilizado não vira foto à força: só reforço de qualidade.
STYLE_PRESET = (
    "masterpiece, ultra-detailed, sharp focus, cinematic lighting, "
    "rich colors, high quality"
)
_NON_PHOTO_HINTS = (
    "anime", "cartoon", "desenho", "ilustra", "illustration", "logo",
    "ícone", "icone", "icon", "pixel art", "aquarela", "watercolor",
    "pintura", "painting", "vetor", "vector", "emoji", "sticker",
    "adesivo", "3d render", "render 3d", "cgi", "clay", "massinha",
)
_PHOTO_TERMS = ("photorealistic", "ultra-realistic", "ultra realistic",
                "fotorrealista", "ultra-realista", "ultra realista")

# Cota diária de imagens por plano. Free = amostra do potencial
# (David, 2026-12-24): 5/dia, qualidade igual; limite é de quantidade.
IMAGE_DAILY_LIMITS = {
    "free": 5,
    "starter": 10,
    "creator": 30,
    "pro": 100,
    "ultra": 300,
    "business": 1000,
}

# Tamanhos nativos do SDXL (buckets treinados); width/height livres
# também são aceitos dentro da validação de resolve_size().
SIZE_PRESETS = {
    "1024x1024": (1024, 1024),
    "1152x896": (1152, 896),
    "896x1152": (896, 1152),
    "1216x832": (1216, 832),
    "832x1216": (832, 1216),
    "1344x768": (1344, 768),
    "768x1344": (768, 1344),
    # Tamanhos que o frontend oferecia e o backend recusava com 422
    # (retrato/paisagem nunca geravam): aceitos por compatibilidade.
    "768x1024": (768, 1024),
    "1024x768": (1024, 768),
    # Razões oficiais Qwen-Image-2512 / FLUX.2 Klein.
    "1328x1328": (1328, 1328),
    "1664x928": (1664, 928),
    "928x1664": (928, 1664),
    "1472x1104": (1472, 1104),
    "1104x1472": (1104, 1472),
    "1584x1056": (1584, 1056),
    "1056x1584": (1056, 1584),
}

# Registro de motores/modos (espelha app/image_worker.py ENGINES).
ENGINES = {
    "flux2-klein-4b": {
        "mode": "speed", "label": "Rápido · FLUX.2 Klein 4B",
        "model": "FLUX.2 Klein 4B (black-forest-labs, Apache-2.0)",
        "repo": "black-forest-labs/FLUX.2-klein-4B",
        "pipeline": "Flux2KleinPipeline", "license": "Apache-2.0",
        "env_dir": "PANDORA_IMAGE_FLUX_DIR",
        "default_dir": r"F:\PandoraAstra\models\FLUX.2-klein-4B",
        "steps": 4, "guidance": 1.0, "true_cfg": None,
        "steps_range": (1, 20), "guidance_range": (0.0, 10.0),
        "max_side": 1664, "max_area": 1328 * 1328,
        "default_size": (1024, 1024), "timeout": 600, "batch_max": 4,
        "edit": True,
    },
    "qwen-image-2512-fp8": {
        "mode": "quality", "label": "Qualidade máxima · Qwen-Image-2512 FP8",
        "model": "Qwen-Image-2512 FP8 (Qwen oficial, Apache-2.0)",
        "repo": "Qwen/Qwen-Image-2512",
        "pipeline": "QwenImagePipeline", "license": "Apache-2.0",
        "env_dir": "PANDORA_IMAGE_QWEN_DIR",
        "default_dir": r"F:\PandoraAstra\models\Qwen-Image-2512",
        "steps": 50, "guidance": 1.0, "true_cfg": 4.0,
        "steps_range": (10, 80), "guidance_range": (0.0, 10.0),
        "max_side": 1664, "max_area": 1328 * 1328,
        "default_size": (1328, 1328), "timeout": 3600, "batch_max": 2,
        "edit": False,
    },
    "qwen-image-edit-2511-fp8": {
        "mode": "edit", "label": "Edição · Qwen-Image-Edit-2511 FP8",
        "model": "Qwen-Image-Edit-2511 FP8 (Qwen oficial, Apache-2.0)",
        "repo": "Qwen/Qwen-Image-Edit-2511",
        "pipeline": "QwenImageEditPlusPipeline", "license": "Apache-2.0",
        "env_dir": "PANDORA_IMAGE_QWEN_EDIT_DIR",
        "default_dir": r"F:\PandoraAstra\models\Qwen-Image-Edit-2511",
        "steps": 40, "guidance": 1.0, "true_cfg": 4.0,
        "steps_range": (10, 80), "guidance_range": (0.0, 10.0),
        "max_side": 1664, "max_area": 1328 * 1328,
        "default_size": (1024, 1024), "timeout": 3600, "batch_max": 1,
        "edit": True,
    },
    "sdxl": {
        "mode": "sdxl", "label": "Fallback · SDXL-base-1.0",
        "model": MODEL_NAME, "repo": "stabilityai/stable-diffusion-xl-base-1.0",
        "pipeline": "StableDiffusionXLPipeline", "license": "OpenRAIL++",
        "env_dir": "PANDORA_IMAGE_MODEL_DIR",
        "default_dir": r"F:\GaiaModels\SDXL-base-1.0",
        "steps": DEFAULT_STEPS, "guidance": DEFAULT_GUIDANCE,
        "true_cfg": None, "steps_range": (10, 50),
        "guidance_range": (1.0, 15.0), "max_side": 1536,
        "max_area": 1536 * 1024, "default_size": (1024, 1024),
        "timeout": 300, "batch_max": 8, "edit": True,
    },
}
MODE_ENGINE = {"speed": "flux2-klein-4b", "quality": "qwen-image-2512-fp8",
               "edit": "qwen-image-edit-2511-fp8", "sdxl": "sdxl"}
_MODE_ALIASES = {"fast": "speed", "flux": "speed", "max": "quality",
                 "qwen": "quality", "qwen-edit": "edit",
                 "flux2-klein-4b": "speed",
                 "qwen-image-2512-fp8": "quality",
                 "qwen-image-edit-2511-fp8": "edit"}


def resolve_mode(requested: str | None, *, has_input: bool = False) -> str:
    """Modo efetivo: auto = edit com imagem, quality sem imagem."""
    mode = (requested or "auto").strip().lower()
    mode = _MODE_ALIASES.get(mode, mode)
    if mode == "auto":
        return "edit" if has_input else "quality"
    if mode not in MODE_ENGINE:
        raise ValueError(
            "mode inválido. Use: auto, speed (FLUX.2 Klein 4B), "
            "quality (Qwen-Image-2512 FP8), edit "
            "(Qwen-Image-Edit-2511 FP8) ou sdxl (fallback).")
    if mode == "edit" and not has_input:
        raise ValueError(
            "mode=edit exige uma imagem de entrada (upload em "
            "POST /api/v1/images/edit ou source_job_id de uma imagem sua).")
    if mode == "quality" and has_input:
        return "edit"  # qualidade máxima com imagem = edição Qwen
    return mode


def fallback_chain(mode: str) -> list[str]:
    """Motores tentados em ordem; o usado é sempre rotulado."""
    if _env("PANDORA_IMAGE_FALLBACK", "1") in ("0", "false", "nao", "não"):
        return [MODE_ENGINE[mode]]
    return {
        "quality": ["qwen-image-2512-fp8", "flux2-klein-4b", "sdxl"],
        "speed": ["flux2-klein-4b", "sdxl"],
        "edit": ["qwen-image-edit-2511-fp8", "flux2-klein-4b", "sdxl"],
        "sdxl": ["sdxl"],
    }[mode]


def apply_quality_preset(prompt: str) -> tuple[str, str | None]:
    """Anexa o preset de qualidade ao prompt final, sem duplicar.

    Retorna (prompt_final, preset_aplicado|None). Pedido realista ganha
    o preset fotográfico ultra-realista/cinematográfico; pedido
    estilizado (anime, logo, ilustração...) ganha só o reforço genérico
    — nunca força foto onde o usuário pediu outro estilo. Se o prompt
    (ex.: já dirigido pelo GPT-6.3) já traz fotorrealismo, não mexe.
    """
    clean = (prompt or "").strip()
    lowered = clean.lower()
    if any(term in lowered for term in _PHOTO_TERMS):
        return clean, None
    if any(hint in lowered for hint in _NON_PHOTO_HINTS):
        preset, label = STYLE_PRESET, "qualidade-cinematografica"
    else:
        preset, label = PHOTO_PRESET, "foto-ultra-realista"
    if "masterpiece" in lowered and "ultra-detailed" in lowered:
        return clean, None
    return f"{clean}, {preset}"[:2000], label


def upscale_factor() -> float:
    try:
        return max(1.0, min(4.0, float(
            _env("PANDORA_IMAGE_UPSCALE_FACTOR", "2"))))
    except ValueError:
        return 2.0


def upscale_png_2x(path: Path) -> dict:
    """Upscale Lanczos (fator configurável) — ROTULADO, não é IA.

    É o FALLBACK quando o hires img2img SDXL do worker não rodou:
    entrega arquivo maior e o resultado declara método/dimensões.
    Sem Pillow ou com PANDORA_IMAGE_UPSCALE=0: motivo, sem tocar.
    """
    if _env("PANDORA_IMAGE_UPSCALE", "1") in ("0", "false", "nao", "não"):
        return {"applied": False, "method": None, "ai_upscale": False,
                "reason": "upscale desligado (PANDORA_IMAGE_UPSCALE=0)"}
    try:
        from PIL import Image
    except ImportError:
        return {"applied": False, "method": None, "ai_upscale": False,
                "reason": "Pillow indisponível neste servidor; imagem "
                          "entregue na resolução nativa do SDXL"}
    factor = upscale_factor()
    try:
        with Image.open(path) as image:
            image.load()
            original = (image.width, image.height)
            enlarged = image.convert("RGB").resize(
                (round(original[0] * factor),
                 round(original[1] * factor)), Image.LANCZOS)
        tmp = path.with_suffix(".upscale.png")
        enlarged.save(tmp, format="PNG", optimize=True)
        tmp.replace(path)
    except Exception as exc:  # upscale nunca derruba a imagem gerada
        return {"applied": False, "method": None, "ai_upscale": False,
                "reason": f"upscale falhou ({type(exc).__name__}); imagem "
                          "entregue na resolução nativa do SDXL"}
    label = f"{factor:g}x"
    return {"applied": True, "method": f"pillow-lanczos-{label}",
            "ai_upscale": False, "factor": factor,
            "original_width": original[0], "original_height": original[1],
            "width": enlarged.width, "height": enlarged.height}

# Fila da GPU única: 1 geração por vez em todo o servidor. Quem espera
# fica 'queued' com progresso 0 — posição real calculável pelo banco.
# TODA geração SDXL passa por este semáforo (job de imagem e capa de
# jogo do Builder): nunca duas gerações ao mesmo tempo na A10.
_gpu_semaphore = threading.BoundedSemaphore(1)
ESTIMATED_PNG_BYTES = 12 * 1024 * 1024  # pré-checagem (PNG hires 1,5x)
_ESTIMATED_PNG_BYTES = ESTIMATED_PNG_BYTES


class ImageUnavailable(Exception):
    """Modelo/GPU indisponível — vira 503 honesto, sem cota nem job."""


class GpuBusy(Exception):
    """GPU ocupada além do tempo de espera — quem chama decide o
    fallback (a capa de jogo segue procedural, sem travar o job)."""


def gpu_wait_timeout_seconds() -> float:
    """Espera máxima na fila da GPU p/ usos embutidos (capa de jogo).

    O job de imagem espera sem teto (fila própria, progresso 0); a capa
    do Builder não pode travar a criação do jogo, então espera no
    máximo isto (padrão 120s ≈ várias imagens à frente) e cai para o
    fallback procedural honesto. Override: PANDORA_IMAGE_GPU_WAIT_SECONDS.
    """
    try:
        return min(3600.0, max(
            0.0, float(_env("PANDORA_IMAGE_GPU_WAIT_SECONDS", "120"))))
    except ValueError:
        return 120.0


@contextmanager
def gpu_slot(timeout_seconds: float | None = None):
    """Ocupa a GPU única (o mesmo semáforo do job de imagem).

    ``timeout_seconds=None`` espera sem teto (job de imagem, que tem
    fila própria); com teto, levanta GpuBusy se a GPU seguir ocupada.
    """
    if timeout_seconds is None:
        _gpu_semaphore.acquire()
    elif not _gpu_semaphore.acquire(timeout=max(0.0, timeout_seconds)):
        raise GpuBusy(
            f"GPU A10 ocupada por mais de {timeout_seconds:.0f}s "
            "(fila de imagens).")
    try:
        yield
    finally:
        _gpu_semaphore.release()


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def model_dir(engine: str = "sdxl") -> Path:
    spec = ENGINES[engine]
    return Path(_env(spec["env_dir"], spec["default_dir"]))


def worker_python() -> str:
    """Python do worker multi-motor (venv isolado dos motores)."""
    explicit = _env("PANDORA_IMAGE_PYTHON")
    if explicit:
        return explicit
    engines = _env("PANDORA_IMAGE_ENGINES_PYTHON",
                   r"F:\PandoraAstra\image-venv\Scripts\python.exe")
    if Path(engines).is_file():
        return engines
    return sys.executable


def worker_script() -> Path:
    return Path(__file__).resolve().parent.parent / "image_worker.py"


def timeout_seconds(engine: str = "sdxl") -> int:
    override = _env("PANDORA_IMAGE_TIMEOUT_SECONDS")
    if override:
        try:
            return max(30, int(override))
        except ValueError:
            pass
    return ENGINES[engine]["timeout"]


def _engine_availability(settings: Settings, engine: str) -> dict:
    spec = ENGINES[engine]
    base = {"engine": engine, "mode": spec["mode"], "label": spec["label"],
            "model": spec["model"], "repo": spec["repo"],
            "pipeline": spec["pipeline"], "license": spec["license"],
            "edit": spec["edit"], "default_steps": spec["steps"],
            "default_size": f"{spec['default_size'][0]}x"
                            f"{spec['default_size'][1]}"}
    if _env("PANDORA_IMAGE_ENABLED", "1") in ("0", "false", "nao", "não"):
        return {**base, "available": False,
                "reason": "Geração de imagem desligada neste ambiente "
                          "(PANDORA_IMAGE_ENABLED=0)."}
    directory = model_dir(engine)
    base["model_dir"] = str(directory)
    if not directory.is_dir():
        return {**base, "available": False,
                "reason": f"Modelo {spec['model']} não encontrado em "
                          f"{directory}. Instale com "
                          "infrastructure/windows/Install-ImageModels.ps1 "
                          f"ou confira {spec['env_dir']}."}
    has_index = (directory / "model_index.json").is_file()
    has_weights = any(directory.rglob("*.safetensors"))
    # SDXL legado: model_index OU safetensors (como antes). Motores
    # novos: ambos (download parcial não vira "disponível").
    if engine == "sdxl":
        complete = has_index or has_weights
    else:
        complete = has_index and has_weights
    if not complete:
        return {**base, "available": False,
                "reason": f"Pasta do modelo incompleta: {directory} "
                          "(esperado model_index.json e pesos "
                          "safetensors; download incompleto?)."}
    if not worker_script().is_file():
        return {**base, "available": False,
                "reason": "Worker de imagem ausente (app/image_worker.py)."}
    python = worker_python()
    if python != sys.executable and not Path(python).is_file():
        return {**base, "available": False,
                "reason": f"Python do worker não existe: {python} "
                          "(PANDORA_IMAGE_PYTHON/PANDORA_IMAGE_ENGINES_"
                          "PYTHON deve apontar para o venv de imagem)."}
    return {**base, "available": True, "reason": None}


def engines_status(settings: Settings) -> dict:
    """Disponibilidade honesta de cada motor (sem importar torch)."""
    return {engine: _engine_availability(settings, engine)
            for engine in ENGINES}


def availability(settings: Settings, engine: str | None = None) -> dict:
    """Compatível: sem engine = SDXL (vídeo/capa); com engine = ele.

    Sempre inclui ``engines`` com o estado de todos os motores.
    """
    engines = engines_status(settings)
    state = dict(engines[engine or "sdxl"])
    state["engines"] = engines
    return state


def chain_availability(settings: Settings, mode: str) -> dict:
    """Primeiro motor disponível da cadeia do modo (+ motivos)."""
    engines = engines_status(settings)
    reasons = []
    for engine in fallback_chain(mode):
        if engines[engine]["available"]:
            return {"available": True, "engine": engine,
                    "fallback": engine != MODE_ENGINE[mode],
                    "reason": None, "engines": engines,
                    "unavailable_reasons": reasons}
        reasons.append(f"{engine}: {engines[engine]['reason']}")
    return {"available": False, "engine": None, "fallback": False,
            "reason": "Nenhum motor de imagem disponível. "
                      + " | ".join(reasons),
            "engines": engines, "unavailable_reasons": reasons}


def resolve_size(size: str | None, width: int | None,
                 height: int | None,
                 engine: str = "sdxl") -> tuple[int, int]:
    spec = ENGINES[engine]
    if width is not None or height is not None:
        if width is None or height is None:
            raise ValueError("Informe width e height juntos (ou use size).")
        w, h = int(width), int(height)
    elif size:
        key = size.strip().lower().replace(" ", "")
        if key not in SIZE_PRESETS:
            raise ValueError(
                "size inválido. Use: " + ", ".join(SIZE_PRESETS)
                + " (ou width/height).")
        w, h = SIZE_PRESETS[key]
    else:
        w, h = spec["default_size"]
    for label, value in (("width", w), ("height", h)):
        if value % 8 or not (512 <= value <= spec["max_side"]):
            raise ValueError(
                f"{label} inválido: {value} (múltiplo de 8, entre 512 e "
                f"{spec['max_side']} no motor {engine}).")
    if w * h > spec["max_area"]:
        raise ValueError(
            f"Área da imagem acima do teto do motor {engine} "
            f"({spec['max_area']} px).")
    return w, h


def edit_size_for_input(input_width: int, input_height: int,
                        engine: str) -> tuple[int, int]:
    """Tamanho de edição a partir da entrada (~1 MP, múltiplo de 16)."""
    spec = ENGINES[engine]
    scale = min(1.0, (1024 * 1024 / max(1, input_width * input_height)) ** 0.5)
    w = max(512, round(input_width * scale / 16) * 16)
    h = max(512, round(input_height * scale / 16) * 16)
    w = min(w, spec["max_side"]); h = min(h, spec["max_side"])
    while w * h > spec["max_area"]:
        w -= 16; h -= 16
    return w, h


def image_daily_limit(settings: Settings, user) -> int:
    override = _env("PANDORA_IMAGE_DAILY_LIMIT")
    if override:
        try:
            return max(0, int(override))
        except ValueError:
            pass
    limit = IMAGE_DAILY_LIMITS.get(effective_plan_id(user))
    if limit is None:  # plano futuro/desconhecido: teto de IA do plano
        limit = daily_ai_limit(settings, user)
    return limit


def check_image_quota(settings: Settings, user) -> None:
    limit = image_daily_limit(settings, user)
    if used_today_kind(user["id"], KIND) >= limit:
        plan = plan_for_user(user)
        raise QuotaExceeded(
            f"Cota diária de imagens atingida ({limit}/dia no plano "
            f"{plan['name']}). Ela renova à meia-noite (UTC).")


def images_dir(settings: Settings, user_id: int) -> Path:
    return settings.storage_dir / "images" / str(user_id)


def image_path(settings: Settings, user_id: int, job_id: int) -> Path:
    return images_dir(settings, user_id) / f"{job_id}.png"


def image_storage_used(user_id: int, settings: Settings) -> int:
    directory = images_dir(settings, user_id)
    if not directory.is_dir():
        return 0
    return sum(p.stat().st_size for p in directory.glob("*.png")
               if p.is_file())


def check_image_storage(settings: Settings, user,
                        additional_bytes: int) -> None:
    """Storage do plano contando também as imagens (quotas.storage_used_
    bytes ainda não soma images/ — coordenador: incluir lá depois)."""
    plan = plan_for_user(user)
    used = (storage_used_bytes(user["id"])
            + image_storage_used(user["id"], settings))
    if used + additional_bytes > plan["storage_bytes"]:
        raise QuotaExceeded(
            f"Limite de armazenamento do plano {plan['name']} atingido. "
            "Apague projetos/arquivos ou faça upgrade para gerar imagens.")


def batch_max(engine: str = "sdxl") -> int:
    if engine != "sdxl":
        return ENGINES[engine]["batch_max"]
    try:
        return max(1, min(8, int(_env("PANDORA_IMAGE_BATCH_MAX", "8"))))
    except ValueError:
        return 8


def hires_config() -> dict:
    try:
        factor = max(1.0, min(2.0, float(
            _env("PANDORA_IMAGE_HIRES_FACTOR", "1.5"))))
    except ValueError:
        factor = 1.5
    return {"enabled": _env("PANDORA_IMAGE_HIRES", "1")
            not in ("0", "false", "nao", "não"),
            "factor": factor, "strength": 0.35, "steps": 24}


def _persistent_enabled() -> bool:
    return _env("PANDORA_IMAGE_WORKER_PERSISTENT", "1") not in (
        "0", "false", "nao", "não")


def _worker_idle_seconds() -> float:
    try:
        return max(0.0, float(
            _env("PANDORA_IMAGE_WORKER_IDLE_SECONDS", "0")))
    except ValueError:
        return 0.0


# Worker persistente: modelo residente na VRAM/RAM entre gerações.
# Um só processo, protegido por lock; quem serializa o uso da GPU é o
# gpu_slot dos chamadores. Timeout/EOF mata e limpa p/ respawn limpo.
_worker_lock = threading.Lock()
_worker: dict = {"proc": None, "events": None, "last_used": 0.0,
                 "stderr_tail": []}


def _kill_worker_locked() -> None:
    proc = _worker.get("proc")
    _worker.update(proc=None, events=None)
    if proc is not None and proc.poll() is None:
        try:
            proc.kill()
            proc.wait(timeout=10)
        except Exception:
            pass


def reset_persistent_worker() -> None:
    """Encerra o worker residente (testes/manutenção)."""
    with _worker_lock:
        _kill_worker_locked()


def _ensure_worker_locked():
    proc = _worker.get("proc")
    idle = _worker_idle_seconds()
    if proc is not None and proc.poll() is None and idle > 0 and \
            time.time() - _worker["last_used"] > idle:
        _kill_worker_locked()  # unload por ociosidade, só se configurado
        proc = None
    if proc is not None and proc.poll() is None:
        return proc
    proc = subprocess.Popen(
        [worker_python(), str(worker_script()), "--serve"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8",
        errors="replace")
    events: queue.Queue = queue.Queue()
    tail: list[str] = []

    def _reader() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            events.put(line.strip())
        events.put(None)  # EOF

    def _stderr_reader() -> None:
        assert proc.stderr is not None
        for line in proc.stderr:
            tail.append(line.strip())
            del tail[:-20]

    threading.Thread(target=_reader, daemon=True,
                     name="image-worker-events").start()
    threading.Thread(target=_stderr_reader, daemon=True,
                     name="image-worker-stderr").start()
    _worker.update(proc=proc, events=events, stderr_tail=tail,
                   last_used=time.time())
    return proc


def _progress_from_event(event: dict, progress_cb, count: int) -> None:
    kind = event.get("event")
    engine = event.get("engine")
    label = ENGINES.get(engine, {}).get("label", "SDXL")
    if kind == "loading":
        progress_cb(20, f"Carregando o modelo na GPU ({label})")
    elif kind == "loaded":
        progress_cb(25, f"Modelo carregado ({label}); gerando")
    elif kind == "step":
        step = int(event.get("step") or 0)
        total = max(1, int(event.get("total_steps") or 1))
        progress_cb(25 + round(60 * step / total),
                    f"Gerando na GPU ({label}, passo {step}/{total}"
                    + (f", batch de {count})" if count > 1 else ")"))
    elif kind == "hires":
        progress_cb(88, f"Hires img2img {event.get('factor')}x "
                        "(detalhe real na GPU)")


def _run_persistent(payload: dict, progress_cb, deadline: float) -> dict:
    """Um pedido no worker residente; levanta em erro/timeout/EOF."""
    with _worker_lock:
        proc = _ensure_worker_locked()
        events = _worker["events"]
        request_id = uuid.uuid4().hex
        payload = {**payload, "request_id": request_id}
        try:
            assert proc.stdin is not None
            proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            _kill_worker_locked()
            raise RuntimeError(f"worker de imagem morreu ao receber: {exc}")
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                _kill_worker_locked()
                raise TimeoutError(
                    f"Geração de imagem excedeu o tempo limite e o "
                    f"worker foi reiniciado. Sua cota foi reembolsada.")
            try:
                line = events.get(timeout=min(remaining, 5.0))
            except queue.Empty:
                if proc.poll() is not None:
                    _kill_worker_locked()
                    raise RuntimeError(
                        "worker de imagem encerrou no meio da geração: "
                        + " | ".join(_worker["stderr_tail"][-3:]))
                continue
            if line is None:
                _kill_worker_locked()
                raise RuntimeError(
                    "worker de imagem encerrou (EOF): "
                    + " | ".join(_worker["stderr_tail"][-3:]))
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("request_id") not in (None, request_id):
                continue
            _progress_from_event(event, progress_cb,
                                 len(payload.get("items") or []))
            if event.get("event") == "done":
                _worker["last_used"] = time.time()
                return event
            if event.get("event") == "error":
                _worker["last_used"] = time.time()
                raise RuntimeError(
                    f"Falha no motor de imagem local: {event.get('message')}")


def _run_oneshot(payload: dict, progress_cb, deadline: float,
                 output: Path) -> dict:
    """Processo por geração (fallback rotulado do persistente)."""
    request_path = output.with_suffix(".request.json")
    request_path.write_text(json.dumps(payload, ensure_ascii=False),
                            encoding="utf-8")
    proc = subprocess.Popen(
        [worker_python(), str(worker_script()),
         "--request", str(request_path), "--output", str(output)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace")
    lines: list[str] = []

    def _reader() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            lines.append(line.strip())

    reader = threading.Thread(target=_reader, daemon=True,
                              name="image-worker-oneshot")
    reader.start()
    done = None
    error_message = None
    try:
        seen = 0
        while True:
            while seen < len(lines):
                raw, seen = lines[seen], seen + 1
                try:
                    event = json.loads(raw)
                except ValueError:
                    continue
                _progress_from_event(event, progress_cb,
                                     len(payload.get("items") or []))
                if event.get("event") == "done":
                    done = event
                elif event.get("event") == "error":
                    error_message = str(event.get("message") or "erro")
            if proc.poll() is not None:
                reader.join(timeout=5)
                if seen < len(lines):
                    continue
                break
            if time.time() > deadline:
                proc.kill()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    pass
                raise TimeoutError(
                    "Geração de imagem excedeu o tempo limite e foi "
                    "interrompida. Sua cota foi reembolsada.")
            time.sleep(0.1)
    finally:
        request_path.unlink(missing_ok=True)
    if done is None or proc.returncode != 0:
        stderr = ""
        try:
            stderr = (proc.stderr.read() or "") if proc.stderr else ""
        except Exception:
            pass
        detail = error_message or stderr.strip()[-400:] or \
            f"worker saiu com código {proc.returncode} sem gerar a imagem"
        raise RuntimeError(f"Falha no motor de imagem local: {detail}")
    return done


def _clamp_engine_params(engine: str, request: dict) -> dict:
    """Steps/guidance efetivos dentro da faixa do motor (registrados)."""
    spec = ENGINES[engine]
    steps = request.get("steps") or spec["steps"]
    steps = max(spec["steps_range"][0],
                min(spec["steps_range"][1], int(steps)))
    guidance = request.get("guidance_scale")
    guidance = spec["guidance"] if guidance is None else float(guidance)
    guidance = max(spec["guidance_range"][0],
                   min(spec["guidance_range"][1], guidance))
    true_cfg = request.get("true_cfg_scale")
    true_cfg = spec["true_cfg"] if true_cfg is None else float(true_cfg)
    if true_cfg is not None:
        true_cfg = max(1.0, min(10.0, true_cfg))
    return {"steps": steps, "guidance_scale": guidance,
            "true_cfg_scale": true_cfg}


def _generate_engine_batch(settings: Settings, engine: str,
                           requests: list[dict], outputs: list[Path],
                           progress_cb) -> list[dict]:
    """Um batch num motor específico (sem fallback aqui)."""
    state = availability(settings, engine)
    if not state["available"]:
        raise ImageUnavailable(state["reason"])
    spec = ENGINES[engine]
    items = []
    for request, output in zip(requests, outputs):
        output.parent.mkdir(parents=True, exist_ok=True)
        items.append({**request, **_clamp_engine_params(engine, request),
                      "engine": engine, "output": str(output)})
    payload = {"engine": engine, "model_dir": str(model_dir(engine)),
               "items": items,
               "hires": hires_config() if engine == "sdxl"
               else {"enabled": False}}
    started = time.time()
    deadline = started + timeout_seconds(engine) * max(1, len(items))
    worker_mode = "persistent"
    if _persistent_enabled():
        try:
            done = _run_persistent(payload, progress_cb, deadline)
        except TimeoutError:
            raise
        except RuntimeError:
            worker_mode = "oneshot-fallback"
            done = _run_oneshot(payload, progress_cb, deadline, outputs[0])
    else:
        worker_mode = "oneshot"
        done = _run_oneshot(payload, progress_cb, deadline, outputs[0])
    done_items = done.get("items") or []
    outcomes = []
    for index, (request, output) in enumerate(zip(requests, outputs)):
        if not output.is_file() or \
                output.read_bytes()[:8] != b"\x89PNG\r\n\x1a\n":
            output.unlink(missing_ok=True)
            raise RuntimeError(
                f"Worker não produziu PNG válido no item {index + 1}.")
        item_done = done_items[index] if index < len(done_items) else {}
        outcomes.append({
            "source": f"{engine}-local",
            "engine": engine,
            "engine_label": spec["label"],
            "model": done.get("model") or spec["model"],
            "quantization": done.get("quantization"),
            "offload": done.get("offload"),
            "steps": items[index]["steps"],
            "guidance_scale": items[index]["guidance_scale"],
            "true_cfg_scale": items[index]["true_cfg_scale"],
            "seed": int(item_done.get("seed") or request["seed"]),
            "width": int(item_done.get("width") or request["width"]),
            "height": int(item_done.get("height") or request["height"]),
            "native_width": item_done.get("native_width",
                                          request["width"]),
            "native_height": item_done.get("native_height",
                                           request["height"]),
            "upscale": item_done.get("upscale"),
            "load_seconds": done.get("load_seconds"),
            "model_cached": done.get("model_cached"),
            "generation_seconds": done.get("generation_seconds"),
            "batch_size": done.get("batch_size") or len(items),
            "oom_retries": done.get("oom_retries") or 0,
            "worker_mode": worker_mode,
            "vram_peak_mb": done.get("vram_peak_mb"),
            "vram_reserved_mb": done.get("vram_reserved_mb"),
            "vram_total_mb": done.get("vram_total_mb"),
            "worker_rss_mb": done.get("worker_rss_mb"),
            "gpu": done.get("gpu"),
            "compute_capability": done.get("compute_capability"),
            "duration_seconds": round(time.time() - started, 2),
            "size_bytes": output.stat().st_size,
        })
    return outcomes


def generate_batch(settings: Settings, requests: list[dict],
                   outputs: list[Path], progress_cb) -> list[dict]:
    """Batch real no motor pedido, com fallback ROTULADO entre motores.

    Sem ``mode`` no pedido (vídeo/capa): SDXL direto, como antes.
    Com mode speed/quality/edit: tenta a cadeia do modo; o outcome
    declara requested_engine/engine/fallback_reason. Falha de todos
    levanta o último erro (o chamador reembolsa a cota).
    """
    if not requests or len(requests) != len(outputs):
        raise ValueError("batch vazio ou requests/outputs desencontrados")
    mode = requests[0].get("mode")
    if mode:
        chain = fallback_chain(mode)
    else:
        chain = [requests[0].get("engine") or "sdxl"]
    requested_engine = chain[0]
    reasons: list[str] = []
    last_error: Exception | None = None
    for engine in chain:
        state = availability(settings, engine)
        if not state["available"]:
            reasons.append(f"{engine} indisponível: {state['reason']}")
            last_error = ImageUnavailable(state["reason"])
            continue
        try:
            if engine != requested_engine:
                progress_cb(15, "Motor pedido indisponível/falhou; "
                                f"usando fallback rotulado "
                                f"{ENGINES[engine]['label']}")
            outcomes = _generate_engine_batch(
                settings, engine, requests, outputs, progress_cb)
        except Exception as exc:  # tenta o próximo da cadeia
            reasons.append(f"{engine} falhou: {exc}")
            last_error = exc
            continue
        for outcome in outcomes:
            outcome["requested_engine"] = requested_engine
            outcome["mode"] = mode or ENGINES[engine]["mode"]
            outcome["fallback"] = engine != requested_engine
            outcome["fallback_reason"] = (
                " | ".join(reasons)[:500] if reasons else None)
        return outcomes
    raise last_error or ImageUnavailable(
        "Nenhum motor de imagem disponível.")


def resource_snapshot(outcome: dict) -> dict:
    """Números medidos da geração p/ resultado do job e ledger.

    VRAM/RAM do worker vêm do evento done (torch.cuda/RSS); RAM do
    sistema é medida aqui. None onde não foi medido — nunca estimado.
    """
    return {
        "engine": outcome.get("engine"),
        "engine_label": outcome.get("engine_label"),
        "model": outcome.get("model"),
        "quantization": outcome.get("quantization"),
        "offload": outcome.get("offload"),
        "fallback": outcome.get("fallback"),
        "fallback_reason": outcome.get("fallback_reason"),
        "compute_capability": outcome.get("compute_capability"),
        "gpu": outcome.get("gpu"),
        "vram_peak_mb": outcome.get("vram_peak_mb"),
        "vram_reserved_mb": outcome.get("vram_reserved_mb"),
        "vram_total_mb": outcome.get("vram_total_mb"),
        "worker_rss_mb": outcome.get("worker_rss_mb"),
        "model_cached": outcome.get("model_cached"),
        "load_seconds": outcome.get("load_seconds"),
        "generation_seconds": outcome.get("generation_seconds"),
        "batch_size": outcome.get("batch_size"),
        "oom_retries": outcome.get("oom_retries"),
        "worker_mode": outcome.get("worker_mode"),
        **governor.memory_snapshot(),
    }


def generate_image(settings: Settings, request: dict, output: Path,
                   progress_cb) -> dict:
    """Uma imagem via batch de 1 no worker residente.

    Nos testes esta função é substituída por um dublê ROTULADO
    (tests/test_images.py); em produção ela é sempre o SDXL local.
    """
    return generate_batch(settings, [request], [output], progress_cb)[0]


def _refund(job_id: int, user_id: int, workspace_id, reason: str) -> None:
    record_usage(user_id, workspace_id, f"{KIND}_refund", -1,
                 {"job_id": job_id, "reason": reason[:200]})


def run_image_job(settings: Settings, job_id: int, payload: dict) -> None:
    """Executa o job na fila da GPU (1 por vez) com progresso real."""
    user_id = payload["user_id"]
    workspace_id = payload["workspace_id"]
    with gpu_slot():  # fila única da A10 (sem teto: job tem fila própria)
        try:
            with governor.slot("render", settings.data_dir, timeout=60,
                               caller="image_generate",
                               ceiling=2) as _acquired:
                # Governor é contabilidade/proteção (sem trava global):
                # se o slot não vier, a fila única acima já serializa.
                jobs_service.update_job(
                    job_id, status="running", progress=10,
                    stage="Preparando a geração")
                user = db.query_one(
                    "SELECT * FROM users WHERE id = ?", (user_id,))
                if user is None:
                    raise RuntimeError("Usuário do job não existe mais.")
                mode = payload.get("mode") or "quality"
                engine = MODE_ENGINE[mode]
                # Preset de tags só p/ SDXL; FLUX/Qwen leem linguagem
                # natural (prompt dirigido pelo GPT-6.3 já vem pronto).
                if engine == "sdxl":
                    final_prompt, preset = apply_quality_preset(
                        payload["prompt"])
                else:
                    final_prompt, preset = payload["prompt"], None
                request = {
                    "mode": mode, "engine": engine,
                    "prompt": final_prompt,
                    "negative_prompt": payload.get("negative_prompt")
                    or (DEFAULT_NEGATIVE if engine == "sdxl" else " "),
                    "width": payload["width"],
                    "height": payload["height"],
                    "steps": payload.get("steps"),
                    "guidance_scale": payload.get("guidance_scale"),
                    "true_cfg_scale": payload.get("true_cfg_scale"),
                    "seed": payload["seed"],
                    "input_image": payload.get("input_image_path"),
                }
                output = image_path(settings, user_id, job_id)

                def progress_cb(progress: int, stage: str) -> None:
                    jobs_service.update_job(
                        job_id, progress=max(10, min(95, progress)),
                        stage=stage)

                outcome = generate_image(settings, request, output,
                                         progress_cb)
                outcome = {"engine": engine, "mode": mode,
                           "requested_engine": engine, "fallback": False,
                           "fallback_reason": None, **outcome}
                # Hires/Lanczos só no SDXL; FLUX/Qwen entregam a
                # resolução nativa pedida, sem upscale disfarçado.
                upscale = outcome.get("upscale") or {}
                if outcome["engine"] == "sdxl" and \
                        not upscale.get("applied"):
                    jobs_service.update_job(
                        job_id, progress=93,
                        stage="Ampliando a imagem (upscale Lanczos)")
                    lanczos = upscale_png_2x(output)
                    if lanczos["applied"]:
                        upscale = {**lanczos,
                                   "hires_reason": upscale.get("reason")}
                        outcome = {**outcome,
                                   "width": upscale["width"],
                                   "height": upscale["height"],
                                   "size_bytes": output.stat().st_size}
                    elif upscale.get("reason"):
                        upscale = {**upscale, **lanczos,
                                   "hires_reason": upscale["reason"]}
                    else:
                        upscale = lanczos
                resources = resource_snapshot(outcome)
                jobs_service.update_job(job_id, progress=95,
                                        stage="Gravando a imagem")
                check_image_storage(settings, user, 0)
                record_usage(user_id, workspace_id, f"{KIND}_detail", 0, {
                    "job_id": job_id, "seed": outcome["seed"],
                    "width": outcome["width"], "height": outcome["height"],
                    "mode": mode, "engine": outcome["engine"],
                    "requested_engine": outcome["requested_engine"],
                    "fallback": outcome["fallback"],
                    "fallback_reason": outcome["fallback_reason"],
                    "quantization": outcome.get("quantization"),
                    "offload": outcome.get("offload"),
                    "steps": outcome.get("steps") or request["steps"],
                    "guidance_scale": outcome.get("guidance_scale")
                    or request["guidance_scale"],
                    "true_cfg_scale": outcome.get("true_cfg_scale"),
                    "quality_preset": preset,
                    "upscale": upscale,
                    "model": outcome["model"],
                    "duration_seconds": outcome["duration_seconds"],
                    "vram_peak_mb": outcome["vram_peak_mb"],
                    "resources": resources,
                    "size_bytes": outcome["size_bytes"],
                })
                result = {
                    "image": {
                        "job_id": job_id,
                        "prompt": payload["prompt"],
                        "prompt_final": final_prompt,
                        "quality_preset": preset,
                        "upscale": upscale,
                        "negative_prompt": request["negative_prompt"],
                        "width": outcome["width"],
                        "height": outcome["height"],
                        "seed": outcome["seed"],
                        "mode": mode, "engine": outcome["engine"],
                        "engine_label": outcome.get("engine_label")
                        or ENGINES[outcome["engine"]]["label"],
                        "requested_engine": outcome["requested_engine"],
                        "fallback": outcome["fallback"],
                        "fallback_reason": outcome["fallback_reason"],
                        "quantization": outcome.get("quantization"),
                        "offload": outcome.get("offload"),
                        "steps": outcome.get("steps") or request["steps"],
                        "guidance_scale": outcome.get("guidance_scale")
                        or request["guidance_scale"],
                        "true_cfg_scale": outcome.get("true_cfg_scale"),
                        "input_source": payload.get("input_source"),
                        "source": outcome["source"],
                        "model": outcome["model"],
                        "size_bytes": outcome["size_bytes"],
                        "duration_seconds": outcome["duration_seconds"],
                        "vram_peak_mb": outcome["vram_peak_mb"],
                        "resources": resources,
                        "download_url":
                            f"/api/v1/images/jobs/{job_id}/download.png",
                        "file_url":
                            f"/api/v1/images/jobs/{job_id}/file.png",
                    },
                    "job_id": job_id,
                }
                relative = output.relative_to(settings.storage_dir).as_posix()
                existing = db.query_one(
                    "SELECT id FROM artifacts WHERE owner_id = ?"
                    " AND storage_path = ?", (user_id, relative))
                if existing:
                    artifact_id = existing["id"]
                else:
                    artifact_id = db.execute(
                        "INSERT INTO artifacts (workspace_id, owner_id,"
                        " project_id, conversation_id, type, name, content,"
                        " storage_path, version, created_at, updated_at,"
                        " size_bytes) VALUES (?, ?, NULL, NULL, 'image', ?,"
                        " NULL, ?, 1, datetime('now'), datetime('now'), 0)",
                        (workspace_id, user_id,
                         f"imagem-{job_id}.png", relative))
                result["image"]["artifact_id"] = artifact_id
                jobs_service.finish_job(
                    job_id, "completed",
                    f"imagem {outcome['width']}x{outcome['height']} "
                    f"via {outcome['source']}", result=result)
        except Exception as exc:
            message = exc.message if isinstance(exc, QuotaExceeded) \
                else str(exc)
            # PNG parcial/órfão de job falho nunca fica servível.
            image_path(settings, user_id, job_id).unlink(missing_ok=True)
            if jobs_service.finish_job(job_id, "failed", message[:300],
                                       error=message[:500]):
                _refund(job_id, user_id, workspace_id, message)


def spawn_image_job(settings: Settings, job_id: int, payload: dict) -> None:
    threading.Thread(
        target=run_image_job, args=(settings, job_id, payload),
        daemon=True, name=f"image-job-{job_id}").start()


def resume_pending_image_jobs(settings: Settings) -> dict:
    """Na subida do app (coordenador chama no lifespan, ao lado do
    builder.resume_pending_jobs): retoma 'queued' e encerra 'running'
    órfãos de restart com reembolso de cota."""
    resumed = refunded = 0
    for row in db.query_all(
            "SELECT * FROM jobs WHERE kind = ? AND status = 'running'",
            (KIND,)):
        if jobs_service.finish_job(
                row["id"], "failed", "interrompido por restart",
                error="A geração da imagem foi interrompida por reinício "
                      "do servidor. Sua cota foi reembolsada; tente de novo."):
            _refund(row["id"], row["user_id"], row["workspace_id"],
                    "restart")
            refunded += 1
    for row in db.query_all(
            "SELECT * FROM jobs WHERE kind = ? AND status = 'queued'"
            " ORDER BY id", (KIND,)):
        payload = jobs_service.job_dict(row).get("payload")
        if not payload:
            if jobs_service.finish_job(row["id"], "failed", "sem payload",
                                       error="Job sem dados para retomar."):
                _refund(row["id"], row["user_id"], row["workspace_id"],
                        "sem payload")
                refunded += 1
            continue
        spawn_image_job(settings, row["id"], payload)
        resumed += 1
    return {"resumed": resumed, "refunded": refunded}


def new_seed() -> int:
    return random.SystemRandom().randint(0, 2**31 - 1)
