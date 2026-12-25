"""Характеристики компьютера для справочной оценки моделей."""
from __future__ import annotations

import csv
import ctypes
import math
import os
import shutil
import subprocess
from threading import Lock
from time import monotonic


_GIB = 1024 ** 3
_CACHE_SECONDS = 60
_LOCK = Lock()
_cached: tuple[float, dict] | None = None


def _positive_number(value: str) -> float | None:
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) and number > 0 else None


def _gpu_query(binary: str, fields: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([binary, f"--query-gpu={fields}", "--format=csv,noheader,nounits"],
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          encoding="utf-8", errors="replace", timeout=2,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _nvidia_gpu() -> tuple[str | None, float | None, float | None]:
    binary = shutil.which("nvidia-smi")
    if binary is None:
        return None, None, None
    try:
        reply = _gpu_query(binary, "name,memory.total,compute_cap")
        if reply.returncode:
            reply = _gpu_query(binary, "name,memory.total")
        if not reply.returncode:
            for row in csv.reader(reply.stdout.splitlines(), skipinitialspace=True):
                if len(row) not in (2, 3):
                    continue
                name, memory, *capabilities = (value.strip() for value in row)
                if not name or name.casefold() in {"n/a", "[n/a]", "[not supported]"}:
                    continue
                memory_mib = _positive_number(memory)
                capability = _positive_number(capabilities[0]) if capabilities else None
                return name, memory_mib / 1024 if memory_mib is not None else None, capability
    except (OSError, subprocess.SubprocessError, csv.Error):
        pass
    return None, None, None


class _MemoryStatus(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32),
                ("physical_bytes", ctypes.c_uint64), ("available_physical", ctypes.c_uint64),
                ("total_page_file", ctypes.c_uint64), ("available_page_file", ctypes.c_uint64),
                ("total_virtual", ctypes.c_uint64), ("available_virtual", ctypes.c_uint64),
                ("available_extended_virtual", ctypes.c_uint64)]


def _windows_ram_gib(kernel32) -> float | None:
    kilobytes = ctypes.c_uint64()
    installed = getattr(kernel32, "GetPhysicallyInstalledSystemMemory", None)
    if installed is not None and installed(ctypes.byref(kilobytes)) and kilobytes.value:
        return kilobytes.value / 1024 ** 2

    state = _MemoryStatus(length=ctypes.sizeof(_MemoryStatus))
    if not kernel32.GlobalMemoryStatusEx(ctypes.byref(state)) or not state.physical_bytes:
        return None
    usable = state.physical_bytes / _GIB
    whole = math.ceil(usable)
    # При недоступных данных SMBIOS учитываем небольшой аппаратный резерв Windows.
    return float(whole) if whole - usable <= 0.25 else usable


def _ram_gib() -> float | None:
    if os.name == "nt":
        try:
            return _windows_ram_gib(ctypes.windll.kernel32)
        except (AttributeError, OSError):
            pass
    return None


def local_hardware() -> dict:
    global _cached
    with _LOCK:
        if _cached is None or monotonic() >= _cached[0]:
            gpu, vram, capability = _nvidia_gpu()
            snapshot = {"gpu": gpu, "vram_gb": vram, "ram_gb": _ram_gib(), "compute_capability": capability}
            _cached = (monotonic() + _CACHE_SECONDS, snapshot)
        return _cached[1].copy()
