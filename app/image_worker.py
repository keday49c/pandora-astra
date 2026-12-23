"""Worker SDXL local (Pandora Astra v0.6) — processo filho, 1 imagem por vez.

Roda FORA do processo web, invocado por app/services/image_gen.py como:

    <python-com-torch> app/image_worker.py --request pedido.json --output saida.png

Por que processo filho por imagem:
- VRAM liberada de verdade ao sair (o modelo morre com o processo);
- timeout do pai mata o processo sem derrubar a API;
- crash de CUDA/torch não derruba o servidor web.
Custo medido na A10 (prova 2026-12-23): load ~7,3s + geração 1024x1024
~9,4s, pico de VRAM ~10,73 GB. O load por imagem é o preço da liberação
garantida de VRAM; se um dia o volume justificar, vira worker persistente
com unload por ociosidade — sem mudar o contrato abaixo.

Contrato (stdout = 1 JSON por linha, progresso REAL):
    {"event": "loading", "model_dir": "..."}
    {"event": "loaded", "load_seconds": 7.3}
    {"event": "step", "step": 3, "total_steps": 28}
    {"event": "done", "seed": N, "width": W, "height": H,
     "generation_seconds": 9.4, "vram_peak_mb": 10730}
Erro: linha {"event": "error", "message": "..."} no stdout, detalhe no
stderr e exit code != 0. NUNCA grava imagem falsa/placeholder: se o
modelo/GPU falhar, não existe PNG de saída.

O diretório do modelo é SOMENTE LEITURA (F:\\GaiaModels na VM):
local_files_only=True, nenhuma escrita/cache dentro dele.

Este arquivo importa só a biblioteca padrão no topo — torch/diffusers
são importados dentro de main(), então ele pode ser lido/testado em
máquina sem GPU. Sem imports do pacote app: roda com qualquer Python
que tenha torch+diffusers+Pillow (PANDORA_IMAGE_PYTHON).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path


def emit(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=False), flush=True)


def validate_request(req: dict) -> dict:
    """Valida o pedido sem tocar em torch (testável sem GPU)."""
    prompt = str(req.get("prompt") or "").strip()
    if not prompt:
        raise ValueError("prompt vazio")
    width = int(req.get("width") or 1024)
    height = int(req.get("height") or 1024)
    for label, value in (("width", width), ("height", height)):
        if value % 8 or not (512 <= value <= 1536):
            raise ValueError(f"{label} inválido: {value} (múltiplo de 8, 512..1536)")
    if width * height > 1536 * 1024:
        raise ValueError("área da imagem acima do teto SDXL (1536x1024)")
    steps = int(req.get("steps") or 28)
    if not (10 <= steps <= 50):
        raise ValueError(f"steps inválido: {steps} (10..50)")
    guidance = float(req.get("guidance_scale") or 7.0)
    if not (1.0 <= guidance <= 15.0):
        raise ValueError(f"guidance_scale inválido: {guidance} (1..15)")
    seed = req.get("seed")
    if seed is None:
        raise ValueError("seed é obrigatório no worker (o pai sorteia e registra)")
    model_dir = str(req.get("model_dir") or "").strip()
    if not model_dir or not Path(model_dir).is_dir():
        raise ValueError(f"diretório do modelo não existe: {model_dir!r}")
    return {
        "prompt": prompt,
        "negative_prompt": str(req.get("negative_prompt") or ""),
        "width": width,
        "height": height,
        "steps": steps,
        "guidance_scale": guidance,
        "seed": int(seed),
        "model_dir": model_dir,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SDXL local — 1 imagem")
    parser.add_argument("--request", required=True, help="JSON do pedido")
    parser.add_argument("--output", required=True, help="PNG de saída")
    args = parser.parse_args(argv)

    try:
        req = validate_request(
            json.loads(Path(args.request).read_text(encoding="utf-8")))
    except Exception as exc:
        emit({"event": "error", "message": f"pedido inválido: {exc}"})
        return 2

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp_output = output.with_suffix(".tmp.png")

    pipe = None
    try:
        import torch
        from diffusers import StableDiffusionXLPipeline

        if not torch.cuda.is_available():
            emit({"event": "error",
                  "message": "CUDA indisponível neste Python/máquina "
                             "(torch.cuda.is_available() == False)."})
            return 3

        emit({"event": "loading", "model_dir": req["model_dir"]})
        started = time.time()
        # variant fp16 só se os pesos fp16 existirem de fato no diretório
        # (somente leitura); senão carrega o padrão e converte p/ fp16.
        model_path = Path(req["model_dir"])
        has_fp16 = any(model_path.glob("*/*.fp16.safetensors")) or any(
            model_path.glob("*.fp16.safetensors"))
        kwargs = {"torch_dtype": torch.float16, "local_files_only": True,
                  "use_safetensors": True}
        if has_fp16:
            kwargs["variant"] = "fp16"
        pipe = StableDiffusionXLPipeline.from_pretrained(
            req["model_dir"], **kwargs)
        pipe.to("cuda")
        # SDXL VAE em fp16 pode gerar NaN em alguns setups; ligar só se a
        # prova na VM mostrar imagem preta (PANDORA_IMAGE_VAE_FP32=1).
        if os.environ.get("PANDORA_IMAGE_VAE_FP32", "").strip() in ("1", "true"):
            pipe.vae.to(dtype=torch.float32)
        pipe.set_progress_bar_config(disable=True)
        load_seconds = round(time.time() - started, 2)
        emit({"event": "loaded", "load_seconds": load_seconds})

        total_steps = req["steps"]

        def on_step(_pipe, step_index, _timestep, callback_kwargs):
            emit({"event": "step", "step": step_index + 1,
                  "total_steps": total_steps})
            return callback_kwargs

        generator = torch.Generator(device="cuda").manual_seed(req["seed"])
        torch.cuda.reset_peak_memory_stats()
        gen_started = time.time()
        result = pipe(
            prompt=req["prompt"],
            negative_prompt=req["negative_prompt"] or None,
            width=req["width"],
            height=req["height"],
            num_inference_steps=total_steps,
            guidance_scale=req["guidance_scale"],
            generator=generator,
            callback_on_step_end=on_step,
        )
        image = result.images[0]
        # Grava em temporário e renomeia: PNG parcial nunca é servido.
        image.save(str(tmp_output), format="PNG")
        os.replace(tmp_output, output)
        emit({
            "event": "done",
            "seed": req["seed"],
            "width": req["width"],
            "height": req["height"],
            "load_seconds": load_seconds,
            "generation_seconds": round(time.time() - gen_started, 2),
            "vram_peak_mb": round(
                torch.cuda.max_memory_allocated() / (1024 * 1024)),
            "gpu": torch.cuda.get_device_name(0),
        })
        return 0
    except Exception as exc:  # erro honesto, sem PNG falso
        tmp_output.unlink(missing_ok=True)
        print(f"image_worker erro: {type(exc).__name__}: {exc}",
              file=sys.stderr, flush=True)
        emit({"event": "error",
              "message": f"{type(exc).__name__}: {exc}"[:500]})
        return 1
    finally:
        # Libera VRAM explicitamente; a saída do processo garante o resto.
        try:
            if pipe is not None:
                del pipe
            import gc

            import torch
            gc.collect()
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
