import ctypes
import subprocess
from types import SimpleNamespace

from factory import hardware


def test_nvidia_gpu_reads_the_first_adapter_with_a_hidden_bounded_query(monkeypatch):
    monkeypatch.setattr(hardware.shutil, "which", lambda name: f"fixture/{name}")

    def query(command, **options):
        assert command == ["fixture/nvidia-smi", "--query-gpu=name,memory.total,compute_cap", "--format=csv,noheader,nounits"]
        assert options["timeout"] == 2 and options["stdin"] == subprocess.DEVNULL
        assert options["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)
        return SimpleNamespace(returncode=0, stdout='"NVIDIA Fixture, One", 6144, 7.5\nFixture Two, 8192, 8.6\n')

    monkeypatch.setattr(hardware.subprocess, "run", query)
    assert hardware._nvidia_gpu() == ("NVIDIA Fixture, One", 6.0, 7.5)


def test_nvidia_gpu_keeps_memory_when_the_driver_lacks_compute_capability_query(monkeypatch):
    monkeypatch.setattr(hardware.shutil, "which", lambda name: "fixture/nvidia-smi")
    queries = []

    def query(binary, fields):
        queries.append(fields)
        if fields.endswith("compute_cap"):
            return SimpleNamespace(returncode=2, stdout="")
        return SimpleNamespace(returncode=0, stdout="NVIDIA Fixture, 8192\n")

    monkeypatch.setattr(hardware, "_gpu_query", query)
    assert hardware._nvidia_gpu() == ("NVIDIA Fixture", 8.0, None)
    assert queries == ["name,memory.total,compute_cap", "name,memory.total"]


def test_nvidia_gpu_degrades_on_missing_utility_and_timeout(monkeypatch):
    def timeout(binary, fields):
        raise subprocess.TimeoutExpired(binary, 2)

    monkeypatch.setattr(hardware, "_gpu_query", timeout)
    monkeypatch.setattr(hardware.shutil, "which", lambda name: None)
    assert hardware._nvidia_gpu() == (None, None, None)
    monkeypatch.setattr(hardware.shutil, "which", lambda name: "fixture/nvidia-smi")
    assert hardware._nvidia_gpu() == (None, None, None)


def test_windows_ram_uses_installed_memory_and_accepts_reserved_fallback():
    def installed(pointer):
        pointer._obj.value = 16 * 1024 ** 2
        return True

    def available(pointer):
        state = pointer._obj
        assert state.length == ctypes.sizeof(state)
        state.physical_bytes = round(15.8 * 1024 ** 3)
        return True

    assert hardware._windows_ram_gib(SimpleNamespace(GetPhysicallyInstalledSystemMemory=installed)) == 16
    assert hardware._windows_ram_gib(SimpleNamespace(GlobalMemoryStatusEx=available)) == 16
    assert hardware._windows_ram_gib(SimpleNamespace(GlobalMemoryStatusEx=lambda _: False)) is None


def test_hardware_cache_keeps_fallback_isolated_and_refreshes(monkeypatch):
    now = 10.0
    adaptors = iter([(None, None, None), ("NVIDIA Fixture", 6.0, 7.5)])
    monkeypatch.setattr(hardware, "_cached", None)
    monkeypatch.setattr(hardware, "monotonic", lambda: now)
    monkeypatch.setattr(hardware, "_nvidia_gpu", lambda: next(adaptors))
    monkeypatch.setattr(hardware, "_ram_gib", lambda: 16.0)

    first = hardware.local_hardware()
    assert first == {"gpu": None, "vram_gb": None, "ram_gb": 16.0, "compute_capability": None}
    first["ram_gb"] = 99
    now += 59
    assert hardware.local_hardware()["ram_gb"] == 16.0
    now += 1
    assert hardware.local_hardware() == {"gpu": "NVIDIA Fixture", "vram_gb": 6.0, "ram_gb": 16.0, "compute_capability": 7.5}
