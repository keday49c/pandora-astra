"""Execução isolada de código Python gerado (sandbox interno).

Camadas de isolamento (todas aplicadas em toda execução):
- Processo separado, diretório temporário exclusivo (apagado ao fim),
  ambiente mínimo sem nenhum segredo/variável do servidor, stdin
  limitado, stdout/stderr capturados com teto.
- Audit hook permanente (``sys.addaudithook``, impossível de remover
  pelo código executado): bloqueia rede (connect/bind/DNS/UDP),
  subprocesso/exec/fork, ctypes/cffi, leitura de arquivos fora do
  temporário e das bibliotecas do Python/sistema, e escrita fora do
  temporário. Symlink/hardlink bloqueados (anti-fuga do temporário).
- Limites por plano: tempo de parede (kill da árvore de processos),
  CPU/memória (rlimits no POSIX; monitoramento + kill no Windows),
  tamanho do código/stdin/saída, cota diária no ledger e rate/min.
- Concorrência limitada (global e 1 por usuário) para não saturar a VM.

Limitação honesta: isto é isolamento de processo reforçado, não um
container/VM. Para Python o audit hook fecha rede/host/segredos nas
vias normais; canais laterais de CPU e listagem de nomes de diretório
do sistema não são elimináveis sem container. JavaScript NÃO é
executado nesta versão: sem container, o Node não oferece bloqueio de
rede equivalente — oferecer seria fingir isolamento. HTML continua no
preview isolado existente. Endurecimento futuro (container/AppContainer
na VM) está documentado em SANDBOX.md.
"""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

# Limites por plano (backend-enforced; cota diária kind=sandbox_run).
SANDBOX_PLAN_LIMITS = {
    "free":     {"daily": 10,   "timeout_seconds": 5,
                 "memory_mb": 256, "max_code_bytes": 32 * 1024},
    "starter":  {"daily": 50,   "timeout_seconds": 10,
                 "memory_mb": 256, "max_code_bytes": 64 * 1024},
    "creator":  {"daily": 200,  "timeout_seconds": 15,
                 "memory_mb": 512, "max_code_bytes": 64 * 1024},
    "pro":      {"daily": 500,  "timeout_seconds": 30,
                 "memory_mb": 1024, "max_code_bytes": 128 * 1024},
    "ultra":    {"daily": 2000, "timeout_seconds": 60,
                 "memory_mb": 2048, "max_code_bytes": 128 * 1024},
    "business": {"daily": 5000, "timeout_seconds": 60,
                 "memory_mb": 2048, "max_code_bytes": 256 * 1024},
}
SANDBOX_RATE_PER_MINUTE = 20
MAX_STDIN_BYTES = 8 * 1024
MAX_OUTPUT_BYTES = 64 * 1024          # por stream, guardado e devolvido
_OUTPUT_FLOOD_BYTES = 4 * MAX_OUTPUT_BYTES  # acima disso, mata o processo
MAX_CONCURRENT = 4

SUPPORTED_LANGUAGES = ("python",)
_LANGUAGE_ALIASES = {"python": "python", "py": "python", "python3": "python"}

_global_slots = threading.BoundedSemaphore(MAX_CONCURRENT)
_user_lock = threading.Lock()
_users_running: set[int] = set()


class SandboxBusy(Exception):
    message = ("Já há uma execução sua em andamento ou o sandbox está "
               "cheio agora. Aguarde alguns segundos e tente de novo.")


