"""Worker Chatterbox Multilingual V3 (MIT) — voz premium pt-BR.

Roda no venv próprio da VM (F:\\PandoraAstra\\voice-venv), nunca no
processo do servidor. Dois modos:

* ``--serve`` (padrão do pai, residente): processo persistente que
  carrega o modelo 0.5B na A10 UMA vez e sintetiza pedidos seguidos
  sem recarregar. Protocolo: 1 JSON por linha no stdin
  ``{request_id, command: "synthesize", text, out, lang, reference,
  exaggeration, cfg, temperature}`` e 1 JSON por linha no stdout
  (``ready``/``loading``/``loaded``/``done``/``error``/``unloaded``/
  ``pong``/``bye``, sempre com o ``request_id`` do pedido). Comandos
  ``ping`` e ``shutdown`` também são aceitos. Erro de import/carga/
  geração é fatal: emite ``error`` e sai (o pai reinicia e repete o
  pedido uma vez); erro de validação não derruba o modelo residente.
  Idle unload: após ``--idle-seconds`` sem pedidos o modelo sai da
  VRAM (processo e imports seguem vivos); ``0`` = nunca descarregar.
* One-shot (smoke do Install-VoicePremium.ps1 e fallback do pai se o
  residente não conseguir nem subir): carrega, sintetiza e sai,
  liberando a VRAM. Saída: WAV no caminho pedido + uma linha JSON em
  stdout com tempos/VRAM medidos.

Uso one-shot:
  python voice_worker.py --text-file texto.txt --out voz.wav \
      --lang pt [--reference referencia.wav] [--exaggeration 0.35] \
      [--cfg 0.5] [--temperature 0.6] [--device cuda]

Uso residente:
  python voice_worker.py --serve [--device cuda] [--idle-seconds 1800]

Parâmetros claros (David 2026-12-24): exaggeration 0.35, cfg 0.5,
temperatura 0.6 — dicção inteligível pt-BR em todos os estilos.

A referência (opcional) define o timbre zero-shot; deve ser uma voz
sintética/consentida no mesmo idioma (a padrão da Astra é gerada pelo
Kokoro pf_dora, Apache-2.0). Sem referência usa a voz padrão do modelo.
Marca d'água neural PerTh do Chatterbox vai embutida na saída.
"""
from __future__ import annotations

import argparse
import gc
import json
import os
import queue
import sys
import threading
import time
from pathlib import Path

ENGINE = "chatterbox-multilingual-v3"
# Voz clara: parâmetros acústicos fixos e explícitos (ver docstring).
DEFAULT_EXAGGERATION = 0.35
DEFAULT_CFG = 0.5
DEFAULT_TEMPERATURE = 0.6
DEFAULT_IDLE_SECONDS = 1800.0


class WorkerError(Exception):
    """Erro do worker; ``code`` vira exit code no one-shot e ``fatal``
    decide se o residente sai após emitir o erro (pai reinicia)."""

    def __init__(self, message: str, *, code: int = 1, fatal: bool = True):
        super().__init__(message)
        self.code = code
        self.fatal = fatal


