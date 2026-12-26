"""Portable checks for selecting, validating and staging macOS release bundles."""

from contextlib import contextmanager
from hashlib import sha256
from http.client import HTTPConnection
from io import BytesIO
import json
import os
from pathlib import PurePosixPath
import plistlib
import stat
import struct
from threading import Thread
from time import monotonic, sleep
from urllib.error import HTTPError
from zipfile import ZipFile, ZipInfo

import pytest

import macos_runtime
import serve
from desktop.macos import build
from factory import desktop_updates, macos_updates
from factory.env import load_env
from factory.updates import UpdateController


CURRENT = "a" * 40
AVAILABLE = "b" * 40
CDHASH = "c" * 40
TAG = f"desktop-{AVAILABLE}"
ARCHITECTURES = {"arm64": ("arm64", 0x0100000C), "x64": ("x86_64", 0x01000007)}
MARKER = build.PAYLOAD / build.shared.BUILD_MARKER


def _files(version, arch):
    header = struct.pack("<8I", 0xFEEDFACF, ARCHITECTURES[arch][1], 0, 2, 0, 0, 0, 0)
    plist = plistlib.dumps({
        "CFBundleIdentifier": "com.contentfactory.desktop",
        "CFBundleExecutable": build.NAME,
        "CFBundlePackageType": "APPL",
        "ContentFactoryBuildRevision": version,
    })
    return {
        build.CONTENTS / "Info.plist": (plist, 0o644),
        build.LAUNCHER: (header, 0o755),
        MARKER: (f"{version}\n".encode("ascii"), 0o644),
        build.PAYLOAD / build.PYTHON: (header, 0o755),
        build.PAYLOAD / build.NODE: (header, 0o755),
        build.PAYLOAD / "scripts/macos_runtime.py": (b"# test fixture", 0o644),
        build.PAYLOAD / "web/index.html": (b"<title>Content Factory</title>", 0o644),
    }


def _installed_bundle(bundle, version, arch):
    for relative, (data, mode) in _files(version, arch).items():
        target = bundle / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        target.chmod(mode)
    return bundle / build.PAYLOAD


@pytest.fixture(params=ARCHITECTURES)
def mac(request, tmp_path, monkeypatch):
    arch = request.param
    monkeypatch.setattr(macos_updates.platform, "machine", lambda: ARCHITECTURES[arch][0])
    bundle = tmp_path.resolve() / build.APP
    root = _installed_bundle(bundle, CURRENT, arch)
    profile = bundle.parent / "profile"
    profile.mkdir(mode=0o700)
    (profile / ".env").write_text("WAVESPEED_API_KEY=profile-placeholder\n", encoding="utf-8")
    (profile / "projects").mkdir(mode=0o700)
    return arch, root, profile, macos_updates.MacOSUpdateBackend(root, profile)


def _archive(arch, *, version=AVAILABLE, raw=()):
    def write(archive, name, data, mode):
        member = ZipInfo(name)
        member.create_system = 3
        member.external_attr = mode << 16
        archive.writestr(member, data)

    files = _files(version, arch)
    directories = {
        PurePosixPath(build.APP) / parent
        for path in files
        for parent in PurePosixPath(path.as_posix()).parents
    }
    contents = BytesIO()
    with ZipFile(contents, "w") as archive:
        for directory in sorted(directories):
            write(archive, directory.as_posix() + "/", b"", stat.S_IFDIR | 0o755)
        for path, (data, mode) in files.items():
            write(archive, f"{build.APP}/{path.as_posix()}", data, stat.S_IFREG | mode)
        for name, data, mode in raw:
            write(archive, name, data, mode)
    return contents.getvalue()


