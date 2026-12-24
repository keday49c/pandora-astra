"""Build REAL de executável a partir do projeto web gerado.

Windows (.exe): PyInstaller (onefile, sem console) empacotando um shell
stdlib que serve os arquivos do projeto em 127.0.0.1 (porta efêmera) e
abre janela própria do app via Microsoft Edge em modo --app (WebView2/
Chromium, sem barra de endereço, perfil próprio por app); sem Edge, abre
o navegador padrão. Sem login/senha: abre direto no sistema. O processo
encerra sozinho quando a janela fecha (heartbeat da página).

Android (.apk): WebView APK assinado com chave debug, montado sem Gradle
(aapt2 + javac + d8 + zipalign + apksigner do Android SDK build-tools).
Instalável em qualquer Android (sideload); assinatura debug é rotulada
no resultado — não é assinatura de loja.

macOS (.app): indisponível honesto — não há Mac na infraestrutura e
PyInstaller não faz cross-compile. Nunca entregamos PWA/ZIP disfarçado.

Toolchain ausente = 503 honesto ANTES de cobrar cota. Em dev (Linux),
o build Windows/Android responde indisponível com o motivo exato; os
testes usam dublê rotulado injetado (nunca em produção).
"""
from __future__ import annotations

import colorsys
import hashlib
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import unicodedata
import zipfile
import zlib
from pathlib import Path

from .. import db
from ..config import Settings
from . import governor
from . import jobs as jobs_service
from .quotas import record_usage

PLATFORMS = ("windows", "android", "macos")
JOB_KIND = "executable_build"
USAGE_KIND = "executable_build"
MAX_PROJECT_BYTES = 60 * 1024 * 1024
MAX_PROJECT_FILES = 500
# Estimativa de armazenamento cobrada na checagem de cota antes do build
# (o .exe onefile fica ~10-15 MB; o APK, bem menor). Não pode passar do
# storage do plano Free (20 MB) ou nenhum usuário Free builda.
ESTIMATED_OUTPUT_BYTES = {"windows": 15 * 1024 * 1024,
                          "android": 5 * 1024 * 1024}
BUILD_TIMEOUT_SECONDS = 900

MACOS_UNAVAILABLE_REASON = (
    "Build para macOS (.app) indisponível: não há nenhum Mac na "
    "infraestrutura e o empacotador não faz cross-compile para macOS. "
    "Não entregamos PWA/ZIP disfarçado de .app. Use o executável "
    "Windows, o APK Android ou o ZIP do projeto."
)


class BuildError(Exception):
    """Falha real de build (vira job failed + reembolso de cota)."""


class ToolchainUnavailable(Exception):
    def __init__(self, platform_name: str, reason: str):
        super().__init__(reason)
        self.platform = platform_name
        self.reason = reason


# ---------------------------------------------------------------------------
# Nome do app / ícone
# ---------------------------------------------------------------------------

def sanitize_app_name(name: str, fallback: str = "Meu App") -> str:
    """Nome seguro p/ arquivo .exe/.apk e título de janela (mantém acentos
    no título; o nome do arquivo usa a forma sem acentos)."""
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", name or "")
    clean = re.sub(r"\s+", " ", clean).strip(" .")
    return (clean or fallback)[:60]


def file_stem(app_name: str) -> str:
    ascii_name = unicodedata.normalize("NFKD", app_name)
    ascii_name = ascii_name.encode("ascii", "ignore").decode("ascii")
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", ascii_name).strip("-.")
    return stem or "Meu-App"


def _png_bytes(size: int, pixel) -> bytes:
    """PNG RGBA codificado só com stdlib (zlib + struct)."""
    raw = bytearray()
    for y in range(size):
        raw.append(0)  # filtro None
        for x in range(size):
            raw.extend(pixel(x, y))
    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))
    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
            + chunk(b"IEND", b""))


def generated_icon_png(app_name: str, size: int = 256) -> bytes:
    """Ícone geométrico determinístico (gradiente + estrela) a partir do
    nome do projeto — sem depender de Pillow no venv do app."""
    seed = int(hashlib.sha256(app_name.encode("utf-8")).hexdigest()[:8], 16)
    hue = (seed % 360) / 360.0
    c1 = colorsys.hsv_to_rgb(hue, 0.75, 0.55)
    c2 = colorsys.hsv_to_rgb((hue + 0.12) % 1.0, 0.85, 0.95)
    radius = size * 0.22
    center = size / 2.0

    def pixel(x: int, y: int):
        # Cantos arredondados (transparente fora).
        dx = max(radius - x, x - (size - 1 - radius), 0)
        dy = max(radius - y, y - (size - 1 - radius), 0)
        if dx * dx + dy * dy > radius * radius:
            return (0, 0, 0, 0)
        t = (x + y) / (2.0 * size)
        r = int(255 * (c1[0] + (c2[0] - c1[0]) * t))
        g = int(255 * (c1[1] + (c2[1] - c1[1]) * t))
        b = int(255 * (c1[2] + (c2[2] - c1[2]) * t))
        # Estrela de 4 pontas branca no centro.
        sx = abs(x - center) / (size * 0.34)
        sy = abs(y - center) / (size * 0.34)
        if sx ** 0.55 + sy ** 0.55 < 1.0:
            return (255, 255, 255, 255)
        return (r, g, b, 255)

    return _png_bytes(size, pixel)


