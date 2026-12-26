"""Exercise a native update with signed copies of the application and an offline release."""

import argparse
from contextlib import contextmanager, suppress
from hashlib import file_digest
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import platform
import plistlib
from queue import Empty, Queue
import re
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from desktop.macos import build


RUNTIME = build.PAYLOAD / "scripts/macos_runtime.py"
MARKER = build.PAYLOAD / build.shared.BUILD_MARKER
INFO = build.CONTENTS / "Info.plist"
REVISION = "ContentFactoryBuildRevision"
REPO = "ll-larr/content-factory"
KEY = "macos-update-smoke-fixture"


# Injected solely into the signed copies created by this test.
FIXTURE_TRANSPORT = """
from io import BytesIO as _FixtureBytes
from factory import desktop_updates as _fixture_updates

def _fixture_open(request, allowed_hosts=frozenset()):
    assert not request.has_header("Authorization")
    fixture = json.loads(Path(_fixture_manifest).read_text(encoding="utf-8"))
    if request.full_url == fixture["url"]:
        assert allowed_hosts == _fixture_updates.ASSET_HOSTS
        result = Path(fixture["archive"]).open("rb")
        result.status = 200
        return result
    assert not allowed_hosts
    return _FixtureBytes(json.dumps(fixture["documents"][request.full_url]).encode("utf-8"))

_fixture_updates._open = _fixture_open
if _fixture_candidate:
    _fixture_profile = Path(sys.argv[sys.argv.index("--profile-dir") + 1])
    if (_fixture_profile / "fail-update").is_file():
        print("CF_ERROR Content Factory smoke fixture failed before startup.", flush=True)
        sys.exit(1)

"""


def signed_copy(source, destination, manifest, *, version=None):
    destination.parent.mkdir()
    subprocess.run(["/usr/bin/ditto", "--norsrc", source, destination], check=True, timeout=90)
    if version is not None:
        info = destination / INFO
        plist = plistlib.loads(info.read_bytes())
        plist[REVISION] = version
        info.write_bytes(plistlib.dumps(plist))
        (destination / MARKER).write_text(version + "\n", encoding="ascii")

    script = destination / RUNTIME
    original = script.read_text(encoding="utf-8")
    entry = 'if __name__ == "__main__":'
    assert original.count(entry) == 1
    local_values = f"_fixture_manifest = {str(manifest)!r}\n_fixture_candidate = {version is not None!r}\n"
    script.write_text(original.replace(entry, local_values + FIXTURE_TRANSPORT + entry), encoding="utf-8")
    subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", "--timestamp=none", destination],
                   check=True, timeout=180)


def offline_release(candidate, version, manifest):
    arch = next(arch for arch, machine in build.MACHINES.items() if machine == platform.machine())
    archive = manifest.parent / f"Content-Factory-macOS-{arch}.zip"
    subprocess.run(["/usr/bin/ditto", "-c", "-k", "--norsrc", "--keepParent", candidate, archive],
                   check=True, timeout=180)
    with archive.open("rb") as source:
        checksum = file_digest(source, "sha256").hexdigest()

    api = f"https://api.github.com/repos/{REPO}"
    tag = f"desktop-{version}"
    url = f"https://github.com/{REPO}/releases/download/{tag}/{archive.name}"
    asset = {"name": archive.name, "state": "uploaded", "browser_download_url": url,
             "size": archive.stat().st_size, "digest": f"sha256:{checksum}"}
    documents = {
        f"{api}/branches/master": {"name": "master", "commit": {"sha": version}},
        f"{api}/releases/tags/{tag}": {"tag_name": tag, "draft": False, "prerelease": False,
                                      "name": "Content Factory Update Smoke", "assets": [asset]},
        f"{api}/git/ref/tags/{tag}": {"ref": f"refs/tags/{tag}", "object": {"type": "commit", "sha": version}},
    }
    manifest.write_text(json.dumps({"documents": documents, "url": url, "archive": str(archive)}),
                        encoding="utf-8")


@contextmanager
def launcher(anchor, profile):
    profile.mkdir(mode=0o700, exist_ok=True)
    commands = [anchor / build.LAUNCHER, "--update-smoke-test", "--profile-dir", profile]
    env = {"HOME": str(profile), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}
    with subprocess.Popen(commands, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                          encoding="utf-8", env=env, cwd=anchor.parent, start_new_session=True) as process:
        messages = Queue()
        closed = Event()

        def read_output():
            for line in process.stdout:
                messages.put(line.rstrip("\n"))
            messages.put(None)
            closed.set()

        Thread(target=read_output, daemon=True).start()
        try:
            yield messages
            process.stdin.write("CF_STOP\n")
            process.stdin.flush()
            assert closed.wait(45), "Content Factory did not finish after CF_STOP"
            assert process.wait(timeout=5) == 0
        finally:
            if not closed.is_set():
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)


