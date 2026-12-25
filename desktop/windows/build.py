"""Build or audit the Content Factory Windows x64 ZIP."""

from __future__ import annotations

import argparse
from contextlib import ExitStack
from dataclasses import dataclass
from hashlib import file_digest, sha256
from io import BytesIO
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo


REPO = Path(__file__).resolve().parents[2]
DESKTOP = REPO / "desktop/windows"
FOLDER = "Content Factory"
EXE = f"{FOLDER}.exe"
BUNDLE = "Content-Factory-Windows-x64"
PYTHON = "python-3.12.10-embed-amd64.zip"
NODE = "node-v24.14.0-win-x64"
SDK = "microsoft.web.webview2.1.0.4402.50.nupkg"
YAML = "pyyaml-6.0.3-cp312-cp312-win_amd64.whl"
PSL = "publicsuffixlist-1.1.2.20261218-py3-none-any.whl"
BUILD_MARKER = "desktop-build-sha.txt"

# Python's publisher Sigstore bundle supplies the message digest, Node publishes
# SHASUMS256.txt, and PyPI provides the two hashes in its release metadata.
DOWNLOADS = {
    PYTHON: (
        f"https://www.python.org/ftp/python/3.12.10/{PYTHON}",
        "4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3",
    ),
    f"{NODE}.zip": (
        f"https://nodejs.org/dist/v24.14.0/{NODE}.zip",
        "313fa40c0d7b18575821de8cb17483031fe07d95de5994f6f435f3b345f85c66",
    ),
    SDK: (
        f"https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/1.0.4402.50/{SDK}",
        "ce932a5fc2e49a050839434eec3d31f8ff0b7cb8e2ffcc79cb541b256f4b1f2b",
    ),
    YAML: (
        f"https://files.pythonhosted.org/packages/86/bf/899e81e4cce32febab4fb42bb97dcdf66bc135272882d1987881a4b519e9/{YAML}",
        "5fcd34e47f6e0b794d17de1b4ff496c00986e1c83f7ab2fb8fcfe9616ff7477b",
    ),
    PSL: (
        f"https://files.pythonhosted.org/packages/c3/27/fb37b139cd8f330190145dbf24464ba742bad9cd28437ae715df81da72cb/{PSL}",
        "28dc8b8d181b326841ed56a287915834c4ba091e36771361218d382d40fb8f45",
    ),
}

