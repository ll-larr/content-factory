from __future__ import annotations

from email.message import Message
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import stat
import subprocess
from urllib.parse import quote

import pytest

from factory import preprod, project_edit, webapp
from factory.artifact import Artifact, save_artifact
from factory.manifest import Manifest, ManifestConflict
from factory.project import load_project
from factory.providers.local_state import lock_file, write_record
from factory.providers.wavespeed import WaveSpeedProvider
from factory.tasks import TaskBusyError, TaskRunner

KNOWLEDGE = Path(__file__).resolve().parents[1] / "knowledge"


def creation_fields(name):
    return {"name": name, "theme": "Дождь на побережье", "genre": "animation",
            "format": "wide_16x9", "audience": "6–9", "language": "ru",
            "episodes": 2, "episode_duration_sec": 90}


def create(root, name="Маяк"):
    webapp.create_project(root, creation_fields(name), KNOWLEDGE)
    return root / name


def edit(project, changes, **kwargs):
    root, key = project.parent, project.name
    revision = kwargs.pop("revision", webapp.project_edit_form(root, key, KNOWLEDGE)["revision"])
    return webapp.edit_project(root, key, changes, revision, KNOWLEDGE, **kwargs)


def test_rename_keeps_project_id_models_and_settings(tmp_path):
    project = create(tmp_path)
    path = project / "project.json"
    raw = json.loads(path.read_bytes())
    raw.update(autonomy="manual", budget_usd=2.5, camera={"preset": "статичный"})
    raw["models"]["video"] = {"provider": "wangp", "model": "wan", "extra": "авторская настройка"}
    path.write_text(json.dumps(raw), encoding="utf-8")
    (project / "episodes/ep02/render.mp4").write_bytes(b"fixture")

    updated = edit(project, {"name": "Свет на берегу", "episodes": 1})
    assert updated["warnings"]
    assert updated["project"] == "Маяк"
    assert not (tmp_path / "Свет на берегу").exists()
    assert webapp.project_index(tmp_path) == {"projects": ["Маяк"], "names": {"Маяк": "Свет на берегу"}}
    stored = load_project(path)
    assert stored.schema_version == 2
    assert stored.raw == {**raw, "name": "Свет на берегу", "episodes": 1}
    assert not (project / "brief-history").exists()
    assert preprod.episode_ids(project) == ["ep01"]
    edit(project, {"episodes": 3})
    assert preprod.episode_ids(project) == ["ep01", "ep02", "ep03"]
    assert (project / "episodes/ep03").is_dir()
    assert (project / "episodes/ep02/render.mp4").read_bytes() == b"fixture"


def test_edit_legacy_format_preserves_schema_and_implicit_providers(tmp_path):
    project = tmp_path / "старый"
    project.mkdir()
    path = project / "project.json"
    path.write_text(json.dumps({"name": "Пилот", "type": "animated_film", "theme": "Пилот",
                                "duration_sec": 80, "audience": "6–9",
                                "models": {"image": "image", "video": {"model": "video", "tier": "fast"}}}),
                    encoding="utf-8")
    edit(project, {"episode_duration_sec": 75})
    legacy = load_project(path)
    assert legacy.type == "animated_film" and legacy.raw["duration_sec"] == 75
    edit(project, {"format": "shorts_9x16", "duration_sec": 42, "language": "en", "theme": "Новая тема"})
    converted = load_project(path)
    assert converted.schema_version == 1
    assert converted.type == "shorts" and converted.genre == "animation"
    assert converted.raw["duration_sec"] == 42 and converted.language == "en"
    assert converted.image_provider == converted.video_provider == "runware"
    assert converted.video_model == "video" and converted.video_tier == "fast"