def _github(monkeypatch, arch, archive, *, issue=None, content=None, branch=AVAILABLE):
    api = desktop_updates.API
    repo = desktop_updates.REPOSITORY
    filename = f"Content-Factory-macOS-{arch}.zip"
    url = f"https://github.com/{repo}/releases/download/{TAG}/{filename}"
    asset = {"name": filename, "state": "uploaded", "browser_download_url": url,
             "size": len(archive), "digest": f"sha256:{sha256(archive).hexdigest()}"}
    other = "x64" if arch == "arm64" else "arm64"
    other_asset = {**asset, "name": f"Content-Factory-macOS-{other}.zip", "browser_download_url": "https://example.invalid/"}
    release = {"tag_name": TAG, "draft": False, "prerelease": False,
               "name": "Новая сборка", "assets": [other_asset, asset]}
    ref = {"ref": f"refs/tags/{TAG}", "object": {"type": "commit", "sha": AVAILABLE}}
    if issue == "wrong_arch":
        release["assets"].remove(asset)
    elif issue == "digest":
        asset.pop("digest")
    elif issue == "untrusted_url":
        asset["browser_download_url"] = f"https://github.com.example.invalid/{repo}/{filename}"
    elif issue == "tag_mismatch":
        ref["object"]["sha"] = CURRENT
    endpoints = {
        f"{api}/branches/master": {"name": "master", "commit": {"sha": branch}},
        f"{api}/releases/tags/{TAG}": release if issue != "unpublished" else None,
        f"{api}/git/ref/tags/{TAG}": ref,
    }
    contacted = []

    class Response(BytesIO):
        status = 200

    def open_request(request, allowed_hosts=frozenset()):
        assert not request.has_header("Authorization")
        address = request.full_url
        contacted.append(address)
        if address == url:
            assert allowed_hosts == desktop_updates.ASSET_HOSTS
            return Response(content if content is not None else archive)
        assert not allowed_hosts
        if (body := endpoints[address]) is None:
            raise HTTPError(address, 404, "unpublished fixture", {}, BytesIO())
        return Response(json.dumps(body).encode("utf-8"))

    monkeypatch.setattr(desktop_updates, "_open", open_request)
    return contacted, url


def _pending_status(controller):
    deadline = monotonic() + 5
    while (status := controller())["status"] == "checking" and monotonic() < deadline:
        sleep(0.01)
    return status


def test_stages_verified_release_for_native_architecture(mac, monkeypatch):
    arch, root, profile, backend = mac
    contacted, expected_url = _github(monkeypatch, arch, _archive(arch))

    def verified_hash(bundle):
        assert (bundle / MARKER).read_text(encoding="ascii").strip() == AVAILABLE
        return CDHASH

    monkeypatch.setattr(macos_updates, "_code_hash", verified_hash)
    assert backend.current_version() == CURRENT
    assert backend.state_directory() == profile
    assert backend.check() == (AVAILABLE, "Новая сборка")
    assert expected_url not in contacted
    assert backend.install(AVAILABLE)() == f"{AVAILABLE} {CDHASH}"
    ready = profile / "updates" / AVAILABLE
    assert (ready / build.APP / MARKER).read_text(encoding="ascii").strip() == AVAILABLE
    assert list((profile / "updates").iterdir()) == [ready]
    assert contacted[-1] == expected_url
    assert backend.current_version() == CURRENT
    assert (root / build.shared.BUILD_MARKER).read_text(encoding="ascii").strip() == CURRENT
    assert (profile / ".env").read_text(encoding="utf-8") == "WAVESPEED_API_KEY=profile-placeholder\n"
    assert backend.install(AVAILABLE)() == f"{AVAILABLE} {CDHASH}"
    assert list((profile / "updates").iterdir()) == [ready]


@pytest.mark.parametrize("issue", ["unpublished", "wrong_arch", "digest", "untrusted_url", "tag_mismatch"])
def test_discovery_requires_a_published_tag_and_matching_asset(mac, monkeypatch, issue):
    arch, _, profile, backend = mac
    contacted, _ = _github(monkeypatch, arch, _archive(arch), issue=issue)
    status = _pending_status(UpdateController(backend).status)
    assert status["mode"] == "desktop"
    assert status["current"] == CURRENT
    if issue in {"unpublished", "wrong_arch"}:
        assert status["status"] == "current" and status["latest"] is None
        assert "Готовое обновление пока не опубликовано" in status["message"]
    else:
        assert status["status"] == "error" and "GitHub" in status["message"]
    assert all(url.startswith(desktop_updates.API) for url in contacted)
    assert not (profile / "updates").exists()


