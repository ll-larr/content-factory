import json
from pathlib import Path

import pytest

from factory import references
from factory.manifest import ManifestConflict
from factory.text import stages


REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "project.json").write_text(json.dumps({
        "schema_version": 2, "name": "Тест", "type": "series", "genre": "animation",
        "theme": "маяк", "episodes": 2, "episode_duration_sec": 60,
        "language": "ru", "models": {"image": None, "video": None},
    }), encoding="utf-8")
    return root


@pytest.fixture
def image(tmp_path, make_jpeg):
    return make_jpeg(tmp_path / "img.jpg").read_bytes()


def _activate(root, data, instructions, episode=None):
    draft = references.add_file(root, "личное-имя-кадра.jpg", data)
    return references.save_analysis(root, draft["id"], draft["revision"], instructions=instructions,
                                    prompt="Личное пояснение к референсу", episode=episode,
                                    engine="codex", model="test-model")


def test_reference_guidance_for_creative_stages(project, image):
    general = _activate(project, image, 'Силуэт маяка\nПалитра «прохладная»')
    specific = _activate(project, image, 'В сцене 3 источник света "фонарь"', "ep02")
    disabled = _activate(project, image, "Скрытый цвет фона")
    references.update_reference(project, disabled["id"], disabled["revision"], enabled=False)
    references.add_file(project, "черновик.jpg", image)

    for stage in ("pitch", "story", "script", "characters", "storyboard", "audio_plan"):
        prompt = stages.build_prompt(stage, project, REPO, episode="ep02", request="Просьба автора")
        expected = [general["instructions"]]
        if stage not in {"pitch", "story"}:
            expected.append('В сцене 3 источник света "фонарь"')
        assert json.loads(prompt.user.split("## Визуальные ориентиры\n\n")[1]) == expected
        assert "Просьба автора" in prompt.user and "Текущий запрос автора имеет приоритет" in prompt.system
        assert "Сохраняй заданные автором поля и ссылки refs" in prompt.system
        assert "личное-имя-кадра.jpg" not in prompt.user and ".references" not in prompt.user
        assert "Личное пояснение к референсу" not in prompt.user and "черновик.jpg" not in prompt.user
        if stage == "audio_plan":
            assert "для ритма и настроения" in prompt.system
            assert "Звуковые события определяй по сценарию и раскадровке" in prompt.system

    other_series = stages.build_prompt("script", project, REPO, episode="ep01")
    assert json.loads(other_series.user.split("## Визуальные ориентиры\n\n")[1]) == [general["instructions"]]
    global_versions = [stages.stage_versions(project, stage, "ep02") for stage in ("pitch", "story")]
    references.update_reference(project, specific["id"], specific["revision"], instructions="Свет в серии 2")
    for version in global_versions:
        stages.check_stage_versions(project, version)


def test_v1_project_receives_guidance(project, image):
    path = project / "project.json"
    brief = json.loads(path.read_bytes())
    brief.pop("schema_version")
    brief["models"] = {"image": "test-image", "video": "test-video"}
    path.write_text(json.dumps(brief), encoding="utf-8")
    _activate(project, image, "Площадь освещена луной")
    assert "Площадь освещена луной" in stages.build_prompt("pitch", project, REPO).user


def test_research_and_factcheck_do_not_access_reference_store(project, monkeypatch):
    path = project / "project.json"
    brief = json.loads(path.read_bytes())
    brief["genre"] = "educational"
    path.write_text(json.dumps(brief), encoding="utf-8")

    def forbid_read(*args):
        pytest.fail("Research and factcheck must not read visual references")

    monkeypatch.setattr(references, "active_guidance", forbid_read)
    for stage in ("research", "factcheck"):
        prompt = stages.build_prompt(stage, project, REPO, episode="ep01")
        expected = stages.stage_versions(project, stage, "ep01")
        assert "Визуальные ориентиры" not in prompt.user
        stages.check_stage_versions(project, expected)


def test_guidance_version_changes_only_for_applicable_instructions(project, image):
    general = _activate(project, image, "Крупный план")
    expected = stages.stage_versions(project, "script", "ep01")
    _activate(project, image, "Дальний план", "ep02")
    references.add_file(project, "draft.jpg", image)
    new = references.save_analysis(project, general["id"], general["revision"], instructions="Крупный план",
                                  prompt="Исправленный промпт", episode=None, engine="openrouter",
                                  model="test-model-2")
    stages.check_stage_versions(project, expected)
    references.update_reference(project, new["id"], new["revision"], instructions="Герой смотрит в окно")
    rel = "episodes/ep01/script.md"
    with pytest.raises(stages.StageError, match="визуальные ориентиры изменились"):
        stages.write_files("script", project, {rel: "Ответ устарел."}, episode="ep01", expected=expected)
    assert not (project / rel).exists()
    current = stages.stage_versions(project, "script", "ep01")
    assert stages.write_files("script", project, {rel: "Герой у окна."}, episode="ep01", expected=current) == [rel]


def test_build_leaves_absent_store_and_reports_missing_active_frame(project, image):
    stages.build_prompt("story", project, REPO)
    stages.stage_versions(project, "story", None)
    assert not (project / ".references").exists()
    record = _activate(project, image, "Дрожание отражений")
    frame, = references.image_paths(project, record)
    frame.unlink()
    with pytest.raises(stages.StageError, match="У активного референса недоступен кадр"):
        stages.build_prompt("story", project, REPO)
    references.update_reference(project, record["id"], record["revision"], enabled=False)
    assert "Визуальные ориентиры" not in stages.build_prompt("story", project, REPO).user


def test_guidance_budget_errors_before_a_prompt_is_returned(project, image, monkeypatch):
    _activate(project, image, "Неоновый свет в темноте")
    monkeypatch.setattr(stages, "_REFERENCE_BUDGET", 10)
    with pytest.raises(stages.StageError, match="Слишком много активных инструкций"):
        stages.build_prompt("pitch", project, REPO)


def test_guidance_lock_does_not_replace_project_manifest_error(project, monkeypatch):
    from factory.manifest import Manifest

    expected = stages.stage_versions(project, "script", "ep01")
    real_commit = Manifest._commit

    def fail_project_commit(self):
        if self.path.name == "manifest.json":
            raise ManifestConflict("Версия манифеста проекта изменилась")
        return real_commit(self)

    monkeypatch.setattr(Manifest, "_commit", fail_project_commit)
    with pytest.raises(ManifestConflict, match="Версия манифеста проекта изменилась"):
        stages.write_files("script", project, {"episodes/ep01/script.md": "Герой у окна."},
                           episode="ep01", expected=expected)
    assert not (project / "episodes" / "ep01" / "script.md").exists()