def test_legacy_retention_default_can_be_read_and_changed_in_the_edit_form(tmp_path):
    project = tmp_path / "legacy"
    project.mkdir()
    brief = project / "project.json"
    raw = {"name": "Пилот", "type": "film", "theme": "Пилот", "duration_sec": 80,
           "models": {"image": "image", "video": "video"}}
    brief.write_text(json.dumps(raw), encoding="utf-8")
    before = brief.read_bytes()

    form = webapp.project_edit_form(tmp_path, project.name, KNOWLEDGE)
    assert form["fields"]["retention_mode"] == "natural"
    edit(project, {"retention_mode": "natural"}, revision=form["revision"])
    assert brief.read_bytes() == before
    assert webapp.project_edit_form(tmp_path, project.name, KNOWLEDGE)["revision"] == form["revision"]

    edit(project, {"name": "Новый пилот"})
    raw["name"] = "Новый пилот"
    assert load_project(brief).raw == raw

    edit(project, {"retention_mode": "enhanced"})
    assert load_project(brief).raw == {**raw, "retention_mode": "enhanced"}
    webapp.set_project_settings(project, {"budget_usd": 3}, KNOWLEDGE)
    edit(project, {"name": "Второй пилот"})
    assert load_project(brief).raw == {**raw, "name": "Второй пилот", "budget_usd": 3,
                                      "retention_mode": "enhanced"}


@pytest.mark.parametrize("mode", ["unknown", " natural ", None, True, 2, ["off"], {"value": "off"}])
def test_invalid_retention_mode_is_rejected_on_create_and_edit(tmp_path, mode):
    with pytest.raises(webapp.WebappError, match="retention_mode"):
        webapp.create_project(tmp_path, {**creation_fields("Новый"), "retention_mode": mode}, KNOWLEDGE)
    assert not (tmp_path / "Новый").exists()

    project = create(tmp_path)
    brief = project / "project.json"
    before = brief.read_bytes()
    with pytest.raises(webapp.WebappError, match="retention_mode"):
        edit(project, {"retention_mode": mode})
    assert brief.read_bytes() == before


def test_retention_mode_edit_preserves_approved_story_and_production_files(tmp_path):
    project = create(tmp_path)
    brief = project / "project.json"
    assert load_project(brief).raw["retention_mode"] == "natural"
    idea = Artifact(project / "bible/idea.md", {"kind": "idea", "status": "approved"}, "Гроза у берега")
    idea.meta["content_sha"] = idea.sha
    save_artifact(idea)
    episode = project / "episodes/ep01"
    shots = episode / "shots.json"
    shots.write_bytes(b'{"frames": ["original"]}')
    frame = episode / "storyboard/001.png"
    frame.parent.mkdir(exist_ok=True)
    frame.write_bytes(b"approved frame fixture")
    final = episode / "final/ep01.mp4"
    final.parent.mkdir(exist_ok=True)
    final.write_bytes(b"production fixture")
    manifest_path = project / "manifest.json"
    item_id = "episodes/ep01/storyboard/001"
    with Manifest(manifest_path).edit() as manifest:
        manifest.add(item_id, "frame")
        manifest.set_status(item_id, "generating")
        manifest.set_status(item_id, "generated", file=frame.relative_to(project).as_posix())
        manifest.set_status(item_id, "done", accepted_by="author")
        manifest.data["builds"] = {"ep01": {"build-fixture": {"source": "historical"}}}
    previous_files = {path: path.read_bytes() for path in (idea.path, shots, frame, final)}
    previous_manifest = Manifest(manifest_path).data

    saved = edit(project, {"retention_mode": "maximum"})

    assert saved["retention_mode"] == load_project(brief).retention_mode == "maximum"
    assert "review" not in saved and "archive" not in saved
    assert not (project / "brief-history").exists()
    assert all(path.read_bytes() == contents for path, contents in previous_files.items())
    assert preprod.artifact_state(project, idea.path) == "approved"
    current_manifest = Manifest(manifest_path).data
    current_manifest.pop("file_commit")
    assert current_manifest == previous_manifest