def png_to_ico(png: bytes, size: int = 256) -> bytes:
    """ICO moderno (PNG embutido, Windows Vista+) com uma entrada."""
    header = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack(
        "<BBBBHHII", 0 if size >= 256 else size, 0 if size >= 256 else size,
        0, 0, 1, 32, len(png), len(header) + 16)
    return header + entry + png


def project_icon(files: list[tuple[str, bytes]], app_name: str) -> tuple[bytes, bytes]:
    """(ico_bytes, png_bytes): usa ícone do próprio projeto se houver
    (favicon.ico / icon.png / logo.png na raiz); senão gera um."""
    by_path = {p.lower(): data for p, data in files}
    if "favicon.ico" in by_path and by_path["favicon.ico"][:4] in (
            b"\x00\x00\x01\x00", b"\x00\x00\x02\x00"):
        return by_path["favicon.ico"], generated_icon_png(app_name, 192)
    for candidate in ("icon.png", "logo.png", "favicon.png"):
        data = by_path.get(candidate)
        if data and data[:8] == b"\x89PNG\r\n\x1a\n":
            return png_to_ico(data), data
    png = generated_icon_png(app_name, 256)
    return png_to_ico(png), generated_icon_png(app_name, 192)


# ---------------------------------------------------------------------------
# Coleta de arquivos do projeto
# ---------------------------------------------------------------------------

def collect_project_files(settings: Settings,
                          project_id: int) -> list[tuple[str, bytes]]:
    rows = db.query_all(
        "SELECT * FROM project_files WHERE project_id = ? ORDER BY path",
        (project_id,))
    if not rows:
        raise BuildError("Projeto sem arquivos para empacotar.")
    if len(rows) > MAX_PROJECT_FILES:
        raise BuildError(
            f"Projeto com {len(rows)} arquivos excede o limite de "
            f"{MAX_PROJECT_FILES} arquivos por build.")
    files: list[tuple[str, bytes]] = []
    total = 0
    for row in rows:
        path = row["path"].replace("\\", "/").lstrip("/")
        if not path or ".." in path.split("/"):
            raise BuildError(f"Caminho de arquivo inválido no projeto: {path!r}")
        if row["storage_path"]:
            target = settings.storage_dir / row["storage_path"]
            if not target.is_file():
                raise BuildError(
                    f"Arquivo '{path}' não está mais no storage.")
            data = target.read_bytes()
        else:
            data = (row["content"] or "").encode("utf-8")
        total += len(data)
        if total > MAX_PROJECT_BYTES:
            raise BuildError(
                "Projeto excede o limite de 60 MB para build de executável.")
        files.append((path, data))
    return files


def ensure_entry(files: list[tuple[str, bytes]],
                 app_name: str) -> list[tuple[str, bytes]]:
    """Garante index.html na raiz (entrada do app) com título e favicon.
    Sem index.html: se houver um único .html na raiz, ele vira a entrada;
    senão erro honesto listando o que falta."""
    paths = {p for p, _ in files}
    files = list(files)
    if "index.html" not in paths:
        root_html = [p for p in paths if "/" not in p and p.lower().endswith(".html")]
        if len(root_html) != 1:
            raise BuildError(
                "O projeto precisa de um index.html na raiz para virar "
                "executável (é a tela inicial do app). "
                f"Arquivos HTML na raiz encontrados: {root_html or 'nenhum'}.")
        entry_data = dict(files)[root_html[0]]
        files.append(("index.html", entry_data))
        paths.add("index.html")
    # Título/favicon na cópia empacotada (original do projeto intacto).
    out = []
    for path, data in files:
        if path == "index.html":
            text = data.decode("utf-8", errors="replace")
            inject = ""
            if "<title" not in text.lower():
                title = (app_name.replace("&", "&amp;").replace("<", "&lt;"))
                inject += f"<title>{title}</title>"
            if "rel=\"icon\"" not in text and "rel='icon'" not in text:
                inject += '<link rel="icon" href="favicon.ico">'
            if inject:
                if "</head>" in text.lower():
                    idx = text.lower().index("</head>")
                    text = text[:idx] + inject + text[idx:]
                else:
                    text = inject + text
            data = text.encode("utf-8")
        out.append((path, data))
    return out


