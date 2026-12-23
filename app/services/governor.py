"""Pandora Resource Governor (plano, seções 28/53).

Mede a máquina real (CPU/RAM/GPU/disco/processo/filas) e calcula tetos
adaptativos de concorrência por tipo de tarefa. Sem travas globais: os
tetos organizam filas e protegem o interativo; cotas por usuário/plano
continuam sendo aplicadas separadamente (services/quotas.py). Nada aqui
reserva RAM antecipadamente nem cria workers além do medido.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path

_START = time.time()
_gpu_cache: dict = {"at": 0.0, "value": None}
_lock = threading.Lock()
_in_use: dict[str, int] = {}
_semaphores: dict[str, threading.BoundedSemaphore] = {}
_semaphore_limits: dict[str, int] = {}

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
        "pressure": adapt["pressure"],
        "concurrency_limits": adapt["limits"],
        "concurrency_base": adapt["base_limits"],
        # Cache dimensionado pela medição: até 25% da RAM livre, teto 64 GiB.
        "cache_budget_bytes": min(64 * 1024**3, int(free_ram * 0.25)),
        "note": ("Tetos adaptativos por tipo de tarefa; sem travas globais. "
                 "Cotas por usuário/plano continuam aplicadas no backend."),
    }


@contextmanager
def slot(kind: str, data_dir: Path, timeout: float = 30.0):
    """Ocupa um slot do tipo de tarefa respeitando o teto adaptativo atual."""
    if kind not in TASK_KINDS:
        kind = "documents"
    limit = measure(data_dir)["concurrency_limits"][kind]
    with _lock:
        sem = _semaphores.get(kind)
        if sem is None or (_semaphore_limits.get(kind) != limit
                           and _in_use.get(kind, 0) == 0):
            sem = threading.BoundedSemaphore(limit)
            _semaphores[kind] = sem
            _semaphore_limits[kind] = limit
    acquired = sem.acquire(timeout=timeout)
    if acquired:
        with _lock:
            _in_use[kind] = _in_use.get(kind, 0) + 1
    try:
        yield acquired
    finally:
        if acquired:
            with _lock:
                _in_use[kind] = max(0, _in_use.get(kind, 1) - 1)
            sem.release()