def test_creative_edit_previews_exact_archive_and_saves_old_sources(tmp_path):
    project = create(tmp_path)
    idea = project / "bible/idea.md"
    save_artifact(Artifact(idea, {"kind": "idea", "status": "approved"}, "Прежняя идея"))
    episode = project / "episodes/ep01"
    (episode / "script.md").write_text("---\nstatus: approved\n---\n\nИсходный сценарий", encoding="utf-8")
    (episode / "shots.json").write_bytes(b'{"frames": ["original"]}')
    (episode / "audio.json").write_bytes(b'{"audio": "original"}')
    (episode / "final").mkdir()
    (episode / "final/ep01.mp4").write_bytes(b"production fixture")
    manifest_path = project / "manifest.json"
    manifest = Manifest(manifest_path)
    manifest.data["builds"] = {"ep01": {"build-fixture": {"source": "historical"}}}
    manifest.save()
    brief = (project / "project.json").read_bytes()

    changes = {"theme": "Облака", "genre": "educational", "language": "en", "retention_mode": "enhanced",
               "audience": "12+", "format": "shorts_9x16", "duration_sec": 45, "visual_mode": "stills"}
    preview = edit(project, changes)["review"]
    assert set(preview["files"]) == {"bible/idea.md", "episodes/ep01/script.md",
                                     "episodes/ep01/shots.json", "episodes/ep01/audio.json"}
    assert (project / "project.json").read_bytes() == brief
    assert not (project / "brief-history").exists()

    idea.write_bytes(idea.read_bytes() + b"\nFresh draft\n")
    stale = edit(project, changes, confirm_archive=preview["confirm_archive"])["review"]
    assert stale["confirm_archive"] != preview["confirm_archive"]
    previous = {rel: (project / rel).read_bytes() for rel in stale["files"]}

    saved = edit(project, changes, confirm_archive=stale["confirm_archive"])
    archive = project / saved["archive"]
    assert (archive / "project.json").read_bytes() == brief
    for rel, old in previous.items():
        assert not (project / rel).exists()
        assert (archive / rel).read_bytes() == old
    raw = load_project(project / "project.json").raw
    assert all(raw[key] == value for key, value in changes.items())
    assert "episodes" not in raw and "episode_duration_sec" not in raw
    assert (episode / "final/ep01.mp4").read_bytes() == b"production fixture"
    assert Manifest(manifest_path).data["builds"] == manifest.data["builds"]
    assert preprod.next_stage(project) == ("research", None)


def test_stills_toggle_keeps_written_idea_and_archives_existing_plans(tmp_path):
    project = create(tmp_path)
    edit(project, {"genre": "educational"})
    idea = project / "bible/idea.md"
    save_artifact(Artifact(idea, {"kind": "idea", "status": "draft"}, "Набросок"))
    shots = project / "episodes/ep01/shots.json"
    shots.write_text("{}", encoding="utf-8")
    preview = edit(project, {"visual_mode": "video"})["review"]
    assert preview["files"] == ["episodes/ep01/shots.json"]
    edit(project, {"visual_mode": "video"}, confirm_archive=preview["confirm_archive"])
    assert idea.is_file() and not shots.exists()


@pytest.mark.parametrize("changes", [
    {"name": "../другой"}, {"name": "con"}, {"name": "плохое:имя"}, {"theme": " "}, {"episodes": True},
    {"episode_duration_sec": 2.5}, {"genre": "несуществующий"}, {"language": "unknown"},
    {"visual_mode": "stills"}, {"audience": ""}, {"models": {}},
])
def test_revalidates_edited_fields_without_writes(tmp_path, changes):
    project = create(tmp_path)
    path = project / "project.json"
    before = path.read_bytes()
    with pytest.raises(webapp.WebappError):
        edit(project, changes)
    assert path.read_bytes() == before


def test_duplicate_display_names_and_folder_ids_are_reserved(tmp_path):
    project = create(tmp_path)
    second = create(tmp_path, "Закат")
    edit(second, {"name": "О́сень"})
    for duplicate in ("ЗАКАТ", "О́СЕНЬ"):
        with pytest.raises(webapp.WebappError, match="занято"):
            edit(project, {"name": duplicate})
        with pytest.raises(webapp.WebappError, match="занято"):
            create(tmp_path, duplicate)