# ---------------------------------------------------------------------------
# Shell do executável Windows (stdlib puro, embutido no .exe)
# ---------------------------------------------------------------------------

SHELL_SOURCE = '''"""App gerado pela Pandora Astra: serve o projeto localmente e abre
janela própria (Edge --app) ou o navegador padrão. Sem login/senha."""
import mimetypes
import os
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

APP_NAME = %APP_NAME_REPR%
BASE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
SITE = BASE / "site"
STATE = {"last_heartbeat": None, "started": time.time()}

HEARTBEAT_JS = (
    "<script>(function(){function hb(){fetch('/__heartbeat',"
    "{method:'POST',keepalive:true}).catch(function(){});}"
    "hb();setInterval(hb,2000);"
    "window.addEventListener('beforeunload',function(){"
    "navigator.sendBeacon('/__quit');});})();</script>"
)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path == "/__heartbeat":
            STATE["last_heartbeat"] = time.time()
            self.send_response(204)
            self.end_headers()
        elif self.path == "/__quit":
            STATE["last_heartbeat"] = 0
            self.send_response(204)
            self.end_headers()
        else:
            self.send_error(404)

    def do_GET(self):
        self._serve(head=False)

    def do_HEAD(self):
        self._serve(head=True)

    def _serve(self, head):
        rel = unquote(urlparse(self.path).path).lstrip("/") or "index.html"
        if ".." in rel.split("/"):
            self.send_error(403)
            return
        target = (SITE / rel).resolve()
        if SITE.resolve() not in target.parents and target != SITE.resolve():
            self.send_error(403)
            return
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file():
            self.send_error(404)
            return
        data = target.read_bytes()
        media = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if target.suffix.lower() in (".html", ".htm"):
            text = data.decode("utf-8", errors="replace")
            if "</body>" in text.lower():
                idx = text.lower().rindex("</body>")
                text = text[:idx] + HEARTBEAT_JS + text[idx:]
            else:
                text += HEARTBEAT_JS
            data = text.encode("utf-8")
            media = "text/html; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", media)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if not head:
            self.wfile.write(data)


def find_edge():
    candidates = [
        Path(os.environ.get("ProgramFiles(x86)", r"C:\\Program Files (x86)"))
        / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("ProgramFiles", r"C:\\Program Files"))
        / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("LOCALAPPDATA", ""))
        / "Microsoft/Edge/Application/msedge.exe",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def open_window(url):
    edge = find_edge()
    if edge:
        profile = (Path(os.environ.get("LOCALAPPDATA", "."))
                   / "PandoraAstraApps" / APP_NAME / "webview-profile")
        profile.mkdir(parents=True, exist_ok=True)
        try:
            subprocess.Popen([
                edge, "--app=" + url, "--window-size=1280,800",
                "--user-data-dir=" + str(profile),
                "--no-first-run", "--disable-extensions",
            ])
            return "edge-app"
        except OSError:
            pass
    webbrowser.open(url)
    return "browser"


def main():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    url = "http://127.0.0.1:%d/" % port
    print(APP_NAME + " em " + url, flush=True)
    port_file = os.environ.get("PANDORA_EXE_PORT_FILE")
    if port_file:
        Path(port_file).write_text(url, encoding="utf-8")
    if os.environ.get("PANDORA_EXE_NO_WINDOW") != "1":
        open_window(url)
    grace = float(os.environ.get("PANDORA_EXE_GRACE_SECONDS", "120"))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        while True:
            time.sleep(1)
            last = STATE["last_heartbeat"]
            if last is not None and time.time() - last > 10:
                break  # janela fechou
            if last is None and time.time() - STATE["started"] > grace:
                break  # janela nunca abriu
    except KeyboardInterrupt:
        pass
    server.shutdown()


if __name__ == "__main__":
    main()
'''


def render_shell(app_name: str) -> str:
    return SHELL_SOURCE.replace("%APP_NAME_REPR%", repr(app_name))


# ---------------------------------------------------------------------------
# Descoberta de toolchain (honesta: sem toolchain, sem build)
# ---------------------------------------------------------------------------

def _pyinstaller_command() -> list[str] | None:
    env_cmd = os.environ.get("PANDORA_PYINSTALLER", "").strip()
    if env_cmd:
        return [env_cmd]
    build_python = os.environ.get("PANDORA_BUILD_PYTHON", "").strip()
    if build_python:
        return [build_python, "-m", "PyInstaller"]
    found = shutil.which("pyinstaller")
    if found:
        return [found]
    for candidate in (r"C:\Python312\Scripts\pyinstaller.exe",
                      r"C:\Python311\Scripts\pyinstaller.exe",
                      r"C:\Python313\Scripts\pyinstaller.exe"):
        if Path(candidate).is_file():
            return [candidate]
    import importlib.util
    if importlib.util.find_spec("PyInstaller") is not None:
        return [sys.executable, "-m", "PyInstaller"]
    return None


