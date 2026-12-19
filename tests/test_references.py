import json
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from factory import references


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "project.json").write_text(json.dumps({"schema_version": 2, "episodes": 2}), encoding="utf-8")
    return root


def _ffmpeg(path, *args):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", *args, str(path)],
                   check=True, capture_output=True, timeout=30)
    return path


def _save(root, record, *, episode=None):
    return references.save_analysis(root, record["id"], record["revision"], instructions="Силуэты в тумане",
                                    prompt="Посмотри на свет", episode=episode,
                                    engine="codex", model="test-model", effort="high")


def test_draft_order_removal_and_analysis(project, tmp_path, make_jpeg):
    image = make_jpeg(tmp_path / "still.jpg").read_bytes()
    assert references.list_references(project) == []
    assert not (project / ".references").exists()
    record = references.add_file(project, "Начало.jpg", image)
    ref_id = record["id"]
    assert record["revision"] == 1
    assert record["prompt"] == record["instructions"] == ""
    assert record["episode"] is record["engine"] is record["model"] is record["effort"] is None
    assert record["enabled"] is False
    assert references.active_guidance(project, None) == []
    with pytest.raises(references.ReferenceError, match="последний файл"):
        references.remove_file(project, ref_id, 1, 0)
    with pytest.raises(references.ReferenceError, match="прежде чем включать"):
        references.update_reference(project, ref_id, 1, enabled=True)
    with pytest.raises(references.ReferenceError, match="серии нет"):
        references.update_reference(project, ref_id, 1, episode="ep03")

    record = references.add_file(project, "Конец.jpg", image, ref_id, 1)
    assert [media["name"] for media in record["files"]] == ["Начало.jpg", "Конец.jpg"]
    assert record["revision"] == 2
    old, remaining = references.image_paths(project, record)
    assert old != remaining
    record = references.remove_file(project, ref_id, 2, 0)
    assert not old.exists()
    assert references.image_paths(project, record) == [remaining]
    saved = _save(project, record, episode="ep02")
    assert saved["revision"] == 4
    assert saved["enabled"] is True
    assert saved["engine"] == "codex" and saved["model"] == "test-model" and saved["effort"] == "high"
    assert references.active_guidance(project, "ep02") == [saved]
    assert references.active_guidance(project, "ep01") == references.active_guidance(project, None) == []
    with pytest.raises(references.ReferenceConflict):
        _save(project, record)
    with pytest.raises(references.ReferenceError, match="только в черновике"):
        references.add_file(project, "Лишний кадр.jpg", image, ref_id, saved["revision"])

    updated = references.update_reference(project, ref_id, saved["revision"], episode=None)
    assert references.active_guidance(project, None) == [updated]
    assert references.active_guidance(project, "ep01") == [updated]
    updated = references.update_reference(project, ref_id, updated["revision"], enabled=False)
    assert references.active_guidance(project, None) == []
    assert updated["instructions"] == saved["instructions"]
    other = remaining.parent / "запись.txt"
    other.write_text("keep", encoding="utf-8")
    references.delete_reference(project, ref_id, updated["revision"])
    assert not remaining.exists()
    assert other.read_text(encoding="utf-8") == "keep"
    assert references.list_references(project) == []


def test_rotation_exif_and_normalized_image_size(project, tmp_path):
    raw = _ffmpeg(tmp_path / "large.jpg", "-f", "lavfi", "-i", "color=c=red:s=1800x900:d=1",
                  "-frames:v", "1").read_bytes()
    tiff = b"II\x2a\x00" + struct.pack("<IHHHIHHI", 8, 1, 0x0112, 3, 1, 6, 0, 0)
    exif = b"Exif\0\0" + tiff
    data = raw[:2] + b"\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif + raw[2:]
    record = references.add_file(project, "Большой портрет.jpg", data)
    media = record["files"][0]
    assert (media["kind"], media["width"], media["height"], media["duration_sec"]) == ("image", 640, 1280, None)
    assert media["frames"][0]["at_sec"] is None
    path, = references.image_paths(project, record)
    contents = path.read_bytes()
    assert contents.startswith(b"\xff\xd8") and contents.endswith(b"\xff\xd9")
    assert b"Exif\0\0" not in contents
    assert set((project / ".references").rglob("*.jpg")) == {path}
    assert references.reference_media_path(project, media["frames"][0]["path"]) == path


