"""Offline checks for Windows release discovery, integrity and staging."""
from hashlib import sha256
from io import BytesIO
import json
import os
from queue import Queue
import stat
import threading
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from zipfile import ZipFile, ZipInfo

import pytest

from desktop.windows import build
import desktop_runtime
import serve
from factory import desktop_updates as updates
from factory import webapp

CURRENT = "a" * 40
AVAILABLE = "b" * 40
TAG = f"desktop-{AVAILABLE}"


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    profile = tmp_path / "ContentFactory"
    app = profile / "app"
    app.mkdir(parents=True)
    (app / updates.BUILD_MARKER).write_bytes((CURRENT + "\n").encode())
    (app / ".env").write_bytes(b"profile fixture")
    (app / "projects").mkdir()
    monkeypatch.setenv(updates.PROFILE_ENV, str(profile))
    monkeypatch.setenv(updates.BUILD_ENV, CURRENT)
    return profile, updates.DesktopUpdateBackend(app)


def _bundle(*, marker=AVAILABLE, extra_path=None, link=False):
    payload, release = BytesIO(), BytesIO()
    with ZipFile(payload, "w") as package:
        for name in updates.REQUIRED_PAYLOAD - {updates.BUILD_MARKER}:
            package.writestr(name, b"signed fixture contents")
        package.writestr(updates.BUILD_MARKER, marker + "\n")
    data = payload.getvalue()
    launcher = b"MZ" + bytes(58) + (64).to_bytes(4, "little") + b"PE\0\0\x64\x86"
    launcher += sha256(data).hexdigest().encode("utf-16-le") + AVAILABLE.encode("utf-16-le")
    with ZipFile(release, "w") as archive:
        for name in updates.BUNDLE_FILES:
            member = ZipInfo(f"{updates.BUNDLE_DIRECTORY}/{name}")
            if link and name == "Content Factory.exe":
                member.create_system = 3
                member.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(member, {"payload.zip": data, "Content Factory.exe": launcher}.get(name, b"release fixture"))
        if extra_path:
            archive.writestr(extra_path, b"unexpected file")
    return release.getvalue()


def _mock_github(monkeypatch, data, *, received=None, bad_metadata=None):
    url = f"https://github.com/{updates.REPOSITORY}/releases/download/{TAG}/{updates.BUNDLE}"
    master = {"name": "master", "commit": {"sha": AVAILABLE}}
    asset = {"name": updates.BUNDLE, "state": "uploaded", "browser_download_url": url, "size": len(data),
             "digest": f"sha256:{sha256(data).hexdigest()}"}
    release = {"tag_name": TAG, "draft": False, "prerelease": False, "name": "New fixture", "assets": [asset]}
    ref = {"ref": f"refs/tags/{TAG}", "object": {"type": "commit", "sha": AVAILABLE}}
    paths = {f"{updates.API}/branches/master": master,
             f"{updates.API}/releases/tags/{TAG}": release,
             f"{updates.API}/git/ref/tags/{TAG}": ref}
    if bad_metadata == "missing":
        paths[f"{updates.API}/releases/tags/{TAG}"] = None
    if bad_metadata == "other_url":
        asset["browser_download_url"] = "https://elsewhere.invalid/Windows.zip"
    if bad_metadata == "no_digest":
        del asset["digest"]
    if bad_metadata == "tag_mismatch":
        ref["object"]["sha"] = CURRENT

    class Response(BytesIO):
        status = 200

    requests = []

    def open_request(request, hosts=frozenset()):
        assert not request.has_header("Authorization")
        address = request.full_url
        requests.append(address)
        if address == url:
            assert hosts == updates.ASSET_HOSTS
            return Response(data if received is None else received)
        assert not hosts
        value = paths[address]
        if value is None:
            raise HTTPError(address, 404, "missing fixture", {}, BytesIO())
        return Response(json.dumps(value).encode("utf-8"))

    monkeypatch.setattr(updates, "_open", open_request)
    return requests