def _android_sdk_dir() -> Path | None:
    for env in ("PANDORA_ANDROID_SDK_HOME", "ANDROID_SDK_ROOT", "ANDROID_HOME"):
        value = os.environ.get(env, "").strip()
        if value and Path(value).is_dir():
            return Path(value)
    for candidate in (r"F:\PandoraAstra\toolchain\android-sdk",
                      str(Path.home() / "android-sdk"),
                      str(Path.home() / "Android" / "Sdk")):
        if Path(candidate).is_dir():
            return Path(candidate)
    return None


def _java_home() -> Path | None:
    for env in ("PANDORA_JAVA_HOME", "JAVA_HOME"):
        value = os.environ.get(env, "").strip()
        if value and (Path(value) / "bin").is_dir():
            return Path(value)
    roots = [Path(r"F:\PandoraAstra\toolchain"), Path.home()]
    for root in roots:
        if root.is_dir():
            for child in sorted(root.glob("jdk*")):
                if (child / "bin" / ("java.exe" if os.name == "nt" else "java")).is_file():
                    return child
    java = shutil.which("java")
    if java:
        return Path(java).resolve().parent.parent
    return None


def _android_tools() -> dict | None:
    """Ferramentas do build-tools mais novo + android.jar da plataforma
    mais nova. None se o SDK estiver incompleto."""
    sdk = _android_sdk_dir()
    java_home = _java_home()
    if sdk is None or java_home is None:
        return None
    build_tools = sorted((sdk / "build-tools").glob("*")) if (sdk / "build-tools").is_dir() else []
    platforms = sorted((sdk / "platforms").glob("android-*")) if (sdk / "platforms").is_dir() else []
    if not build_tools or not platforms:
        return None
    bt = build_tools[-1]
    ext = ".exe" if os.name == "nt" else ""
    bat = ".bat" if os.name == "nt" else ""
    tools = {
        "sdk": sdk, "java_home": java_home,
        "android_jar": platforms[-1] / "android.jar",
        "aapt2": bt / f"aapt2{ext}",
        "zipalign": bt / f"zipalign{ext}",
        "apksigner": bt / f"apksigner{bat}",
        "d8": bt / f"d8{bat}",
        "javac": java_home / "bin" / f"javac{ext}",
        "keytool": java_home / "bin" / f"keytool{ext}",
        "build_tools_version": bt.name,
        "platform": platforms[-1].name,
    }
    if not all(Path(tools[k]).is_file() for k in
               ("android_jar", "aapt2", "zipalign", "apksigner", "d8",
                "javac", "keytool")):
        return None
    return tools


def toolchain_status() -> dict:
    """Disponibilidade real por plataforma (frontend liga/desliga o
    seletor por isto; o POST revalida e responde 503/501 honesto)."""
    windows_cmd = _pyinstaller_command()
    if platform.system() != "Windows":
        windows = {
            "available": False,
            "reason": (
                "Build Windows (.exe) só roda no servidor Windows da "
                "plataforma (PyInstaller não faz cross-compile); este "
                f"ambiente é {platform.system()}."),
        }
    elif windows_cmd is None:
        windows = {
            "available": False,
            "reason": (
                "PyInstaller não encontrado no servidor Windows. "
                "Instalar com: pip install pyinstaller (gratuito) no "
                "Python do sistema ou definir PANDORA_PYINSTALLER."),
        }
    else:
        windows = {"available": True, "reason": None,
                   "builder": "PyInstaller (onefile, janela própria Edge --app)"}

    tools = _android_tools()
    if tools is None:
        sdk = _android_sdk_dir()
        java_home = _java_home()
        missing = []
        if java_home is None:
            missing.append("JDK 17 (ex.: Eclipse Temurin, ~190 MB)")
        if sdk is None:
            missing.append(
                "Android SDK command-line tools + platform android-34 + "
                "build-tools (~400 MB) em F:\\PandoraAstra\\toolchain\\android-sdk "
                "ou ANDROID_SDK_ROOT")
        android = {
            "available": False,
            "reason": "Toolchain Android incompleta no servidor. Falta: "
                      + "; ".join(missing) + ".",
        }
    else:
        android = {"available": True, "reason": None,
                   "builder": (f"Android SDK {tools['platform']} / "
                               f"build-tools {tools['build_tools_version']} "
                               "(WebView APK, assinatura debug)")}

    return {
        "windows": windows,
        "android": android,
        "macos": {"available": False, "reason": MACOS_UNAVAILABLE_REASON},
    }