def test_video_samples_first_and_last_with_actual_timestamps(project, tmp_path):
    path = _ffmpeg(tmp_path / "clip.mp4", "-f", "lavfi", "-i", "testsrc2=s=1120x280:r=8:d=2",
                   "-f", "lavfi", "-i", "sine=440:d=2", "-c:v", "libx264", "-c:a", "aac", "-shortest")
    record = references.add_file(project, "clip.mp4", path.read_bytes())
    media = record["files"][0]
    assert (media["kind"], media["width"], media["height"], media["duration_sec"]) == ("video", 896, 224, 2.0)
    assert [frame["at_sec"] for frame in media["frames"]] == [0, .375, .75, 1.125, 1.5, 1.875]
    images = references.image_paths(project, record)
    assert all(path.suffix == ".jpg" for path in images)
    assert images[0].read_bytes() != images[-1].read_bytes()


def test_photo_and_portrait_video_upload_to_same_draft(project, tmp_path):
    video = _ffmpeg(tmp_path / "Камера у окна.mp4", "-f", "lavfi", "-i", "testsrc2=s=180x320:r=4:d=1",
                    "-c:v", "libx264")
    photo = _ffmpeg(tmp_path / "Палитра вокзала.jpg", "-i", str(video), "-frames:v", "1", "-threads", "1")

    draft = references.add_file(project, photo.name, photo.read_bytes())
    draft = references.add_file(project, video.name, video.read_bytes(), draft["id"], draft["revision"])

    still, clip = draft["files"]
    assert (still["name"], still["kind"], still["width"], still["height"]) == (photo.name, "image", 180, 320)
    assert (clip["name"], clip["kind"], clip["width"], clip["height"]) == (video.name, "video", 180, 320)
    assert [frame["at_sec"] for frame in still["frames"]] == [None]
    assert [frame["at_sec"] for frame in clip["frames"]] == [0, .25, .5, .75]
    assert len(references.image_paths(project, draft)) == 5


def test_short_webm_uses_unique_frames(project, tmp_path):
    path = _ffmpeg(tmp_path / "tiny.webm", "-f", "lavfi", "-i", "testsrc2=s=48x32:r=20:d=0.15",
                   "-c:v", "libvpx-vp9")
    media = references.add_file(project, "tiny.webm", path.read_bytes())["files"][0]
    assert media["duration_sec"] == pytest.approx(.15)
    assert [frame["at_sec"] for frame in media["frames"]] == [0, .05, .1]


def test_mov_duration_boundary_and_display_rotation(project, tmp_path):
    path = _ffmpeg(tmp_path / "source.mov", "-f", "lavfi", "-i", "color=c=red:s=48x32:r=1:d=120",
                   "-c:v", "libx264")
    rotated = tmp_path / "turned.mov"
    try:
        _ffmpeg(rotated, "-display_rotation:v:0", "90", "-i", str(path), "-c", "copy")
    except subprocess.CalledProcessError as exc:
        if b"Unrecognized option 'display_rotation" not in exc.stderr:
            raise
        _ffmpeg(rotated, "-i", str(path), "-c", "copy", "-metadata:s:v:0", "rotate=90")
    result = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream_side_data=rotation",
                             "-of", "json", str(rotated)], check=True, capture_output=True, timeout=10)
    assert abs(json.loads(result.stdout)["streams"][0]["side_data_list"][0]["rotation"]) == 90
    media = references.add_file(project, "turned.mov", rotated.read_bytes())["files"][0]
    assert (media["width"], media["height"]) == (32, 48)
    assert media["duration_sec"] == 120
    assert [frame["at_sec"] for frame in media["frames"]] == [0, 24, 48, 71, 95, 119]


@pytest.mark.parametrize("data", [b"#EXTM3U\nhttps://example.invalid/private.ts\n",
                                  b"https://example.invalid/file.mp4", b"\x89PNG\r\n\x1a\ninvalid"])
def test_rejects_non_media_and_invalid_media(project, data):
    with pytest.raises(references.ReferenceError):
        references.add_file(project, "renamed.mp4", data)
    assert references.list_references(project) == []


