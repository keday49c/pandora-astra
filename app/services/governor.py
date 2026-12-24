"""Pandora Resource Governor (plano, seções 28/53).

Mede a máquina real (CPU/RAM/GPU/disco/processo/filas) e calcula tetos
adaptativos de concorrência por tipo de tarefa. Sem travas globais: os
tetos organizam filas e protegem o interativo; cotas por usuário/plano
continuam sendo aplicadas separadamente (services/quotas.py). Nada aqui
reserva RAM antecipadamente nem cria workers além do medido.
"""
from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import threading
import time
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

_START = time.time()
_gpu_cache: dict = {"at": 0.0, "value": None}
_lock = threading.Lock()
_condition = threading.Condition(_lock)
_in_use: dict[str, int] = {}
_waiting: dict[str, int] = {}
_in_use_by_caller: dict[str, int] = {}
_waiting_by_caller: dict[str, int] = {}
_slot_timeouts: dict[str, int] = {}
_local = threading.local()

# Prioridades do plano (seção 28): P0 auth/interativo ... P5 render/manutenção.
TASK_KINDS = ("chat", "documents", "media", "render", "indexing")


def _memory() -> tuple[int, int]:
    """(total_bytes, livre_bytes) — Windows via ctypes, Linux via /proc."""
    try:
        if os.name == "nt":
            import ctypes

            class _MS(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong),
                            ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong),
                            ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong),
                            ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong),
                            ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

            ms = _MS()
            ms.dwLength = ctypes.sizeof(_MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms))  # type: ignore[attr-defined]
            return int(ms.ullTotalPhys), int(ms.ullAvailPhys)
        info = {}
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, _, rest = line.partition(":")
            info[key] = int(rest.split()[0]) * 1024
        return info.get("MemTotal", 0), info.get("MemAvailable", 0)
    except Exception:
        return 0, 0


def _process_rss() -> int:
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            class _PMC(ctypes.Structure):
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

            pmc = _PMC()
            pmc.cb = ctypes.sizeof(_PMC)
            handle = ctypes.windll.kernel32.GetCurrentProcess()  # type: ignore[attr-defined]
            ctypes.windll.psapi.GetProcessMemoryInfo(  # type: ignore[attr-defined]
                handle, ctypes.byref(pmc), pmc.cb)
            return int(pmc.WorkingSetSize)
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    except Exception:
        pass
    return 0


def _gpu() -> dict | None:
    now = time.time()
    if now - _gpu_cache["at"] < 30:
        return _gpu_cache["value"]
    value = None
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total,memory.used,utilization.gpu",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5)
        if out.returncode == 0 and out.stdout.strip():
            name, total, used, util = [p.strip() for p in out.stdout.strip().splitlines()[0].split(",")]
            value = {"name": name, "vram_total_mb": int(float(total)),
                     "vram_used_mb": int(float(used)), "util_percent": int(float(util))}
    except Exception:
        value = None
    _gpu_cache.update(at=now, value=value)
    return value