def test_old_form_cannot_overwrite_saved_settings(tmp_path):
    project = create(tmp_path)
    revision = webapp.project_edit_form(tmp_path, project.name, KNOWLEDGE)["revision"]
    webapp.set_project_settings(project, {"budget_usd": 3}, KNOWLEDGE)
    with pytest.raises(ManifestConflict, match="Бриф изменился"):
        edit(project, {"retention_mode": "off"}, revision=revision)
    saved = load_project(project / "project.json")
    assert saved.raw["budget_usd"] == 3 and saved.retention_mode == "natural"


@pytest.mark.parametrize("run_state", ["active", "cancelling", "cancel_requested"])
def test_an_old_unfinished_run_blocks_edit_but_allows_deletion(tmp_path, run_state):
    project = create(tmp_path)
    with Manifest(project / "manifest.json").edit() as live:
        live.data["runs"] = {"older": {"status": run_state}, "newer": {"status": "finished"}}
    with pytest.raises(ManifestConflict, match="незавершённый прогон"):
        edit(project, {"name": "Новое название"})
    assert webapp.project_deletion_info(tmp_path, project.name)["busy"] is False
    webapp.delete_project(tmp_path, project.name, confirm=project.name)
    assert not project.exists()


def test_task_guard_blocks_only_its_project(tmp_path):
    project = create(tmp_path)
    second = create(tmp_path, "Другой")
    runner = TaskRunner()
    runner._task = {"project": project.name, "status": "done"}
    runner._continuing = True
    with pytest.raises(TaskBusyError):
        edit(project, {"retention_mode": "off"}, runner=runner)
    with pytest.raises(TaskBusyError):
        webapp.delete_project(tmp_path, project.name, confirm=project.name, runner=runner)
    assert webapp.project_deletion_info(tmp_path, project.name, runner=runner)["busy"] is True
    assert webapp.project_deletion_info(tmp_path, second.name, runner=runner)["busy"] is False
    edit(second, {"name": "Независимый проект"}, runner=runner)
    webapp.delete_project(tmp_path, second.name, confirm="Независимый проект", runner=runner)
    assert project.is_dir() and not second.exists()


def _generation_attempt(project, *, provider="wangp", external_id=None):
    attempt_id = "a" * 32
    item_id = "ep01/audio/sfx-022-1"
    with Manifest(project / "manifest.json").edit() as live:
        live.data["runs"] = {"older": {"status": "stopped"}}
        live.data["units"] = {item_id: {"attempts": {attempt_id: {
            "attempt_id": attempt_id, "run_id": "older", "provider": provider,
            "status": "running", "dispatch": "sending", "external_id": external_id,
        }}}}
    return attempt_id


@pytest.mark.parametrize("lock_kind", ["driver", "batch", "dispatch"])
def test_deletion_rechecks_live_generation_lock_without_runner(tmp_path, lock_kind):
    project = create(tmp_path)
    attempt = _generation_attempt(project)
    driver = hashlib.sha256(b"older").hexdigest()
    lock = project / {"driver": f".production-runs/{driver}.lock",
                      "batch": f".production-runs/{attempt}.batch.lock",
                      "dispatch": f"attempt_media/{attempt}/dispatch.lock"}[lock_kind]
    lock.parent.mkdir(parents=True)
    details = webapp.project_deletion_info(tmp_path, project.name)
    assert details["busy"] is False and not lock.exists()

    with lock_file(lock):
        assert webapp.project_deletion_info(tmp_path, project.name)["busy"] is True
        with pytest.raises(ManifestConflict, match="идёт генерация"):
            webapp.delete_project(tmp_path, project.name, confirm=details["name"], revision=details["revision"])
        assert project.is_dir() and not list(tmp_path.glob(".project-delete-*"))

    if os.name == "nt":
        lock.chmod(stat.S_IREAD)
    assert webapp.project_deletion_info(tmp_path, project.name)["busy"] is False
    webapp.delete_project(tmp_path, project.name, confirm=details["name"], revision=details["revision"])
    assert not project.exists()