class ChatterboxEngine:
    """Modelo residente: carga preguiçosa na 1ª síntese, reuso nas
    seguintes, unload por ociosidade sem matar o processo."""

    def __init__(self, device: str = "cuda"):
        self.requested_device = device or "cuda"
        self.model = None
        self.device: str | None = None
        self.load_seconds: float | None = None
        self.syntheses = 0
        self._torch = None
        self._torchaudio = None

    @property
    def loaded(self) -> bool:
        return self.model is not None

    def ensure_loaded(self) -> tuple[bool, float]:
        """(reusou_modelo, segundos_de_carga). Levanta WorkerError."""
        if self.loaded:
            return True, 0.0
        started = time.time()
        try:
            import torch
            import torchaudio as ta
            from chatterbox.mtl_tts import ChatterboxMultilingualTTS
        except Exception as exc:  # venv sem o pacote: erro honesto
            raise WorkerError(f"import: {exc}", code=3) from exc
        self._torch, self._torchaudio = torch, ta
        device = self.requested_device
        if device == "cuda" and not torch.cuda.is_available():
            device = "cpu"
        try:
            try:
                model = ChatterboxMultilingualTTS.from_pretrained(
                    device=device, t3_model="v3")
            except TypeError:
                model = ChatterboxMultilingualTTS.from_pretrained(
                    device=device)
        except Exception as exc:
            raise WorkerError(f"carga do modelo: {exc}") from exc
        self.model, self.device = model, device
        self.load_seconds = round(time.time() - started, 2)
        return False, self.load_seconds

    def unload(self) -> None:
        """Libera modelo/VRAM; imports e processo continuam vivos."""
        self.model = None
        self.load_seconds = None
        gc.collect()
        torch = self._torch
        if torch is not None and self.device == "cuda":
            try:
                torch.cuda.empty_cache()
            except Exception:
                pass

    def synthesize(self, *, text: str, out: str, lang: str = "pt",
                   reference: str = "",
                   exaggeration: float = DEFAULT_EXAGGERATION,
                   cfg: float = DEFAULT_CFG,
                   temperature: float = DEFAULT_TEMPERATURE,
                   emit=None, request_id=None) -> dict:
        clean = (text or "").strip()
        if not clean:
            raise WorkerError("texto vazio", code=2, fatal=False)
        if not out:
            raise WorkerError("caminho de saída vazio", code=2, fatal=False)
        started = time.time()
        if not self.loaded and emit is not None:
            emit({"event": "loading", "request_id": request_id,
                  "engine": ENGINE})
        reused, load_seconds = self.ensure_loaded()
        if not reused and emit is not None:
            emit({"event": "loaded", "request_id": request_id,
                  "engine": ENGINE, "device": self.device,
                  "load_seconds": load_seconds})
        torch, ta, model = self._torch, self._torchaudio, self.model
        if self.device == "cuda":
            try:
                torch.cuda.reset_peak_memory_stats()
            except Exception:
                pass
        kwargs = {"language_id": lang or "pt",
                  "exaggeration": max(0.0, min(1.5, float(exaggeration))),
                  "cfg_weight": max(0.0, min(1.0, float(cfg))),
                  "temperature": max(0.05, min(2.0, float(temperature)))}
        if reference and Path(reference).is_file():
            kwargs["audio_prompt_path"] = reference
        gen_started = time.time()
        try:
            try:
                wav = model.generate(clean, **kwargs)
            except TypeError:
                kwargs.pop("exaggeration", None)
                kwargs.pop("cfg_weight", None)
                kwargs.pop("temperature", None)
                wav = model.generate(clean, **kwargs)
        except Exception as exc:
            raise WorkerError(f"geração: {exc}") from exc
        gen_seconds = time.time() - gen_started
        out_path = Path(out)
        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            ta.save(str(out_path), wav, model.sr)
        except Exception as exc:
            raise WorkerError(f"salvar WAV: {exc}") from exc
        self.syntheses += 1
        peak_vram_mb = None
        if self.device == "cuda":
            try:
                peak_vram_mb = round(
                    torch.cuda.max_memory_allocated() / 1048576)
            except Exception:
                peak_vram_mb = None
        return {
            "ok": True, "engine": ENGINE,
            "device": self.device, "sample_rate": int(model.sr),
            "duration_seconds": round(wav.shape[-1] / float(model.sr), 3),
            "load_seconds": load_seconds,
            "model_reused": reused,
            "syntheses": self.syntheses,
            "generation_seconds": round(gen_seconds, 2),
            "total_seconds": round(time.time() - started, 2),
            "peak_vram_mb": peak_vram_mb,
            "reference_used": bool(kwargs.get("audio_prompt_path")),
            "bytes": out_path.stat().st_size,
        }


