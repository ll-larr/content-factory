"""Stage a verified macOS release without changing the running app or its data."""
from __future__ import annotations

from collections import deque
from collections.abc import Callable
import errno
import os
from pathlib import Path
import platform
import plistlib
import re
import stat
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import unicodedata
from xml.parsers.expat import ExpatError
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo
from zlib import error as CompressionError

from factory import desktop_updates as github

APP = "Content Factory.app"
PAYLOAD = Path("Contents/Resources/app")
LAUNCHER = Path("Contents/MacOS/Content Factory")
INFO_PLIST = Path("Contents/Info.plist")
BUNDLE_IDENTIFIER = "com.contentfactory.desktop"
ARCHITECTURES = {"arm64": "arm64", "x86_64": "x64"}
CPU_TYPES = {"arm64": 0x0100000C, "x64": 0x01000007}
BYTE_ORDER = {b"\xcf\xfa\xed\xfe": "little", b"\xfe\xed\xfa\xcf": "big"}
CDHASH = re.compile(rb"^CDHash=([0-9a-f]{40})$", re.MULTILINE)

MAX_ENTRIES = 32_768
MAX_DIRECTORY_BYTES = 8 * 1024 * 1024
MAX_EXPANDED_BYTES = 1024 * 1024 * 1024
MAX_PATH_BYTES = 768
MAX_PATH_DEPTH = 32
MAX_SYMLINKS_PER_PATH = 32
CENTRAL_DIRECTORY_END = struct.Struct("<4s4H2IH")
END_SIGNATURE = b"PK\x05\x06"
BAD_BUNDLE = github.BAD_BUNDLE
NO_PROFILE = "Автоматическое обновление доступно при запуске официальной сборки Content Factory для macOS."
NO_UPDATES_DIRECTORY = "Недоступна папка обновлений Content Factory."
OCCUPIED_VERSION = "Не удалось подготовить обновление. Папка этой версии уже занята."


def _private_directory(path: Path) -> Path:
    github._directory(path)
    if os.name != "nt":
        info = path.lstat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise OSError("Update directory permissions allow access by another user")
    return path


def _path_parts(value: str, *, link: bool = False) -> tuple[str, ...]:
    parts = tuple(value.split("/"))
    if (len(value.encode("utf-8")) > MAX_PATH_BYTES or len(parts) > MAX_PATH_DEPTH
            or any(char in "\\:" or unicodedata.category(char) == "Cc" for char in value)
            or any(not part or len(part.encode("utf-8")) > 255 for part in parts)
            or (not link and any(part in (".", "..") for part in parts))):
        raise RuntimeError(BAD_BUNDLE)
    return parts


def _entry_count(path: Path) -> int:
    # Bound the central directory before ZipFile reads it into memory. The
    # released ZIPs fit within the ordinary single-disk ZIP format.
    with path.open("rb") as source:
        end = source.seek(0, os.SEEK_END)
        start = max(0, end - (CENTRAL_DIRECTORY_END.size + 65_535))
        source.seek(start)
        tail = source.read()
    record = tail.rfind(END_SIGNATURE)
    if record < 0 or len(tail) - record < CENTRAL_DIRECTORY_END.size:
        raise RuntimeError(BAD_BUNDLE)
    _, disk, directory_disk, disk_entries, entries, size, offset, comment = (
        CENTRAL_DIRECTORY_END.unpack_from(tail, record)
    )
    if (disk or directory_disk or disk_entries != entries or not 0 < entries <= MAX_ENTRIES
            or not 0 < size <= MAX_DIRECTORY_BYTES or offset + size != start + record
            or record + CENTRAL_DIRECTORY_END.size + comment != len(tail)):
        raise RuntimeError(BAD_BUNDLE)
    return entries


def _zip_layout(archive: ZipFile, count: int) -> tuple[dict[tuple[str, ...], ZipInfo], set[tuple[str, ...]]]:
    members = archive.infolist()
    if len(members) != count or sum(member.file_size for member in members) > MAX_EXPANDED_BYTES:
        raise RuntimeError(BAD_BUNDLE)
    entries: dict[tuple[str, ...], ZipInfo] = {}
    directories: set[tuple[str, ...]] = {()}
    for member in members:
        name = member.orig_filename
        parts = _path_parts(name.removesuffix("/")) if member.is_dir() else _path_parts(name)
        path = parts[1:]
        mode = member.external_attr >> 16
        if (parts[0] != APP or path in entries or member.flag_bits & 1 or member.create_system != 3
                or member.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
                or mode & (stat.S_ISUID | stat.S_ISGID | stat.S_ISVTX)
                or member.file_size > max(github.BLOCK, member.compress_size * 1000)):
            raise RuntimeError(BAD_BUNDLE)
        if member.is_dir():
            if not stat.S_ISDIR(mode) or member.file_size != 0:
                raise RuntimeError(BAD_BUNDLE)
            directories.add(path)
        elif not path or stat.S_IFMT(mode) not in (stat.S_IFREG, stat.S_IFLNK):
            raise RuntimeError(BAD_BUNDLE)
        elif stat.S_ISLNK(mode) and not 0 < member.file_size <= MAX_PATH_BYTES:
            raise RuntimeError(BAD_BUNDLE)
        entries[path] = member
        directories.update(path[:length] for length in range(1, len(path)))
        if len(directories) > MAX_ENTRIES:
            raise RuntimeError(BAD_BUNDLE)

    paths = entries.keys() | directories
    if len(paths) > MAX_ENTRIES:
        raise RuntimeError(BAD_BUNDLE)
    aliases = {unicodedata.normalize("NFD", unicodedata.normalize("NFD", "/".join(path)).casefold())
               for path in paths}
    if len(aliases) != len(paths) or any(path in directories and not member.is_dir()
                                       for path, member in entries.items()):
        raise RuntimeError(BAD_BUNDLE)
    return entries, directories