@pytest.mark.parametrize("provider", ["wangp", "voicestudio"])
def test_deletion_checks_live_local_jobs_without_changing_provider_records(tmp_path, monkeypatch, provider):
    from factory.providers import voicestudio, wangp

    project = create(tmp_path)
    attempt = _generation_attempt(project, provider=provider)
    state = tmp_path / "provider"
    jobs = state / "jobs"
    jobs.mkdir(parents=True)
    module = wangp if provider == "wangp" else voicestudio
    monkeypatch.setattr(module, "state_directory", lambda _name: state)
    journal = jobs / f"{attempt}.json"
    write_record(journal, {"status": "running", "attempt_id": attempt})
    before = journal.read_bytes()
    lock = state / "worker.lock" if provider == "wangp" else jobs / f"{attempt}.lock"

    with lock_file(lock):
        details = webapp.project_deletion_info(tmp_path, project.name)
        assert details["busy"] is True
        with pytest.raises(ManifestConflict, match="идёт генерация"):
            webapp.delete_project(tmp_path, project.name, confirm=details["name"], revision=details["revision"])

    assert webapp.project_deletion_info(tmp_path, project.name)["busy"] is False
    webapp.delete_project(tmp_path, project.name, confirm=details["name"], revision=details["revision"])
    assert not project.exists() and journal.read_bytes() == before


def test_deletion_uses_provider_response_for_known_cloud_job(tmp_path, monkeypatch):
    project = create(tmp_path)
    _generation_attempt(project, provider="wavespeed", external_id="paid-job")
    status = "processing"

    def poll(self, job_id):
        assert job_id == "paid-job" and 0 < self.request_timeout <= 1
        return {"data": {"id": job_id, "status": status}}

    monkeypatch.setattr(WaveSpeedProvider, "poll", poll)
    details = webapp.project_deletion_info(tmp_path, project.name)
    assert details["busy"] is True
    with pytest.raises(ManifestConflict, match="идёт генерация"):
        webapp.delete_project(tmp_path, project.name, confirm=details["name"], revision=details["revision"])
    status = "completed"
    assert webapp.project_deletion_info(tmp_path, project.name)["busy"] is False
    webapp.delete_project(tmp_path, project.name, confirm=details["name"], revision=details["revision"])
    assert not project.exists()


def test_deletion_uses_current_full_display_name(tmp_path):
    current = create(tmp_path)
    background = create(tmp_path, "Второй")
    obsolete = webapp.project_deletion_info(tmp_path, background.name)
    edit(background, {"name": "На заднем плане"})
    details = webapp.project_deletion_info(tmp_path, background.name)
    with pytest.raises(ManifestConflict):
        webapp.delete_project(tmp_path, background.name, confirm=details["name"], revision=obsolete["revision"])
    with pytest.raises(webapp.WebappError, match="полное название"):
        webapp.delete_project(tmp_path, background.name, confirm=background.name)
    webapp.delete_project(tmp_path, details["project"], confirm=details["name"], revision=details["revision"])
    assert current.exists() and not background.exists()


def test_delete_addresses_one_project_when_legacy_titles_match(tmp_path):
    target = create(tmp_path)
    other = create(tmp_path, "Второй")
    other_brief = other / "project.json"
    other_brief.write_bytes(project_edit.json_bytes({**json.loads(other_brief.read_bytes()), "name": target.name}))
    details = webapp.project_deletion_info(tmp_path, target.name)

    result = webapp.delete_project(tmp_path, target.name, confirm=details["name"], revision=details["revision"])

    assert result == {"deleted": target.name, "name": target.name}
    assert webapp.project_index(tmp_path) == {"projects": [other.name], "names": {other.name: target.name}}
    assert not list(tmp_path.glob(".project-delete-*"))


@pytest.mark.skipif(os.name != "nt", reason="атрибут ReadOnly в Windows")
def test_deletion_removes_readonly_files_and_directories(tmp_path, monkeypatch):
    project = create(tmp_path)
    empty = project / "episodes/ep01/empty"
    empty.mkdir()
    media = project / "episodes/ep01/render.mp4"
    media.write_bytes(b"render fixture")
    for path in (project, empty.parent, empty, media):
        path.chmod(stat.S_IREAD)
        assert path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY

    mkdtemp = project_edit.tempfile.mkdtemp

    def make_readonly_staging(*args, **kwargs):
        directory = Path(mkdtemp(*args, **kwargs))
        directory.chmod(stat.S_IREAD)
        assert directory.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY
        return str(directory)

    monkeypatch.setattr(project_edit.tempfile, "mkdtemp", make_readonly_staging)
    result = webapp.delete_project(tmp_path, project.name, confirm=project.name)

    assert result == {"deleted": project.name, "name": project.name}
    assert not project.exists()
    assert not list(tmp_path.glob(".project-delete-*"))


