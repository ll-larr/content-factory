"""Build and audit the Content Factory application ZIP for macOS."""

from __future__ import annotations

import argparse
from hashlib import file_digest
import json
import os
from pathlib import Path
import platform
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit
from urllib.request import urlopen
from zipfile import BadZipFile, ZipFile


REPO = Path(__file__).resolve().parents[2]
DESKTOP = REPO / "desktop/macos"
if __package__ in {None, ""}:
    sys.path.insert(0, str(REPO))

from desktop.windows import build as shared


NAME = "Content Factory"
APP = f"{NAME}.app"
CONTENTS = Path("Contents")
LAUNCHER = CONTENTS / "MacOS" / NAME
RESOURCES = CONTENTS / "Resources"
PAYLOAD = RESOURCES / "app"
ICON = "content-factory.icns"
# Remotion's bundled macOS FFmpeg and libraries have a 15.0 deployment target.
MINIMUM_MACOS = "15.0"
MACHINES = {"arm64": "arm64", "x64": "x86_64"}
NODE_VERSION = "24.14.0"
NODE = Path("runtime/node/bin/node")
PYTHON_VERSION = "3.12.16"
PYTHON = Path("runtime/python/bin/python3")
SITE_PACKAGES = Path("runtime/python/lib/python3.12/site-packages")
TLS_CERTIFICATES = SITE_PACKAGES / "certifi/cacert.pem"
PYTHON_RELEASE = "20261215"
ASTRAL_COMMIT = "e71e6429170678ded6b7c5033cb9a71254df6260"
ASTRAL_SOURCE = (
    f"https://codeload.github.com/astral-sh/python-build-standalone/tar.gz/{ASTRAL_COMMIT}",
    "aac4c770bdc0cb225ef78ad2766f6b56e0a727288c90be93c483dd646bce6fd3",
)
CERTIFI = (
    "https://files.pythonhosted.org/packages/6d/39/5eec3296860b94ac20bb8ed807725b88f6adfab3f343df592afd975f5f86/"
    "certifi-2026.11.20-py3-none-any.whl",
    "7422df25243767b9877031a2248cb14d09ddac9beee846f4cef3d5c9191d488f",
)
FFMPEG_GPL = (
    "https://raw.githubusercontent.com/FFmpeg/FFmpeg/n7.1/COPYING.GPLv2",
    "8177f97513213526df2cf6184d8ff986c675afb514d4e68a404010521b880643",
)
YAML = {
    "arm64": (
        "https://files.pythonhosted.org/packages/89/a0/6cf41a19a1f2f3feab0e9c0b74134aa2ce6849093d5517a0c550fe37a648/"
        "pyyaml-6.0.3-cp312-cp312-macosx_11_0_arm64.whl",
        "fc09d0aa354569bc501d4e787133afc08552722d3ab34836a80547331bb5d4a0",
    ),
    "x64": (
        "https://files.pythonhosted.org/packages/d1/33/422b98d2195232ca1826284a76852ad5a86fe23e31b009c9886b2d0fb8b2/"
        "pyyaml-6.0.3-cp312-cp312-macosx_10_13_x86_64.whl",
        "7f047e29dcae44602496db43be01ad42fc6f1cc0d8cd6c83d342306c32270196",
    ),
}
PYTHON_HASHES = {
    "arm64": "608715a9847420a9928bdf8d2fb8138b85fdd688880a5f957c25513160597255",
    "x64": "c6383b7e07bfda82bde259e716b1a66b57e794601bc883c4a60a14d5685fa995",
}
NODE_HASHES = {
    "arm64": "448f01d4dfa5a21d280cfbacf00abc22b51aad52f38db0f4886e0e5d00df541d",
    "x64": "c17b234c4db75eeb03c3a86664428ec25ee849e1ebbe8cb05c4a70f282187866",
}
MACH_O_SIGNATURES = {
    b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf",
}


def download(cache: Path, asset: tuple[str, str]) -> Path:
    url, checksum = asset
    name = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
    path = cache / name
    if not path.is_file() or shared.digest(path) != checksum:
        with TemporaryDirectory(prefix="download-", dir=cache) as stage:
            temporary = Path(stage) / name
            with urlopen(url, timeout=90) as response, temporary.open("xb") as destination:
                shutil.copyfileobj(response, destination)
            if shared.digest(temporary) != checksum:
                raise ValueError(f"SHA-256 mismatch for {name}")
            temporary.replace(path)
    print(f"Verified {name}", flush=True)
    return path


