"""Проверки общего сетевого ограничения pytest."""

import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path


def test_loopback_still_works():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        with socket.create_connection(("localhost", listener.getsockname()[1]), timeout=2) as client:
            peer, _ = listener.accept()
            with peer:
                client.sendall(b"ok")
                assert peer.recv(2) == b"ok"


def test_swallowed_dns_or_socket_attempt_still_fails_pytest(tmp_path):
    shutil.copyfile(Path(__file__).with_name("conftest.py"), tmp_path / "conftest.py")
    (tmp_path / "test_attempt.py").write_text('''
import socket

def test_resolution():
    try:
        socket.getaddrinfo("unexpected.invalid", 443)
    except BaseException as exc:
        assert "Неожиданный внешний сетевой вызов" in str(exc)
    else:
        raise AssertionError("DNS call was not blocked")

def test_direct_connect():
    with socket.socket() as client:
        try:
            client.connect_ex(("192.0.2.1", 443))
        except BaseException as exc:
            assert "Неожиданный внешний сетевой вызов" in str(exc)
        else:
            raise AssertionError("connect_ex call was not blocked")
''', encoding="utf-8")
    check = subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=tmp_path, timeout=30,
                           capture_output=True, encoding="utf-8", check=False,
                           env={**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PYTHONIOENCODING": "utf-8"})
    assert check.returncode == 1, check.stdout + check.stderr
    assert check.stdout.count("Запрещённые сетевые обращения в тесте:") == 2, check.stdout
    assert "2 passed, 2 errors" in check.stdout