def sharing_violation(path):
    error = PermissionError(f"test sharing violation: {path}")
    error.winerror = 32
    return error


def test_delete_retries_transient_cleanup_failure(tmp_path, monkeypatch):
    project = create(tmp_path)
    old_staging = tmp_path / ".project-delete-previous"
    old_staging.mkdir()
    old_brief = old_staging / "project.json"
    old_brief.write_bytes((project / "project.json").read_bytes())
    assert webapp.project_index(tmp_path)["projects"] == [project.name]

    rmtree = project_edit.shutil.rmtree
    attempts, delays = [], []

    def fail_first(path, **kwargs):
        attempts.append(path)
        if len(attempts) == 1:
            # Simulate a partially completed cleanup interrupted by another process.
            first_file = path / "project.json"
            assert first_file.resolve(strict=True).is_relative_to(tmp_path.resolve())
            first_file.unlink()
            raise sharing_violation(path)
        return rmtree(path, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(project_edit.shutil, "rmtree", fail_first)
        patch.setattr(project_edit, "sleep", delays.append)
        result = webapp.delete_project(tmp_path, project.name, confirm=project.name)

    assert result == {"deleted": project.name, "name": project.name}
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    assert len(delays) == 1
    assert not project.exists() and old_brief.is_file()
    assert list(tmp_path.glob(".project-delete-*")) == [old_staging]


def test_delete_reports_failed_move_and_keeps_project(tmp_path, monkeypatch):
    project = create(tmp_path)
    brief = (project / "project.json").read_bytes()
    delays = []

    def blocked_move(path, destination):
        assert path == project and destination.parent.parent == tmp_path.resolve()
        raise sharing_violation(path)

    monkeypatch.setattr(Path, "rename", blocked_move)
    monkeypatch.setattr(project_edit, "sleep", delays.append)
    with pytest.raises(webapp.WebappError, match="test sharing violation"):
        webapp.delete_project(tmp_path, project.name, confirm=project.name)

    assert 1 <= len(delays) <= 3
    assert (project / "project.json").read_bytes() == brief
    assert not list(tmp_path.glob(".project-delete-*"))


def test_delete_checks_project_revision_again_before_retrying_move(tmp_path, monkeypatch):
    project = create(tmp_path)
    details = webapp.project_deletion_info(tmp_path, project.name)
    attempts = []

    def blocked_move(path, destination):
        attempts.append(path)
        brief = path / "project.json"
        assert path == project
        brief.write_bytes(brief.read_bytes() + b"\n")
        raise sharing_violation(path)

    monkeypatch.setattr(Path, "rename", blocked_move)
    monkeypatch.setattr(project_edit, "sleep", lambda _: None)
    with pytest.raises(ManifestConflict, match="Бриф изменился"):
        webapp.delete_project(tmp_path, project.name, confirm=details["name"], revision=details["revision"])

    assert attempts == [project]
    assert project.is_dir() and not list(tmp_path.glob(".project-delete-*"))


def test_delete_rejects_staging_outside_projects_before_moving(tmp_path, monkeypatch):
    root = tmp_path / "projects"
    project = create(root)
    outside = tmp_path / ".project-delete-outside"
    outside.mkdir()
    marker = outside / "keep.txt"
    marker.write_bytes(b"external fixture")
    monkeypatch.setattr(project_edit.tempfile, "mkdtemp", lambda **_: str(outside))

    with pytest.raises(webapp.WebappError, match="служебной папке"):
        webapp.delete_project(root, project.name, confirm=project.name)

    assert (project / "project.json").is_file()
    assert marker.read_bytes() == b"external fixture"


def test_delete_does_not_clean_a_different_directory_after_moving(tmp_path, monkeypatch):
    root = tmp_path / "projects"
    project = create(root)
    rename = Path.rename

    def replace_after_move(path, destination):
        assert path == project and destination.resolve().is_relative_to(root.resolve())
        moved = rename(path, destination)
        saved = moved.with_name("saved")
        assert moved.resolve(strict=True).is_relative_to(root.resolve())
        assert saved.resolve().is_relative_to(root.resolve())
        rename(moved, saved)
        moved.mkdir()
        (moved / "keep.txt").write_bytes(b"replacement fixture")
        return moved

    monkeypatch.setattr(Path, "rename", replace_after_move)
    result = webapp.delete_project(root, project.name, confirm=project.name)

    assert result["deleted"] == project.name and result["cleanup_pending"] is True
    staged, = root.glob(".project-delete-*")
    assert (staged / "project/keep.txt").read_bytes() == b"replacement fixture"
    assert (staged / "saved/project.json").is_file()
    assert not project.exists()


def test_symlink_cannot_substitute_another_project(tmp_path):
    root = tmp_path / "projects"
    real = create(root, "original")
    other = root / "symlink"
    try:
        other.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks are unavailable")
    with pytest.raises(webapp.WebappError, match="недоступен"):
        webapp.project_deletion_info(root, other.name)
    with pytest.raises(webapp.WebappError, match="недоступен"):
        webapp.delete_project(root, other.name, confirm=other.name)
    assert real.is_dir() and other.is_symlink()


@pytest.mark.skipif(os.name != "nt", reason="directory junctions require Windows")
def test_delete_never_traverses_junctions(tmp_path):
    root = tmp_path / "projects"
    project = create(root)
    outside = create(tmp_path, "external")
    marker = outside / "keep.txt"
    marker.write_bytes(b"external fixture")
    for link in (root / "alias", project / "alias"):
        try:
            subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(outside)],
                           check=True, capture_output=True)
        except (OSError, subprocess.CalledProcessError):
            pytest.skip("directory junctions are unavailable")
        assert link.is_junction()

    with pytest.raises(webapp.WebappError, match="недоступен"):
        webapp.delete_project(root, "alias", confirm="alias")
    assert webapp.delete_project(root, project.name, confirm=project.name)["deleted"] == project.name
    assert not project.exists() and not list(root.glob(".project-delete-*"))
    assert (root / "alias").is_junction()
    assert (outside / "project.json").is_file() and marker.read_bytes() == b"external fixture"