def copy_sources(payload: Path, revision: str) -> None:
    # The shared allowlist exists for both releases. Exclude new local Python
    # files from the package directories that the allowlist scans with glob.
    index = subprocess.check_output(["git", "ls-files", "-z"], cwd=REPO)
    tracked = set(index.decode("utf-8").split("\0"))
    allowed = {name: path for name, path in shared.repository_files().items() if name in tracked}
    mac_runtime = "scripts/macos_runtime.py"
    allowed[mac_runtime] = REPO / mac_runtime
    for name, source in allowed.items():
        shared.check_name(name)
        if source.resolve() != source or not source.is_file():
            raise ValueError(f"Expected a regular repository file: {name}")
        contents = shared.read_source(name, source)
        if source.suffix not in {".woff2", ".mp3"}:
            shared.check_text(name, contents)
        target = payload / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(contents)
    (payload / shared.BUILD_MARKER).write_text(f"{revision}\n", encoding="ascii")


def unpack(archive: Path, destination: Path) -> None:
    with tarfile.open(archive) as source:
        source.extractall(destination, filter="data")


def copy_python_licenses(archive: Path, destination: Path) -> None:
    destination.mkdir(parents=True)
    with tarfile.open(archive) as source:
        for member in source:
            parent, _, name = member.name.rpartition("/")
            if parent == f"python-build-standalone-{ASTRAL_COMMIT}" and member.isfile() and (
                name == "LICENSE" or re.fullmatch(r"LICENSE\.[a-zA-Z0-9_-]+\.txt", name)
            ):
                with source.extractfile(member) as contents, (destination / name).open("xb") as license_file:
                    shutil.copyfileobj(contents, license_file)
    if not (destination / "LICENSE.cpython.txt").is_file():
        raise ValueError("The CPython archive must be accompanied by its third-party licenses")


def safe_member_name(name: str) -> bool:
    return (bool(name) and not any(char in name for char in ("\\", ":"))
            and not any(part in {"", ".", ".."} for part in name.split("/")))


def install_wheel(wheel: Path, destination: Path) -> None:
    with ZipFile(wheel) as source:
        for member in source.infolist():
            name = member.filename.rstrip("/")
            if not safe_member_name(name) or stat.S_ISLNK(member.external_attr >> 16):
                raise ValueError(f"Unsafe member in verified wheel {wheel.name}: {name}")
            if not member.is_dir():
                target = destination / name
                target.parent.mkdir(parents=True, exist_ok=True)
                with source.open(member) as contents, target.open("xb") as output:
                    shutil.copyfileobj(contents, output)


def install_python(payload: Path, downloads: Path, arch: str) -> None:
    target = {"arm64": "aarch64", "x64": "x86_64"}[arch]
    python_name = f"cpython-{PYTHON_VERSION}%2B{PYTHON_RELEASE}-{target}-apple-darwin-install_only_stripped.tar.gz"
    python_url = f"https://github.com/astral-sh/python-build-standalone/releases/download/{PYTHON_RELEASE}/{python_name}"
    unpack(download(downloads, (python_url, PYTHON_HASHES[arch])), payload / "runtime")
    copy_python_licenses(download(downloads, ASTRAL_SOURCE), payload / "licenses/Python")
    for asset in (YAML[arch], shared.DOWNLOADS[shared.PSL], CERTIFI):
        install_wheel(download(downloads, asset), payload / SITE_PACKAGES)


def unpack_node(downloads: Path, stage: Path, arch: str) -> Path:
    node_name = f"node-v{NODE_VERSION}-darwin-{arch}"
    node_url = f"https://nodejs.org/dist/v{NODE_VERSION}/{node_name}.tar.xz"
    unpack(download(downloads, (node_url, NODE_HASHES[arch])), stage)
    return stage / node_name


def install_node(payload: Path, downloads: Path, stage: Path, arch: str, runner_arch: str) -> None:
    distribution = unpack_node(downloads, stage, arch)
    (payload / NODE).parent.mkdir(parents=True)
    shutil.copy2(distribution / "bin/node", payload / NODE)
    shutil.copyfile(distribution / "LICENSE", payload / "licenses/Node.txt")

    runner = distribution if runner_arch == arch else unpack_node(downloads, stage, runner_arch)
    binary = runner / "bin/node"
    npm_cli = runner / "lib/node_modules/npm/bin/npm-cli.js"
    montage = payload / "montage"
    packages = json.loads((montage / "package-lock.json").read_bytes())["packages"]
    for name, dependency in packages.items():
        if name and (
            not dependency.get("resolved", "").startswith("https://registry.npmjs.org/")
            or not dependency.get("integrity", "").startswith("sha512-")
        ):
            raise ValueError(f"The montage dependency must have a pinned npm registry integrity: {name}")
    home = stage / "npm-home"
    home.mkdir()
    user_config, global_config = home / "user.npmrc", home / "global.npmrc"
    user_config.touch()
    global_config.touch()
    env = {"HOME": str(home), "PATH": f"{binary.parent}:/usr/bin:/bin:/usr/sbin:/sbin"}
    subprocess.run([
        str(binary), str(npm_cli), "ci", "--omit=dev", "--include=optional", "--ignore-scripts",
        "--no-audit", "--no-fund", "--no-update-notifier", "--registry=https://registry.npmjs.org/",
        f"--userconfig={user_config}", f"--globalconfig={global_config}", "--os=darwin", f"--cpu={arch}",
    ], cwd=montage, env=env, check=True, timeout=600)
    shutil.copyfile(DESKTOP / "THIRD-PARTY.md", payload / "licenses/THIRD-PARTY.md")
    shutil.copyfile(download(downloads, FFMPEG_GPL), payload / "licenses/FFmpeg-COPYING.GPLv2")