def require_toolchain(platform_name: str) -> None:
    if platform_name == "macos":
        raise ToolchainUnavailable("macos", MACOS_UNAVAILABLE_REASON)
    status = toolchain_status()[platform_name]
    if not status["available"]:
        raise ToolchainUnavailable(platform_name, status["reason"])


# ---------------------------------------------------------------------------
# Build Windows (.exe)
# ---------------------------------------------------------------------------

def _run(command: list[str], cwd: Path, env: dict | None = None,
         runner=None) -> subprocess.CompletedProcess:
    run = runner or subprocess.run
    result = run(command, cwd=str(cwd), capture_output=True, text=True,
                 timeout=BUILD_TIMEOUT_SECONDS, env=env)
    if result.returncode != 0:
        tail = ((result.stdout or "") + "\n" + (result.stderr or ""))[-3000:]
        raise BuildError(
            f"Comando falhou ({Path(command[0]).name}, "
            f"código {result.returncode}):\n{tail}")
    return result


def build_windows(files: list[tuple[str, bytes]], app_name: str,
                  work_dir: Path, progress=None, runner=None) -> Path:
    """Gera o .exe onefile em work_dir/dist/<Nome>.exe e retorna o caminho.
    `runner` é injetável só para testes (dublê rotulado pelo chamador)."""
    def report(pct: int, stage: str) -> None:
        if progress:
            progress(pct, stage)

    command_prefix = _pyinstaller_command()
    if command_prefix is None and runner is None:
        raise ToolchainUnavailable(
            "windows", toolchain_status()["windows"]["reason"])

    report(5, "Preparando arquivos do projeto")
    site_dir = work_dir / "site"
    for path, data in files:
        target = site_dir / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    ico_bytes, _png = project_icon(files, app_name)
    if not (site_dir / "favicon.ico").is_file():
        (site_dir / "favicon.ico").write_bytes(ico_bytes)

    report(20, "Gerando janela do aplicativo e ícone")
    shell_path = work_dir / "app_shell.py"
    shell_path.write_text(render_shell(app_name), encoding="utf-8")
    icon_path = work_dir / "app.ico"
    icon_path.write_bytes(ico_bytes)

    stem = file_stem(app_name)
    separator = ";" if os.name == "nt" else ":"
    command = (command_prefix or ["pyinstaller"]) + [
        "--onefile", "--windowed", "--noconfirm", "--clean",
        "--name", stem,
        "--icon", str(icon_path),
        "--add-data", f"{site_dir}{separator}site",
        "--distpath", str(work_dir / "dist"),
        "--workpath", str(work_dir / "build"),
        "--specpath", str(work_dir),
        str(shell_path),
    ]
    report(35, "Compilando executável Windows (PyInstaller)")
    _run(command, cwd=work_dir, runner=runner)

    report(85, "Verificando executável gerado")
    exe_path = work_dir / "dist" / f"{stem}.exe"
    if not exe_path.is_file() or exe_path.stat().st_size < 1024:
        raise BuildError("PyInstaller terminou sem gerar o .exe esperado.")
    with exe_path.open("rb") as fh:
        if fh.read(2) != b"MZ":
            raise BuildError("Arquivo gerado não é um executável Windows (sem cabeçalho MZ).")
    return exe_path


# ---------------------------------------------------------------------------
# Build Android (.apk WebView, sem Gradle)
# ---------------------------------------------------------------------------

MAIN_ACTIVITY_JAVA = """package %PACKAGE%;

import android.app.Activity;
import android.os.Bundle;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

public class MainActivity extends Activity {
    private WebView webView;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        webView = new WebView(this);
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(true);
        settings.setMediaPlaybackRequiresUserGesture(false);
        webView.setWebViewClient(new WebViewClient());
        setContentView(webView);
        webView.loadUrl("file:///android_asset/index.html");
    }

    @Override
    public void onBackPressed() {
        if (webView != null && webView.canGoBack()) {
            webView.goBack();
        } else {
            super.onBackPressed();
        }
    }
}
"""

ANDROID_MANIFEST = """<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    package="%PACKAGE%">
    <uses-sdk android:minSdkVersion="24" android:targetSdkVersion="34" />
    <uses-permission android:name="android.permission.INTERNET" />
    <application
        android:label="%LABEL%"
        android:icon="@mipmap/ic_launcher"
        android:allowBackup="true"
        android:usesCleartextTraffic="true">
        <activity
            android:name=".MainActivity"
            android:exported="true"
            android:configChanges="orientation|screenSize|keyboardHidden">
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.LAUNCHER" />
            </intent-filter>
        </activity>
    </application>
</manifest>
"""