class SandboxUnavailable(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def sandbox_limits_for_plan(plan_id: str | None) -> dict:
    return SANDBOX_PLAN_LIMITS.get(plan_id or "free",
                                   SANDBOX_PLAN_LIMITS["free"])


def normalize_language(language: str | None) -> str | None:
    return _LANGUAGE_ALIASES.get((language or "").strip().lower())


def isolation_description() -> str:
    if os.name == "nt":
        return ("Processo isolado no Windows: diretório temporário, "
                "ambiente sem segredos, rede/host bloqueados por audit "
                "hook, tempo/saída limitados e memória/CPU monitoradas "
                "com encerramento ao estourar. Não é container.")
    return ("Processo isolado: diretório temporário, ambiente sem "
            "segredos, rede/host bloqueados por audit hook, limites de "
            "CPU/memória/arquivos via rlimits e kill ao estourar o "
            "tempo. Não é container.")


# Runner executado no processo filho: instala limites + audit hook e só
# então roda o código do usuário como __main__. Sem segredos aqui.
_RUNNER_SOURCE = r'''
import os
import runpy
import sys

TEMP = os.path.realpath(sys.argv[1])
TARGET = sys.argv[2]
TIMEOUT = float(sys.argv[3])
MEMORY_MB = int(sys.argv[4])

if os.name != "nt":
    try:
        import resource
        cpu = max(1, int(TIMEOUT + 0.999))
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
        mem = MEMORY_MB * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
        resource.setrlimit(resource.RLIMIT_FSIZE,
                           (16 * 1024 * 1024, 16 * 1024 * 1024))
        resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
        resource.setrlimit(resource.RLIMIT_NPROC, (64, 64))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    except Exception:
        pass

_ALLOWED_READ = [TEMP]
for _root in (sys.base_prefix, sys.prefix):
    if _root:
        _ALLOWED_READ.append(os.path.realpath(_root))
if os.name == "nt":
    _system_root = os.environ.get("SystemRoot", "")
    if _system_root:
        _ALLOWED_READ.append(os.path.realpath(_system_root))
else:
    _ALLOWED_READ += ["/usr/lib", "/usr/share", "/etc/localtime",
                      "/etc/ssl/certs", "/dev/null", "/dev/urandom",
                      "/dev/zero"]
_ALLOWED_READ = tuple(dict.fromkeys(_ALLOWED_READ))

_BLOCK_IMPORT = {"ctypes", "_ctypes", "cffi", "subprocess",
                 "multiprocessing", "pty"}
# Threads puras (threading/concurrent.futures.ThreadPool) funcionam;
# ProcessPool cai nos bloqueios de multiprocessing/subprocess.
_BLOCK_EVENTS = {
    "socket.connect", "socket.bind", "socket.getaddrinfo",
    "socket.sendmsg", "socket.sendto", "socket.sethostname",
    "subprocess.Popen", "os.system", "os.exec", "os.spawn",
    "os.fork", "os.forkpty", "pty.spawn",
    "ctypes.dlopen", "ctypes.dlsym", "os.symlink", "os.link",
}
_MUTATE_EVENTS = {"os.remove", "os.rename", "os.mkdir", "os.rmdir",
                  "os.truncate", "os.chmod", "os.utime", "os.chown"}


def _inside(path, roots):
    return any(path == root or path.startswith(root + os.sep)
               for root in roots)


def _resolve(path):
    if path is None or isinstance(path, int):
        return None
    try:
        raw = os.fspath(path)
    except TypeError:
        return None
    if isinstance(raw, bytes):
        raw = os.fsdecode(raw)
    if not os.path.isabs(raw):
        raw = os.path.join(os.getcwd(), raw)
    return os.path.realpath(raw)


def _deny(what):
    raise PermissionError(
        "Sandbox Pandora Astra: " + what + " não é permitido na "
        "execução isolada (sem rede, sem acesso ao servidor).")


def _hook(event, args):
    if event == "import":
        module = (args[0] or "").split(".")[0]
        if module in _BLOCK_IMPORT:
            _deny("importar " + module)
        return
    if event in _BLOCK_EVENTS:
        _deny(event)
    if event == "open":
        path, mode, flags = args[0], args[1], args[2]
        resolved = _resolve(path)
        if resolved is None:
            return
        writing = bool(mode and any(c in mode for c in "wax+")) or bool(
            flags and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT
                               | os.O_TRUNC | os.O_APPEND))
        if writing:
            if not _inside(resolved, (TEMP,)):
                _deny("escrever fora da pasta temporária")
        elif not _inside(resolved, _ALLOWED_READ):
            _deny("ler arquivo fora da pasta temporária/bibliotecas")
        return
    if event in _MUTATE_EVENTS:
        for arg in args:
            resolved = _resolve(arg) if isinstance(
                arg, (str, bytes, os.PathLike)) else None
            if resolved is not None and not _inside(resolved, (TEMP,)):
                _deny(event + " fora da pasta temporária")


sys.addaudithook(_hook)

# Defesa extra (o audit hook continua valendo mesmo se isto for desfeito):
# listar/stat fora das áreas permitidas também é recusado.
_real_listdir, _real_scandir = os.listdir, os.scandir


def _guarded_listdir(path="."):
    resolved = _resolve(path)
    if resolved is not None and not _inside(resolved, _ALLOWED_READ):
        _deny("listar pasta fora da área permitida")
    return _real_listdir(path)


def _guarded_scandir(path="."):
    resolved = _resolve(path)
    if resolved is not None and not _inside(resolved, _ALLOWED_READ):
        _deny("listar pasta fora da área permitida")
    return _real_scandir(path)


os.listdir = _guarded_listdir
os.scandir = _guarded_scandir

os.chdir(TEMP)
sys.argv = [TARGET]
sys.path.insert(0, TEMP)
runpy.run_path(TARGET, run_name="__main__")
'''


def _minimal_env(temp_dir: Path) -> dict:
    env = {
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONIOENCODING": "utf-8",
        "HOME": str(temp_dir),
        "TMPDIR": str(temp_dir),
        "TEMP": str(temp_dir),
        "TMP": str(temp_dir),
        "LANG": "C.UTF-8",
        "TZ": "UTC",
    }
    if os.name == "nt":
        system_root = os.environ.get("SystemRoot", r"C:\Windows")
        env["SystemRoot"] = system_root
        env["PATH"] = system_root + r"\System32;" + system_root
        env["USERPROFILE"] = str(temp_dir)
    else:
        env["PATH"] = "/usr/bin:/bin"
    return env


def _kill_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=5, check=False)
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


