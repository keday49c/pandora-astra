# -*- mode: python ; coding: utf-8 -*-
"""Spec do PyInstaller: app desktop onedir (rápido de abrir, fácil de
inspecionar/atualizar). Rodar via build-installer.ps1, que gera o ícone
e define PANDORA_VERSION. Sem segredos: só código + frontend."""
import os
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parents[1]
ICON = Path(SPECPATH) / "pandora-astra.ico"

a = Analysis(
    [str(Path(SPECPATH) / "desktop_launcher.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[(str(ROOT / "frontend"), "frontend")],
    hiddenimports=[
        "uvicorn.logging", "uvicorn.loops.auto", "uvicorn.protocols.http.auto",
        "uvicorn.protocols.websockets.auto", "uvicorn.lifespan.on",
        "uvicorn.lifespan.off", "multipart", "PIL.Image",
    ],
    hookspath=[], hooksconfig={}, runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "numpy", "pandas"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [], exclude_binaries=True,
    name="PandoraAstra", debug=False, bootloader_ignore_signals=False,
    strip=False, upx=False, console=True,  # console = fechar a janela encerra
    icon=str(ICON) if ICON.is_file() else None,
)
coll = COLLECT(
    exe, a.binaries, a.datas, strip=False, upx=False,
    name="PandoraAstra",
)
