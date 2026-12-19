from __future__ import annotations

import json
import subprocess
import sys
import time

import pytest

from factory.providers import wangp


CLI = '''
import argparse

def parse_wgp_args(config_filename, argv):
    parser = argparse.ArgumentParser()
    add = parser.add_argument
    add("--loras")
{offline_flag}
    return parser.parse_args(argv)
'''

API = '''
import json
import os

from shared.cli_args import parse_wgp_args

class Session:
    def get_model_schema(self, model):
        return {"metadata": {"model_type": model, "main_output": ["image"]}}

    def get_model_def(self, model):
        return {"vae_block_size": 16}

    def get_model_availability(self, model):
        return {"status": "available", "available": True}

    def get_default_settings(self, model):
        return {}

    def close(self):
        pass

def init(*, root, output_dir, cli_args, console_output, console_isatty):
    assert not console_output and not console_isatty
    assert output_dir.name == "media"
    assert os.environ["HF_HUB_OFFLINE"] == os.environ["TRANSFORMERS_OFFLINE"] == "1"
    parse_wgp_args("wgp_config.json", cli_args)
    (root / "startup.json").write_text(json.dumps(cli_args), encoding="utf-8")
    return Session()
'''

LEGACY_NETWORK_CHECK = '''
import socket
import sys

# Проверяем события Python напрямую, чтобы ошибочный тест сам не обращался к сети.
with socket.socket() as sock:
    for event, args in (
        ("socket.getaddrinfo", ("unavailable.invalid", 443, 0, 0, 0)),
        ("socket.connect", (sock, ("192.0.2.1", 443))),
        ("socket.sendto", (sock, ("192.0.2.1", 443))),
    ):
        try:
            sys.audit(event, *args)
        except PermissionError:
            pass
        else:
            raise AssertionError("external address was allowed")

local, peer = socket.socketpair()
with local, peer:
    local.sendall(b"ok")
    assert peer.recv(2) == b"ok"
'''


def _installation(tmp_path, monkeypatch, *, legacy: bool):
    root = tmp_path / "local WanGP"
    shared = root / "shared"
    shared.mkdir(parents=True)
    version = "13.141" if legacy else "fixture-current"
    (root / "wgp.py").write_text(f'WanGP_version = "{version}"\n', encoding="utf-8")
    flag = '    add("--offline", action="store_true")'
    (shared / "cli_args.py").write_text(CLI.format(offline_flag="    # " + flag.strip() if legacy else flag),
                                       encoding="utf-8")
    (shared / "api.py").write_text((LEGACY_NETWORK_CHECK if legacy else "") + API, encoding="utf-8")
    validator = '''
def validate_agent_resolution(definition, resolution, guidance_phases, video_prompt_type):
    if resolution == "640x384":
        raise ValueError("fixture rejects this size")
'''
    (shared / "resolutions.py").write_text("# Старый API\n" if legacy else validator, encoding="utf-8")
    library = tmp_path / "local LoRA"
    library.mkdir()
    monkeypatch.setenv("CONTENT_FACTORY_WANGP_ROOT", str(root))
    monkeypatch.setenv("CONTENT_FACTORY_WANGP_PYTHON", sys.executable)
    monkeypatch.setenv("CONTENT_FACTORY_LORA_DIR", str(library))
    return wangp.WanGPProvider(state=tmp_path / "state"), root, library, version


def _wait_status(provider, *states):
    deadline = time.monotonic() + 10
    while True:
        status = provider.worker_status()
        if status["status"] in states:
            return status
        if time.monotonic() >= deadline:
            pytest.fail(f"Истекло ожидание состояния: {status}")
        time.sleep(0.05)


@pytest.mark.parametrize("legacy", [True, False], ids=["13.141", "current"])
def test_startup_uses_supported_cli_and_keeps_resolution_validation(tmp_path, monkeypatch, legacy):
    provider, root, library, version = _installation(tmp_path, monkeypatch, legacy=legacy)
    try:
        provider.start_worker()
        status = _wait_status(provider, "idle", "unavailable")
        assert status["status"] == "idle", status
        assert status["version"] == version
        flags = json.loads((root / "startup.json").read_text(encoding="utf-8"))
        assert flags == ([] if legacy else ["--offline"]) + ["--loras", str(library)]

        prompt = {"role": "image", "prompt": "тест"}
        grid = provider.preflight_problems("image-model", {**prompt, "resolution": "641x384"})
        assert grid and "сетку" in grid[0]
        valid = provider.preflight_problems("image-model", {**prompt, "resolution": "640x384"})
        if legacy:
            assert valid == []
        else:
            assert valid and "отклоняет размер" in valid[0]
    finally:
        if provider.worker_status()["status"] == "idle":
            provider.stop_worker()
            _wait_status(provider, "stopped", "unavailable")


@pytest.mark.parametrize(("source", "code", "reason"), [
    ('import argparse\nargparse.ArgumentParser().parse_args(["--PRIVATE_FIXTURE"])\n', 2, "отклонил параметры"),
    ('raise SystemExit("PRIVATE_FIXTURE")\n', 1, "прервал инициализацию"),
    ('raise ImportError("PRIVATE_FIXTURE")\n', 1, "зависимости"),
])
def test_startup_failure_is_visible_without_raw_error(tmp_path, monkeypatch, source, code, reason):
    provider, root, _, _ = _installation(tmp_path, monkeypatch, legacy=True)
    (root / "shared" / "api.py").write_text(source, encoding="utf-8")
    result = subprocess.run([sys.executable, "-I", str(wangp._SCRIPT), str(provider.state), str(root)],
                            cwd=root, capture_output=True, timeout=10)
    assert result.returncode == code, result.stderr

    status = provider.worker_status()
    assert status["status"] == "unavailable"
    assert reason in status["error"]
    assert "PRIVATE_FIXTURE" not in status["error"]
    assert str(root) not in status["error"]