class _CappedReader(threading.Thread):
    """Lê um stream guardando só o teto; sinaliza flood para matar."""

    def __init__(self, stream, on_flood):
        super().__init__(daemon=True)
        self.stream = stream
        self.on_flood = on_flood
        self.data = b""
        self.total = 0

    def run(self):
        try:
            while True:
                chunk = self.stream.read1(65536) if hasattr(
                    self.stream, "read1") else self.stream.read(65536)
                if not chunk:
                    break
                self.total += len(chunk)
                if len(self.data) < MAX_OUTPUT_BYTES:
                    self.data += chunk[:MAX_OUTPUT_BYTES - len(self.data)]
                if self.total > _OUTPUT_FLOOD_BYTES:
                    self.on_flood()
                    break
        except (OSError, ValueError):
            pass

    @property
    def truncated(self) -> bool:
        return self.total > len(self.data)


def _windows_monitor(proc: subprocess.Popen, memory_mb: int,
                     cpu_seconds: float, state: dict) -> None:
    """Windows sem rlimits: vigia memória/CPU e mata ao estourar.

    Best-effort via ctypes (psapi/kernel32); se a leitura falhar, o
    timeout de parede e o teto de saída continuam valendo.
    """
    try:
        import ctypes
        from ctypes import wintypes

        class ProcessMemoryCounters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD),
                        ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t),
                        ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t),
                        ("PeakPagefileUsage", ctypes.c_size_t)]

        psapi = ctypes.WinDLL("psapi")
        kernel32 = ctypes.WinDLL("kernel32")
        handle = int(proc._handle)  # noqa: SLF001 - handle do Popen
        limit_bytes = memory_mb * 1024 * 1024
        while proc.poll() is None and not state.get("stop"):
            counters = ProcessMemoryCounters()
            counters.cb = ctypes.sizeof(counters)
            if psapi.GetProcessMemoryInfo(
                    handle, ctypes.byref(counters), counters.cb):
                if counters.WorkingSetSize > limit_bytes:
                    state["reason"] = "memory_limit"
                    _kill_tree(proc)
                    return
            creation = wintypes.FILETIME()
            exit_time = wintypes.FILETIME()
            kernel_time = wintypes.FILETIME()
            user_time = wintypes.FILETIME()
            if kernel32.GetProcessTimes(
                    handle, ctypes.byref(creation), ctypes.byref(exit_time),
                    ctypes.byref(kernel_time), ctypes.byref(user_time)):
                def _seconds(ft):
                    ticks = (ft.dwHighDateTime << 32) | ft.dwLowDateTime
                    return ticks / 10_000_000
                if _seconds(kernel_time) + _seconds(user_time) > cpu_seconds:
                    state["reason"] = "cpu_limit"
                    _kill_tree(proc)
                    return
            time.sleep(0.2)
    except Exception:
        return


def run_python(code: str, *, stdin_text: str, limits: dict,
               storage_dir: Path, user_id: int) -> dict:
    """Executa e devolve saída capturada. Levanta SandboxBusy/Unavailable."""
    timeout = float(limits["timeout_seconds"])
    memory_mb = int(limits["memory_mb"])
    with _user_lock:
        if user_id in _users_running:
            raise SandboxBusy()
        _users_running.add(user_id)
    try:
        if not _global_slots.acquire(timeout=2.0):
            raise SandboxBusy()
        try:
            return _run_python_locked(code, stdin_text, timeout,
                                      memory_mb, storage_dir)
        finally:
            _global_slots.release()
    finally:
        with _user_lock:
            _users_running.discard(user_id)