def readiness(messages):
    deadline = monotonic() + 135
    notes = []
    while monotonic() < deadline:
        try:
            line = messages.get(timeout=max(0, deadline - monotonic()))
        except Empty:
            break
        if line is None:
            break
        match = re.fullmatch(r"CF_READY (http://127\.0\.0\.1:[0-9]{4,5}/)", line)
        if match:
            return match[1], notes
        notes.append(line)
    raise RuntimeError(f"Content Factory did not report a panel address. Output {notes!r}")


def request(base, path, payload=None):
    local = urlsplit(base)
    connection = HTTPConnection(local.hostname, local.port, timeout=10)
    try:
        connection.request("GET" if payload is None else "POST", path,
                           body=None if payload is None else json.dumps(payload),
                           headers={"Origin": base.rstrip("/"), "Content-Type": "application/json"})
        response = connection.getresponse()
        body = json.load(response)
        assert response.status == 200, (path, response.status, body)
        return body
    finally:
        connection.close()


def expect_panel(base, revision):
    status = request(base, "/api/updates")
    assert status["mode"] == "desktop" and status["current"] == revision, status
    return status["instance"]


def wait_for_offer(base, new):
    deadline = monotonic() + 10
    while (offer := request(base, "/api/updates"))["status"] == "checking" and monotonic() < deadline:
        sleep(0.05)
    assert offer["status"] == "available" and offer["latest"] == new, offer
    return offer


def install(base, old, new):
    instance = expect_panel(base, old)
    wait_for_offer(base, new)
    deferred = request(base, "/api/updates/defer", {"version": new})
    assert deferred["deferred"]
    accepted = request(base, "/api/updates/install", {"version": new})
    assert accepted["status"] == "installing", accepted
    assert accepted["instance"] == instance


def check_update(anchor, profile, old, new):
    with launcher(anchor, profile) as messages:
        address, _ = readiness(messages)
        original = expect_panel(address, old)
        request(address, "/api/new", {"name": KEY, "theme": "Проверка обновления", "genre": "animation",
                                     "format": "wide_16x9", "audience": "6–9", "language": "ru",
                                     "episodes": 1, "episode_duration_sec": 60})
        request(address, "/api/keys", {"provider": "WaveSpeed", "value": KEY})
        install(address, old, new)
        reopened, notes = readiness(messages)
        assert reopened == address, notes
        updated = expect_panel(reopened, new)
        assert updated != original
        assert request(reopened, "/api/projects")["projects"] == [KEY]
        assert f"WAVESPEED_API_KEY={KEY}" in (profile / ".env").read_text(encoding="utf-8")
        active = json.loads((profile / "updates/active.json").read_bytes())
        assert active["anchor"] == old and active["active"]["version"] == new

    with launcher(anchor, profile) as messages:
        reopened, notes = readiness(messages)
        assert reopened == address, notes
        assert expect_panel(reopened, new) != updated
        assert request(reopened, "/api/projects")["projects"] == [KEY]
        keys = request(reopened, "/api/keys")["keys"]
        assert next(entry for entry in keys if entry["provider"] == "WaveSpeed")["set"]


def check_fallback(anchor, profile, old, new):
    profile.mkdir(mode=0o700)
    (profile / "fail-update").touch()
    with launcher(anchor, profile) as messages:
        address, _ = readiness(messages)
        original = expect_panel(address, old)
        install(address, old, new)
        reopened, notes = readiness(messages)
        assert reopened == address, notes
        assert expect_panel(reopened, old) != original
        if not any(line.startswith("CF_ERROR ") for line in notes):
            notes.append(messages.get(timeout=5) or "")
        assert any(line.startswith("CF_ERROR ") and "предыдущая версия Content Factory" in line
                   for line in notes), notes
        active = profile / "updates/active.json"
        assert not active.exists() or json.loads(active.read_bytes()).get("active", {}).get("version") != new
        assert wait_for_offer(reopened, new)["deferred"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", type=Path, required=True, help="a native release bundle to copy for the test")
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.error("The native update smoke test requires macOS")
    source = args.app.resolve(strict=True)
    old = (source / MARKER).read_text(encoding="ascii").strip()
    assert re.fullmatch(r"[0-9a-f]{40}", old)
    new = ("a" if old != "a" * 40 else "b") * 40
    with TemporaryDirectory(prefix="content-factory-update-smoke-") as directory:
        work = Path(directory).resolve()
        manifest = work / "release.json"
        anchor = work / "Original" / build.APP
        candidate = work / "Candidate" / build.APP
        signed_copy(source, candidate, manifest, version=new)
        offline_release(candidate, new, manifest)
        signed_copy(source, anchor, manifest)
        check_update(anchor, work / "Update Profile", old, new)
        check_fallback(anchor, work / "Fallback Profile", old, new)
    print("Проверка обновления macOS пройдена. Панель и данные доступны после установки и отката.", flush=True)


if __name__ == "__main__":
    main()