def _xml_escape(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def _debug_keystore(settings: Settings, tools: dict, runner=None) -> Path:
    """Chave debug da plataforma (gerada uma vez, fora do repo). APK de
    teste/instalação direta — não é assinatura de loja."""
    keystore = settings.storage_dir / "executables" / "debug.keystore"
    if keystore.is_file():
        return keystore
    keystore.parent.mkdir(parents=True, exist_ok=True)
    _run([str(tools["keytool"]), "-genkeypair", "-v",
          "-keystore", str(keystore), "-alias", "androiddebugkey",
          "-keyalg", "RSA", "-keysize", "2048", "-validity", "10000",
          "-storepass", "android", "-keypass", "android",
          "-dname", "CN=Android Debug,O=Pandora Astra,C=BR"],
         cwd=keystore.parent, runner=runner)
    return keystore


def build_android(settings: Settings, files: list[tuple[str, bytes]],
                  app_name: str, package: str, work_dir: Path,
                  progress=None, runner=None) -> Path:
    def report(pct: int, stage: str) -> None:
        if progress:
            progress(pct, stage)

    tools = _android_tools()
    if tools is None and runner is None:
        raise ToolchainUnavailable(
            "android", toolchain_status()["android"]["reason"])
    env = dict(os.environ)
    if tools is not None:
        env["JAVA_HOME"] = str(tools["java_home"])
        env["PATH"] = (str(tools["java_home"] / "bin") + os.pathsep
                       + env.get("PATH", ""))

    report(5, "Preparando arquivos do projeto")
    assets_dir = work_dir / "assets"
    for path, data in files:
        target = assets_dir / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    _ico, png = project_icon(files, app_name)
    if not (assets_dir / "favicon.ico").is_file():
        (assets_dir / "favicon.ico").write_bytes(_ico)

    report(20, "Gerando aplicativo Android (WebView)")
    manifest_path = work_dir / "AndroidManifest.xml"
    manifest_path.write_text(
        ANDROID_MANIFEST.replace("%PACKAGE%", package)
        .replace("%LABEL%", _xml_escape(app_name)), encoding="utf-8")
    res_dir = work_dir / "res" / "mipmap-xxxhdpi"
    res_dir.mkdir(parents=True, exist_ok=True)
    (res_dir / "ic_launcher.png").write_bytes(png)
    java_dir = work_dir / "src" / Path(*package.split("."))
    java_dir.mkdir(parents=True, exist_ok=True)
    (java_dir / "MainActivity.java").write_text(
        MAIN_ACTIVITY_JAVA.replace("%PACKAGE%", package), encoding="utf-8")

    if tools is None:  # só em teste com dublê: comandos simbólicos
        tools = {k: Path(k) for k in
                 ("aapt2", "zipalign", "apksigner", "d8", "javac", "keytool")}
        tools["android_jar"] = Path("android.jar")

    report(35, "Compilando recursos e manifesto (aapt2)")
    compiled_res = work_dir / "res.zip"
    _run([str(tools["aapt2"]), "compile", "--dir", str(work_dir / "res"),
          "-o", str(compiled_res)], cwd=work_dir, env=env, runner=runner)
    unsigned_apk = work_dir / "unsigned.apk"
    gen_dir = work_dir / "gen"
    gen_dir.mkdir(exist_ok=True)
    _run([str(tools["aapt2"]), "link", "-o", str(unsigned_apk),
          "-I", str(tools["android_jar"]),
          "--manifest", str(manifest_path),
          "-A", str(assets_dir),
          "--java", str(gen_dir),
          str(compiled_res)], cwd=work_dir, env=env, runner=runner)

    report(55, "Compilando código do aplicativo (javac + d8)")
    classes_dir = work_dir / "classes"
    classes_dir.mkdir(exist_ok=True)
    r_java = gen_dir / Path(*package.split(".")) / "R.java"
    sources = [str(java_dir / "MainActivity.java")]
    if r_java.is_file():
        sources.append(str(r_java))
    _run([str(tools["javac"]), "-source", "17", "-target", "17",
          "-classpath", str(tools["android_jar"]),
          "-d", str(classes_dir)] + sources,
         cwd=work_dir, env=env, runner=runner)
    dex_dir = work_dir / "dex"
    dex_dir.mkdir(exist_ok=True)
    class_files = [str(p) for p in classes_dir.rglob("*.class")]
    if not class_files and runner is None:
        raise BuildError("javac não gerou classes do aplicativo.")
    _run([str(tools["d8"]), "--lib", str(tools["android_jar"]),
          "--output", str(dex_dir)] + class_files,
         cwd=work_dir, env=env, runner=runner)

    report(75, "Montando e assinando o APK")
    with_dex = work_dir / "with-dex.apk"
    shutil.copyfile(unsigned_apk, with_dex)
    with zipfile.ZipFile(with_dex, "a", zipfile.ZIP_DEFLATED) as archive:
        archive.write(dex_dir / "classes.dex", "classes.dex")
    aligned_apk = work_dir / "aligned.apk"
    _run([str(tools["zipalign"]), "-p", "-f", "4",
          str(with_dex), str(aligned_apk)],
         cwd=work_dir, env=env, runner=runner)
    keystore = _debug_keystore(settings, tools, runner=runner)
    stem = file_stem(app_name)
    final_apk = work_dir / f"{stem}.apk"
    _run([str(tools["apksigner"]), "sign",
          "--ks", str(keystore), "--ks-pass", "pass:android",
          "--key-pass", "pass:android", "--ks-key-alias", "androiddebugkey",
          "--out", str(final_apk), str(aligned_apk)],
         cwd=work_dir, env=env, runner=runner)

    report(90, "Verificando assinatura do APK")
    _run([str(tools["apksigner"]), "verify", "--print-certs",
          str(final_apk)], cwd=work_dir, env=env, runner=runner)
    if not final_apk.is_file() or final_apk.stat().st_size < 1024:
        raise BuildError("Build Android terminou sem gerar o APK esperado.")
    with zipfile.ZipFile(final_apk) as archive:
        names = archive.namelist()
    if "classes.dex" not in names or "AndroidManifest.xml" not in names:
        raise BuildError("APK gerado está incompleto (sem classes.dex/manifesto).")
    return final_apk


# ---------------------------------------------------------------------------
# Job assíncrono (cota reservada no POST; reembolso único em falha)
# ---------------------------------------------------------------------------

_build_semaphore = threading.BoundedSemaphore(2)


def _refund(job_id: int, user_id: int, workspace_id, reason: str) -> None:
    record_usage(user_id, workspace_id, f"{USAGE_KIND}_refund", -1,
                 {"job_id": job_id, "reason": reason[:200]})


def run_build_job(settings: Settings, job_id: int, payload: dict,
                  builder_override=None) -> None:
    """Executa o build (thread do router). builder_override é o dublê
    rotulado dos testes: callable(settings, files, app_name, platform,
    work_dir, progress) -> Path do artefato."""
    user_id = payload["user_id"]
    workspace_id = payload.get("workspace_id")
    project_id = payload["project_id"]
    platform_name = payload["platform"]
    app_name = payload["app_name"]

    def progress(pct: int, stage: str) -> None:
        jobs_service.update_job(job_id, status="running",
                                progress=pct, stage=stage)

    try:
        progress(2, "Iniciando build")
        files = ensure_entry(
            collect_project_files(settings, project_id), app_name)
        # Work dir FORA do TEMP do sistema: o PyInstaller recusa rodar de
        # C:\Windows\TEMP ("Do not run pyinstaller from ...\TEMP").
        build_root = settings.storage_dir / "build-tmp"
        build_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
                prefix=f"pandora-build-{job_id}-", dir=build_root) as tmp:
            work_dir = Path(tmp)
            if builder_override is not None:
                artifact = builder_override(
                    settings, files, app_name, platform_name,
                    work_dir, progress)
                builder_label = "dublê de teste (sem toolchain real)"
            elif platform_name == "windows":
                artifact = build_windows(files, app_name, work_dir,
                                         progress=progress)
                builder_label = "PyInstaller"
            elif platform_name == "android":
                package = f"com.pandoraastra.u{user_id}.p{project_id}"
                artifact = build_android(
                    settings, files, app_name, package, work_dir,
                    progress=progress)
                builder_label = "Android SDK (aapt2/d8/apksigner)"
            else:
                raise ToolchainUnavailable(
                    platform_name, MACOS_UNAVAILABLE_REASON)

            progress(95, "Guardando executável para download")
            data = artifact.read_bytes()
            sha256 = hashlib.sha256(data).hexdigest()
            filename = artifact.name
            relative = f"executables/{user_id}/{job_id}_{filename}"
            target = settings.storage_dir / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        result = {
            "platform": platform_name,
            "app_name": app_name,
            "filename": filename,
            "size_bytes": len(data),
            "sha256": sha256,
            "builder": builder_label,
            "signed": "debug" if platform_name == "android" else None,
            "file_count": len(files),
            "download_url": f"/api/v1/builder/executable-jobs/{job_id}/download",
            "_storage_path": relative,
        }
        jobs_service.finish_job(
            job_id, "completed",
            f"{filename} ({len(data)} bytes, sha256 {sha256[:16]}…)",
            result=result, project_id=project_id)
    except Exception as exc:  # falha real: job failed + reembolso único
        reason = (exc.reason if isinstance(exc, ToolchainUnavailable)
                  else str(exc))
        if jobs_service.finish_job(
                job_id, "failed", reason[:300],
                error=f"Build falhou: {reason[:1000]} "
                      "Sua cota foi reembolsada."):
            _refund(job_id, user_id, workspace_id, reason)


