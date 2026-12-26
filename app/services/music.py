"""Música (seção 18): IA generativa local ACE-Step + fallback procedural.

DECISÃO DE MODELO/LICENÇA (pesquisa 2026-12-24; detalhe em
infrastructure/windows/MUSICA-GENERATIVA.md):
- MusicGen/AudioCraft (facebook/musicgen-small|medium): código MIT, mas
  PESOS CC-BY-NC 4.0 (não-comercial) -> INVIÁVEL para SaaS pago, mesmo
  rotulado. Small ~0,84 GB + EnCodec 0,24 GB; medium ~3,68 GB + 0,24 GB
  (formato AudioCraft; transformers fp32 é bem maior), GPU >=16 GB
  recomendada p/ medium, teto de 30 s, só instrumental. Não entra.
- Stable Audio Open 1.0: Community License — comercial grátis só com
  registro e receita anual < US$ 1 mi (acima, licença enterprise),
  download gated, ~5,3-9,5 GB, até 47 s estéreo 44,1 kHz; forte em
  loops/SFX, mais fraco como "música" completa. Plano B, não o padrão.
- YuE original: Apache-2.0, mas 7B+1B, lento (minutos por 30 s) e
  orientado a Linux; YuE2 tem pesos CC-BY-NC (empresa precisa licença
  comercial). Não entra.
- ESCOLHIDO: ACE-Step v1 3.5B (ACE-Step/ACE-Step-v1-3.5B), código E
  pesos Apache-2.0 (uso comercial permitido, sem teto de receita, sem
  gate), ~8,3 GB de pesos, roda em Windows/NVIDIA (mín. ~8 GB VRAM com
  offload; 12-16 GB confortável -> A10 24 GB folgada), música completa
  com letra/vocal ou instrumental "[inst]", 48 kHz estéreo. Tempo
  esperado p/ 30 s na A10: NÃO medido ainda (prova na VM pendente);
  referência pública RTX 3090 ~12,8x tempo real a 27 steps, então a
  estimativa honesta é dezenas de segundos incluindo o load do modelo.

HONESTIDADE DE RÓTULO (regra dura):
- Faixa do modelo: GENERATIVE_LABEL, provider "ace-step".
- Fallback procedural SÓ quando o modelo está AUSENTE/indisponível no
  ambiente (env desligada, pesos não instalados, worker/Python ausente)
  e sempre com LABEL procedural + ``fallback_reason`` explícito.
- Se o modelo existe mas a geração FALHA (CUDA, timeout, GPU ocupada),
  NÃO há fallback disfarçado: erro honesto e cota reembolsada.
- Provider "procedural" explícito continua disponível (escolha do
  usuário, rotulado, sem fallback_reason).

A geração roda em subprocesso (app/music_worker.py, mesmo padrão do
SDXL): VRAM liberada na saída, timeout mata o filho, crash de CUDA não
derruba a API. Fila de GPU compartilhada com a imagem (semáforo de
image_gen): nunca ACE-Step e SDXL ao mesmo tempo na A10.

Ambiente (lido a cada chamada):
- PANDORA_MUSIC_ENABLED=1            (0 desliga a IA; fallback rotulado)
- PANDORA_MUSIC_MODEL_DIR=F:\\PandoraAstra\\models\\ACE-Step-v1-3.5B
- PANDORA_MUSIC_PYTHON=<python>      (venv com torch+acestep da VM)
- PANDORA_MUSIC_TIMEOUT_SECONDS=1800
- PANDORA_MUSIC_GPU_WAIT_SECONDS=10800 (espera na fila da GPU)
- PANDORA_MUSIC_AI_DAILY_LIMIT=N     (override operacional/teste)

Persistência: tabela ``music_tracks`` aditiva/idempotente, arquivo em
``storage_dir/music/<user_id>/<uuid>.wav``. Cotas no router: kind
``music_generate`` (procedural) e ``music_generate_ai`` (IA, teto
próprio por plano) + armazenamento do plano.
"""
from __future__ import annotations

import io
import json
import math
import os
import random
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import wave
from array import array
from pathlib import Path

from .. import db
from ..config import Settings
from ..security import now_iso
from .quotas import (QuotaExceeded, daily_ai_limit, effective_plan_id,
                     plan_for_user, storage_used_bytes)

SAMPLE_RATE = 22050
LABEL = "Composição procedural gerada por código (não é IA generativa)"
MAX_DURATION_SECONDS = 90.0
MIN_BPM, MAX_BPM = 40, 200
MIN_BARS, MAX_BARS = 2, 32

# --- Provedor generativo (ACE-Step v1 3.5B, Apache-2.0) -------------------
GENERATIVE_PROVIDER = "ace-step"
GENERATIVE_MODEL_ID = "ACE-Step/ACE-Step-v1-3.5B"
GENERATIVE_MODEL_NAME = "ACE-Step v1 3.5B (local, GPU A10)"
GENERATIVE_LICENSE = "Apache-2.0 (código e pesos; uso comercial permitido)"
GENERATIVE_LABEL = "Música gerada por IA (ACE-Step v1 3.5B, local na GPU)"
GENERATIVE_SAMPLE_RATE = 48000
AI_KIND = "music_generate_ai"
MIN_AI_DURATION_SECONDS = 5.0
MAX_AI_DURATION_SECONDS = 180.0
DEFAULT_AI_DURATION_SECONDS = 30.0
DEFAULT_INFER_STEPS = 60
MIN_INFER_STEPS, MAX_INFER_STEPS = 10, 100
# Componentes do checkpoint oficial (snapshot_download do repo HF).
GENERATIVE_COMPONENTS = ("ace_step_transformer", "umt5-base",
                         "music_dcae_f8c8", "music_vocoder")