def _link_destination(path: tuple[str, ...], links: dict[tuple[str, ...], tuple[str, ...]],
                      files: set[tuple[str, ...]], directories: set[tuple[str, ...]]) -> tuple[str, ...]:
    parent = path[:-1]
    remaining = deque(links[path])
    traversed = 1
    while remaining:
        part = remaining.popleft()
        if part == ".":
            continue
        if part == "..":
            if not parent:
                raise RuntimeError(BAD_BUNDLE)
            parent = parent[:-1]
            continue
        target = (*parent, part)
        if target in links:
            traversed += 1
            if traversed > MAX_SYMLINKS_PER_PATH:
                raise RuntimeError(BAD_BUNDLE)
            remaining.extendleft(reversed(links[target]))
        elif target in directories or (not remaining and target in files):
            parent = target
        else:
            raise RuntimeError(BAD_BUNDLE)
    if not parent:
        raise RuntimeError(BAD_BUNDLE)
    return parent


def _extract(zip_path: Path, bundle: Path) -> None:
    count = _entry_count(zip_path)
    try:
        with ZipFile(zip_path) as archive:
            entries, directories = _zip_layout(archive, count)
            links = {path: _path_parts(archive.read(member).decode("utf-8"), link=True)
                     for path, member in entries.items() if stat.S_ISLNK(member.external_attr >> 16)}
            files = entries.keys() - directories - links.keys()
            endpoints = {path: _link_destination(path, links, files, directories) for path in links}
            for path in sorted(directories, key=len):
                bundle.joinpath(*path).mkdir(mode=0o700)
            for path in sorted(files):
                member = entries[path]
                target = bundle.joinpath(*path)
                length = 0
                with archive.open(member) as source, target.open("xb") as output:
                    while block := source.read(github.BLOCK):
                        length += len(block)
                        if length > member.file_size:
                            raise RuntimeError(BAD_BUNDLE)
                        output.write(block)
                if length != member.file_size:
                    raise RuntimeError(BAD_BUNDLE)
                target.chmod(0o700 if member.external_attr >> 16 & 0o111 else 0o600)
            for path, link in links.items():
                bundle.joinpath(*path).symlink_to("/".join(link), target_is_directory=endpoints[path] in directories)
    except (BadZipFile, CompressionError, EOFError, NotImplementedError, ValueError):
        raise RuntimeError(BAD_BUNDLE) from None


def _check_executable(path: Path, arch: str) -> None:
    github._directory(path.parent)
    metadata = github._regular(path)
    with path.open("rb") as executable:
        header = executable.read(8)
    byte_order = BYTE_ORDER.get(header[:4])
    if (len(header) != 8 or byte_order is None
            or int.from_bytes(header[4:], byte_order) != CPU_TYPES[arch]
            or (os.name != "nt" and not metadata.st_mode & stat.S_IXUSR)):
        raise RuntimeError(BAD_BUNDLE)


def _bundle_version(bundle: Path, arch: str) -> str:
    github._directory(bundle)
    plist = bundle / INFO_PLIST
    marker = bundle / PAYLOAD / github.BUILD_MARKER
    github._directory(plist.parent)
    github._directory(marker.parent)
    if github._regular(plist).st_size > 64 * 1024 or github._regular(marker).st_size != 41:
        raise RuntimeError(BAD_BUNDLE)
    try:
        properties = plistlib.loads(plist.read_bytes())
    except (ExpatError, ValueError, OverflowError, RecursionError):
        raise RuntimeError(BAD_BUNDLE) from None
    if not isinstance(properties, dict):
        raise RuntimeError(BAD_BUNDLE)
    version = properties.get("ContentFactoryBuildRevision")
    if (properties.get("CFBundleIdentifier") != BUNDLE_IDENTIFIER
            or properties.get("CFBundleExecutable") != LAUNCHER.name
            or properties.get("CFBundlePackageType") != "APPL"
            or not isinstance(version, str) or not github.SHA.fullmatch(version)
            or marker.read_bytes() != (version + "\n").encode("ascii")):
        raise RuntimeError(BAD_BUNDLE)
    _check_executable(bundle / LAUNCHER, arch)
    return version


