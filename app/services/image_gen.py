"""Geração de imagem local SDXL na GPU A10 da VM (Pandora Astra v0.6).

Provado na VM em 2026-12-23 (STATUS.md): SDXL-base-1.0 em F:\\GaiaModels
(somente leitura), torch/diffusers instalados, 1024x1024 com load ~7,3s +
geração ~9,4s, pico de VRAM ~10,73 GB, custo marginal ~R$0 (sem
deployment de imagem no Azure; FLUX/DALL·E custariam ~R$0,23-0,25/img).

Desenho (mesmo padrão do Builder assíncrono v0.4.1):
- POST enfileira job persistido (kind='image_generation') e responde 202;
  progresso por marcos REAIS: 0 na fila → 10 preparando → 20 carregando
  modelo → 25..90 pelos steps reais do SDXL → 95 gravando → 100 pronto.
- Fila de GPU: 1 imagem por vez (semáforo próprio) + slot 'render' do
  Resource Governor para contabilidade/proteção do interativo.
- A geração roda em processo filho (app/image_worker.py): timeout mata o
  filho, VRAM é liberada na saída dele, crash de CUDA não derruba a API.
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
"""
from __future__ import annotations

import json
import os
import random
import subprocess
import sys
import threading
import time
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
DEFAULT_NEGATIVE = "blurry, low quality, deformed, distorted, watermark, text"

# Cota diária de imagens por plano (sugerida nesta frente; David aprova).
# A GPU gera 1 por vez (~17s/img com load), então o teto é bem menor que
# o de mensagens de IA do plano. Free = só teste, como o resto do Free.
IMAGE_DAILY_LIMITS = {
    "free": 2,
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
}

# Fila da GPU única: 1 geração por vez em todo o servidor. Quem espera
# fica 'queued' com progresso 0 — posição real calculável pelo banco.
# TODA geração SDXL passa por este semáforo (job de imagem e capa de
# jogo do Builder): nunca duas gerações ao mesmo tempo na A10.
_gpu_semaphore = threading.BoundedSemaphore(1)
ESTIMATED_PNG_BYTES = 4 * 1024 * 1024  # pré-checagem de storage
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


def model_dir() -> Path:
    return Path(_env("PANDORA_IMAGE_MODEL_DIR",
                     r"F:\GaiaModels\SDXL-base-1.0"))


def worker_python() -> str:
    return _env("PANDORA_IMAGE_PYTHON") or sys.executable


def worker_script() -> Path:
    return Path(__file__).resolve().parent.parent / "image_worker.py"


def timeout_seconds() -> int:
    try:
        return max(30, int(_env("PANDORA_IMAGE_TIMEOUT_SECONDS", "300")))
    except ValueError:
        return 300


def availability(settings: Settings) -> dict:
    """Checagem barata e honesta (sem importar torch no processo web)."""
    if _env("PANDORA_IMAGE_ENABLED", "1") in ("0", "false", "nao", "não"):
        return {"available": False,
                "reason": "Geração de imagem desligada neste ambiente "
                          "(PANDORA_IMAGE_ENABLED=0)."}
    directory = model_dir()
    if not directory.is_dir():
        return {"available": False,
                "reason": "Modelo de imagem local não encontrado em "
                          f"{directory}. Na VM ele fica em F:\\GaiaModels "
                          "(somente leitura); confira "
                          "PANDORA_IMAGE_MODEL_DIR."}
    if not (directory / "model_index.json").is_file() and not any(
            directory.rglob("*.safetensors")):
        return {"available": False,
                "reason": f"Pasta do modelo sem pesos SDXL: {directory} "
                          "(esperado model_index.json ou *.safetensors)."}
    if not worker_script().is_file():
        return {"available": False,
                "reason": "Worker de imagem ausente (app/image_worker.py)."}
    python = worker_python()
    if python != sys.executable and not Path(python).is_file():
        return {"available": False,
                "reason": f"Python do worker não existe: {python} "
                          "(PANDORA_IMAGE_PYTHON deve apontar para o "
                          "Python com torch/diffusers da VM)."}
    return {"available": True, "reason": None, "model": MODEL_NAME,
            "model_dir": str(directory)}


def resolve_size(size: str | None, width: int | None,
                 height: int | None) -> tuple[int, int]:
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
        w, h = SIZE_PRESETS["1024x1024"]
    for label, value in (("width", w), ("height", h)):
        if value % 8 or not (512 <= value <= 1536):
            raise ValueError(
                f"{label} inválido: {value} (múltiplo de 8, entre 512 e 1536).")
    if w * h > 1536 * 1024:
        raise ValueError("Área da imagem acima do teto SDXL (1536x1024).")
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