def compile_launcher(bundle: Path, arch: str, revision: str) -> None:
    launcher = bundle / LAUNCHER
    launcher.parent.mkdir(parents=True)
    subprocess.run([
        "/usr/bin/xcrun", "swiftc", "-O", "-target", f"{MACHINES[arch]}-apple-macosx{MINIMUM_MACOS}",
        "-o", str(launcher), str(DESKTOP / "Launcher.swift"),
    ], cwd=REPO, check=True, timeout=180)
    shutil.copyfile(DESKTOP / ICON, bundle / RESOURCES / ICON)
    with (bundle / CONTENTS / "Info.plist").open("wb") as output:
        plistlib.dump({
            "CFBundleDisplayName": NAME,
            "CFBundleExecutable": NAME,
            "CFBundleIconFile": ICON,
            "CFBundleIdentifier": "com.contentfactory.desktop",
            "CFBundleInfoDictionaryVersion": "6.0",
            "CFBundleName": NAME,
            "CFBundlePackageType": "APPL",
            "CFBundleShortVersionString": "1.0.0",
            "CFBundleVersion": "1",
            "ContentFactoryBuildRevision": revision,
            "LSMinimumSystemVersion": MINIMUM_MACOS,
            "NSHighResolutionCapable": True,
        }, output)


def deployment_version(output: str) -> str | None:
    modern = re.search(r"^\s*minos\s+(\d+(?:\.\d+){1,2})\s*$", output, re.MULTILINE)
    legacy = re.search(r"\bcmd LC_VERSION_MIN_MACOSX\n\s*cmdsize \d+\n\s*version (\d+(?:\.\d+){1,2})", output)
    version = modern or legacy
    return version[1] if version else None


def version_tuple(version: str) -> tuple[int, ...]:
    return tuple(map(int, (version + ".0.0").split(".")[:3]))


def native_files(bundle: Path, arch: str) -> list[Path]:
    machine = MACHINES[arch]
    files = []
    for path in sorted(bundle.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        with path.open("rb") as source:
            if source.read(4) not in MACH_O_SIGNATURES:
                continue
        architectures = subprocess.check_output(["/usr/bin/lipo", "-archs", path], text=True).split()
        if machine not in architectures:
            raise ValueError(f"Expected {machine} Mach-O: {path.relative_to(bundle)}")
        build = subprocess.check_output([
            "/usr/bin/xcrun", "vtool", "-arch", machine, "-show-build", path,
        ], text=True)
        version = deployment_version(build)
        if not version or version_tuple(version) > version_tuple(MINIMUM_MACOS):
            raise ValueError(f"Incompatible deployment target for {path.relative_to(bundle)}: {version}")
        files.append(path)

    compositor = bundle / PAYLOAD / "montage/node_modules/@remotion" / f"compositor-darwin-{arch}"
    required = {
        bundle / LAUNCHER, (bundle / PAYLOAD / PYTHON).resolve(), bundle / PAYLOAD / NODE,
        *(compositor / name for name in ("remotion", "ffmpeg", "ffprobe")),
    }
    if not required.issubset(files):
        missing = ", ".join(path.name for path in sorted(required.difference(files)))
        raise ValueError(f"Missing native executables for {arch}: {missing}")
    return files


def sign(bundle: Path, binaries: list[Path]) -> None:
    command = ["/usr/bin/codesign", "--force", "--sign", "-", "--timestamp=none"]
    subprocess.run([*command, *binaries], check=True, timeout=180)
    subprocess.run([*command, bundle], check=True, timeout=180)


def audit_archive(bundle: Path, archive: Path) -> None:
    files = {path.relative_to(bundle.parent).as_posix(): path for path in bundle.rglob("*")
             if path.is_file() or path.is_symlink()}
    checked = set()
    folded = set()
    with ZipFile(archive) as release:
        for member in release.infolist():
            name = member.filename.rstrip("/")
            key = name.casefold()
            if not safe_member_name(name) or key in folded:
                raise ValueError(f"Unsafe or duplicate ZIP member: {name}")
            folded.add(key)
            mode = member.external_attr >> 16
            if member.is_dir() and name not in files:
                if (bundle.parent / name).is_relative_to(bundle) and (bundle.parent / name).is_dir():
                    continue
            if name not in files or member.is_dir():
                raise ValueError(f"Unexpected ZIP member: {name}")
            original = files[name]
            if original.is_symlink():
                if (Path(os.readlink(original)).is_absolute() or not original.resolve(strict=True).is_relative_to(bundle)
                        or not stat.S_ISLNK(mode) or release.read(member) != os.fsencode(os.readlink(original))):
                    raise ValueError(f"Unsafe or missing symbolic link: {name}")
            else:
                if not stat.S_ISREG(mode) or (mode & 0o111) != (original.stat().st_mode & 0o111):
                    raise ValueError(f"ZIP changed the mode of {name}")
                with release.open(member) as source:
                    if file_digest(source, "sha256").hexdigest() != shared.digest(original):
                        raise ValueError(f"ZIP changed the contents of {name}")
            checked.add(name)
    if checked != files.keys():
        raise ValueError(f"Missing ZIP entries: {', '.join(sorted(files.keys() - checked)[:5])}")


def verify_bundle(bundle: Path, *, smoke: bool) -> None:
    subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", bundle], check=True, timeout=180)
    if smoke:
        payload = bundle / PAYLOAD
        env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(bundle.parent),
               "SSL_CERT_FILE": str(payload / TLS_CERTIFICATES)}
        subprocess.run([
            str(payload / PYTHON), "-I", "-B", "-c",
            "import certifi, ssl, publicsuffixlist, yaml; "
            "assert yaml.__with_libyaml__; "
            "assert ssl.create_default_context().cert_store_stats()['x509_ca'] > 0",
        ], env=env, cwd=payload, check=True, timeout=30)
        subprocess.run([
            str(bundle / LAUNCHER), "--smoke-test", "--profile-dir", str(bundle.parent / "Smoke Profile"),
        ], env=env, cwd=bundle.parent, check=True, timeout=180)
        subprocess.run([
            sys.executable, "-B", str(REPO / "tests/macos_update_smoke.py"), "--app", str(bundle),
        ], check=True, timeout=600)