def test_windows_bundle_members_match_the_build_allowlist():
    assert updates.BUILD_MARKER == build.BUILD_MARKER
    assert updates.BUNDLE_FILES == {build.EXE, "payload.zip", "START.html", "LICENSE", *build.SDK_FILES,
                                    "licenses/Python.txt", "licenses/Node.txt", "licenses/PyYAML.txt",
                                    "licenses/publicsuffixlist.txt"}


def test_official_release_is_staged_without_touching_profile_or_active_version(desktop, monkeypatch):
    profile, backend = desktop
    requests = _mock_github(monkeypatch, _bundle())

    assert backend.current_version() == CURRENT
    assert backend.state_directory() == profile
    assert backend.check() == (AVAILABLE, "New fixture")
    assert len(requests) == 3  # Discovery does not download the bundle.
    launch = backend.install(AVAILABLE)
    ready = profile / "updates" / AVAILABLE
    receipt = (ready / updates.RECEIPT).read_bytes()
    assert launch() == f"{AVAILABLE} {sha256(receipt).hexdigest()}"
    assert set(path.name for path in ready.iterdir()) == {updates.BUNDLE_DIRECTORY, updates.RECEIPT}
    assert list((profile / "updates").iterdir()) == [ready]
    assert (profile / "app/.env").read_bytes() == b"profile fixture"
    assert (profile / "app/projects").is_dir()
    assert backend.current_version() == CURRENT
    assert backend.install(AVAILABLE)() == launch()  # A failed startup can retry the same stage.


def test_projects_and_env_use_the_original_directory_after_activation(desktop, monkeypatch):
    profile, backend = desktop
    other_app = profile / "updates" / AVAILABLE / "app"
    other_app.mkdir(parents=True)
    (other_app / updates.BUILD_MARKER).write_bytes((AVAILABLE + "\n").encode())
    monkeypatch.setenv(updates.BUILD_ENV, AVAILABLE)
    assert updates.DesktopUpdateBackend(other_app).current_version() == AVAILABLE
    assert updates.data_directory(other_app) == backend.root


def test_desktop_routes_restart_on_same_port_and_preserve_projects_and_keys(desktop, monkeypatch):
    profile, backend = desktop
    _mock_github(monkeypatch, _bundle())
    monkeypatch.setattr(serve, "PROJECTS_ROOT", profile / "unused")
    monkeypatch.setattr(serve, "ENV_ROOT", profile / "unused")
    monkeypatch.setenv("OPENROUTER_API_KEY", "")
    webapp.create_project(backend.root / "projects", {
        "name": "preserved", "genre": "live_action", "theme": "Дождь", "format": "wide_16x9",
        "episodes": 1, "episode_duration_sec": 5,
    })
    commands, ready, finished = Queue(), Queue(), Queue()

    def run(root, port=0):
        finished.put(desktop_runtime._serve(root, ready.put, iter(commands.get, None), port))

    opener = build_opener(ProxyHandler({}))

    def request(base, path, payload=None):
        req = Request(base + path) if payload is None else Request(
            base + path, data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "Origin": base.rstrip("/")},
        )
        with opener.open(req, timeout=5) as response:
            return json.load(response)

    worker = threading.Thread(target=run, args=(backend.root,), daemon=True)
    worker.start()
    try:
        url = ready.get(timeout=5)
        index = request(url, "api/projects")
        assert index["projects"] == ["preserved"]
        key = request(url, "api/keys", {"provider": "OpenRouter", "value": "fixture-key-value"})
        assert key["key"]["set"]
        deadline = monotonic() + 5
        while (update := request(url, "api/updates"))["status"] == "checking" and monotonic() < deadline:
            sleep(0.01)
        assert update["status"] == "available"
        accepted = request(url, "api/updates/install", {"version": AVAILABLE})
        assert accepted["status"] == "installing"
        version, digest = finished.get(timeout=5).split()
        assert version == AVAILABLE and updates.DIGEST.fullmatch(digest)
    finally:
        commands.put(None)
        worker.join(timeout=5)
    assert not worker.is_alive()

    newer = profile / "updates" / AVAILABLE / "app"
    newer.mkdir()
    (newer / updates.BUILD_MARKER).write_bytes((AVAILABLE + "\n").encode())
    monkeypatch.setenv(updates.BUILD_ENV, AVAILABLE)
    os.environ.pop("OPENROUTER_API_KEY", None)  # Model the new process loading .env.
    port = int(url.rsplit(":", 1)[1].rstrip("/"))
    commands = Queue()
    worker = threading.Thread(target=run, args=(newer, port), daemon=True)
    worker.start()
    try:
        reopened = ready.get(timeout=5)
        assert reopened == url
        assert request(reopened, "api/projects") == index
        keys = request(reopened, "api/keys")["keys"]
        assert next(row for row in keys if row["provider"] == "OpenRouter")["set"]
        assert "OPENROUTER_API_KEY=fixture-key-value" in (backend.root / ".env").read_text(encoding="utf-8")
        assert not (newer / "projects").exists() and not (newer / ".env").exists()
    finally:
        commands.put(None)
        worker.join(timeout=5)
    assert not worker.is_alive()