def spawn_build(settings: Settings, job_id: int, payload: dict,
                builder_override=None) -> None:
    def _target():
        with _build_semaphore, governor.slot(
                "media", settings.data_dir, timeout=300,
                caller="executable_build", ceiling=2):
            run_build_job(settings, job_id, payload,
                          builder_override=builder_override)
    threading.Thread(target=_target, daemon=True,
                     name=f"executable-build-{job_id}").start()


def resume_pending_executable_jobs(settings: Settings) -> dict:
    """Para o lifespan (coordenador liga): retoma 'queued' e encerra
    'running' órfãos de restart com reembolso — mesmo padrão do Builder."""
    resumed = refunded = 0
    for row in db.query_all(
            "SELECT * FROM jobs WHERE kind = ? AND status = 'running'",
            (JOB_KIND,)):
        if jobs_service.finish_job(
                row["id"], "failed", "interrompido por restart",
                error="O build foi interrompido por reinício do servidor. "
                      "Sua cota foi reembolsada; tente de novo."):
            _refund(row["id"], row["user_id"], row["workspace_id"], "restart")
            refunded += 1
    for row in db.query_all(
            "SELECT * FROM jobs WHERE kind = ? AND status = 'queued'"
            " ORDER BY id", (JOB_KIND,)):
        payload = jobs_service.job_dict(row).get("payload")
        if not payload:
            if jobs_service.finish_job(row["id"], "failed", "sem payload",
                                       error="Job sem dados para retomar."):
                _refund(row["id"], row["user_id"], row["workspace_id"],
                        "sem payload")
                refunded += 1
            continue
        spawn_build(settings, row["id"], payload)
        resumed += 1
    return {"resumed": resumed, "refunded": refunded}


