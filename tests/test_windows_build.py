"""Regression coverage for the Windows release allowlists, audit, and offline guide."""

from hashlib import sha256
from io import BytesIO
import shutil
from zipfile import ZipFile

import pytest

from desktop.windows import build
from desktop.windows.guide import render_guide


GUIDE = "# Первый ролик\n\n## Запуск\n\nРаспакуйте архив и откройте **Content Factory.exe**.\n"
REVISION = "a" * 40


def test_download_is_published_only_after_a_matching_hash(tmp_path, monkeypatch):
    contents = b"verified runtime fixture"
    url = "https://example.invalid/runtime.zip"
    monkeypatch.setattr(build, "DOWNLOADS", {"runtime.zip": (url, sha256(contents).hexdigest())})
    replies = iter([b"damaged runtime", contents])
    calls = []

    def download(address, *, timeout):
        calls.append(address)
        return BytesIO(next(replies))

    monkeypatch.setattr(build, "urlopen", download)
    cached = tmp_path / "runtime.zip"
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        build.prepare(tmp_path)
    assert not cached.exists()
    assert build.prepare(tmp_path) == {"runtime.zip": cached}
    assert cached.read_bytes() == contents

    cached.write_bytes(b"modified after transfer")
    with pytest.raises(ValueError, match="SHA-256 mismatch for cached"):
        build.prepare(tmp_path)
    assert calls == [url, url]


@pytest.mark.parametrize("name", [
    "../brief.md",
    "/absolute/file",
    r"scripts\desktop_runtime.py",
    "D:/foreign/file",
    "web/asset.css.",
    "projects/episode.md",
    "scripts/.env.local",
    "scripts/.git/config",
    "montage/node_modules/locally-installed/index.js",
])
def test_payload_names_reject_unsafe_and_local_paths(name):
    with pytest.raises(ValueError):
        build.check_name(name)


def test_payload_names_allow_pinned_npm_cache_source_and_reject_case_duplicates():
    member = "runtime/node/node_modules/npm/node_modules/make-fetch-happen/lib/cache/index.js"
    with ZipFile(BytesIO(), "w") as archive:
        archive.writestr(member, b"npm source fixture")
        build.audit_names(archive, {member})
        archive.writestr(member.replace("index.js", "Index.js"), b"duplicate")
        with pytest.raises(ValueError, match="duplicate"):
            build.audit_names(archive, {member, member.replace("index.js", "Index.js")})


def test_text_audit_reports_category_and_file_without_echoing_credential():
    mock_token = b"sk-or-v1-" + b"x" * 40
    with pytest.raises(ValueError, match="Potential API token in knowledge/example.md") as failure:
        build.check_text("knowledge/example.md", mock_token)
    assert mock_token.decode() not in str(failure.value)