def _code_hash(bundle: Path) -> str:
    command = ["/usr/bin/codesign"]
    options = {"check": True, "capture_output": True, "timeout": 180, "env": {"LC_ALL": "C"}}
    try:
        subprocess.run([*command, "--verify", "--deep", "--strict", bundle], **options)
        metadata = subprocess.run([*command, "--display", "--verbose=4", bundle], **options)
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError(BAD_BUNDLE) from None
    hashes = CDHASH.findall(metadata.stderr)
    if len(hashes) != 1:
        raise RuntimeError(BAD_BUNDLE)
    return hashes[0].decode("ascii")


def _verify_bundle(bundle: Path, version: str, arch: str) -> str:
    if _bundle_version(bundle, arch) != version:
        raise RuntimeError(BAD_BUNDLE)
    python = (bundle / PAYLOAD / "runtime/python/bin/python3").resolve(strict=True)
    if not python.is_relative_to(bundle):
        raise RuntimeError(BAD_BUNDLE)
    _check_executable(python, arch)
    _check_executable(bundle / PAYLOAD / "runtime/node/bin/node", arch)
    return _code_hash(bundle)


def _promote(candidate: Path, destination: Path) -> None:
    if sys.platform == "darwin":
        import ctypes

        rename = ctypes.CDLL(None, use_errno=True).renamex_np
        rename.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
        rename.restype = ctypes.c_int
        rename_exclusive = 0x00000004  # Darwin RENAME_EXCL
        if rename(os.fsencode(candidate), os.fsencode(destination), rename_exclusive):
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error), destination)
    else:
        if os.path.lexists(destination):
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), destination)
        candidate.rename(destination)


class MacOSUpdateBackend:
    mode = "desktop"

    def __init__(self, root: Path, profile: Path) -> None:
        self.root = root
        self.profile = profile
        self.arch = ARCHITECTURES.get(platform.machine(), "")

    def current_version(self) -> str | None:
        if not self.arch or self.root.parts[-3:] != PAYLOAD.parts:
            return None
        bundle = self.root.parents[2]
        if bundle.suffix.lower() != ".app":
            return None
        try:
            version = _bundle_version(bundle, self.arch)
        except (OSError, RuntimeError):
            return None
        if bundle.is_relative_to(self.profile) and bundle != self.profile / "updates" / version / APP:
            return None
        return version

    def state_directory(self) -> Path | None:
        try:
            return _private_directory(self.profile) if self.current_version() else None
        except OSError:
            return None

    def writable_reason(self, latest: str | None = None) -> str | None:
        if self.state_directory() is None:
            return NO_PROFILE
        try:
            updates = self.profile / "updates"
            if os.path.lexists(updates):
                _private_directory(updates)
        except OSError:
            return NO_UPDATES_DIRECTORY
        return None

    def _release(self, version: str) -> github.Release | None:
        return github._release(version, bundle=f"Content-Factory-macOS-{self.arch}.zip",
                               platform_name="macOS", allow_missing_asset=True)

    def check(self) -> tuple[str | None, str]:
        if reason := self.writable_reason():
            raise RuntimeError(reason)
        version = github._master_version()
        if version == self.current_version():
            return version, ""
        release = self._release(version)
        return (release.version, release.name) if release else (None, "")

    def install(self, version: str) -> Callable[[], str | None]:
        if reason := self.writable_reason():
            raise RuntimeError(reason)
        if (not isinstance(version, str) or not github.SHA.fullmatch(version)
                or version == self.current_version() or github._master_version() != version):
            raise RuntimeError("Версия обновления изменилась. Проверьте обновления ещё раз.")
        release = self._release(version)
        if release is None:
            raise RuntimeError("Обновление этой версии ещё не опубликовано. Попробуйте позже.")
        updates = self.profile / "updates"
        destination = updates / version
        try:
            updates.mkdir(mode=0o700, exist_ok=True)
            _private_directory(updates)
            with TemporaryDirectory(prefix=".download-", dir=updates) as temporary:
                scratch = Path(temporary)
                archive = scratch / "release.zip"
                github._download(release, archive)
                candidate = scratch / version
                candidate.mkdir(mode=0o700)
                bundle = candidate / APP
                _extract(archive, bundle)
                cdhash = _verify_bundle(bundle, version, self.arch)
                try:
                    _promote(candidate, destination)
                except FileExistsError:
                    try:
                        _private_directory(destination)
                        existing = _verify_bundle(destination / APP, version, self.arch)
                    except (OSError, RuntimeError):
                        raise RuntimeError(OCCUPIED_VERSION) from None
                    if existing != cdhash:
                        raise RuntimeError(OCCUPIED_VERSION)
        except OSError:
            raise RuntimeError("Не удалось подготовить обновление. Проверьте доступ и свободное место на диске.") from None
        return lambda: f"{version} {cdhash}"