# ---------------------------------------------------------------------------
# CLI operacional (prova/manual na VM, mesmo código do job):
#   python -m app.services.executable status
#   python -m app.services.executable build-windows --project-dir DIR
#       --name "Meu App" --out DIR_SAIDA
#   python -m app.services.executable build-android --project-dir DIR
#       --name "Meu App" --out DIR_SAIDA --storage-dir DIR_STORAGE
# ---------------------------------------------------------------------------

def _files_from_dir(project_dir: Path) -> list[tuple[str, bytes]]:
    files = []
    for path in sorted(project_dir.rglob("*")):
        if path.is_file():
            files.append((path.relative_to(project_dir).as_posix(),
                          path.read_bytes()))
    return files


def main(argv: list[str] | None = None) -> int:
    import argparse
    parser = argparse.ArgumentParser(prog="executable")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status")
    for name in ("build-windows", "build-android"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--project-dir", required=True)
        cmd.add_argument("--name", required=True)
        cmd.add_argument("--out", required=True)
        cmd.add_argument("--storage-dir", default=".")
        cmd.add_argument("--package", default="com.pandoraastra.prova")
    args = parser.parse_args(argv)

    if args.command == "status":
        import json as _json
        print(_json.dumps(toolchain_status(), ensure_ascii=False, indent=2))
        return 0

    app_name = sanitize_app_name(args.name)
    files = ensure_entry(_files_from_dir(Path(args.project_dir)), app_name)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    def progress(pct: int, stage: str) -> None:
        print(f"[{pct:3d}%] {stage}", flush=True)

    # Fora do TEMP do sistema (PyInstaller recusa C:\Windows\TEMP).
    with tempfile.TemporaryDirectory(
            prefix="pandora-build-cli-", dir=out_dir) as tmp:
        if args.command == "build-windows":
            require_toolchain("windows")
            artifact = build_windows(files, app_name, Path(tmp),
                                     progress=progress)
        else:
            require_toolchain("android")
            settings = Settings(
                host="127.0.0.1", port=0, data_dir=Path(args.storage_dir),
                storage_dir=Path(args.storage_dir), max_upload_bytes=0,
                session_ttl_hours=1, cookie_secure=False, azure_endpoint="",
                azure_deployment="", azure_api_key="",
                azure_use_managed_identity=False, azure_api_version="",
                mercadopago_token="", stripe_secret_key="",
                daily_ai_override=None)
            artifact = build_android(settings, files, app_name, args.package,
                                     Path(tmp), progress=progress)
        target = out_dir / artifact.name
        shutil.copyfile(artifact, target)
    data = target.read_bytes()
    print(f"OK {target} bytes={len(data)} "
          f"sha256={hashlib.sha256(data).hexdigest()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
