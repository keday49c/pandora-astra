"""Download público do instalador Windows do Pandora Astra.

O artefato é gerado na VM Windows por
infrastructure/windows/build-installer.ps1 -PublishTo <pasta> e servido
daqui com tamanho e SHA-256 calculados do arquivo real (cache por
mtime+tamanho). Sem artefato publicado, responde indisponível honesto —
nunca um link quebrado nem hash inventado.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from ..config import Settings

# Só estes nomes são servidos (sem path traversal, sem arquivo arbitrário).
_PATTERNS = (
    (re.compile(r"^PandoraAstra-Setup-([\d.]+)\.exe$"), "inno-setup-exe"),
    (re.compile(r"^PandoraAstra-([\d.]+)-windows\.zip$"), "zip-install-ps1"),
)
_hash_cache: dict[tuple[str, int, int], str] = {}


def downloads_dir(settings: Settings) -> Path:
    configured = getattr(settings, "downloads_dir", None)
    if configured:
        return Path(configured)
    return settings.data_dir / "downloads"


def _sha256(path: Path) -> str:
    stat = path.stat()
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    if key not in _hash_cache:
        digest = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(chunk)
        _hash_cache.clear()
        _hash_cache[key] = digest.hexdigest()
    return _hash_cache[key]


def find_windows_artifact(settings: Settings) -> dict | None:
    """Artefato mais novo publicado (Setup .exe tem prioridade no empate)."""
    folder = downloads_dir(settings)
    if not folder.is_dir():
        return None
    candidates = []
    for path in folder.iterdir():
        if not path.is_file():
            continue
        for pattern, kind in _PATTERNS:
            match = pattern.match(path.name)
            if match:
                candidates.append((path.stat().st_mtime, kind == "inno-setup-exe",
                                   path, match.group(1), kind))
                break
    if not candidates:
        return None
    _, _, path, version, kind = max(candidates, key=lambda c: (c[0], c[1]))
    return {"path": path, "version": version, "kind": kind}


def windows_download_info(settings: Settings) -> dict:
    artifact = find_windows_artifact(settings)
    base = {
        "product": "Pandora Astra",
        "platform": "windows-x64",
        "signed": False,
        "instructions_url": "/baixar",
        "notes": (
            "Instalação por usuário, sem administrador. Dados em "
            "%LOCALAPPDATA%\\PandoraAstra\\data (preservados ao desinstalar). "
            "O instalador ainda não tem assinatura de código: o Windows "
            "SmartScreen pode avisar na primeira abertura — confira o "
            "SHA-256 abaixo antes de executar."
        ),
    }
    if artifact is None:
        return {**base, "available": False, "version": None, "file": None,
                "size_bytes": None, "sha256": None, "download_url": None,
                "reason": ("Instalador Windows ainda não publicado nesta "
                           "instância. Gere na VM Windows com "
                           "infrastructure/windows/build-installer.ps1 "
                           "-PublishTo <pasta-de-downloads>.")}
    path: Path = artifact["path"]
    return {**base, "available": True, "version": artifact["version"],
            "kind": artifact["kind"], "file": path.name,
            "size_bytes": path.stat().st_size, "sha256": _sha256(path),
            "download_url": "/api/v1/downloads/windows/file", "reason": None}