@pytest.mark.skipif(os.name != "nt", reason="атрибут ReadOnly в Windows")
def test_delete_does_not_clear_readonly_on_a_hard_link(tmp_path, monkeypatch):
    root = tmp_path / "projects"
    project = create(root)
    outside = tmp_path / "external.txt"
    outside.write_bytes(b"external fixture")
    hard_link = project / "external.txt"
    try:
        os.link(outside, hard_link)
    except OSError:
        pytest.skip("hard links are unavailable")
    outside.chmod(stat.S_IREAD)
    monkeypatch.setattr(project_edit, "sleep", lambda _: None)

    try:
        result = webapp.delete_project(root, project.name, confirm=project.name)

        assert result["deleted"] == project.name and result["cleanup_pending"] is True
        assert not project.exists()
        assert outside.read_bytes() == b"external fixture"
        assert outside.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY
    finally:
        outside.chmod(stat.S_IWRITE)


@pytest.mark.skipif(os.name != "nt", reason="атрибут ReadOnly в Windows")
def test_delete_refuses_a_readonly_cleanup_path_outside_the_staging_directory(tmp_path, monkeypatch):
    project = create(tmp_path / "projects")
    outside = tmp_path / "external.txt"
    outside.write_bytes(b"external fixture")
    outside.chmod(stat.S_IREAD)

    def cleanup_unexpected_path(path, *, onexc):
        error = PermissionError("test access denied")
        error.winerror = 5
        onexc(os.unlink, outside, error)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(project_edit.shutil, "rmtree", cleanup_unexpected_path)
            patch.setattr(project_edit, "sleep", lambda _: None)
            result = webapp.delete_project(project.parent, project.name, confirm=project.name)

        assert result["cleanup_pending"] is True
        assert outside.read_bytes() == b"external fixture"
        assert outside.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY
    finally:
        outside.chmod(stat.S_IWRITE)