@pytest.mark.parametrize("change", ["modify", "add"])
def test_voice_demos_are_pinned_even_on_crlf_worktrees(tmp_path, monkeypatch, change):
    public_samples = build.REPO / build.VOICE_SAMPLES
    samples = tmp_path / build.VOICE_SAMPLES
    shutil.copytree(public_samples, samples)
    monkeypatch.setattr(build, "REPO", tmp_path)
    phrase = samples / "phrase.txt"
    phrase.write_bytes(phrase.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    assert build.read_source(f"{build.VOICE_SAMPLES}/phrase.txt", phrase).endswith(b"\n")
    assert b"\r\n" not in build.read_source(f"{build.VOICE_SAMPLES}/phrase.txt", phrase)
    assert len(build.voice_samples()) == 31

    if change == "modify":
        next(samples.glob("*.mp3")).write_bytes(b"changed public demo")
    else:
        (samples / "local-recording.mp3").write_bytes(b"unexpected local demo")
    with pytest.raises(ValueError, match="voice demo"):
        build.voice_samples()


def test_release_requires_guide_but_explicit_test_package_can_use_an_offline_stub(tmp_path, monkeypatch):
    monkeypatch.setattr(build, "REPO", tmp_path)
    with pytest.raises(ValueError, match="ONBOARDING.md"):
        build.guide_contents(test=False)
    assert b"<h1>Test package</h1>" in build.guide_contents(test=True)
    (tmp_path / "ONBOARDING.md").write_text(GUIDE, encoding="utf-8")
    assert build.guide_contents(test=False) == render_guide(GUIDE).encode("utf-8")


@pytest.mark.parametrize(("failure", "diagnostic"), [
    (None, ""),
    ("binding", "launcher is not bound"),
    ("source", "Payload differs from repository source"),
    ("extra", "differs from its allowlist"),
    ("launcher_revision", "launcher does not identify the expected commit"),
    ("payload_revision", "payload does not identify the expected commit"),
])
def test_audit_checks_archive_members_contents_and_binding(tmp_path, monkeypatch, failure, diagnostic):
    monkeypatch.setattr(build, "REPO", tmp_path)
    license_path = tmp_path / "LICENSE"
    license_path.write_bytes(b"original license fixture")
    entry = tmp_path / "desktop_runtime.py"
    entry.write_bytes(b"# approved launcher source fixture")
    (tmp_path / "ONBOARDING.md").write_text(GUIDE, encoding="utf-8")
    source_name = "scripts/desktop_runtime.py"

    # Minimal PE header for the byte-level audit, never an executable used by a test process.
    with ZipFile(BytesIO(), "w") as vendor:
        vendor.writestr("python.exe", b"pinned runtime")
        vendor.writestr("NOTICE.txt", b"notice for pinned runtime")
        vendors = {"runtime/python/python.exe": build.Asset(vendor, "python.exe")}
        documents = {"licenses/Python.txt": build.Asset(vendor, "NOTICE.txt")}
        sources = {source_name: entry}
        payload = tmp_path / "payload.zip"
        build.build_payload(payload, sources, vendors, "b" * 40 if failure == "payload_revision" else REVISION)
        if failure == "source":
            entry.write_bytes(b"# source changed after packaging")
        if failure == "extra":
            with ZipFile(payload, "a") as archive:
                archive.writestr("knowledge/local-file.md", b"unapproved local file")
        payload_hash = sha256(payload.read_bytes()).hexdigest() if failure != "binding" else "0" * 64
        revision = "b" * 40 if failure == "launcher_revision" else REVISION
        executable = (b"MZ" + bytes(58) + (64).to_bytes(4, "little") + b"PE\0\0\x64\x86" +
                      payload_hash.encode("utf-16-le") + revision.encode("utf-16-le"))
        bundle = tmp_path / "release.zip"
        with ZipFile(bundle, "w") as archive:
            archive.writestr(f"{build.FOLDER}/{build.EXE}", executable)
            archive.writestr(f"{build.FOLDER}/payload.zip", payload.read_bytes())
            archive.writestr(f"{build.FOLDER}/LICENSE", license_path.read_bytes())
            archive.writestr(f"{build.FOLDER}/START.html", build.guide_contents(test=False))
            archive.writestr(f"{build.FOLDER}/licenses/Python.txt", b"notice for pinned runtime")

        if diagnostic:
            with pytest.raises(ValueError, match=diagnostic):
                build.audit(bundle, sources, vendors, documents, False, REVISION)
        else:
            build.audit(bundle, sources, vendors, documents, False, REVISION)


def test_guide_preserves_structure_and_escapes_html_and_unsafe_links():
    markdown = (
        "# Ролик & монтаж\n\n"
        "## Запуск\n\n"
        "1. Откройте **студию**.\n"
        "2. Введите \x60<команда>\x60.\n\n"
        "## Ресурсы\n\n"
        "- [Источник](https://example.com/guide?lang=ru&format=html)\n"
        "- [Локальный источник](file:///private/file.html) и [повреждённая ссылка](https://[)\n\n"
        "<example data-attribute=\"value\">черновик</example>\n"
    )
    html = render_guide(markdown)
    assert '<html lang="ru">' in html
    assert '<a href="#section-1">Запуск</a>' in html
    assert '<a href="#section-2">Ресурсы</a>' in html
    assert '<h2 id="section-1">Запуск</h2>' in html
    assert "<li>Откройте <strong>студию</strong>.</li>" in html
    assert "<code>&lt;команда&gt;</code>" in html
    assert '<a href="https://example.com/guide?lang=ru&amp;format=html">Источник</a>' in html
    assert '[Локальный источник](file:///private/file.html)' in html
    assert "[повреждённая ссылка](https://[)" in html
    assert '&lt;example data-attribute=&quot;value&quot;&gt;' in html
    assert '<example' not in html
    assert '<script' not in html
    assert 'href="file:' not in html