def adaptive_limits(cpu: int, free_ram_ratio: float, gpu: dict | None) -> dict:
    """Tetos por tipo de tarefa a partir da medição (nunca zero: sem trava)."""
    if free_ram_ratio >= 0.5:
        factor, pressure = 1.0, "baixa"
    elif free_ram_ratio >= 0.25:
        factor, pressure = 0.6, "media"
    else:
        factor, pressure = 0.35, "alta"
    base = {
        "chat": max(4, min(32, cpu)),            # P1 interativo: prioridade máxima
        "documents": max(2, cpu // 2),           # P3
        "media": max(2, cpu // 3),               # P4
        "render": 2 if gpu else 1,               # P5, GPU quando houver módulo
        "indexing": max(1, cpu // 4),            # P3/P5
    }
    limits = {k: max(2 if k == "chat" else 1, round(v * factor)) for k, v in base.items()}
    return {"pressure": pressure, "factor": factor, "limits": limits,
            "base_limits": base}


def measure(data_dir: Path) -> dict:
    cpu = os.cpu_count() or 1
    total_ram, free_ram = _memory()
    free_ratio = (free_ram / total_ram) if total_ram else 0.0
    gpu = _gpu()
    try:
        disk = shutil.disk_usage(str(data_dir))
        disk_info = {"total_bytes": disk.total, "free_bytes": disk.free,
                     "used_bytes": disk.used}
    except Exception:
        disk_info = {"total_bytes": 0, "free_bytes": 0, "used_bytes": 0}
    queues: dict[str, int] = {}
    try:
        from .. import db
        for row in db.query_all("SELECT status, COUNT(*) AS n FROM jobs GROUP BY status"):
            queues[row["status"]] = int(row["n"])
    except Exception:
        queues = {}
    adapt = adaptive_limits(cpu, free_ratio, gpu)
    with _lock:
        in_use = dict(_in_use)
        waiting = dict(_waiting)
        in_use_by_caller = dict(_in_use_by_caller)
        waiting_by_caller = dict(_waiting_by_caller)
        slot_timeouts = dict(_slot_timeouts)
    disk_total = disk_info["total_bytes"]
    return {
        "cpu_logical": cpu,
        "ram_total_bytes": total_ram,
        "ram_free_bytes": free_ram,
        "ram_free_ratio": round(free_ratio, 3),
        "disk": disk_info,
        "gpu": gpu,
        "process_rss_bytes": _process_rss(),
        "uptime_seconds": round(time.time() - _START),
        "queues": queues,
        "in_use": in_use,
        # Fila real do governor: quem espera slot agora, por tipo e por
        # chamador (builder/música/office/...). Timeout não vira trava:
        # o trabalho segue e o timeout fica contabilizado aqui.
        "waiting": waiting,
        "in_use_by_caller": in_use_by_caller,
        "waiting_by_caller": waiting_by_caller,
        "slot_timeouts": slot_timeouts,
        "disk_free_ratio": round(
            disk_info["free_bytes"] / disk_total, 4) if disk_total else None,
        "pressure": adapt["pressure"],
        "concurrency_limits": adapt["limits"],
        "concurrency_base": adapt["base_limits"],
        # Cache dimensionado pela medição: até 25% da RAM livre, teto 64 GiB.
        "cache_budget_bytes": min(64 * 1024**3, int(free_ram * 0.25)),
        "note": ("Tetos adaptativos por tipo de tarefa; sem travas globais. "
                 "Cotas por usuário/plano continuam aplicadas no backend."),
    }


def _effective_limit(kind: str, data_dir: Path,
                     ceiling: int | None) -> int:
    limit = measure(data_dir)["concurrency_limits"][kind]
    if ceiling is not None:
        limit = min(limit, max(1, int(ceiling)))
    return max(1, limit)


def _acquire(kind: str, limit: int, timeout: float, caller: str) -> bool:
    """Espera um slot até ``timeout``. False = seguiu sem slot (sem trava
    global: quem chama decide; os chamadores atuais executam mesmo assim
    e o timeout fica registrado em ``measure()['slot_timeouts']``)."""
    deadline = time.monotonic() + max(0.0, timeout)
    label = caller or kind
    with _condition:
        if _in_use.get(kind, 0) >= limit:
            _waiting[kind] = _waiting.get(kind, 0) + 1
            _waiting_by_caller[label] = _waiting_by_caller.get(label, 0) + 1
            try:
                while _in_use.get(kind, 0) >= limit:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        _slot_timeouts[label] = \
                            _slot_timeouts.get(label, 0) + 1
                        return False
                    _condition.wait(timeout=min(remaining, 1.0))
            finally:
                _waiting[kind] = max(0, _waiting.get(kind, 1) - 1)
                _waiting_by_caller[label] = max(
                    0, _waiting_by_caller.get(label, 1) - 1)
        _in_use[kind] = _in_use.get(kind, 0) + 1
        _in_use_by_caller[label] = _in_use_by_caller.get(label, 0) + 1
        return True


def _release(kind: str, caller: str) -> None:
    label = caller or kind
    with _condition:
        _in_use[kind] = max(0, _in_use.get(kind, 1) - 1)
        _in_use_by_caller[label] = max(
            0, _in_use_by_caller.get(label, 1) - 1)
        _condition.notify_all()


def acquire_slot(kind: str, data_dir: Path, timeout: float = 30.0, *,
                 caller: str = "", ceiling: int | None = None) -> bool:
    """Forma manual de ``slot`` (ex.: gerador async de streaming)."""
    if kind not in TASK_KINDS:
        kind = "documents"
    return _acquire(kind, _effective_limit(kind, data_dir, ceiling),
                    timeout, caller)


def release_slot(kind: str, caller: str = "") -> None:
    if kind not in TASK_KINDS:
        kind = "documents"
    _release(kind, caller)


@contextmanager
def slot(kind: str, data_dir: Path, timeout: float = 30.0, *,
         caller: str = "", ceiling: int | None = None):
    """Ocupa um slot do tipo de tarefa respeitando o teto adaptativo atual.

    ``ceiling`` preserva um teto próprio já existente do chamador (ex.:
    Builder 6, vídeo 3): o limite efetivo é o menor entre o adaptativo
    medido e esse teto — sob pressão de RAM a fila aperta, sem nunca
    virar trava global (timeout devolve False e o trabalho segue).
    Cotas por usuário/plano são outra camada e ficam intactas.
    """
    if kind not in TASK_KINDS:
        kind = "documents"
    held = getattr(_local, "held", None)
    if held is None:
        held = _local.held = {}
    if held.get(kind, 0) > 0:
        # Reentrante: a mesma thread ja ocupa este tipo (ex.: router de
        # video segura media e o servico pede media) — nao espera a si.
        held[kind] += 1
        try:
            yield True
        finally:
            held[kind] -= 1
        return
    limit = _effective_limit(kind, data_dir, ceiling)
    acquired = _acquire(kind, limit, timeout, caller)
    if acquired:
        held[kind] = 1
    try:
        yield acquired
    finally:
        if acquired:
            held[kind] = 0
            _release(kind, caller)


@asynccontextmanager
async def async_slot(kind: str, data_dir: Path, timeout: float = 30.0, *,
                     caller: str = "", ceiling: int | None = None):
    """Versão async de ``slot``: a espera roda em thread, sem bloquear o
    event loop (chat/automações/design). Mesma semântica sem trava."""
    if kind not in TASK_KINDS:
        kind = "documents"
    limit = await asyncio.to_thread(
        _effective_limit, kind, data_dir, ceiling)
    acquired = await asyncio.to_thread(
        _acquire, kind, limit, timeout, caller)
    try:
        yield acquired
    finally:
        if acquired:
            _release(kind, caller)