def generate_image(settings: Settings, request: dict, output: Path,
                   progress_cb) -> dict:
    """Geração REAL via processo filho SDXL. Sem fallback, sem imagem
    falsa: qualquer falha levanta exceção e o job reembolsa a cota.

    Nos testes esta função é substituída por um dublê ROTULADO
    (tests/test_images.py); em produção ela é sempre o SDXL local.
    """
    state = availability(settings)
    if not state["available"]:
        raise ImageUnavailable(state["reason"])
    output.parent.mkdir(parents=True, exist_ok=True)
    request_path = output.with_suffix(".request.json")
    worker_request = dict(request, model_dir=str(model_dir()))
    request_path.write_text(json.dumps(worker_request, ensure_ascii=False),
                            encoding="utf-8")
    command = [worker_python(), str(worker_script()),
               "--request", str(request_path),
               "--output", str(output)]
    started = time.time()
    deadline = started + timeout_seconds()
    done: dict | None = None
    error_message: str | None = None
    proc = subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace")
    lines: list[str] = []

    def _reader() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            lines.append(line.strip())

    reader = threading.Thread(target=_reader, daemon=True,
                              name="image-worker-reader")
    reader.start()
    try:
        seen = 0
        while True:
            while seen < len(lines):
                raw, seen = lines[seen], seen + 1
                try:
                    event = json.loads(raw)
                except ValueError:
                    continue
                kind = event.get("event")
                if kind == "loading":
                    progress_cb(20, "Carregando o modelo SDXL na GPU")
                elif kind == "loaded":
                    progress_cb(25, "Modelo carregado; gerando a imagem")
                elif kind == "step":
                    step = int(event.get("step") or 0)
                    total = max(1, int(event.get("total_steps") or 1))
                    progress_cb(25 + round(65 * step / total),
                                f"Gerando a imagem (passo {step}/{total})")
                elif kind == "done":
                    done = event
                elif kind == "error":
                    error_message = str(event.get("message") or "erro")
            if proc.poll() is not None:
                reader.join(timeout=5)
                if seen < len(lines):
                    continue  # drena as linhas finais antes de concluir
                break
            if time.time() > deadline:
                proc.kill()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    pass
                raise TimeoutError(
                    f"Geração de imagem excedeu {timeout_seconds()}s e "
                    "foi interrompida. Sua cota foi reembolsada.")
            time.sleep(0.1)
    finally:
        request_path.unlink(missing_ok=True)
    stderr = ""
    try:
        if proc.stderr is not None:
            stderr = proc.stderr.read() or ""
    except Exception:
        stderr = ""
    if done is None or proc.returncode != 0 or not output.is_file():
        output.unlink(missing_ok=True)
        detail = error_message or stderr.strip()[-400:] or \
            f"worker saiu com código {proc.returncode} sem gerar a imagem"
        raise RuntimeError(f"Falha no SDXL local: {detail}")
    if output.read_bytes()[:8] != b"\x89PNG\r\n\x1a\n":
        output.unlink(missing_ok=True)
        raise RuntimeError("Worker não produziu um PNG válido.")
    return {
        "source": "sdxl-local",
        "model": MODEL_NAME,
        "seed": int(done.get("seed") or request["seed"]),
        "width": int(done.get("width") or request["width"]),
        "height": int(done.get("height") or request["height"]),
        "load_seconds": done.get("load_seconds"),
        "generation_seconds": done.get("generation_seconds"),
        "vram_peak_mb": done.get("vram_peak_mb"),
        "gpu": done.get("gpu"),
        "duration_seconds": round(time.time() - started, 2),
        "size_bytes": output.stat().st_size,
    }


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
                request = {
                    "prompt": payload["prompt"],
                    "negative_prompt": payload.get("negative_prompt")
                    or DEFAULT_NEGATIVE,
                    "width": payload["width"],
                    "height": payload["height"],
                    "steps": payload.get("steps") or 28,
                    "guidance_scale": payload.get("guidance_scale") or 7.0,
                    "seed": payload["seed"],
                }
                output = image_path(settings, user_id, job_id)

                def progress_cb(progress: int, stage: str) -> None:
                    jobs_service.update_job(
                        job_id, progress=max(10, min(95, progress)),
                        stage=stage)

                outcome = generate_image(settings, request, output,
                                         progress_cb)
                jobs_service.update_job(job_id, progress=95,
                                        stage="Gravando a imagem")
                check_image_storage(settings, user, 0)
                record_usage(user_id, workspace_id, f"{KIND}_detail", 0, {
                    "job_id": job_id, "seed": outcome["seed"],
                    "width": outcome["width"], "height": outcome["height"],
                    "steps": request["steps"],
                    "model": outcome["model"],
                    "duration_seconds": outcome["duration_seconds"],
                    "vram_peak_mb": outcome["vram_peak_mb"],
                    "size_bytes": outcome["size_bytes"],
                })
                result = {
                    "image": {
                        "job_id": job_id,
                        "prompt": payload["prompt"],
                        "negative_prompt": request["negative_prompt"],
                        "width": outcome["width"],
                        "height": outcome["height"],
                        "seed": outcome["seed"],
                        "steps": request["steps"],
                        "guidance_scale": request["guidance_scale"],
                        "source": outcome["source"],
                        "model": outcome["model"],
                        "size_bytes": outcome["size_bytes"],
                        "duration_seconds": outcome["duration_seconds"],
                        "vram_peak_mb": outcome["vram_peak_mb"],
                        "download_url":
                            f"/api/v1/images/jobs/{job_id}/download.png",
                        "file_url":
                            f"/api/v1/images/jobs/{job_id}/file.png",
                    },
                    "job_id": job_id,
                }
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