@pytest.mark.parametrize("issue", ["missing", "other_url", "no_digest", "tag_mismatch"])
def test_discovery_rejects_unpublished_or_unverifiable_releases(desktop, monkeypatch, issue):
    profile, backend = desktop
    requests = _mock_github(monkeypatch, _bundle(), bad_metadata=issue)
    if issue == "missing":
        assert backend.check() == (None, "")
    else:
        with pytest.raises(RuntimeError, match="GitHub"):
            backend.check()
    assert all(url.startswith(updates.API) for url in requests)
    assert not (profile / "updates").exists()


@pytest.mark.parametrize("problem", ["digest", "oversize", "escape", "alias", "extra_dll", "link", "commit"])
def test_failed_package_validation_leaves_running_version_and_no_staging(desktop, monkeypatch, problem):
    profile, backend = desktop
    path = {"escape": "Content Factory/../../.env", "alias": "Content Factory/START.HTML",
            "extra_dll": "Content Factory/injected.dll"}.get(problem)
    bundle = _bundle(marker=CURRENT if problem == "commit" else AVAILABLE, extra_path=path, link=problem == "link")
    received = {"digest": bytes(len(bundle)), "oversize": bundle + b"extra"}.get(problem)
    _mock_github(monkeypatch, bundle, received=received)
    with pytest.raises(RuntimeError, match="не прошёл проверку"):
        backend.install(AVAILABLE)
    assert list((profile / "updates").iterdir()) == []
    assert (profile / "app/.env").read_bytes() == b"profile fixture"
    assert backend.current_version() == CURRENT


def test_package_redirects_allow_only_the_github_release_hosts():
    request = updates.Request(f"https://github.com/{updates.REPOSITORY}/releases/download/fixture.zip")
    policy = updates._GitHubRedirects(updates.ASSET_HOSTS)
    trusted = "https://release-assets.githubusercontent.com/bundle?download=1"
    assert policy.redirect_request(request, BytesIO(), 302, "test", {}, trusted).get_full_url() == trusted
    for target in ("https://release-assets.githubusercontent.com.evil.invalid/bundle",
                   "https://release-assets.githubusercontent.com@evil.invalid/bundle",
                   "http://release-assets.githubusercontent.com/bundle",
                   "https://release-assets.githubusercontent.com:1234/bundle"):
        with pytest.raises(HTTPError):
            policy.redirect_request(request, BytesIO(), 302, "test", {}, target)


def test_desktop_mode_without_launcher_identity_never_contacts_github(desktop, monkeypatch):
    _, backend = desktop
    monkeypatch.delenv(updates.BUILD_ENV)
    assert updates.is_desktop_root(backend.root)
    assert backend.current_version() is None
    assert backend.state_directory() is None
    expected = "официальной сборки"
    with pytest.raises(RuntimeError, match=expected):
        backend.check()


@pytest.mark.skipif(os.name == "nt", reason="Windows reparse points need local symlink privileges")
def test_rejects_profile_updates_redirected_by_a_link(desktop, tmp_path):
    profile, backend = desktop
    external = tmp_path / "another-profile"
    external.mkdir()
    (profile / "updates").symlink_to(external, target_is_directory=True)
    assert "Недоступна папка" in backend.writable_reason()