@pytest.mark.parametrize("brand", [b"avif", b"heic"])
def test_iso_image_brands_are_not_decoded_as_video(project, brand):
    data = b"\0\0\0\x18ftyp" + brand + b"\0\0\0\0mif1" + brand
    with pytest.raises(references.ReferenceError, match="Поддерживаются JPG"):
        references.add_file(project, "renamed.mp4", data)


def test_audio_byte_limit_and_names(project, tmp_path, make_tone, make_jpeg, monkeypatch):
    audio = make_tone(tmp_path / "audio.m4a", .1).read_bytes()
    with pytest.raises(references.ReferenceError, match="нет изображения или видеодорожки"):
        references.add_file(project, "подмена.mp4", audio)
    jpg = make_jpeg(tmp_path / "still.jpg").read_bytes()
    with pytest.raises(references.ReferenceError, match="имя файла"):
        references.add_file(project, "../still.jpg", jpg)
    monkeypatch.setattr(references, "MAX_FILE_BYTES", len(jpg) - 1)
    with pytest.raises(references.ReferenceError, match="Размер каждого файла"):
        references.add_file(project, "still.jpg", jpg)


def test_disallowed_paths_never_read_or_removed(project, tmp_path, make_jpeg):
    source = make_jpeg(tmp_path / "original.jpg")
    data = source.read_bytes()
    record = _save(project, references.add_file(project, "still.jpg", data))
    media = record["files"][0]
    original, = references.image_paths(project, record)
    arbitrary = original.parent / ("f" * 32 + "-01.jpg")
    arbitrary.write_bytes(data)
    with pytest.raises(references.ReferenceError):
        references.reference_media_path(project, arbitrary.relative_to(project).as_posix())
    with pytest.raises(references.ReferenceError):
        references.reference_media_path(project, ".references/index.json")
    with pytest.raises(references.ReferenceError):
        references.get_reference(project, "../project.json")
    original.unlink()
    original.hardlink_to(source)
    with pytest.raises(references.ReferenceError):
        references.image_paths(project, record)
    with pytest.raises(references.ReferenceError):
        references.reference_media_path(project, media["frames"][0]["path"])
    with pytest.raises(references.ReferenceError, match="недоступен кадр"):
        references.active_guidance(project, None)
    with pytest.raises(references.ReferenceError):
        references.delete_reference(project, record["id"], record["revision"])
    assert source.read_bytes() == arbitrary.read_bytes() == data


def test_timed_out_upload_leaves_no_original_or_draft(project, tmp_path, make_jpeg, monkeypatch):
    data = make_jpeg(tmp_path / "photo.jpg").read_bytes()
    sources = []

    def timeout(command, *, cwd, timeout, **kwargs):
        source = Path(cwd) / "upload.bin"
        assert not source.is_relative_to(project)
        assert source.read_bytes() == data
        assert command[command.index("-protocol_whitelist") + 1] == "file"
        sources.append(source)
        raise subprocess.TimeoutExpired(command, timeout)

    monkeypatch.setattr(references.subprocess, "run", timeout)
    with pytest.raises(references.ReferenceError, match="отведённое время"):
        references.add_file(project, "photo.jpg", data)
    assert len(sources) == 1 and not sources[0].parent.exists()
    assert references.list_references(project) == []


def test_revision_compare_and_swap_across_processes(project, tmp_path, make_jpeg):
    record = references.add_file(project, "photo.jpg", make_jpeg(tmp_path / "img.jpg").read_bytes())
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    program = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from factory.references import ReferenceConflict, save_analysis
try:
    save_analysis(Path(sys.argv[2]), sys.argv[3], 1, instructions=sys.argv[4],
                  prompt='', episode=None, engine=None, model=None)
except ReferenceConflict:
    raise SystemExit(4)
"""
    first = subprocess.Popen([sys.executable, "-c", program, str(scripts), str(project), record["id"], "first"])
    second = subprocess.Popen([sys.executable, "-c", program, str(scripts), str(project), record["id"], "second"])
    results = [first.wait(timeout=20), second.wait(timeout=20)]
    assert sorted(results) == [0, 4]
    saved = references.get_reference(project, record["id"])
    assert saved["instructions"] == ["first", "second"][results.index(0)]
    assert saved["enabled"] is True and saved["revision"] == 2
