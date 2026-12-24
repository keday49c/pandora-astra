"""Launcher desktop do Pandora Astra (Windows, empacotado com PyInstaller).

Sobe o MESMO app FastAPI em 127.0.0.1 e abre a interface no navegador
(Edge em modo --app quando existir, senão o navegador padrão). Os dados
ficam fora da pasta de instalação: %LOCALAPPDATA%\\PandoraAstra\\data
(desinstalar/atualizar não apaga projetos). Nenhum segredo vai no pacote:
sem AZURE_* configurado pelo próprio usuário, a IA aparece como
"não configurada" — igual ao app web sem provedor.

Uso: PandoraAstra.exe [--port 8123] [--data-dir CAMINHO] [--no-browser]
"""
from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path


def default_data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "PandoraAstra" / "data"


def pick_port(preferred: int) -> int:
    """Porta preferida se livre; senão uma efêmera (evita colisão)."""
    for candidate in (preferred, 0):
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", candidate))
                return int(sock.getsockname()[1])
            except OSError:
                continue
    raise RuntimeError("Nenhuma porta local livre para o Pandora Astra.")


def _open_when_ready(url: str, timeout: float = 30.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url + "/health/live", timeout=2) as resp:
                if resp.status == 200:
                    break
        except Exception:
            time.sleep(0.3)
    # Edge --app = janela própria sem barra de endereço (mesmo padrão do
    # executável gerado); sem Edge, navegador padrão.
    edge_candidates = [
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
        / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        / "Microsoft/Edge/Application/msedge.exe",
    ]
    for edge in edge_candidates:
        if edge.is_file():
            import subprocess
            subprocess.Popen([str(edge), f"--app={url}"])
            return
    webbrowser.open(url)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="PandoraAstra")
    parser.add_argument("--port", type=int,
                        default=int(os.environ.get("PANDORA_PORT", "8123")))
    parser.add_argument("--data-dir", default=os.environ.get("PANDORA_DATA_DIR", ""))
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)

    data_dir = Path(args.data_dir).expanduser() if args.data_dir else default_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "storage").mkdir(parents=True, exist_ok=True)
    port = pick_port(args.port)

    # Configuração local honesta: só loopback, sem cookie Secure (HTTP local),
    # sem segredo embutido. Variáveis já definidas pelo usuário prevalecem.
    os.environ.setdefault("PANDORA_HOST", "127.0.0.1")
    os.environ["PANDORA_PORT"] = str(port)
    os.environ["PANDORA_DATA_DIR"] = str(data_dir)
    os.environ.setdefault("PANDORA_STORAGE_DIR", str(data_dir / "storage"))
    os.environ.setdefault("PANDORA_COOKIE_SECURE", "0")
    os.environ.setdefault("PANDORA_PUBLIC_BASE_URL", f"http://127.0.0.1:{port}")

    # Raiz do pacote: no PyInstaller, _MEIPASS; em dev, a raiz do repo.
    bundle_root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
    if str(bundle_root) not in sys.path:
        sys.path.insert(0, str(bundle_root))
    os.chdir(bundle_root)

    from app.config import load_settings
    from app.main import create_app
    import uvicorn

    settings = load_settings()
    app = create_app(settings)
    url = f"http://127.0.0.1:{port}"
    if not args.no_browser:
        threading.Thread(target=_open_when_ready, args=(url,), daemon=True).start()
    print(f"Pandora Astra em {url} (dados em {data_dir}). Feche esta janela para encerrar.")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