@pytest.mark.parametrize("issue", ["digest", "size", "outside", "alias", "unicode", "link", "link_chain"])
def test_rejects_invalid_zip_without_staging_or_changing_profile(mac, monkeypatch, issue):
    arch, _, profile, backend = mac
    regular = stat.S_IFREG | 0o644
    symbolic = stat.S_IFLNK | 0o755
    extra = {
        "outside": [(f"{build.APP}/../../.env", b"unexpected", regular)],
        "alias": [(f"{build.APP}/Contents/INFO.PLIST", b"unexpected", regular)],
        "unicode": [(f"{build.APP}/Café/first", b"unexpected", regular),
                    (f"{build.APP}/Cafe\u0301/second", b"unexpected", regular)],
        "link": [(f"{build.APP}/escape", b"../../.env", symbolic)],
        "link_chain": [(f"{build.APP}/Contents/hop", b"../Contents", symbolic),
                       (f"{build.APP}/escape", b"Contents/hop/../../.env", symbolic)],
    }
    archive = _archive(arch, raw=extra.get(issue, ()))
    content = {"digest": b"x" * len(archive), "size": archive + b"x"}.get(issue)
    _github(monkeypatch, arch, archive, content=content)

    def unexpected_signature_check(*args):
        pytest.fail("Rejected archives must not reach signature verification")

    monkeypatch.setattr(macos_updates, "_verify_bundle", unexpected_signature_check)
    with pytest.raises(RuntimeError):
        backend.install(AVAILABLE)
    assert (profile / ".env").read_text(encoding="utf-8") == "WAVESPEED_API_KEY=profile-placeholder\n"
    assert backend.current_version() == CURRENT
    assert not any((profile / "updates").iterdir())


@pytest.mark.parametrize("issue", ["wrong_revision", "wrong_architecture", "unsigned"])
def test_checks_bundle_revision_architecture_and_signature(mac, monkeypatch, issue):
    arch, _, profile, backend = mac
    other = "x64" if arch == "arm64" else "arm64"
    archive = _archive(other if issue == "wrong_architecture" else arch,
                       version=CURRENT if issue == "wrong_revision" else AVAILABLE)
    _github(monkeypatch, arch, archive)
    signatures = []

    def bad_signature(bundle):
        signatures.append(bundle)
        raise RuntimeError(macos_updates.BAD_BUNDLE)

    monkeypatch.setattr(macos_updates, "_code_hash", bad_signature)
    with pytest.raises(RuntimeError, match="не прошёл проверку"):
        backend.install(AVAILABLE)
    assert len(signatures) == (1 if issue == "unsigned" else 0)
    assert not any((profile / "updates").iterdir())


def test_install_rechecks_master_before_downloading(mac, monkeypatch):
    arch, _, profile, backend = mac
    _github(monkeypatch, arch, _archive(arch))
    assert backend.check()[0] == AVAILABLE
    contacted, _ = _github(monkeypatch, arch, _archive(arch), branch="d" * 40)
    with pytest.raises(RuntimeError, match="изменилась"):
        backend.install(AVAILABLE)
    assert contacted == [f"{desktop_updates.API}/branches/master"]
    assert not (profile / "updates").exists()


def test_existing_update_directory_is_left_intact(mac, monkeypatch):
    arch, _, profile, backend = mac
    updates = profile / "updates"
    updates.mkdir(mode=0o700)
    destination = updates / AVAILABLE
    destination.mkdir(mode=0o700)
    marker = destination / "sentinel"
    marker.write_bytes(b"existing contents")
    _github(monkeypatch, arch, _archive(arch))
    monkeypatch.setattr(macos_updates, "_code_hash", lambda _: CDHASH)

    with pytest.raises(RuntimeError, match="уже занята"):
        backend.install(AVAILABLE)
    assert list(destination.iterdir()) == [marker]
    assert marker.read_bytes() == b"existing contents"
    assert list(updates.iterdir()) == [destination]