def _run_python_locked(code: str, stdin_text: str, timeout: float,
                       memory_mb: int, storage_dir: Path) -> dict:
    base = storage_dir / "sandbox-tmp"
    try:
        base.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise SandboxUnavailable(
            "Sandbox indisponível neste servidor agora.") from exc
    started = time.monotonic()
    with tempfile.TemporaryDirectory(
            prefix="astra-sandbox-", dir=str(base)) as temp:
        temp_dir = Path(temp)
        target = temp_dir / "main.py"
        runner = temp_dir / "_astra_runner.py"
        target.write_text(code, encoding="utf-8")
        runner.write_text(_RUNNER_SOURCE, encoding="utf-8")
        command = [sys.executable, "-I", "-s", "-B", str(runner),
                   str(temp_dir), str(target), str(timeout), str(memory_mb)]
        popen_kwargs: dict = {}
        if os.name == "nt":
            popen_kwargs["creationflags"] = (
                subprocess.CREATE_NEW_PROCESS_GROUP
                | getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            popen_kwargs["start_new_session"] = True
        try:
            proc = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, cwd=str(temp_dir),
                env=_minimal_env(temp_dir), **popen_kwargs)
        except OSError as exc:
            raise SandboxUnavailable(
                "Sandbox indisponível neste servidor agora.") from exc

        state: dict = {"reason": None, "stop": False}

        def _flood():
            if state["reason"] is None:
                state["reason"] = "output_limit"
            _kill_tree(proc)

        stdout_reader = _CappedReader(proc.stdout, _flood)
        stderr_reader = _CappedReader(proc.stderr, _flood)
        stdout_reader.start()
        stderr_reader.start()
        monitor = None
        if os.name == "nt":
            monitor = threading.Thread(
                target=_windows_monitor,
                args=(proc, memory_mb, timeout, state), daemon=True)
            monitor.start()
        try:
            try:
                proc.stdin.write(
                    stdin_text.encode("utf-8", "replace")[:MAX_STDIN_BYTES])
            except (BrokenPipeError, OSError, ValueError):
                pass
            finally:
                try:
                    proc.stdin.close()
                except Exception:
                    pass
            try:
                exit_code = proc.wait(timeout=timeout + 0.5)
            except subprocess.TimeoutExpired:
                state["reason"] = state["reason"] or "timeout"
                _kill_tree(proc)
                try:
                    exit_code = proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    exit_code = None
        finally:
            state["stop"] = True
            if proc.poll() is None:
                _kill_tree(proc)
        stdout_reader.join(timeout=2)
        stderr_reader.join(timeout=2)
        duration_ms = int((time.monotonic() - started) * 1000)
        stdout = stdout_reader.data.decode("utf-8", "replace")
        stderr = stderr_reader.data.decode("utf-8", "replace")
        reason = state["reason"]
        if reason == "timeout" or exit_code == -getattr(
                signal, "SIGXCPU", 24) or (
                reason is None and duration_ms > (timeout + 0.4) * 1000
                and exit_code not in (0, None)):
            status = "timeout"
        elif reason in ("memory_limit", "cpu_limit", "output_limit"):
            status = reason
        elif exit_code == 0:
            status = "ok"
        elif "MemoryError" in stderr:
            status = "memory_limit"
        else:
            status = "error"
        messages = {
            "ok": "Execução concluída.",
            "error": "O código terminou com erro (veja a saída de erro).",
            "timeout": (f"Execução interrompida: passou do limite de "
                        f"{timeout:g}s do seu plano."),
            "memory_limit": (f"Execução interrompida: passou do limite "
                             f"de memória de {memory_mb} MB do seu plano."),
            "cpu_limit": "Execução interrompida: limite de CPU do plano.",
            "output_limit": ("Execução interrompida: saída grande demais "
                             f"(teto de {MAX_OUTPUT_BYTES // 1024} KB "
                             "por stream)."),
        }
        return {
            "status": status,
            "exit_code": exit_code,
            "stdout": stdout,
            "stderr": stderr,
            "stdout_truncated": stdout_reader.truncated,
            "stderr_truncated": stderr_reader.truncated,
            "duration_ms": duration_ms,
            "message": messages[status],
            "limits": {"timeout_seconds": timeout, "memory_mb": memory_mb,
                       "max_output_bytes": MAX_OUTPUT_BYTES},
            "isolation": isolation_description(),
        }


def python_available() -> bool:
    return bool(sys.executable) and Path(sys.executable).exists()


def status_for_plan(plan_id: str | None) -> dict:
    limits = sandbox_limits_for_plan(plan_id)
    return {
        "languages": [
            {"id": "python", "label": "Python",
             "available": python_available()},
            {"id": "javascript", "label": "JavaScript",
             "available": False,
             "reason": ("Execução JavaScript ainda não é oferecida: sem "
                        "container, não há bloqueio de rede equivalente "
                        "ao do Python. HTML roda no preview do projeto.")},
        ],
        "limits": limits,
        "max_stdin_bytes": MAX_STDIN_BYTES,
        "max_output_bytes": MAX_OUTPUT_BYTES,
        "rate_per_minute": SANDBOX_RATE_PER_MINUTE,
        "isolation": isolation_description(),
        "node_present": bool(shutil.which("node")),
    }