# Cota diária de músicas IA por plano (GPU serializada; sugerida nesta
# frente, David aprova/ajusta). Free = teste limitado, como o resto.
AI_DAILY_LIMITS = {
    "free": 1,
    "starter": 5,
    "creator": 15,
    "pro": 40,
    "ultra": 100,
    "business": 300,
}


class MusicUnavailable(Exception):
    """Modelo generativo ausente/indisponível — 503 honesto, sem cota."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def generative_model_dir() -> Path:
    return Path(_env("PANDORA_MUSIC_MODEL_DIR",
                     r"F:\PandoraAstra\models\ACE-Step-v1-3.5B"))


def generative_python() -> str:
    return _env("PANDORA_MUSIC_PYTHON") or sys.executable


def generative_worker_script() -> Path:
    return Path(__file__).resolve().parent.parent / "music_worker.py"


def generative_timeout_seconds() -> int:
    try:
        return max(60, int(_env("PANDORA_MUSIC_TIMEOUT_SECONDS", "1800")))
    except ValueError:
        return 1800


def generative_gpu_wait_seconds() -> float:
    try:
        return min(14400.0, max(
            0.0, float(_env("PANDORA_MUSIC_GPU_WAIT_SECONDS", "10800"))))
    except ValueError:
        return 10800.0


def generative_availability() -> dict:
    """Checagem barata e honesta (sem importar torch no processo web).

    ``available=False`` aqui é o ÚNICO gatilho do fallback procedural
    rotulado; falha durante a geração não cai para procedural.
    """
    base = {"provider": GENERATIVE_PROVIDER, "model": GENERATIVE_MODEL_NAME,
            "model_id": GENERATIVE_MODEL_ID, "license": GENERATIVE_LICENSE,
            "label": GENERATIVE_LABEL,
            "model_dir": str(generative_model_dir())}
    if _env("PANDORA_MUSIC_ENABLED", "1") in ("0", "false", "nao", "não"):
        return {**base, "available": False,
                "reason": "Música generativa desligada neste ambiente "
                          "(PANDORA_MUSIC_ENABLED=0)."}
    directory = generative_model_dir()
    if not directory.is_dir():
        return {**base, "available": False,
                "reason": "Modelo ACE-Step não instalado em "
                          f"{directory}. Instale com "
                          "infrastructure/windows/Install-MusicModel.ps1 "
                          "na VM (download ~8,3 GB, Apache-2.0)."}
    missing = [name for name in GENERATIVE_COMPONENTS
               if not any((directory / name).glob("*.safetensors"))]
    if missing:
        return {**base, "available": False,
                "reason": f"Checkpoint ACE-Step incompleto em {directory}: "
                          "faltam pesos de " + ", ".join(missing) + "."}
    if not generative_worker_script().is_file():
        return {**base, "available": False,
                "reason": "Worker de música ausente (app/music_worker.py)."}
    python = generative_python()
    if python != sys.executable and not Path(python).is_file():
        return {**base, "available": False,
                "reason": f"Python do worker não existe: {python} "
                          "(PANDORA_MUSIC_PYTHON deve apontar para o venv "
                          "com torch+acestep da VM)."}
    return {**base, "available": True, "reason": None}


def music_ai_daily_limit(settings: Settings, user) -> int:
    override = _env("PANDORA_MUSIC_AI_DAILY_LIMIT")
    if override:
        try:
            return max(0, int(override))
        except ValueError:
            pass
    limit = AI_DAILY_LIMITS.get(effective_plan_id(user))
    if limit is None:  # plano futuro/desconhecido: teto de IA do plano
        limit = daily_ai_limit(settings, user)
    return limit

# Semitons a partir da tônica.
SCALES = {
    "maior": {"label": "Maior", "steps": [0, 2, 4, 5, 7, 9, 11]},
    "menor_natural": {"label": "Menor natural", "steps": [0, 2, 3, 5, 7, 8, 10]},
    "menor_harmonica": {"label": "Menor harmônica", "steps": [0, 2, 3, 5, 7, 8, 11]},
    "dorico": {"label": "Dórico", "steps": [0, 2, 3, 5, 7, 9, 10]},
    "pentatonica_maior": {"label": "Pentatônica maior", "steps": [0, 2, 4, 7, 9]},
    "pentatonica_menor": {"label": "Pentatônica menor", "steps": [0, 3, 5, 7, 10]},
}

ROOTS = {"C": 0, "C#": 1, "Db": 1, "D": 2, "D#": 3, "Eb": 3, "E": 4,
         "F": 5, "F#": 6, "Gb": 6, "G": 7, "G#": 8, "Ab": 8, "A": 9,
         "A#": 10, "Bb": 10, "B": 11}
ROOT_LABELS = {"C": "Dó", "C#": "Dó#", "D": "Ré", "D#": "Ré#", "E": "Mi",
               "F": "Fá", "F#": "Fá#", "G": "Sol", "G#": "Sol#", "A": "Lá",
               "A#": "Lá#", "B": "Si"}
_NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]

# Progressões em graus da escala (0-based), um acorde por compasso,
# repetidas. Padrões rítmicos em 16 passos por compasso (colcheias dobradas).
STYLES = {
    "pop": {
        "label": "Pop", "default_bpm": 112, "progression": [0, 4, 5, 3],
        "wave": "triangle", "melody_density": 0.62, "swing": 0.0,
        "kick": [0, 8], "snare": [4, 12], "hat": [0, 2, 4, 6, 8, 10, 12, 14],
        "bass_pattern": [0, 4, 8, 12], "pad": True,
    },
    "lofi": {
        "label": "Lo-fi", "default_bpm": 76, "progression": [1, 4, 0, 5],
        "wave": "sine", "melody_density": 0.45, "swing": 0.16,
        "kick": [0, 7, 10], "snare": [4, 12], "hat": [0, 2, 4, 6, 8, 10, 12, 14],
        "bass_pattern": [0, 10], "pad": True,
    },
    "eletronica": {
        "label": "Eletrônica", "default_bpm": 128, "progression": [0, 0, 5, 3],
        "wave": "saw", "melody_density": 0.72, "swing": 0.0,
        "kick": [0, 4, 8, 12], "snare": [4, 12],
        "hat": [2, 6, 10, 14], "bass_pattern": [0, 2, 4, 6, 8, 10, 12, 14],
        "pad": False,
    },
    "classica": {
        "label": "Clássica", "default_bpm": 84, "progression": [0, 3, 4, 0],
        "wave": "triangle", "melody_density": 0.55, "swing": 0.0,
        "kick": [], "snare": [], "hat": [],
        "bass_pattern": [0, 8], "pad": True,
    },
    "jazz": {
        "label": "Jazz", "default_bpm": 120, "progression": [1, 4, 0, 0],
        "wave": "sine", "melody_density": 0.58, "swing": 0.22,
        "kick": [0, 10], "snare": [4, 12],
        "hat": [0, 3, 4, 7, 8, 11, 12, 15], "bass_pattern": [0, 4, 8, 12],
        "pad": True,
    },
    "ambiente": {
        "label": "Ambiente", "default_bpm": 64, "progression": [0, 5, 3, 4],
        "wave": "sine", "melody_density": 0.28, "swing": 0.0,
        "kick": [], "snare": [], "hat": [],
        "bass_pattern": [0], "pad": True,
    },
}

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS music_tracks ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " workspace_id INTEGER NOT NULL REFERENCES workspaces(id),"
    " owner_id INTEGER NOT NULL REFERENCES users(id),"
    " project_id INTEGER NOT NULL DEFAULT 0,"
    " title TEXT NOT NULL,"
    " style TEXT NOT NULL, bpm INTEGER NOT NULL,"
    " scale TEXT NOT NULL, root TEXT NOT NULL,"
    " bars INTEGER NOT NULL, seed INTEGER NOT NULL,"
    " duration_seconds REAL NOT NULL,"
    " storage_path TEXT NOT NULL, size_bytes INTEGER NOT NULL DEFAULT 0,"
    " metadata TEXT NOT NULL DEFAULT '{}',"
    " created_at TEXT NOT NULL, updated_at TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS idx_music_tracks_owner"
    " ON music_tracks(owner_id, id)",
    "CREATE INDEX IF NOT EXISTS idx_music_tracks_workspace"
    " ON music_tracks(workspace_id, id)",
)


def ensure_schema() -> None:
    for statement in _SCHEMA:
        db.execute(statement)


def capabilities() -> dict:
    generative = generative_availability()
    return {
        # Rótulo do que o provider "auto" entrega NESTE ambiente agora.
        "label": GENERATIVE_LABEL if generative["available"] else LABEL,
        "default_provider": "auto",
        "effective_provider": (GENERATIVE_PROVIDER
                               if generative["available"] else "procedural"),
        "procedural": True,
        "procedural_label": LABEL,
        "generative_ai": generative["available"],
        "generative": {
            **generative,
            "format": "WAV estéreo",
            "sample_rate": GENERATIVE_SAMPLE_RATE,
            "duration_seconds": {"min": MIN_AI_DURATION_SECONDS,
                                 "max": MAX_AI_DURATION_SECONDS,
                                 "default": DEFAULT_AI_DURATION_SECONDS},
            "infer_steps": {"min": MIN_INFER_STEPS, "max": MAX_INFER_STEPS,
                            "default": DEFAULT_INFER_STEPS},
            "prompt": True,
            "lyrics": True,
            "instrumental": True,
            "quota_kind": AI_KIND,
            "daily_limits_by_plan": AI_DAILY_LIMITS,
            "weights_download_gb": 8.3,
            "rejected_alternatives": (
                "MusicGen/AudioCraft: pesos CC-BY-NC 4.0 (não-comercial), "
                "inviável para SaaS pago. Stable Audio Open: comercial só "
                "com registro e receita < US$ 1 mi/ano. YuE2: pesos "
                "CC-BY-NC. ACE-Step v1: Apache-2.0."),
        },
        "fallback": {
            "provider": "procedural",
            "label": LABEL,
            "only_when": "modelo generativo ausente/indisponível no "
                         "ambiente; sempre rotulado com fallback_reason. "
                         "Falha de geração com modelo presente NÃO cai "
                         "para procedural (erro honesto + reembolso).",
            "reason": None if generative["available"]
                      else generative["reason"],
        },
        "format": "WAV PCM 16-bit estéreo",
        "sample_rate": SAMPLE_RATE,
        "styles": [{"id": k, "label": v["label"],
                    "default_bpm": v["default_bpm"]}
                   for k, v in STYLES.items()],
        "scales": [{"id": k, "label": v["label"]} for k, v in SCALES.items()],
        "roots": [{"id": k, "label": ROOT_LABELS[k]}
                  for k in ("C", "C#", "D", "D#", "E", "F", "F#", "G",
                            "G#", "A", "A#", "B")],
        "bpm": {"min": MIN_BPM, "max": MAX_BPM},
        "bars": {"min": MIN_BARS, "max": MAX_BARS},
        "max_duration_seconds": MAX_DURATION_SECONDS,
    }


# ---------------------------------------------------------------------------
# Teoria musical mínima
# ---------------------------------------------------------------------------

def _midi_freq(midi: int) -> float:
    return 440.0 * (2.0 ** ((midi - 69) / 12.0))


def _note_name(midi: int) -> str:
    return f"{_NOTE_NAMES[midi % 12]}{midi // 12 - 1}"


def _scale_midi(root_midi: int, steps: list[int], degree: int) -> int:
    """Grau da escala (pode passar da oitava / ser negativo) -> MIDI."""
    octave, index = divmod(degree, len(steps))
    return root_midi + 12 * octave + steps[index]


def _chord(root_midi: int, steps: list[int], degree: int) -> list[int]:
    """Tríade diatônica (graus d, d+2, d+4) na escala escolhida."""
    return [_scale_midi(root_midi, steps, degree + offset)
            for offset in (0, 2, 4)]


def _chord_name(chord: list[int]) -> str:
    root, third, fifth = chord
    quality = {4: "", 3: "m"}.get(third - root, "")
    if fifth - root == 6:
        quality += "dim"
    elif fifth - root == 8:
        quality += "aug"
    return f"{_NOTE_NAMES[root % 12]}{quality}"


# ---------------------------------------------------------------------------
# Síntese (wavetables + envelopes; sem dependências externas)
# ---------------------------------------------------------------------------

_TABLE_SIZE = 2048


def _make_table(kind: str) -> list[float]:
    table = []
    for i in range(_TABLE_SIZE):
        phase = i / _TABLE_SIZE
        if kind == "sine":
            value = math.sin(2 * math.pi * phase)
        elif kind == "triangle":
            value = 2 * abs(2 * phase - 1) - 1
            value = -value
        elif kind == "saw":  # serra suave: soma de harmônicos decrescentes
            value = sum(math.sin(2 * math.pi * h * phase) / h
                        for h in (1, 2, 3, 4)) * 0.62
        else:  # square suave
            value = (math.sin(2 * math.pi * phase)
                     + math.sin(6 * math.pi * phase) / 3) * 0.8
        table.append(value)
    return table


_TABLES = {kind: _make_table(kind)
           for kind in ("sine", "triangle", "saw", "square")}


def _render_note(buf_l: array, buf_r: array, start: int, midi: int,
                 duration: float, velocity: float, wave_kind: str,
                 pan: float, attack: float = 0.01,
                 release: float = 0.08) -> None:
    """Soma uma nota com envelope ADSR simples nos buffers estéreo."""
    table = _TABLES[wave_kind]
    freq = _midi_freq(midi)
    step = freq * _TABLE_SIZE / SAMPLE_RATE
    total = int(duration * SAMPLE_RATE)
    attack_n = max(1, int(attack * SAMPLE_RATE))
    release_n = max(1, int(release * SAMPLE_RATE))
    gain_l = velocity * math.sqrt(max(0.0, 1.0 - pan) / 2 + 0.25)
    gain_r = velocity * math.sqrt(max(0.0, 1.0 + pan) / 2 + 0.25)
    phase = 0.0
    end = min(len(buf_l), start + total)
    for i in range(start, end):
        n = i - start
        if n < attack_n:
            env = n / attack_n
        elif n > total - release_n:
            env = max(0.0, (total - n) / release_n)
        else:
            env = 1.0 - 0.25 * (n / max(1, total))  # decay suave
        sample = table[int(phase) % _TABLE_SIZE] * env
        buf_l[i] += sample * gain_l
        buf_r[i] += sample * gain_r
        phase += step


def _render_kick(buf_l: array, buf_r: array, start: int,
                 velocity: float) -> None:
    total = int(0.16 * SAMPLE_RATE)
    phase = 0.0
    for n in range(total):
        i = start + n
        if i >= len(buf_l):
            break
        t = n / SAMPLE_RATE
        freq = 130.0 * math.exp(-t * 28) + 42.0
        phase += 2 * math.pi * freq / SAMPLE_RATE
        env = math.exp(-t * 22)
        sample = math.sin(phase) * env * velocity
        buf_l[i] += sample
        buf_r[i] += sample


def _render_noise(buf_l: array, buf_r: array, start: int, duration: float,
                  velocity: float, rng: random.Random,
                  highpass: bool) -> None:
    total = int(duration * SAMPLE_RATE)
    previous = 0.0
    for n in range(total):
        i = start + n
        if i >= len(buf_l):
            break
        t = n / SAMPLE_RATE
        noise = rng.uniform(-1.0, 1.0)
        if highpass:  # chimbal: diferença aproxima passa-altas
            sample = (noise - previous) * 0.6
            previous = noise
        else:  # caixa: ruído + corpo tonal
            sample = noise * 0.75 + math.sin(2 * math.pi * 190 * t) * 0.35
        env = math.exp(-t * (55 if highpass else 26))
        value = sample * env * velocity
        buf_l[i] += value
        buf_r[i] += value


# ---------------------------------------------------------------------------
# Composição
# ---------------------------------------------------------------------------

def compose(style: str = "pop", bpm: int | None = None, scale: str = "maior",
            root: str = "C", bars: int = 8, seed: int | None = None,
            volumes: dict | None = None) -> dict:
    """Compõe e sintetiza; devolve {wav, metadata...}. ValueError se inválido."""
    if style not in STYLES:
        raise ValueError(f"Estilo inválido: {style}. "
                         f"Opções: {', '.join(STYLES)}.")
    if scale not in SCALES:
        raise ValueError(f"Escala inválida: {scale}. "
                         f"Opções: {', '.join(SCALES)}.")
    if root not in ROOTS:
        raise ValueError(f"Nota raiz inválida: {root}.")
    spec = STYLES[style]
    bpm = int(bpm) if bpm is not None else spec["default_bpm"]
    if not MIN_BPM <= bpm <= MAX_BPM:
        raise ValueError(f"BPM deve ficar entre {MIN_BPM} e {MAX_BPM}.")
    bars = int(bars)
    if not MIN_BARS <= bars <= MAX_BARS:
        raise ValueError(f"Compassos devem ficar entre {MIN_BARS} e {MAX_BARS}.")
    beat = 60.0 / bpm
    duration = bars * 4 * beat
    if duration > MAX_DURATION_SECONDS:
        raise ValueError(
            f"Duração de {duration:.0f}s acima do máximo de "
            f"{MAX_DURATION_SECONDS:.0f}s: aumente o BPM ou reduza os compassos.")
    volumes = volumes or {}
    vol = {k: min(1.0, max(0.0, float(volumes.get(k, default))))
           for k, default in (("melodia", 0.9), ("harmonia", 0.55),
                              ("baixo", 0.8), ("bateria", 0.8))}
    seed = int(seed) if seed is not None else random.SystemRandom().randrange(1, 2**31)
    rng = random.Random(seed)
    steps = SCALES[scale]["steps"]
    root_midi = 60 + ROOTS[root]  # tônica na oitava central (C4=60)
    if root_midi > 65:
        root_midi -= 12

    total_samples = int((duration + 0.25) * SAMPLE_RATE)  # cauda do release
    buf_l = array("f", bytes(4 * total_samples))
    buf_r = array("f", bytes(4 * total_samples))
    sixteenth = beat / 4

    chords_used: list[str] = []
    melody_notes: list[dict] = []
    degree = len(steps)  # começa uma oitava acima da tônica
    for bar in range(bars):
        chord_degree = spec["progression"][bar % len(spec["progression"])]
        chord = _chord(root_midi, steps, chord_degree)
        chords_used.append(_chord_name(chord))
        bar_start = bar * 4 * beat

        def at(step_index: int) -> int:
            offset = step_index * sixteenth
            if spec["swing"] and step_index % 2 == 1:
                offset += sixteenth * spec["swing"]
            return int((bar_start + offset) * SAMPLE_RATE)

        # Harmonia: pad do acorde o compasso inteiro (ataque lento).
        if spec["pad"] and vol["harmonia"] > 0:
            for j, midi in enumerate(chord):
                _render_note(buf_l, buf_r, at(0), midi, 4 * beat,
                             0.16 * vol["harmonia"], "sine",
                             pan=-0.35 + 0.35 * j, attack=0.25,
                             release=0.35)
        # Baixo: fundamental (e quinta ocasional) no padrão do estilo.
        if vol["baixo"] > 0:
            for step_index in spec["bass_pattern"]:
                midi = chord[0] - 12
                if rng.random() < 0.22:
                    midi = chord[2] - 12
                _render_note(buf_l, buf_r, at(step_index), midi,
                             sixteenth * 3.2, 0.5 * vol["baixo"], "sine",
                             pan=0.0, attack=0.005, release=0.06)
        # Melodia: passeio aleatório na escala, viés para notas do acorde
        # nos tempos fortes; durações de 1-4 semicolcheias.
        if vol["melodia"] > 0:
            step_index = 0
            while step_index < 16:
                if rng.random() > spec["melody_density"]:
                    step_index += rng.choice((1, 2))
                    continue
                move = rng.choice((-2, -1, -1, 0, 1, 1, 2))
                degree = max(2, min(2 * len(steps) + 2, degree + move))
                if step_index % 4 == 0 and rng.random() < 0.65:
                    # encaixa na nota do acorde mais próxima
                    chord_degrees = [chord_degree + len(steps) + o
                                     for o in (0, 2, 4)]
                    degree = min(chord_degrees, key=lambda d: abs(d - degree))
                length = rng.choice((2, 2, 3, 4)) if style != "ambiente" \
                    else rng.choice((4, 6, 8))
                length = min(length, 16 - step_index)
                midi = _scale_midi(root_midi, steps, degree)
                _render_note(buf_l, buf_r, at(step_index), midi,
                             length * sixteenth * 0.96,
                             0.42 * vol["melodia"], spec["wave"],
                             pan=rng.uniform(-0.18, 0.18),
                             attack=0.012, release=0.09)
                melody_notes.append({
                    "bar": bar + 1, "step": step_index,
                    "note": _note_name(midi), "midi": midi,
                    "length_steps": length})
                step_index += length
        # Bateria sintetizada.
        if vol["bateria"] > 0:
            for step_index in spec["kick"]:
                _render_kick(buf_l, buf_r, at(step_index),
                             0.85 * vol["bateria"])
            for step_index in spec["snare"]:
                _render_noise(buf_l, buf_r, at(step_index), 0.14,
                              0.5 * vol["bateria"], rng, highpass=False)
            for step_index in spec["hat"]:
                _render_noise(buf_l, buf_r, at(step_index), 0.05,
                              0.28 * vol["bateria"], rng, highpass=True)

    wav = _mix_to_wav(buf_l, buf_r)
    return {
        "wav": wav,
        "label": LABEL,
        "provider": "procedural",
        "source": "procedural",
        "fallback_reason": None,
        "style": style, "style_label": spec["label"],
        "bpm": bpm, "scale": scale, "scale_label": SCALES[scale]["label"],
        "root": root, "bars": bars, "seed": seed,
        "duration_seconds": round(len(wav) and (total_samples / SAMPLE_RATE), 3),
        "sample_rate": SAMPLE_RATE, "channels": 2,
        "chords": chords_used, "melody_note_count": len(melody_notes),
        "melody": melody_notes, "volumes": vol,
    }


def _mix_to_wav(buf_l: array, buf_r: array) -> bytes:
    """Soft-clip, normaliza pico a 0.89, fade curto e empacota WAV 16-bit."""
    peak = 0.0
    for i in range(len(buf_l)):
        buf_l[i] = math.tanh(buf_l[i])
        buf_r[i] = math.tanh(buf_r[i])
        peak = max(peak, abs(buf_l[i]), abs(buf_r[i]))
    gain = 0.89 / peak if peak > 0 else 1.0
    fade = int(0.02 * SAMPLE_RATE)
    frames = bytearray()
    pack = struct.Struct("<hh").pack
    total = len(buf_l)
    for i in range(total):
        env = 1.0
        if i < fade:
            env = i / fade
        elif i > total - fade:
            env = max(0.0, (total - i) / fade)
        left = int(max(-1.0, min(1.0, buf_l[i] * gain * env)) * 32767)
        right = int(max(-1.0, min(1.0, buf_r[i] * gain * env)) * 32767)
        frames += pack(left, right)
    out = io.BytesIO()
    with wave.open(out, "wb") as wav_file:
        wav_file.setnchannels(2)
        wav_file.setsampwidth(2)
        wav_file.setframerate(SAMPLE_RATE)
        wav_file.writeframes(bytes(frames))
    return out.getvalue()


# ---------------------------------------------------------------------------
# Persistência (isolamento por dono; leitura compartilhada via colaboração)
# ---------------------------------------------------------------------------

def tracks_used_bytes(owner_id: int) -> int:
    ensure_schema()
    row = db.query_one(
        "SELECT COALESCE(SUM(size_bytes), 0) AS total FROM music_tracks"
        " WHERE owner_id = ?", (owner_id,))
    return int(row["total"])


def save_track(settings: Settings, user, workspace_id: int, title: str,
               result: dict, project_id: int = 0) -> dict:
    """Grava WAV + registro; cota de armazenamento do plano aplicada."""
    ensure_schema()
    data = result["wav"]
    plan = plan_for_user(user)
    used = storage_used_bytes(user["id"]) + tracks_used_bytes(user["id"])
    if used + len(data) > plan["storage_bytes"]:
        raise QuotaExceeded(
            f"Limite de armazenamento do plano {plan['name']} atingido.")
    relative = Path("music") / str(user["id"]) / f"{uuid.uuid4().hex}.wav"
    target = settings.storage_dir / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    metadata = {k: result[k] for k in (
        "label", "provider", "source", "fallback_reason", "style_label",
        "scale_label", "chords", "melody_note_count", "sample_rate",
        "channels", "volumes") if k in result}
    for extra in ("prompt", "lyrics", "instrumental", "model", "license",
                  "generation_seconds", "load_seconds", "vram_peak_mb",
                  "gpu", "infer_steps"):
        if result.get(extra) is not None:
            metadata[extra] = result[extra]
    now = now_iso()
    try:
        track_id = db.execute(
            "INSERT INTO music_tracks (workspace_id, owner_id, project_id,"
            " title, style, bpm, scale, root, bars, seed, duration_seconds,"
            " storage_path, size_bytes, metadata, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (workspace_id, user["id"], int(project_id or 0), title,
             result["style"], result["bpm"], result["scale"], result["root"],
             result["bars"], result["seed"], result["duration_seconds"],
             relative.as_posix(), len(data),
             json.dumps(metadata, ensure_ascii=False), now, now))
    except Exception:
        target.unlink(missing_ok=True)
        raise
    if not db.query_one("SELECT id FROM artifacts WHERE owner_id = ?"
                        " AND storage_path = ?",
                        (user["id"], relative.as_posix())):
        db.execute(
            "INSERT INTO artifacts (workspace_id, owner_id, project_id,"
            " conversation_id, type, name, content, storage_path, version,"
            " created_at, updated_at, size_bytes) VALUES (?, ?, ?, NULL,"
            " 'music', ?, NULL, ?, 1, ?, ?, 0)",
            (workspace_id, user["id"], int(project_id or 0) or None,
             title if title.endswith(".wav") else title + ".wav",
             relative.as_posix(), now, now))
    return get_track_row(track_id)


def get_track_row(track_id: int):
    ensure_schema()
    return db.query_one("SELECT * FROM music_tracks WHERE id = ?",
                        (track_id,))


def track_dict(row, access_role: str | None = None) -> dict:
    try:
        metadata = json.loads(row["metadata"] or "{}")
    except ValueError:
        metadata = {}
    return {
        "id": row["id"], "title": row["title"],
        "owner_id": row["owner_id"], "workspace_id": row["workspace_id"],
        "project_id": row["project_id"] or None,
        "style": row["style"], "bpm": row["bpm"], "scale": row["scale"],
        "root": row["root"], "bars": row["bars"], "seed": row["seed"],
        "duration_seconds": row["duration_seconds"],
        "size_bytes": row["size_bytes"],
        # Rótulo REAL da faixa (IA vs procedural), gravado na geração;
        # faixas antigas sem metadata são procedurais por construção.
        "label": metadata.get("label") or LABEL,
        "provider": metadata.get("provider") or "procedural",
        "fallback_reason": metadata.get("fallback_reason"),
        "metadata": metadata, "access_role": access_role,
        "download_url": f"/api/v1/music/tracks/{row['id']}/download",
        "created_at": row["created_at"], "updated_at": row["updated_at"],
    }


def resolve_track_path(settings: Settings, row) -> Path | None:
    base = settings.storage_dir.resolve()
    candidate = (base / row["storage_path"]).resolve()
    if base not in candidate.parents:
        return None
    return candidate if candidate.is_file() else None


# ---------------------------------------------------------------------------
# Geração generativa (ACE-Step local, subprocesso GPU)
# ---------------------------------------------------------------------------

_STYLE_TAGS_EN = {
    "pop": "pop, catchy melody, polished production",
    "lofi": "lo-fi hip hop, warm vinyl, mellow chords",
    "eletronica": "electronic dance, synth bass, driving beat",
    "classica": "classical, piano and strings, elegant",
    "jazz": "jazz, piano trio, double bass, brushed drums",
    "ambiente": "ambient, atmospheric pads, calm, spacious",
}
_SCALE_TAGS_EN = {
    "maior": "major key", "menor_natural": "minor key",
    "menor_harmonica": "harmonic minor key", "dorico": "dorian mode",
    "pentatonica_maior": "major pentatonic",
    "pentatonica_menor": "minor pentatonic",
}


def build_generative_prompt(prompt: str = "", style: str = "pop",
                            bpm: int | None = None, scale: str = "maior",
                            root: str = "C", lyrics: str = "") -> str:
    """Prompt de tags do ACE-Step: o do usuário manda; sem prompt, monta
    a partir de estilo/BPM/escala/raiz (tags em inglês, como o modelo
    foi treinado). Letra presente => vocal; ausente => instrumental."""
    tags = (prompt or "").strip()
    if not tags:
        tags = _STYLE_TAGS_EN.get(style, style)
        if bpm:
            tags += f", {int(bpm)} bpm"
        tags += f", {root} {_SCALE_TAGS_EN.get(scale, scale)}"
    if not (lyrics or "").strip() and "instrumental" not in tags.lower():
        tags += ", instrumental, no vocals"
    return tags[:1000]


def effective_provider(requested: str) -> tuple[str, dict]:
    """Resolve auto/generative/procedural ANTES da cota (o router reserva
    o kind certo). Devolve (provider_efetivo, disponibilidade)."""
    state = generative_availability()
    if requested == "procedural":
        return "procedural", state
    if requested == "generative":
        if not state["available"]:
            raise MusicUnavailable(state["reason"])
        return GENERATIVE_PROVIDER, state
    if requested == "auto":
        return (GENERATIVE_PROVIDER if state["available"]
                else "procedural"), state
    raise ValueError("provider deve ser auto, generative ou procedural.")


def generate_generative(prompt: str = "", lyrics: str = "",
                        duration_seconds: float = DEFAULT_AI_DURATION_SECONDS,
                        seed: int | None = None,
                        infer_steps: int = DEFAULT_INFER_STEPS,
                        style: str = "pop", bpm: int | None = None,
                        scale: str = "maior", root: str = "C") -> dict:
    """Geração REAL via subprocesso ACE-Step. Sem fallback aqui: modelo
    ausente -> MusicUnavailable; falha de runtime -> RuntimeError/
    TimeoutError. Nos testes esta função é substituída por dublê
    ROTULADO (tests/test_music_generative.py)."""
    state = generative_availability()
    if not state["available"]:
        raise MusicUnavailable(state["reason"])
    duration = float(duration_seconds)
    if not MIN_AI_DURATION_SECONDS <= duration <= MAX_AI_DURATION_SECONDS:
        raise ValueError(
            f"Duração da música IA deve ficar entre "
            f"{MIN_AI_DURATION_SECONDS:.0f}s e "
            f"{MAX_AI_DURATION_SECONDS:.0f}s.")
    steps = int(infer_steps)
    if not MIN_INFER_STEPS <= steps <= MAX_INFER_STEPS:
        raise ValueError(f"infer_steps deve ficar entre {MIN_INFER_STEPS} "
                         f"e {MAX_INFER_STEPS}.")
    seed = int(seed) if seed is not None else \
        random.SystemRandom().randrange(1, 2**31)
    final_prompt = build_generative_prompt(prompt, style, bpm, scale, root,
                                           lyrics)
    final_lyrics = (lyrics or "").strip() or "[inst]"
    request = {
        "prompt": final_prompt,
        "lyrics": final_lyrics,
        "audio_duration": duration,
        "infer_step": steps,
        "guidance_scale": 15.0,
        "seed": seed,
        "model_dir": str(generative_model_dir()),
    }
    # Fila única da A10 compartilhada com o SDXL (image_gen): nunca os
    # dois modelos na VRAM ao mesmo tempo.
    from . import image_gen
    try:
        with image_gen.gpu_slot(
                timeout_seconds=generative_gpu_wait_seconds()):
            outcome = _run_music_worker(request)
    except image_gen.GpuBusy as exc:
        raise MusicUnavailable(
            f"{exc} Tente de novo em instantes; sua cota foi "
            "reembolsada.") from exc
    wav_bytes = outcome.pop("wav")
    return {
        "wav": wav_bytes,
        "label": GENERATIVE_LABEL,
        "provider": GENERATIVE_PROVIDER,
        "source": "ace-step-local",
        "fallback_reason": None,
        "style": style, "style_label": STYLES.get(style, {}).get(
            "label", style),
        "bpm": int(bpm) if bpm else 0,
        "scale": scale, "scale_label": SCALES.get(scale, {}).get(
            "label", scale),
        "root": root, "bars": 0, "seed": seed,
        "duration_seconds": outcome["duration_seconds"],
        "sample_rate": outcome["sample_rate"],
        "channels": outcome["channels"],
        "chords": [], "melody_note_count": 0, "melody": [], "volumes": {},
        "prompt": final_prompt,
        "lyrics": "" if final_lyrics == "[inst]" else final_lyrics,
        "instrumental": final_lyrics == "[inst]",
        "model": GENERATIVE_MODEL_NAME,
        "license": GENERATIVE_LICENSE,
        "infer_steps": steps,
        "load_seconds": outcome.get("load_seconds"),
        "generation_seconds": outcome.get("generation_seconds"),
        "vram_peak_mb": outcome.get("vram_peak_mb"),
        "gpu": outcome.get("gpu"),
    }


def _run_music_worker(request: dict) -> dict:
    """Roda app/music_worker.py, lê eventos JSON e valida o WAV real."""
    with tempfile.TemporaryDirectory(prefix="pandora-music-") as tmp:
        tmp_dir = Path(tmp)
        request_path = tmp_dir / "request.json"
        output_path = tmp_dir / "track.wav"
        request_path.write_text(json.dumps(request, ensure_ascii=False),
                                encoding="utf-8")
        command = [generative_python(), str(generative_worker_script()),
                   "--request", str(request_path),
                   "--output", str(output_path)]
        started = time.time()
        deadline = started + generative_timeout_seconds()
        env = dict(os.environ)
        shared = Path(_env("PANDORA_FFMPEG_SHARED_DIR",
                           r"F:\PandoraAstra\toolchain\ffmpeg-shared\bin"))
        if shared.is_dir():
            env["PATH"] = str(shared) + os.pathsep + env.get("PATH", "")
        proc = subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", env=env)
        lines: list[str] = []

        def _reader() -> None:
            assert proc.stdout is not None
            for line in proc.stdout:
                lines.append(line.strip())

        reader = threading.Thread(target=_reader, daemon=True,
                                  name="music-worker-reader")
        reader.start()
        done: dict | None = None
        error_message: str | None = None
        seen = 0
        while True:
            while seen < len(lines):
                raw, seen = lines[seen], seen + 1
                try:
                    event = json.loads(raw)
                except ValueError:
                    continue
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
                    f"Geração de música IA excedeu "
                    f"{generative_timeout_seconds()}s e foi interrompida. "
                    "Sua cota foi reembolsada.")
            time.sleep(0.1)
        stderr = ""
        try:
            if proc.stderr is not None:
                stderr = proc.stderr.read() or ""
        except Exception:
            stderr = ""
        if done is None or proc.returncode != 0 or not output_path.is_file():
            detail = error_message or stderr.strip()[-400:] or \
                f"worker saiu com código {proc.returncode} sem gerar áudio"
            raise RuntimeError(f"Falha no ACE-Step local: {detail}")
        wav_bytes = output_path.read_bytes()
    # Valida o WAV de verdade (nunca aceita arquivo disfarçado).
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wav_file:
            channels = wav_file.getnchannels()
            sample_rate = wav_file.getframerate()
            frames = wav_file.getnframes()
            raw = wav_file.readframes(frames)
    except (wave.Error, EOFError) as exc:
        raise RuntimeError(
            f"Worker não produziu um WAV válido: {exc}") from exc
    if frames <= 0 or not any(raw):
        raise RuntimeError("Worker produziu WAV vazio/silencioso.")
    return {
        "wav": wav_bytes,
        "duration_seconds": round(frames / sample_rate, 3),
        "sample_rate": sample_rate,
        "channels": channels,
        "load_seconds": done.get("load_seconds"),
        "generation_seconds": done.get("generation_seconds"),
        "vram_peak_mb": done.get("vram_peak_mb"),
        "gpu": done.get("gpu"),
    }


def generate_track(provider: str = "auto", fallback_reason: str | None = None,
                   **kwargs) -> dict:
    """Orquestra provider efetivo já resolvido pelo router (cota certa).

    ``provider`` aqui é o EFETIVO (ace-step|procedural); ``auto`` também
    é aceito para uso direto/teste e resolve na hora. Fallback procedural
    só com modelo ausente, sempre com ``fallback_reason``.
    """
    generative_kwargs = {k: kwargs.pop(k) for k in (
        "prompt", "lyrics", "duration_seconds", "infer_steps")
        if k in kwargs}
    if provider == "auto":
        provider, state = effective_provider("auto")
        if provider == "procedural":
            fallback_reason = state["reason"]
    if provider == GENERATIVE_PROVIDER:
        shared = {k: v for k, v in kwargs.items() if k in (
            "style", "bpm", "scale", "root", "seed")}
        return generate_generative(**generative_kwargs, **shared)
    if provider == "procedural":
        # kwargs procedurais: style/bpm/scale/root/bars/seed/volumes.
        procedural_kwargs = {k: v for k, v in kwargs.items() if k in (
            "style", "bpm", "scale", "root", "bars", "seed", "volumes")}
        result = compose(**procedural_kwargs)
        if fallback_reason:
            result["fallback_reason"] = fallback_reason
        return result
    raise ValueError("provider deve ser auto, generative ou procedural.")