APP_SCRIPTS = """
    analyze_references desktop_runtime factory generate_batch production_control
    render review serve text_stage timeline_worker voice_samples wangp_worker
""".split()
WEB_FILES = """
    app.css app.js cover-short.svg cover-wide.svg favicon.svg icons.js index.html
    production.css production.js projects.css references.css references.js
    theme.js timeline.css timeline.js updates.css updates.js workflow.js vendor/astryx/LICENSE
    vendor/astryx/fonts.css vendor/astryx/theme.css vendor/lucide/LICENSE
""".split()
MONTAGE_FILES = """
    AudioBed.tsx Captions.tsx Episode16x9.tsx Episode9x16.tsx Root.tsx StillsTrack.tsx
    captionLines.ts ducking.ts envelope.ts episodeMetadata.ts index.ts metadata.ts shortsBox.ts stills.ts
""".split()
SKILLS = """
    factory factory-audio factory-characters factory-factcheck factory-feedback
    factory-pitch factory-research factory-script factory-story factory-story-loops
    factory-storyboard
""".split()
SDK_FILES = {
    "Microsoft.Web.WebView2.Core.dll": "lib/net462/Microsoft.Web.WebView2.Core.dll",
    "Microsoft.Web.WebView2.WinForms.dll": "lib/net462/Microsoft.Web.WebView2.WinForms.dll",
    "WebView2Loader.dll": "runtimes/win-x64/native/WebView2Loader.dll",
    "licenses/WebView2-LICENSE.txt": "LICENSE.txt",
    "licenses/WebView2-NOTICE.txt": "NOTICE.txt",
}
NODE_FILES = {"node.exe", "npm", "npm.cmd", "npm.ps1", "npx", "npx.cmd", "npx.ps1", "LICENSE"}
PYTHON_PATH = "runtime/python/python312._pth"
PYTHON_PATH_CONTENT = b"python312.zip\n.\nLib/site-packages\n../../scripts\n"
VOICE_SAMPLES = "knowledge/audio/voices/samples/gemini_2_5_pro_tts/ru/768e7ec3"
VOICE_SAMPLE_SHA256 = "fe823ad0368b9854c7f85735140e65dd3f4e040a7f4e60146541424b038e32f0"
CHECKS = (
    ("home directory", rb"(?i)(?:[a-z]:[/\\]{1,2}users[/\\]{1,2}|/(?:home|users)/)[a-z0-9_.-]+"),
    ("private key", rb"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    ("API token", rb"(?:sk-(?:or-v1|proj|ant-api[0-9]+)-[a-zA-Z0-9_-]{32,}|"
                  rb"gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}|AKIA[A-Z0-9]{16}|AIza[0-9A-Za-z_-]{35})"),
    ("credential assignment", rb"""(?im)^\s*(?:[A-Z0-9_]+_)?(?:API_KEY|ACCESS_TOKEN|API_TOKEN|SECRET_KEY|PASSWORD)"""
                              rb"""\s*=\s*["']?(?=[A-Za-z0-9._-]*[0-9])[A-Za-z0-9._-]{24,}["']?\s*$"""),
)
SENSITIVE_NAMES = {
    ".env", ".git", ".gitignore", ".venv", ".cache", ".npm", ".npm-cache", ".npmrc", "venv", "cache", "caches",
    "projects", "__pycache__", ".pytest_cache", "node_modules", "openrouter-models.json",
    "project.json", "manifest.json",
}


@dataclass(frozen=True)
class Asset:
    archive: ZipFile
    member: str

    def read(self) -> bytes:
        return self.archive.read(self.member)


def digest(path: Path) -> str:
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def prepare(cache: Path) -> dict[str, Path]:
    cache.mkdir(parents=True, exist_ok=True)
    paths = {}
    for name, (url, checksum) in DOWNLOADS.items():
        path = cache / name
        if not path.exists():
            with TemporaryDirectory(prefix="download-", dir=cache) as stage:
                temporary = Path(stage) / name
                with urlopen(url, timeout=45) as response, temporary.open("wb") as destination:
                    shutil.copyfileobj(response, destination)
                if digest(temporary) != checksum:
                    raise ValueError(f"SHA-256 mismatch for {name}")
                temporary.replace(path)
        if digest(path) != checksum:
            raise ValueError(f"SHA-256 mismatch for cached {name}")
        paths[name] = path
        print(f"Verified {name}")
    return paths


def check_name(name: str) -> None:
    parts = name.split("/")
    if not name or "\\" in name or ":" in name or any(
        part in {"", ".", ".."} or part.endswith((" ", ".")) for part in parts
    ):
        raise ValueError("Unsafe archive member name")
    if name.startswith("runtime/node/node_modules/npm/"):
        # npm ships its own code under these names in the verified Node archive.
        return
    if any(part.casefold() in SENSITIVE_NAMES or part.casefold().startswith(".env.") for part in parts):
        raise ValueError(f"Private or generated archive member: {name}")


def check_text(name: str, contents: bytes) -> None:
    for category, pattern in CHECKS:
        if re.search(pattern, contents):
            raise ValueError(f"Potential {category} in {name}")


def read_source(name: str, path: Path) -> bytes:
    contents = path.read_bytes()
    if name == f"{VOICE_SAMPLES}/phrase.txt":
        return contents.replace(b"\r\n", b"\n")
    return contents


def voice_samples() -> list[str]:
    directory = REPO / VOICE_SAMPLES
    files = sorted(directory.iterdir(), key=lambda path: path.name)
    if len(files) != 31 or any(not path.is_file() or path.is_symlink() or path.name != "phrase.txt" and
                               path.suffix != ".mp3" for path in files):
        raise ValueError("Unexpected entries in the built-in voice demo directory")
    manifest = sha256()
    for path in files:
        contents = read_source(f"{VOICE_SAMPLES}/{path.name}", path)
        manifest.update(path.name.encode("utf-8") + b"\0" + sha256(contents).digest())
    if manifest.hexdigest() != VOICE_SAMPLE_SHA256:
        raise ValueError("Built-in voice demos differ from the pinned set")
    return [f"{VOICE_SAMPLES}/{path.name}" for path in files]


def repository_files() -> dict[str, Path]:
    names = {"LICENSE"}
    names.update(f"scripts/{name}.py" for name in APP_SCRIPTS)
    names.update(f"web/{name}" for name in WEB_FILES)
    names.update(f".claude/skills/{skill}/SKILL.md" for skill in SKILLS)
    names.update(f"montage/{name}" for name in ("package.json", "package-lock.json", "remotion.config.ts", "tsconfig.json"))
    for package in ("scripts/factory", "scripts/factory/providers", "scripts/factory/text"):
        names.update(path.relative_to(REPO).as_posix() for path in (REPO / package).glob("*.py")
                     if not path.name.startswith("test_"))
    names.update(f"montage/src/{name}" for name in MONTAGE_FILES)
    for family, subset in (("figtree", "latin"), ("onest", "cyrillic")):
        font_dir = "web/vendor/astryx/fonts"
        names.add(f"{font_dir}/{family}.LICENSE.txt")
        names.update(f"{font_dir}/{family}-{variant}-{weight}-normal.woff2"
                     for variant in (subset, f"{subset}-ext") for weight in (400, 500, 600, 700))

    # Start with the checked-in knowledge cards to exclude local additions.
    tracked = subprocess.check_output(["git", "ls-files", "-z", "--", "knowledge"], cwd=REPO)
    names.update(name for name in tracked.decode("utf-8").split("\0") if name.endswith(".md"))
    model_profiles = "knowledge/wangp-models.json"
    if (REPO / model_profiles).is_file():
        names.add(model_profiles)
    names.update(voice_samples())
    files = {}
    for name in sorted(names):
        check_name(name)
        path = REPO / name
        if not path.is_file() or not path.resolve().is_relative_to(REPO) or any(
            part.is_symlink() or part.is_junction() for part in (path, *path.parents) if part.is_relative_to(REPO)
        ):
            raise ValueError(f"Expected a regular source file inside the repository: {name}")
        files[name] = path
    return files


def vendor_assets(archives: dict[str, ZipFile]) -> tuple[dict[str, Asset], dict[str, Asset]]:
    python = archives[PYTHON]
    node = archives[f"{NODE}.zip"]
    sdk = archives[SDK]
    vendors = {
        f"runtime/python/{name}": Asset(python, name)
        for name in python.namelist()
        if "/" not in name and name.endswith((".exe", ".dll", ".pyd", ".zip", ".cat", "LICENSE.txt"))
    }
    for source in node.namelist():
        if not source.startswith(f"{NODE}/") or source.endswith("/"):
            continue
        name = source.removeprefix(f"{NODE}/")
        if name in NODE_FILES or name.startswith("node_modules/npm/"):
            vendors[f"runtime/node/{name}"] = Asset(node, source)
    documents = {name: Asset(sdk, member) for name, member in SDK_FILES.items()}
    documents["licenses/Python.txt"] = Asset(python, "LICENSE.txt")
    documents["licenses/Node.txt"] = Asset(node, f"{NODE}/LICENSE")
    for wheel, prefixes, license_name in (
        (YAML, ("yaml/", "_yaml/"), "PyYAML"),
        (PSL, ("publicsuffixlist/",), "publicsuffixlist"),
    ):
        archive = archives[wheel]
        license_member, = (name for name in archive.namelist() if ".dist-info/licenses/LICENSE" in name)
        documents[f"licenses/{license_name}.txt"] = Asset(archive, license_member)
        for name in archive.namelist():
            if name.startswith(prefixes) and not name.endswith(("/", "/test.py", "/test_psl.txt")):
                vendors[f"runtime/python/Lib/site-packages/{name}"] = Asset(archive, name)
    return vendors, documents


def write_member(archive: ZipFile, name: str, contents: bytes, *, compression: int = ZIP_DEFLATED) -> None:
    member = ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
    member.external_attr = (stat.S_IFREG | 0o644) << 16
    archive.writestr(member, contents, compress_type=compression, compresslevel=6)


def build_revision() -> str:
    revision = subprocess.check_output(["git", "rev-parse", "--verify", "HEAD"], cwd=REPO, text=True).strip()
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("A full Git commit SHA is required to identify the Windows build")
    return revision


def build_payload(path: Path, sources: dict[str, Path], vendors: dict[str, Asset], revision: str) -> None:
    with ZipFile(path, "w") as archive:
        for name, source in sources.items():
            contents = read_source(name, source)
            if source.suffix not in {".woff2", ".mp3"}:
                check_text(name, contents)
            write_member(archive, name, contents)
        for name, asset in sorted(vendors.items()):
            check_name(name)
            write_member(archive, name, asset.read())
        write_member(archive, PYTHON_PATH, PYTHON_PATH_CONTENT)
        write_member(archive, BUILD_MARKER, (revision + "\n").encode("ascii"))


def compile_launcher(stage: Path, documents: dict[str, Asset], payload_hash: str, revision: str) -> Path:
    framework = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319"
    compiler = framework / "csc.exe"
    if not compiler.is_file():
        raise ValueError("The x64 .NET Framework C# compiler is required")
    source_files = sorted(DESKTOP.glob("*.cs"))
    if DESKTOP / "Launcher.cs" not in source_files:
        raise ValueError("Launcher.cs is required")
    identity = stage / "PayloadIdentity.cs"
    identity.write_text(
        f'internal static class PayloadIdentity {{ internal const string Sha256 = "{payload_hash}"; '
        f'internal const string BuildSha = "{revision}"; }}\n',
        encoding="utf-8",
    )
    exe = stage / EXE
    command = [str(compiler), "/nologo", "/target:winexe", "/platform:x64", "/langversion:5",
               "/codepage:65001", "/optimize+", "/debug-", f"/out:{exe}"]
    references = ("System", "System.Core", "System.Drawing", "System.Windows.Forms",
                  "System.IO.Compression", "System.IO.Compression.FileSystem", "System.Net.Http", "System.Web.Extensions")
    command.extend(f"/reference:{framework / (name + '.dll')}" for name in references)
    for name in SDK_FILES:
        if name.endswith(".dll"):
            path = stage / name
            path.write_bytes(documents[name].read())
            if name != "WebView2Loader.dll":
                command.append(f"/reference:{path}")
    icon = DESKTOP / "content-factory.ico"
    if icon.is_file():
        command.append(f"/win32icon:{icon}")
    command.extend(str(source) for source in [*source_files, identity])
    subprocess.run(command, cwd=stage, check=True)
    return exe


def audit_names(archive: ZipFile, expected: set[str]) -> None:
    names = set()
    folded = set()
    for member in archive.infolist():
        check_name(member.filename.removeprefix(f"{FOLDER}/"))
        key = member.filename.casefold()
        if key in folded or member.is_dir() or stat.S_ISLNK(member.external_attr >> 16):
            raise ValueError("Unexpected duplicate, directory, or symbolic link in archive")
        names.add(member.filename)
        folded.add(key)
    if names != expected:
        raise ValueError(f"Archive differs from its allowlist ({len(expected - names)} missing, {len(names - expected)} unexpected)")


def audit(bundle: Path, sources: dict[str, Path], vendors: dict[str, Asset], documents: dict[str, Asset],
          test: bool, revision: str) -> None:
    expected = {f"{FOLDER}/{leaf}" for leaf in (EXE, "payload.zip", "START.html", "LICENSE", *documents)}
    with ZipFile(bundle) as archive:
        audit_names(archive, expected)
        payload = archive.read(f"{FOLDER}/payload.zip")
        payload_hash = sha256(payload).hexdigest()
        exe = archive.read(f"{FOLDER}/{EXE}")
        offset = int.from_bytes(exe[0x3c:0x40], "little")
        if not exe.startswith(b"MZ") or exe[offset:offset + 6] != b"PE\0\0\x64\x86":
            raise ValueError("The launcher must be a Windows x64 executable")
        if payload_hash.encode("utf-16-le") not in exe:
            raise ValueError("The launcher is not bound to this payload ZIP")
        if revision.encode("utf-16-le") not in exe:
            raise ValueError("The launcher does not identify the expected commit")
        start = archive.read(f"{FOLDER}/START.html")
        check_text("START.html", start)
        if start != guide_contents(test):
            raise ValueError("START.html differs from the onboarding guide")
        if archive.read(f"{FOLDER}/LICENSE") != (REPO / "LICENSE").read_bytes():
            raise ValueError("The bundle must carry the original project license")
        for name, asset in documents.items():
            if archive.read(f"{FOLDER}/{name}") != asset.read():
                raise ValueError(f"SDK file or license differs from verified source: {name}")

    payload_names = {*sources, *vendors, PYTHON_PATH, BUILD_MARKER}
    with ZipFile(BytesIO(payload)) as archive:
        audit_names(archive, payload_names)
        for name, source in sources.items():
            contents = archive.read(name)
            if source.suffix not in {".woff2", ".mp3"}:
                check_text(name, contents)
            if contents != read_source(name, source):
                raise ValueError(f"Payload differs from repository source: {name}")
        for name, asset in vendors.items():
            if archive.read(name) != asset.read():
                raise ValueError(f"Runtime differs from verified archive: {name}")
        if archive.read(PYTHON_PATH) != PYTHON_PATH_CONTENT:
            raise ValueError("Unexpected embedded Python module search path")
        if archive.read(BUILD_MARKER) != (revision + "\n").encode("ascii"):
            raise ValueError("The payload does not identify the expected commit")
    print(f"Audited {len(payload_names)} payload files and {len(expected)} release files")
    print(f"Payload SHA-256 {payload_hash}")
    print(f"Bundle SHA-256 {digest(bundle)}")


def guide_contents(test: bool) -> bytes:
    if __package__:
        from .guide import render_guide
    else:
        from guide import render_guide

    guide = REPO / "ONBOARDING.md"
    if guide.is_file():
        return render_guide(guide.read_text(encoding="utf-8")).encode("utf-8")
    if test:
        return b"<!doctype html><meta charset=utf-8><title>Content Factory test package</title><h1>Test package</h1>"
    raise ValueError("ONBOARDING.md is required to generate the release's START.html")


def build(work: Path, sources: dict[str, Path], vendors: dict[str, Asset], documents: dict[str, Asset],
          test: bool, revision: str) -> None:
    help_text = guide_contents(test)
    check_text("START.html", help_text)
    if os.name != "nt":
        raise ValueError("Build the x64 Windows launcher on a Windows host")
    output = work / (f"{BUNDLE}-test.zip" if test else f"{BUNDLE}.zip")
    with TemporaryDirectory(prefix="windows-build-", dir=work) as directory:
        stage = Path(directory)
        payload = stage / "payload.zip"
        build_payload(payload, sources, vendors, revision)
        exe = compile_launcher(stage, documents, digest(payload), revision)
        temporary = stage / output.name
        with ZipFile(temporary, "w") as archive:
            write_member(archive, f"{FOLDER}/{EXE}", exe.read_bytes())
            write_member(archive, f"{FOLDER}/payload.zip", payload.read_bytes(), compression=ZIP_STORED)
            write_member(archive, f"{FOLDER}/LICENSE", (REPO / "LICENSE").read_bytes())
            write_member(archive, f"{FOLDER}/START.html", help_text)
            for name, asset in sorted(documents.items()):
                write_member(archive, f"{FOLDER}/{name}", asset.read())
        audit(temporary, sources, vendors, documents, test, revision)
        temporary.replace(output)
    print(f"Bundle {output}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, required=True, help="Directory for verified downloads and output archives")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--prepare", action="store_true", help="Fetch and verify the pinned binary distributions")
    mode.add_argument("--test-package", action="store_true", help="Build a separately named test ZIP with optional help")
    mode.add_argument("--audit", type=Path, help="Verify a previously built ZIP against the allowlists and sources")
    arguments = parser.parse_args()
    work = arguments.work_dir.resolve()
    files = prepare(work / "cache")
    if arguments.prepare:
        return
    revision = build_revision()
    sources = repository_files()
    with ExitStack() as stack:
        archives = {name: stack.enter_context(ZipFile(path)) for name, path in files.items()}
        vendors, documents = vendor_assets(archives)
        if arguments.audit:
            audit(arguments.audit, sources, vendors, documents, arguments.audit.name == f"{BUNDLE}-test.zip", revision)
        else:
            build(work, sources, vendors, documents, arguments.test_package, revision)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, BadZipFile, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
