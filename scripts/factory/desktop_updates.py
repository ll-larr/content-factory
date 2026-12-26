"""Read official desktop releases and prepare the Windows launcher's handoff."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import file_digest, sha256
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import stat
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Callable
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4
from zipfile import BadZipFile, ZipFile
from zlib import error as CompressionError

from factory import environment

REPOSITORY = "ll-larr/content-factory"
API = f"https://api.github.com/repos/{REPOSITORY}"
BUNDLE = "Content-Factory-Windows-x64.zip"
BUNDLE_DIRECTORY = "Content Factory"
BUILD_MARKER = "desktop-build-sha.txt"
PROFILE_ENV = "CF_DESKTOP_UPDATE_PROFILE"
BUILD_ENV = "CF_DESKTOP_BUILD_SHA"
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
RECEIPT = "release-receipt.txt"
CHECKED_FILES = (
    "Content Factory.exe", "Microsoft.Web.WebView2.Core.dll", "Microsoft.Web.WebView2.WinForms.dll",
    "WebView2Loader.dll", "payload.zip", "START.html",
)
BUNDLE_FILES = frozenset((*CHECKED_FILES, "LICENSE", *(f"licenses/{name}.txt" for name in (
    "WebView2-LICENSE", "WebView2-NOTICE", "Python", "Node", "PyYAML", "publicsuffixlist",
))))
REQUIRED_PAYLOAD = frozenset((
    BUILD_MARKER, "runtime/python/python.exe", "runtime/node/node.exe", "scripts/desktop_runtime.py", "web/index.html",
))
ASSET_HOSTS = frozenset(("release-assets.githubusercontent.com", "objects.githubusercontent.com"))
MAX_JSON_SIZE = 1024 * 1024
MAX_BUNDLE_SIZE = 512 * 1024 * 1024
DOWNLOAD_TIMEOUT = 600
IO_TIMEOUT = 20
BLOCK = 1024 * 1024
BAD_METADATA = "GitHub вернул неполные данные официального обновления. Попробуйте позже."
BAD_BUNDLE = "Архив обновления не прошёл проверку. Обновление не установлено."
UNAVAILABLE = "Не удалось проверить обновление на GitHub. Проверьте подключение и попробуйте позже."
NO_PROFILE = "Автоматическое обновление доступно при запуске официальной сборки Content Factory для Windows."


@dataclass(frozen=True)
class Release:
    version: str
    name: str
    url: str
    digest: str
    size: int


def _is_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _directory(path: Path) -> Path:
    if not path.is_absolute() or any(part in {".", ".."} for part in path.parts):
        raise OSError("invalid desktop path")
    for directory in reversed((path, *path.parents)):
        info = directory.lstat()
        if _is_link(info) or not stat.S_ISDIR(info.st_mode):
            raise OSError("unsafe desktop directory")
    return path


def _regular(path: Path) -> os.stat_result:
    info = path.lstat()
    if _is_link(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise OSError("unsafe desktop file")
    return info


def is_desktop_root(root: Path) -> bool:
    return bool(os.environ.get(PROFILE_ENV) or os.environ.get(BUILD_ENV) or
                os.environ.get(environment.DESKTOP_FLAG) == "1" or (root / BUILD_MARKER).is_file())


def _profile_for_root(root: Path) -> Path | None:
    profile = os.environ.get(PROFILE_ENV)
    if not profile:
        return None
    profile = _directory(Path(profile))
    build = os.environ.get(BUILD_ENV, "")
    if (not SHA.fullmatch(build) or root not in (profile / "app", profile / "updates" / build / "app")):
        raise OSError("unrecognized desktop layout")
    return profile


def data_directory(root: Path) -> Path:
    """Keep projects and .env in the original data directory across versions."""
    profile = _profile_for_root(root)
    return root if profile is None else _directory(profile / "app")


class _GitHubRedirects(HTTPRedirectHandler):
    max_redirections = 3

    def __init__(self, allowed_hosts: frozenset[str]) -> None:
        self.allowed_hosts = allowed_hosts

    def redirect_request(self, request, fp, code, reason, headers, newurl):
        target = urlsplit(newurl)
        if (target.scheme != "https" or target.netloc not in self.allowed_hosts or target.fragment):
            raise HTTPError(request.full_url, code, "Unexpected GitHub redirect", headers, fp)
        return super().redirect_request(request, fp, code, reason, headers, newurl)


def _open(request: Request, allowed_hosts: frozenset[str] = frozenset()):
    return build_opener(_GitHubRedirects(allowed_hosts)).open(request, timeout=IO_TIMEOUT)


def _json(path: str, *, optional: bool = False) -> dict | None:
    request = Request(f"{API}/{path}", headers={
        "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "Content-Factory-Windows",
    })
    try:
        with _open(request) as response:
            body = response.read(MAX_JSON_SIZE + 1)
    except HTTPError as error:
        error.close()
        if optional and error.code == 404:
            return None
        raise RuntimeError(UNAVAILABLE) from None
    except (OSError, HTTPException, ValueError):
        raise RuntimeError(UNAVAILABLE) from None
    try:
        value = json.loads(body) if len(body) <= MAX_JSON_SIZE else None
    except (ValueError, RecursionError):
        value = None
    if not isinstance(value, dict):
        raise RuntimeError(BAD_METADATA)
    return value


def _master_version() -> str:
    branch = _json("branches/master")
    commit = branch.get("commit") if branch and branch.get("name") == "master" else None
    version = commit.get("sha") if isinstance(commit, dict) else None
    if not isinstance(version, str) or not SHA.fullmatch(version):
        raise RuntimeError(BAD_METADATA)
    return version


def _release(version: str, *, bundle: str = BUNDLE,
             platform_name: str = "Windows", allow_missing_asset: bool = False) -> Release | None:
    tag = f"desktop-{version}"
    data = _json(f"releases/tags/{tag}", optional=True)
    if data is None:
        return None  # The workflow publishes the release only after it has built the ZIP.
    assets = data.get("assets")
    if (data.get("tag_name") != tag or data.get("draft") is not False or data.get("prerelease") is not False
            or not isinstance(assets, list)):
        raise RuntimeError(BAD_METADATA)
    matches = [asset for asset in assets if isinstance(asset, dict) and asset.get("name") == bundle]
    if not matches and allow_missing_asset:
        return None
    if len(matches) != 1:
        raise RuntimeError(BAD_METADATA)
    asset = matches[0]
    url = f"https://github.com/{REPOSITORY}/releases/download/{tag}/{bundle}"
    size, checksum = asset.get("size"), asset.get("digest")
    if (asset.get("browser_download_url") != url or asset.get("state") != "uploaded" or
            type(size) is not int or not 0 < size <= MAX_BUNDLE_SIZE or
            not isinstance(checksum, str) or not checksum.startswith("sha256:") or
            not DIGEST.fullmatch(checksum[7:])):
        raise RuntimeError(BAD_METADATA)
    ref = _json(f"git/ref/tags/{tag}")
    target = ref.get("object") if ref and ref.get("ref") == f"refs/tags/{tag}" else None
    if not isinstance(target, dict) or target.get("type") != "commit" or target.get("sha") != version:
        raise RuntimeError(BAD_METADATA)
    name = data.get("name")
    title = " ".join(name.split())[:160] if isinstance(name, str) else ""
    return Release(version, title or f"Content Factory {platform_name} {version[:12]}", url, checksum[7:], size)


def _download(release: Release, path: Path) -> None:
    request = Request(release.url, headers={
        "Accept": "application/octet-stream", "User-Agent": "Content-Factory-Windows",
    })
    checksum, count = sha256(), 0
    deadline = monotonic() + DOWNLOAD_TIMEOUT
    try:
        with _open(request, ASSET_HOSTS) as response, path.open("xb") as destination:
            if response.status != 200:
                raise RuntimeError(BAD_BUNDLE)
            while monotonic() < deadline:
                block = response.read1(BLOCK)
                if not block:
                    break
                count += len(block)
                if count > release.size:
                    raise RuntimeError(BAD_BUNDLE)
                checksum.update(block)
                destination.write(block)
            else:
                raise TimeoutError()
    except HTTPError as error:
        error.close()
        raise RuntimeError("Не удалось загрузить обновление с GitHub. Попробуйте ещё раз.") from None
    except (OSError, HTTPException, ValueError):
        raise RuntimeError("Не удалось сохранить скачиваемое обновление. Проверьте подключение и свободное место.") from None
    if count != release.size or checksum.hexdigest() != release.digest:
        raise RuntimeError(BAD_BUNDLE)


def _validate_payload(distribution: Path, version: str, payload_digest: str) -> None:
    executable = distribution / "Content Factory.exe"
    if executable.stat().st_size > 8 * 1024 * 1024:
        raise RuntimeError(BAD_BUNDLE)
    data = executable.read_bytes()
    pe = int.from_bytes(data[0x3c:0x40], "little")
    if (not data.startswith(b"MZ") or data[pe:pe + 6] != b"PE\0\0\x64\x86" or
            payload_digest.encode("utf-16-le") not in data or version.encode("utf-16-le") not in data):
        raise RuntimeError(BAD_BUNDLE)
    with ZipFile(distribution / "payload.zip") as package:
        if not REQUIRED_PAYLOAD.issubset(package.namelist()):
            raise RuntimeError(BAD_BUNDLE)
        marks = [member for member in package.infolist() if member.orig_filename.casefold() == BUILD_MARKER]
        if (len(marks) != 1 or marks[0].orig_filename != BUILD_MARKER or marks[0].file_size != 41 or
                package.read(marks[0]) != (version + "\n").encode("ascii")):
            raise RuntimeError(BAD_BUNDLE)


def _extract(zip_path: Path, distribution: Path, release: Release) -> dict[str, str]:
    hashes = {}
    with ZipFile(zip_path) as archive:
        members = archive.infolist()
        expected = {f"{BUNDLE_DIRECTORY}/{file}" for file in BUNDLE_FILES}
        if len(members) != len(expected) or {entry.orig_filename for entry in members} != expected:
            raise RuntimeError(BAD_BUNDLE)
        if sum(entry.file_size for entry in members) > MAX_BUNDLE_SIZE:
            raise RuntimeError(BAD_BUNDLE)
        for entry in members:
            mode = entry.external_attr >> 16
            if (stat.S_IFMT(mode) not in (0, stat.S_IFREG) or
                    entry.external_attr & stat.FILE_ATTRIBUTE_REPARSE_POINT or entry.flag_bits & 1):
                raise RuntimeError(BAD_BUNDLE)
            name = entry.filename.removeprefix(f"{BUNDLE_DIRECTORY}/")
            target = distribution / name
            target.parent.mkdir(parents=True, exist_ok=True)
            digest, length = sha256(), 0
            with archive.open(entry) as source, target.open("xb") as destination:
                while block := source.read(BLOCK):
                    length += len(block)
                    if length > entry.file_size:
                        raise RuntimeError(BAD_BUNDLE)
                    digest.update(block)
                    destination.write(block)
                if length != entry.file_size:
                    raise RuntimeError(BAD_BUNDLE)
                destination.flush()
                os.fsync(destination.fileno())
            hashes[name] = digest.hexdigest()
    _validate_payload(distribution, release.version, hashes["payload.zip"])
    return hashes


def _same_release(version_dir: Path, receipt: bytes, hashes: dict[str, str]) -> bool:
    """Reuse a complete staging directory if a previous launch needs to be retried."""
    try:
        stored = version_dir / RECEIPT
        if _regular(stored).st_size != len(receipt) or stored.read_bytes() != receipt:
            return False
        distribution = _directory(version_dir / BUNDLE_DIRECTORY)
        if {path.name for path in distribution.iterdir()} != {name.split("/", 1)[0] for name in BUNDLE_FILES}:
            return False
        _directory(distribution / "licenses")
        for name, expected in hashes.items():
            path = distribution / name
            _regular(path)
            with path.open("rb") as contents:
                if file_digest(contents, "sha256").hexdigest() != expected:
                    return False
    except OSError:
        return False
    return True


class DesktopUpdateBackend:
    mode = "desktop"

    def __init__(self, root: Path) -> None:
        self.root = root

    def current_version(self) -> str | None:
        path = self.root / BUILD_MARKER
        version = os.environ.get(BUILD_ENV, "")
        if not SHA.fullmatch(version):
            return None
        try:
            _directory(self.root)
            return version if (_regular(path).st_size == 41 and
                               path.read_bytes() == (version + "\n").encode("ascii")) else None
        except OSError:
            return None

    def state_directory(self) -> Path | None:
        try:
            return _profile_for_root(self.root) if self.current_version() else None
        except OSError:
            return None

    def writable_reason(self, latest: str | None = None) -> str | None:
        profile = self.state_directory()
        if profile is None:
            return NO_PROFILE
        try:
            if (profile / "updates").exists():
                _directory(profile / "updates")
        except OSError:
            return "Недоступна папка обновлений Content Factory."
        return None

    def check(self) -> tuple[str | None, str]:
        if reason := self.writable_reason():
            raise RuntimeError(reason)
        version = _master_version()
        if version == self.current_version():
            return version, ""
        release = _release(version)
        return (release.version, release.name) if release else (None, "")

    def install(self, version: str) -> Callable[[], str | None]:
        if reason := self.writable_reason():
            raise RuntimeError(reason)
        if (not isinstance(version, str) or not SHA.fullmatch(version) or
                version == self.current_version() or _master_version() != version):
            raise RuntimeError("Версия обновления изменилась. Проверьте обновления ещё раз.")
        release = _release(version)
        if release is None:
            raise RuntimeError("Обновление этой версии ещё не опубликовано. Попробуйте позже.")
        profile = self.state_directory()
        if profile is None:
            raise RuntimeError(NO_PROFILE)
        try:
            updates = profile / "updates"
            updates.mkdir(exist_ok=True)
            _directory(updates)
            destination = updates / version
            with TemporaryDirectory(prefix=".download-", dir=updates) as temporary:
                stage = Path(temporary)
                bundle = stage / "release.zip"
                _download(release, bundle)
                candidate = stage / version
                hashes = _extract(bundle, candidate / BUNDLE_DIRECTORY, release)
                lines = ("CF_DESKTOP_RELEASE_1", version, release.digest, *(hashes[name] for name in CHECKED_FILES))
                receipt = ("\n".join(lines) + "\n").encode("ascii")
                with (candidate / RECEIPT).open("xb") as record:
                    record.write(receipt)
                    record.flush()
                    os.fsync(record.fileno())
                if destination.exists():
                    _directory(destination)
                    if _same_release(destination, receipt, hashes):
                        return lambda: f"{version} {sha256(receipt).hexdigest()}"
                    destination.rename(updates / f".replaced-{uuid4().hex}")
                candidate.rename(destination)
        except (BadZipFile, CompressionError, EOFError, NotImplementedError, ValueError):
            raise RuntimeError(BAD_BUNDLE) from None
        except OSError:
            raise RuntimeError("Не удалось подготовить обновление. Проверьте доступ и свободное место на диске.") from None
        return lambda: f"{version} {sha256(receipt).hexdigest()}"