@pytest.mark.parametrize("cleanup_blocked", [False, True])
def test_project_settings_routes_round_trip_without_starting_server(tmp_path, monkeypatch, cleanup_blocked):
    import serve

    project = tmp_path / "Маяк"
    runner = TaskRunner()
    monkeypatch.setattr(serve, "PROJECTS_ROOT", tmp_path)
    monkeypatch.setattr(serve, "RUNNER", runner)

    def request(method, url, payload=None):
        data = json.dumps(payload or {}).encode()
        handler = object.__new__(serve.Handler)
        handler.command = method
        handler.path = url
        handler.headers = Message()
        handler.headers["Content-Type"] = "application/json"
        handler.headers["Content-Length"] = str(len(data))
        handler.rfile = BytesIO(data)
        response = []
        handler._send = lambda code, body, ctype: response.append((code, json.loads(body)))
        getattr(handler, f"do_{method}")()
        return response[0]

    code, created = request("POST", "/api/new", {**creation_fields(project.name), "retention_mode": "maximum"})
    assert code == 200 and created["project"] == project.name
    assert created["retention_mode"] == "maximum"

    key = quote(project.name)
    _, form = request("GET", f"/api/project-edit?project={key}")
    assert form["fields"]["episodes"] == 2
    assert form["fields"]["retention_mode"] == "maximum"
    code, saved = request("POST", "/api/project-edit",
                          {"project": project.name, "revision": form["revision"],
                           "fields": {"name": "Обзор", "retention_mode": "off"}})
    assert code == 200 and saved["project"] == project.name
    assert saved["retention_mode"] == "off"
    _, persisted = request("GET", f"/api/project-edit?project={key}")
    assert persisted["fields"]["retention_mode"] == "off"
    assert runner.current() is None
    _, target = request("GET", f"/api/delete?project={key}")
    assert target["name"] == "Обзор"
    body = {"project": target["project"], "confirm": target["name"], "revision": target["revision"]}
    cleanup_attempts, delays = [], []

    def blocked_cleanup(path, **kwargs):
        cleanup_attempts.append(path)
        raise sharing_violation(path)

    with monkeypatch.context() as patch:
        if cleanup_blocked:
            patch.setattr(project_edit.shutil, "rmtree", blocked_cleanup)
            patch.setattr(project_edit, "sleep", delays.append)
        code, deleted = request("POST", "/api/delete", body)

    assert code == 200 and deleted["deleted"] == project.name and deleted["name"] == "Обзор"
    if cleanup_blocked:
        assert deleted["cleanup_pending"] is True
        assert 1 <= len(delays) < len(cleanup_attempts) <= 4
        staged, = tmp_path.glob(".project-delete-*")
        assert cleanup_attempts == [staged / "project"] * len(cleanup_attempts)
        assert (staged / "project/project.json").is_file()
        assert "Не удалось удалить часть файлов" in deleted["warning"]
        assert staged.name in deleted["warning"]
        assert str(tmp_path) not in deleted["warning"] and "sharing violation" not in deleted["warning"]
    else:
        assert deleted == {"deleted": project.name, "name": "Обзор"}
        assert not list(tmp_path.glob(".project-delete-*"))
    assert request("GET", "/api/projects") == (200, {"projects": [], "names": {}})
    assert request("POST", "/api/delete", body)[0] == 400
    assert not project.exists()


def test_project_opens_without_git(tmp_path, monkeypatch):
    project = create(tmp_path)

    def missing_git(*_args, **_kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr(preprod.subprocess, "run", missing_git)
    overview = webapp.project_overview(project, KNOWLEDGE)
    assert overview["name"] == project.name
    assert {artifact["feedback"] for artifact in overview["artifacts"]} == {"none"}