@pytest.mark.skipif(os.name == "nt", reason="Creating directory symlinks can require Windows privileges")
def test_staging_directory_cannot_be_redirected(mac, monkeypatch, tmp_path):
    arch, _, profile, backend = mac
    target = tmp_path / "external"
    target.mkdir()
    (profile / "updates").symlink_to(target, target_is_directory=True)
    contacted, download = _github(monkeypatch, arch, _archive(arch))
    assert backend.writable_reason(AVAILABLE)
    with pytest.raises(RuntimeError):
        backend.install(AVAILABLE)
    assert download not in contacted
    assert not any(target.iterdir())


@contextmanager
def _panel(root, profile, backend):
    with macos_runtime._listen(profile / "listen-port") as server:
        serve.configure_updates(server, root=root, backend=backend)
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        worker.start()
        try:
            yield server, worker
        finally:
            server.shutdown()
            worker.join(timeout=5)


def _get_or_post(port, path, payload=None, *, error=None, origin=None):
    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        body = json.dumps(payload) if payload is not None else None
        headers = {"Origin": origin or f"http://127.0.0.1:{port}", "Content-Type": "application/json"}
        connection.request("GET" if body is None else "POST", path, body=body, headers=headers)
        response = connection.getresponse()
        result = json.load(response)
        assert response.status == (error or 200), result
        return result
    finally:
        connection.close()


def test_macos_uses_shared_update_routes_and_preserves_profile(mac, monkeypatch):
    arch, root, profile, backend = mac
    monkeypatch.setattr(serve, "PROJECTS_ROOT", profile / "projects")
    monkeypatch.setattr(serve, "ENV_ROOT", profile)
    monkeypatch.setenv("WAVESPEED_API_KEY", "")
    _github(monkeypatch, arch, _archive(arch))
    monkeypatch.setattr(macos_updates, "_code_hash", lambda _: CDHASH)

    with _panel(root, profile, backend) as (server, worker):
        port = server.server_port
        _get_or_post(port, "/api/new", {"name": "preserved", "theme": "Дождь", "genre": "animation",
                                        "format": "wide_16x9", "audience": "6–9", "language": "ru",
                                        "episodes": 1, "episode_duration_sec": 60})
        _get_or_post(port, "/api/keys", {"provider": "WaveSpeed", "value": "saved-placeholder"})
        check = _pending_status(lambda: _get_or_post(port, "/api/updates"))
        assert check["status"] == "available" and check["mode"] == "desktop"
        request = {"version": AVAILABLE}
        _get_or_post(port, "/api/updates/install", request, error=400, origin="https://elsewhere.invalid")
        assert _get_or_post(port, "/api/updates/defer", request)["deferred"]
        assert _get_or_post(port, "/api/updates/install", request)["status"] == "installing"
        worker.join(timeout=5)
        assert not worker.is_alive()
        assert serve.finish_update(server) == f"{AVAILABLE} {CDHASH}"

    updated = profile / "updates" / AVAILABLE / build.APP / build.PAYLOAD
    active = macos_updates.MacOSUpdateBackend(updated, profile)
    assert "WAVESPEED_API_KEY=saved-placeholder" in (profile / ".env").read_text(encoding="utf-8")
    monkeypatch.delenv("WAVESPEED_API_KEY")
    load_env(profile)
    with _panel(updated, profile, active) as (server, _):
        assert server.server_port == port
        panel = _get_or_post(port, "/api/updates")
        assert panel["current"] == AVAILABLE and panel["instance"] != check["instance"]
        assert _get_or_post(port, "/api/projects")["projects"] == ["preserved"]
        keys = _get_or_post(port, "/api/keys")["keys"]
        assert next(key for key in keys if key["provider"] == "WaveSpeed")["set"]
    assert not (updated / "projects").exists() and not (updated / ".env").exists()
