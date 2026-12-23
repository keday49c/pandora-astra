"""Música procedural (seção 18): composição gerada por código, WAV real.

HONESTIDADE: isto NÃO é IA generativa nem modelo de áudio. É síntese
procedural determinística (regras de harmonia/melodia/ritmo + osciladores
e ruído sintetizados em Python puro, biblioteca padrão apenas). A interface
deve rotular exatamente assim: "Composição procedural gerada por código".

O usuário escolhe estilo, BPM, escala, nota raiz, compassos e semente;
o motor monta progressão de acordes do estilo, melodia por passeio
aleatório sobre a escala (semente reproduzível), baixo, pad de harmonia
e bateria sintetizada (bumbo/caixa/chimbal), mixa em estéreo com pan,
normaliza e devolve WAV PCM 16-bit baixável.

Persistência: tabela própria ``music_tracks`` criada de forma aditiva e
idempotente por este módulo (mesmo padrão de prompt_library/billing),
arquivo em ``storage_dir/music/<user_id>/<uuid>.wav``. Cotas no router
(kind ``music_generate`` no ledger + armazenamento do plano).
"""
from __future__ import annotations

import io
import json
import math
import random
import struct
import uuid
import wave
from array import array
from pathlib import Path

from .. import db
from ..config import Settings
from ..security import now_iso
from .quotas import QuotaExceeded, plan_for_user, storage_used_bytes

SAMPLE_RATE = 22050
LABEL = "Composição procedural gerada por código (não é IA generativa)"
MAX_DURATION_SECONDS = 90.0
MIN_BPM, MAX_BPM = 40, 200
MIN_BARS, MAX_BARS = 2, 32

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
    return {
        "label": LABEL,
        "procedural": True,
        "generative_ai": False,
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
        "label", "style_label", "scale_label", "chords",
        "melody_note_count", "sample_rate", "channels", "volumes")}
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
        "size_bytes": row["size_bytes"], "label": LABEL,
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