def serve(device: str = "cuda",
          idle_seconds: float = DEFAULT_IDLE_SECONDS) -> int:
    """Loop residente: 1 pedido JSON por linha no stdin.

    O stdout real vira canal exclusivo do protocolo; prints das
    bibliotecas (torch/chatterbox) vão para o stderr e não corrompem
    as linhas JSON que o pai lê.
    """
    protocol = sys.stdout
    try:
        protocol.reconfigure(line_buffering=True)
        sys.stdin.reconfigure(line_buffering=True)
    except Exception:
        pass
    sys.stdout = sys.stderr

    def emit(event: dict) -> None:
        protocol.write(json.dumps(event, ensure_ascii=False) + "\n")
        protocol.flush()

    engine = ChatterboxEngine(device)
    lines: queue.Queue = queue.Queue()

    def _reader() -> None:
        # readline explícito: iteração de stdin em pipe no Windows pode
        # segurar a linha no buffer e o pedido nunca chegar (residente
        # travava >270s com GPU ociosa; one-shot funcionava).
        while True:
            line = sys.stdin.readline()
            if not line:
                break
            lines.put(line)
        lines.put(None)  # EOF: pai fechou/morreu, sair sem órfão

    threading.Thread(target=_reader, daemon=True,
                     name="voice-worker-stdin").start()
    emit({"event": "ready", "engine": ENGINE, "pid": os.getpid(),
          "device": engine.requested_device,
          "idle_seconds": idle_seconds, "model_loaded": False})
    last_activity = time.time()
    while True:
        timeout = None
        if engine.loaded and idle_seconds > 0:
            timeout = max(0.0, last_activity + idle_seconds - time.time())
        try:
            line = lines.get(timeout=timeout)
        except queue.Empty:
            engine.unload()
            emit({"event": "unloaded", "engine": ENGINE,
                  "reason": "idle", "idle_seconds": idle_seconds,
                  "syntheses": engine.syntheses})
            continue
        if line is None:
            return 0
        line = line.strip()
        if not line:
            continue
        request_id = None
        try:
            try:
                request = json.loads(line)
            except ValueError as exc:
                raise WorkerError(f"JSON inválido: {exc}",
                                  code=2, fatal=False) from exc
            if not isinstance(request, dict):
                raise WorkerError("pedido não é um objeto JSON",
                                  code=2, fatal=False)
            request_id = request.get("request_id")
            command = str(request.get("command") or "synthesize").lower()
            if command == "shutdown":
                emit({"event": "bye", "request_id": request_id,
                      "syntheses": engine.syntheses})
                return 0
            if command == "ping":
                # Ping não adia o idle unload: ociosidade conta desde
                # a última síntese, não desde o último health-check.
                emit({"event": "pong", "request_id": request_id,
                      "engine": ENGINE, "model_loaded": engine.loaded,
                      "device": engine.device,
                      "syntheses": engine.syntheses})
                continue
            if command != "synthesize":
                raise WorkerError(f"comando desconhecido: {command!r}",
                                  code=2, fatal=False)
            try:
                exaggeration = float(request.get(
                    "exaggeration", DEFAULT_EXAGGERATION))
                cfg = float(request.get("cfg", DEFAULT_CFG))
                temperature = float(request.get(
                    "temperature", DEFAULT_TEMPERATURE))
            except (TypeError, ValueError) as exc:
                raise WorkerError(f"parâmetro inválido: {exc}",
                                  code=2, fatal=False) from exc
            result = engine.synthesize(
                text=str(request.get("text") or ""),
                out=str(request.get("out") or ""),
                lang=str(request.get("lang") or "pt"),
                reference=str(request.get("reference") or ""),
                exaggeration=exaggeration, cfg=cfg,
                temperature=temperature,
                emit=emit, request_id=request_id)
            emit({"event": "done", "request_id": request_id, **result})
            last_activity = time.time()
        except WorkerError as exc:
            print(f"voice_worker erro: {exc}", file=sys.stderr, flush=True)
            emit({"event": "error", "ok": False,
                  "request_id": request_id, "error": str(exc),
                  "fatal": exc.fatal})
            if exc.fatal:
                return exc.code if exc.code else 1
            last_activity = time.time()
        except Exception as exc:  # nunca morrer sem responder ao pai
            print(f"voice_worker erro inesperado: {type(exc).__name__}: "
                  f"{exc}", file=sys.stderr, flush=True)
            emit({"event": "error", "ok": False,
                  "request_id": request_id,
                  "error": f"{type(exc).__name__}: {exc}"[:500],
                  "fatal": True})
            return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Chatterbox Multilingual V3 — residente ou one-shot")
    parser.add_argument("--serve", action="store_true",
                        help="worker residente (modelo na VRAM entre "
                             "sínteses; JSON lines no stdin/stdout)")
    parser.add_argument("--idle-seconds", type=float,
                        default=DEFAULT_IDLE_SECONDS,
                        help="ociosidade p/ descarregar o modelo no "
                             "--serve (0 = nunca; padrão 1800)")
    parser.add_argument("--text-file", default="")
    parser.add_argument("--out", default="")
    parser.add_argument("--lang", default="pt")
    parser.add_argument("--reference", default="")
    parser.add_argument("--exaggeration", type=float,
                        default=DEFAULT_EXAGGERATION)
    parser.add_argument("--cfg", type=float, default=DEFAULT_CFG)
    parser.add_argument("--temperature", type=float,
                        default=DEFAULT_TEMPERATURE)
    parser.add_argument("--device", default="cuda")
    args = parser.parse_args(argv)

    if args.serve:
        return serve(device=args.device,
                     idle_seconds=max(0.0, args.idle_seconds))
    if not args.text_file or not args.out:
        parser.error("--text-file e --out são obrigatórios fora do --serve")
    text = Path(args.text_file).read_text(encoding="utf-8").strip()
    if not text:
        print(json.dumps({"ok": False, "error": "texto vazio"}))
        return 2
    engine = ChatterboxEngine(args.device)
    try:
        result = engine.synthesize(
            text=text, out=args.out, lang=args.lang,
            reference=args.reference, exaggeration=args.exaggeration,
            cfg=args.cfg, temperature=args.temperature)
    except WorkerError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return exc.code
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