def build(work: Path, arch: str, *, smoke: bool, cross_build: bool = False) -> Path:
    if cross_build and (arch != "arm64" or platform.machine() != MACHINES["x64"] or smoke):
        raise ValueError("Cross-building requires an Intel Mac and --arch arm64 without --smoke-test")
    runner_arch = "x64" if cross_build else arch
    if sys.platform != "darwin" or platform.machine() != MACHINES[runner_arch]:
        raise ValueError(f"Build the {arch} ZIP on a native {MACHINES[arch]} macOS host")
    work = work.resolve()
    downloads = work / "downloads"
    downloads.mkdir(parents=True, exist_ok=True)
    revision = shared.build_revision()
    output = work / f"Content-Factory-macOS-{arch}.zip"
    with TemporaryDirectory(prefix="macos-build-", dir=work) as directory:
        stage = Path(directory)
        bundle = stage / APP
        payload = bundle / PAYLOAD
        copy_sources(payload, revision)
        install_python(payload, downloads, arch)
        install_node(payload, downloads, stage, arch, runner_arch)
        compile_launcher(bundle, arch, revision)
        sign(bundle, native_files(bundle, arch))

        temporary = stage / output.name
        subprocess.run(["/usr/bin/ditto", "-c", "-k", "--norsrc", "--keepParent", bundle, temporary],
                       check=True, timeout=300)
        audit_archive(bundle, temporary)
        extracted = stage / "Extracted Release"
        subprocess.run(["/usr/bin/ditto", "-x", "-k", "--norsrc", temporary, extracted], check=True, timeout=300)
        verify_bundle(extracted / APP, smoke=smoke)
        temporary.replace(output)
    if cross_build:
        print("Verified the arm64 architecture and application signature. Launch smoke test requires an Apple Silicon host.")
    print(f"Bundle {output}")
    print(f"Bundle SHA-256 {shared.digest(output)}")
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, required=True, help="directory for verified downloads and the release ZIP")
    parser.add_argument("--arch", required=True, choices=MACHINES, help="native macOS architecture")
    parser.add_argument("--smoke-test", action="store_true", help="start the extracted app using a disposable profile")
    parser.add_argument("--cross-build", action="store_true", help="produce an arm64 ZIP on an Intel Mac")
    args = parser.parse_args()
    try:
        build(args.work_dir, args.arch, smoke=args.smoke_test, cross_build=args.cross_build)
    except (OSError, ValueError, BadZipFile, tarfile.TarError, subprocess.SubprocessError) as error:
        parser.exit(1, f"macOS package build failed: {error}\n")


if __name__ == "__main__":
    main()
