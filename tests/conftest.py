"""Общие фикстуры фазы 2: крошечные медиафайлы через ffmpeg lavfi.

ffmpeg обязателен в окружении (спека фазы 2 §10) — отсутствие роняет тесты.
"""
import ipaddress
import socket
import subprocess
from pathlib import Path

import pytest


class _UnexpectedNetwork(BaseException):
    """Обычная обработка ошибок провайдера не может скрыть нарушение."""


@pytest.fixture(autouse=True)
def offline_network(monkeypatch):
    """Блокирует внешние сокеты и DNS в процессе теста, сохраняя loopback."""
    attempts = []

    def local_host(host, family=socket.AF_INET):
        value = host.decode("ascii", errors="replace") if isinstance(host, bytes) else host
        if isinstance(value, str):
            if value.lower().rstrip(".") == "localhost":
                return "::1" if family == socket.AF_INET6 else "127.0.0.1"
            try:
                address = ipaddress.ip_address(value)
                mapped = getattr(address, "ipv4_mapped", None)
                if address.is_loopback or (mapped is not None and mapped.is_loopback):
                    return value
            except ValueError:
                pass
        attempts.append(repr(host))
        raise _UnexpectedNetwork(f"Неожиданный внешний сетевой вызов в тесте: {host!r}")

    def local_address(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            return (local_host(address[0], sock.family), *address[1:])
        return address

    original_getaddrinfo = socket.getaddrinfo
    original_getnameinfo = socket.getnameinfo
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex
    original_sendto = socket.socket.sendto

    def getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        if host is not None:
            host = local_host(host, family)
            flags |= socket.AI_NUMERICHOST
        return original_getaddrinfo(host, port, family, type, proto, flags)

    def getnameinfo(address, flags):
        return original_getnameinfo((local_host(address[0]), *address[1:]), flags | socket.NI_NUMERICHOST)

    def getfqdn(host=""):
        if host and host not in (socket.gethostname(), "0.0.0.0", "::"):
            local_host(host)
        return "localhost"

    def sendto(sock, data, *args):
        if not args:
            return original_sendto(sock, data)
        return original_sendto(sock, data, *args[:-1], local_address(sock, args[-1]))

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket, "getnameinfo", getnameinfo)
    monkeypatch.setattr(socket, "gethostbyname", local_host)
    monkeypatch.setattr(socket, "gethostbyname_ex", lambda host: ("localhost", [], [local_host(host)]))
    monkeypatch.setattr(socket, "gethostbyaddr", lambda host: ("localhost", [], [local_host(host)]))
    monkeypatch.setattr(socket, "getfqdn", getfqdn)
    monkeypatch.setattr(socket.socket, "connect", lambda sock, address: original_connect(sock, local_address(sock, address)))
    monkeypatch.setattr(socket.socket, "connect_ex", lambda sock, address: original_connect_ex(sock, local_address(sock, address)))
    monkeypatch.setattr(socket.socket, "sendto", sendto)
    if hasattr(socket.socket, "sendmsg"):
        original_sendmsg = socket.socket.sendmsg

        def sendmsg(sock, buffers, ancdata=(), flags=0, address=None):
            if address is None:
                return original_sendmsg(sock, buffers, ancdata, flags)
            return original_sendmsg(sock, buffers, ancdata, flags, local_address(sock, address))

        monkeypatch.setattr(socket.socket, "sendmsg", sendmsg)
    yield
    if attempts:
        pytest.fail("Запрещённые сетевые обращения в тесте: " + ", ".join(dict.fromkeys(attempts)), pytrace=False)


def _ffmpeg(args):
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"] + args,
        check=True, capture_output=True, encoding="utf-8", errors="replace")


@pytest.fixture
def make_clip():
    """Видеоклип-заглушка заданной длительности (lavfi color, 64x36, 8 fps)."""
    def _make(path, seconds):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        _ffmpeg(["-f", "lavfi", "-i", f"color=c=red:s=64x36:r=8:d={seconds}",
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)])
        return path
    return _make


@pytest.fixture
def make_tone():
    """Аудио-заглушка (lavfi sine 440 Гц, aac) заданной длительности."""
    def _make(path, seconds):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        _ffmpeg(["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
                 "-c:a", "aac", str(path)])
        return path
    return _make


@pytest.fixture
def make_jpeg():
    """Картинка-заглушка в JPEG (lavfi color) — имитирует ответ WaveSpeed."""
    def _make(path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        _ffmpeg(["-f", "lavfi", "-i", "color=c=blue:s=64x36:d=1",
                 "-frames:v", "1", "-f", "mjpeg", str(path)])
        return path
    return _make


@pytest.fixture
def make_still():
    """Кадр 512×288 с деталями, который ffprobe может распознать как image2."""
    def _make(path):
        _ffmpeg(["-f", "lavfi", "-i", "testsrc2=size=512x288", "-frames:v", "1",
                 "-threads", "1", "-update", "1", str(path)])
        return path
    return _make
