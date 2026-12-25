"""Выбор моделей по ролям из панели.

Это последнее, что заставляло править project.json руками. Проверяется не
«список показался», а то, что панель не даёт записать модель, на которой съёмка
потом откажет, и не прячет от человека существующие, но неподтверждённые.
"""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from factory import webapp

REPO = Path(__file__).resolve().parents[1]
KNOWLEDGE = REPO / "knowledge"

BRIEF = {
    "name": "маяк", "type": "animated_series", "genre": "animation",
    "format": "wide_16x9", "theme": "маяк", "audience": "6-9",
    "episodes": 1, "episode_duration_sec": 60, "language": "ru",
    "models": {"image": {"model": "flux_2_klein", "provider": "runware"},
               "video": {"model": "vidu_q2_turbo", "provider": "runware"}},
}


@pytest.fixture
def project(tmp_path):
    pdir = tmp_path / "маяк"
    (pdir / "episodes" / "ep01").mkdir(parents=True)
    (pdir / "project.json").write_text(
        json.dumps(BRIEF, ensure_ascii=False), encoding="utf-8")
    return pdir


def _roles(project):
    return {row["role"]: row for row in webapp.model_roles(project, KNOWLEDGE)}


# --- что показано ----------------------------------------------------------

def test_every_role_of_the_pipeline_is_offered(project):
    roles = _roles(project)
    assert set(roles) == set(webapp.MODEL_ROLES)


def test_current_choice_comes_from_the_brief(project):
    roles = _roles(project)

    assert roles["image"]["current"]["model"] == "flux_2_klein"
    assert roles["video"]["current"]["provider"] == "runware"


def test_unset_role_is_empty_not_an_error(project):
    """Проект без звука валиден: эпизод просто собирается молча."""
    assert _roles(project)["audio.tts"]["current"]["model"] is None


def test_candidates_match_the_role_kind(project):
    from factory.models import find_card

    for role, row in _roles(project).items():
        spec = webapp.MODEL_ROLES[role]
        for candidate in row["candidates"]:
            card = find_card(KNOWLEDGE, candidate["model"])
            assert card["type"] == spec["type"], candidate
            if spec["kind"]:
                assert card["audio_kind"] == spec["kind"], candidate


def test_skeleton_is_visible_but_not_selectable(project, tmp_path):
    """Спрятать — скрыть, что модель существует; разрешить — обойти гейт трат.

    У такой карточки блоки `providers` закрыты комментарием (правило CLAUDE.md),
    поэтому она попадает в список одной строкой без провайдера и с причиной.
    Карточка пишется в КОПИЮ knowledge: в репозитории скелетов не осталось —
    все открыты по каталогу 2026-09-12, — а поведение гейта от этого не
    изменилось.
    """
    import shutil

    kdir = tmp_path / "knowledge"
    shutil.copytree(KNOWLEDGE, kdir)
    (kdir / "video" / "скелет.md").write_text('---\nid: скелет\ntype: video\nfamily: тест\nstatus: skeleton\n---\n\n# Скелет\n', encoding="utf-8")

    rows = {row["role"]: row for row in webapp.model_roles(project, kdir)}
    seen = [c for row in rows.values()
            for c in row["candidates"] if c["status"] == "skeleton"]

    assert seen, "скелет пропал из списка — значит от человека спрятали модель"
    assert all(c["selectable"] is False for c in seen)
    # Невыбираемое ВСЕГДА объясняет себя: молчаливо серая строка ничем не
    # отличается от ошибки панели.
    assert all(c["reason"] for row in rows.values()
               for c in row["candidates"] if not c["selectable"])


def test_every_role_has_something_to_choose(project):
    """У каждой роли конвейера есть хоть одна выбираемая модель.

    Роль, в которой всё серое (так было у фоли и липсинка до 2026-09-12),
    выглядит как сломанная панель: выпадающий список пуст, а почему — написано
    в свёрнутом блоке, куда не заглядывают.
    """
    for role, row in _roles(project).items():
        assert any(c["selectable"] for c in row["candidates"]), role


def test_price_says_what_it_is_for(project):
    """Число без единицы обманывает: секунда звука и кадр — разные деньги.

    До 2026-09-12 звук считался за НОЛЬ секунд, и панель показывала «$0.0000»
    у модели по цене цента за секунду. Бесплатных моделей не бывает.
    """
    roles = _roles(project)
    sfx = next(c for c in roles["audio.sfx"]["candidates"]
               if c["model"] == "mirelo_sfx_16")
    frame = next(c for c in roles["image"]["candidates"]
                 if c["model"] == "z_image_turbo")

    assert sfx["price"] > 0 and sfx["price_unit"] == "с"
    assert frame["price_unit"] == "кадр"
    assert roles["video"]["candidates"][0]["price_unit"] == "отрезок"


def test_model_that_cannot_hold_the_segment_is_not_offered(project):
    """Панель не предлагает то, что запись выбора немедленно отобьёт.

    `veo3_1` принимает 4, 6 и 8 секунд; у проекта отрезок 5 — карточка
    формально открыта, но недостижима. Раньше такую можно было выбрать и
    получить отказ уже после клика.
    """
    row = _roles(project)["video"]
    candidate = next(c for c in row["candidates"] if c["model"] == "veo3_1")

    assert candidate["selectable"] is False
    assert "5s" in candidate["reason"] or "duration" in candidate["reason"]

    with pytest.raises(webapp.WebappError):
        webapp.set_project_models(
            project, {"video": {"model": "veo3_1", "provider": "wavespeed"}},
            KNOWLEDGE)


def test_one_row_per_model_at_the_cheapest_provider(project):
    """Одна модель у двух провайдеров — это два ценника, а не два выбора.

    `vidu_q2_turbo` стоит $0.11 на Runware и $0.20 на WaveSpeed; дороже берут
    ровно тогда, когда не заметили дешевле.
    """
    row = _roles(project)["video"]
    vidu = [c for c in row["candidates"] if c["model"] == "vidu_q2_turbo"]

    assert len(vidu) == 1
    assert vidu[0]["provider"] == "runware"
    models = [c["model"] for c in row["candidates"]]
    assert len(models) == len(set(models))


def test_the_current_choice_survives_even_if_it_is_dearer(project):
    """Иначе список показывал бы не то, что записано в брифе."""
    webapp.set_project_models(
        project, {"video": {"model": "vidu_q2_turbo", "provider": "wavespeed"}},
        KNOWLEDGE)
    vidu = [c for c in _roles(project)["video"]["candidates"]
            if c["model"] == "vidu_q2_turbo"]

    assert {c["provider"] for c in vidu} == {"runware", "wavespeed"}
    kept = next(c for c in vidu if c["provider"] == "wavespeed")
    assert kept["current"] is True, "вторая строка обязана назвать себя текущей"


def test_model_without_end_frame_support_is_still_offered(project):
    """Стык кадров необязателен (2026-09-03) — и выбор он не запрещает.

    Пока гейт требовал start/end всегда, панель отказывала моделям, которые
    делают ровно ту работу, какую конвейер им и даёт. Панель теперь не молчит
    об ограничении: строка помечена `start_end: False`, а откажет такой выбор
    только на плане со стыками — гейтом платной стадии, до траты.
    """
    row = _roles(project)["video"]
    candidate = next(c for c in row["candidates"]
                     if c["model"] == "grok_video_v15")

    assert candidate["start_end"] is False
    assert candidate["selectable"] is True
    webapp.set_project_models(
        project, {"video": {"model": "grok_video_v15", "provider": "wavespeed"}},
        KNOWLEDGE)


def test_image_model_without_refs_says_so(project):
    """Кадр по референсу персонажа умеет не всякая модель картинок."""
    row = _roles(project)["image"]
    grok = next(c for c in row["candidates"] if c["model"] == "grok_image")
    flux = next(c for c in row["candidates"] if c["model"] == "flux_2_klein")

    assert grok["refs"] is False and grok["selectable"] is True
    assert flux["refs"] is True


def test_the_same_verdict_answers_both_questions(project):
    """Список и запись спрашивают ОДНУ функцию: два ответа разошлись бы (D-3)."""
    for row in _roles(project).values():
        for c in row["candidates"]:
            if not c["provider"]:
                continue
            choice = {row["role"]: {"model": c["model"],
                                    "provider": c["provider"]}}
            if c["selectable"]:
                continue
            with pytest.raises(webapp.WebappError):
                webapp.set_project_models(project, choice, KNOWLEDGE)


def test_price_is_counted_for_this_project(project):
    """Цена в выборе и цена в смете — одно число, иначе выбор по цене врёт."""
    from factory.models import estimate_media_cost, find_card
    from factory.project import load_project

    loaded = load_project(project / "project.json")
    row = _roles(project)["video"]
    candidate = next(c for c in row["candidates"]
                     if c["model"] == "vidu_q2_turbo" and c["provider"] == "runware")

    card = find_card(KNOWLEDGE, "vidu_q2_turbo")
    assert candidate["price"] == estimate_media_cost(
        card, "runware", loaded.resolution, loaded.segment_seconds,
        (card["providers"]["runware"]).get("default_tier"))


def test_native_audio_is_reported_for_video_models(project):
    row = _roles(project)["video"]
    assert any(c["native_audio"] for c in row["candidates"])
    assert any(not c["native_audio"] for c in row["candidates"])


def test_lipsync_role_is_hidden_where_the_genre_forbids_it(tmp_path):
    """Тот же ответ, что даёт лестница стадий: губ в кадре нет — платить не за что."""
    pdir = tmp_path / "познавательный"
    (pdir / "episodes" / "ep01").mkdir(parents=True)
    brief = dict(BRIEF, name="познавательный", genre="educational")
    (pdir / "project.json").write_text(
        json.dumps(brief, ensure_ascii=False), encoding="utf-8")

    assert "audio.lipsync" not in _roles(pdir)


# --- что записывается ------------------------------------------------------

def test_writing_a_choice_updates_the_brief(project):
    webapp.set_project_models(
        project, {"image": {"model": "z_image_turbo", "provider": "wavespeed"}},
        KNOWLEDGE)

    data = json.loads((project / "project.json").read_text("utf-8"))
    assert data["models"]["image"] == {"model": "z_image_turbo",
                                       "provider": "wavespeed"}


def test_audio_role_lands_under_models_audio(project):
    webapp.set_project_models(
        project,
        {"audio.tts": {"model": "gemini_2_5_pro_tts", "provider": "wavespeed"}},
        KNOWLEDGE)

    data = json.loads((project / "project.json").read_text("utf-8"))
    assert data["models"]["audio"]["tts"]["model"] == "gemini_2_5_pro_tts"


def test_skeleton_model_is_refused_before_it_reaches_the_brief(project, tmp_path):
    """Скелет не попадает в бриф даже прямым запросом.

    Карточка пишется в КОПИЮ knowledge: в самом репозитории видео-скелетов
    больше нет (открыты по каталогу 2026-09-12), а проверять гейт на живом
    наборе карточек значило бы отменять тест каждый раз, когда открывают
    очередную модель.
    """
    import shutil

    kdir = tmp_path / "knowledge"
    shutil.copytree(KNOWLEDGE, kdir)
    (kdir / "video" / "скелет.md").write_text(
        "---\nid: скелет\ntype: video\nfamily: тест\nstatus: skeleton\nproviders:\n  wavespeed: {id: 'x/y', pricing: flat, usd_per_sec: 0.01}\n---\n\n# Скелет\n",
        encoding="utf-8")

    with pytest.raises(webapp.WebappError):
        webapp.set_project_models(
            project, {"video": {"model": "скелет", "provider": "wavespeed"}},
            kdir)
    data = json.loads((project / "project.json").read_text("utf-8"))
    assert data["models"]["video"]["model"] == "vidu_q2_turbo"


def test_model_on_a_provider_that_does_not_declare_it_is_refused(project):
    with pytest.raises(webapp.WebappError):
        webapp.set_project_models(
            project, {"image": {"model": "flux_2_klein", "provider": "нетакой"}},
            KNOWLEDGE)


def test_image_model_cannot_be_put_into_the_video_role(project):
    with pytest.raises(webapp.WebappError):
        webapp.set_project_models(
            project, {"video": {"model": "flux_2_klein", "provider": "runware"}},
            KNOWLEDGE)


def test_music_model_cannot_be_put_into_the_voice_role(project):
    """Подмена роли вскрылась бы только на слух, уже после оплаты."""
    with pytest.raises(webapp.WebappError):
        webapp.set_project_models(
            project,
            {"audio.tts": {"model": "sonilo_music", "provider": "wavespeed"}},
            KNOWLEDGE)


def test_unknown_role_never_becomes_a_key_in_the_brief(project):
    with pytest.raises(webapp.WebappError):
        webapp.set_project_models(project, {"../побег": {"model": "x",
                                                        "provider": "y"}},
                                  KNOWLEDGE)
    assert "../побег" not in json.loads(
        (project / "project.json").read_text("utf-8"))["models"]


def test_refusal_leaves_the_brief_readable(project):
    before = (project / "project.json").read_text("utf-8")
    with pytest.raises(webapp.WebappError):
        webapp.set_project_models(project, {"image": {"model": "нет-такой",
                                                      "provider": "runware"}},
                                  KNOWLEDGE)
    assert (project / "project.json").read_text("utf-8") == before


@pytest.fixture
def catalog_worker(tmp_path, monkeypatch):
    from factory import hardware, wangp_model_profiles
    from factory.providers import voicestudio, wangp

    state = SimpleNamespace(status={"status": "idle", "version": "13.141", "worker": "running"},
                            models=[], error=None, calls=0, profiles=tmp_path / "wangp-models.json",
                            hardware={"gpu": "NVIDIA Test GPU", "vram_gb": 6.0, "ram_gb": 16.0,
                                      "compute_capability": 7.5})

    def list_models():
        state.calls += 1
        if state.error is not None:
            raise state.error
        return state.models

    def forbidden():
        pytest.fail("Чтение каталога и выбор модели не должны запускать WanGP")

    monkeypatch.setattr(webapp, "_WANGP_CATALOG_CACHE", {})
    monkeypatch.setenv("CONTENT_FACTORY_WANGP_ROOT", str(tmp_path / "wan-install"))
    monkeypatch.setattr(wangp, "worker_status", lambda: state.status)
    monkeypatch.setattr(wangp, "list_models", list_models)
    monkeypatch.setattr(wangp, "start_worker", forbidden)
    monkeypatch.setattr(voicestudio, "catalog", lambda: {"engines": [], "profiles": []})
    monkeypatch.setattr(hardware, "local_hardware", lambda: state.hardware.copy())
    monkeypatch.setattr(wangp_model_profiles, "_PROFILE_FILE", state.profiles)
    return state


@pytest.fixture
def unconfigured_v2(project):
    from factory.project import unconfigured_models

    brief = dict(BRIEF, schema_version=2, models=unconfigured_models())
    (project / "project.json").write_text(json.dumps(brief, ensure_ascii=False), encoding="utf-8")
    return project


def _local_catalog_models(catalog):
    return {(row["role"], model["model"]): model for row in catalog["roles"]
            for model in row["candidates"] if model["provider"] == "wangp" and "local_available" in model}


def test_wavespeed_auto_is_an_explicit_choice_for_both_visual_roles(unconfigured_v2, catalog_worker):
    from factory.project import WAVESPEED_AUTO_MODELS, load_project

    project = unconfigured_v2
    original = load_project(project / "project.json").models
    roles = {row["role"]: row for row in webapp.production_catalog(project)["roles"]}
    assert {role for role, row in roles.items() if any(c.get("automatic") for c in row["candidates"])} == {"image", "video"}
    options = {role: roles[role]["candidates"][0] for role in WAVESPEED_AUTO_MODELS}
    assert all(row["provider"] == "wavespeed" and row["selectable"] and row["price"] is None
               and row["name"] == "Авто по жанру и сцене" for row in options.values())
    assert all(roles[role]["current"]["provider"] == "wangp" for role in options)
    assert load_project(project / "project.json").models == original

    calls = catalog_worker.calls
    pairs = {role: {"provider": "wavespeed", "model": model} for role, model in WAVESPEED_AUTO_MODELS.items()}
    assert webapp.set_project_models(project, pairs, KNOWLEDGE)["models"] == {**original, **pairs}
    assert catalog_worker.calls == calls
    roles = _roles(project)
    assert all({key: roles[role]["current"][key] for key in pair} == pair for role, pair in pairs.items())

    manual = {"provider": "runware", "model": "flux_2_klein"}
    assert webapp.set_project_models(project, {"image": manual}, KNOWLEDGE)["models"] == {
        **original, "image": manual, "video": pairs["video"],
    }
    assert _roles(project)["image"]["current"]["model"] == manual["model"]


def test_wavespeed_auto_is_absent_from_legacy_roles_and_rejected_on_save(project):
    from factory.project import WAVESPEED_AUTO_MODELS

    assert all(not row.get("automatic") for role in _roles(project).values() for row in role["candidates"])
    with pytest.raises(webapp.WebappError, match="версии 2"):
        webapp.set_project_models(project, {"image": {"model": WAVESPEED_AUTO_MODELS["image"], "provider": "wavespeed"}}, KNOWLEDGE)


@pytest.mark.parametrize(("role", "model", "provider", "tier", "message"), [
    ("video", "wavespeed_auto_image", "wavespeed", None, "для своей роли"),
    ("audio.music", "wavespeed_auto_video", "wavespeed", None, "для своей роли"),
    ("video", "wavespeed_auto_video", "runware", None, "выберите WaveSpeed"),
    ("video", "wavespeed_auto_video", "wangp", None, "выберите WaveSpeed"),
    ("video", "wavespeed_auto_video", "wavespeed", "max", "параметры модели"),
])
def test_invalid_auto_pair_leaves_the_whole_brief_unchanged(unconfigured_v2, role, model, provider, tier, message):
    path = unconfigured_v2 / "project.json"
    original = path.read_bytes()
    changes = {"image": {"model": "wavespeed_auto_image", "provider": "wavespeed"},
               role: {"model": model, "provider": provider, "tier": tier}}
    with pytest.raises(webapp.WebappError, match=message):
        webapp.set_project_models(unconfigured_v2, changes, KNOWLEDGE)
    assert path.read_bytes() == original


def test_wavespeed_catalog_models_have_labels_and_can_be_saved_for_compatible_projects(unconfigured_v2, catalog_worker):
    from factory.models import find_card
    from factory.project import WAVESPEED_AUTO_MODELS
    from factory.scene_models import AUTO_CANDIDATES

    project = unconfigured_v2
    models = {role: AUTO_CANDIDATES[auto] for role, auto in WAVESPEED_AUTO_MODELS.items()}
    assert {role: len(ids) for role, ids in models.items()} == {"image": 10, "video": 10}
    selected = set()
    for resolution in ("480p", "720p", "1080p"):
        webapp.set_project_settings(project, {"resolution": resolution}, KNOWLEDGE)
        roles = {row["role"]: row for row in webapp.production_catalog(project)["roles"]}
        for role, ids in models.items():
            candidates = {row["model"]: row for row in roles[role]["candidates"] if row["provider"] == "wavespeed"}
            for model in ids:
                row = candidates[model]
                card = find_card(KNOWLEDGE, model)
                assert row["status"] == "catalog" and row["name"] == card["display_name"] != model
                if not row["selectable"]:
                    assert row["reason"]
                    continue
                assert row["price"] > 0
                if model not in selected:
                    pair = {"model": model, "provider": "wavespeed"}
                    assert webapp.set_project_models(project, {role: pair}, KNOWLEDGE)["models"][role] == pair
                    selected.add(model)
    assert selected == set(models["image"] + models["video"])


def _reference_profile(*, roles, name="Fixture model", hardware="standard", low_memory_trial=False):
    return {"family": "Fixture family", "name": name, "roles": roles, "hardware": hardware,
            "vram": [8, 12], "ram": [24, 32], "low_memory_trial": low_memory_trial,
            "description": "Описание сборки.", "warning": "Условие проверки."}


def test_catalog_attaches_profiles_by_exact_wangp_model_and_role(unconfigured_v2, catalog_worker):
    project = unconfigured_v2
    brief_path = project / "project.json"
    original = brief_path.read_bytes()
    manifest_path = project / "manifest.json"
    model = "vidu_q2_turbo"
    catalog_worker.models = [
        {"model": model, "roles": ["image", "video", "tts"], "available": True, "version": "live"},
        {"model": f"{model}-variant", "roles": ["video"], "available": True},
    ]
    entries = {model: _reference_profile(hardware="native-fp4", roles={
        "video": {"quality": 4, "version_note": "Профиль для видео."}, "tts": {"quality": "special"},
    }), "offline-only": _reference_profile(roles={"video": {"quality": "unknown"}})}
    catalog_worker.profiles.write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")

    catalog = webapp.production_catalog(project)
    assert catalog["hardware"] == catalog_worker.hardware
    roles = {row["role"]: row for row in catalog["roles"]}
    local = _local_catalog_models(catalog)
    profile = local["video", model]["profile"]
    assert profile == {"family": "Fixture family", "quality": 4, "vram": [8, 12], "ram": [24, 32],
                       "description": "Описание сборки. Профиль для видео.", "warning": "Условие проверки.",
                       "fit": "incompatible", "fit_reason": "Режиму NVFP4 нужен GPU NVIDIA Blackwell или новее."}
    assert local["video", model]["selectable"] and local["video", model]["version"] == "live"
    assert local["audio.tts", model]["profile"]["quality"] == "special"
    assert "profile" not in local["image", model] and "profile" not in local["video", f"{model}-variant"]
    external = [item for item in roles["video"]["candidates"] if item["model"] == model and item["provider"] != "wangp"]
    assert external and all("profile" not in item for item in external)
    assert "reference_models" not in roles["video"]
    assert brief_path.read_bytes() == original and not manifest_path.exists()

    saved = webapp.set_project_models(project, {"video": {"model": model, "provider": "wangp", "profile": profile,
                                                        "hardware": catalog["hardware"]}}, KNOWLEDGE)["models"]["video"]
    assert saved == {"provider": "wangp", "model": model, "version": "live", "capabilities": {}}
    assert "hardware" not in json.loads(brief_path.read_bytes())


def test_catalog_exposes_separate_reference_profiles_with_an_offline_worker(unconfigured_v2, catalog_worker):
    project = unconfigured_v2
    brief = project / "project.json"
    data = json.loads(brief.read_bytes())
    data["models"]["image"] = {"provider": "wangp", "model": "saved", "version": "archived"}
    brief.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    entries = {"saved": _reference_profile(name="Saved Model", roles={"image": {"quality": 3}}),
               "offline-only": _reference_profile(roles={"image": {"quality": 2}, "foley": {"quality": "special"}})}
    catalog_worker.profiles.write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")
    catalog_worker.status.update(status="stopped")

    roles = {row["role"]: row for row in webapp.production_catalog(project)["roles"]}
    image = roles["image"]
    saved, = (item for item in image["candidates"] if item["provider"] == "wangp")
    references = {item["model"]: item for item in image["reference_models"]}
    assert saved["model"] == "saved" and saved["version"] == "archived" and not saved["selectable"]
    assert saved["profile"]["quality"] == 3 and references["saved"]["name"] == "Saved Model"
    assert set(references) == {"saved", "offline-only"}
    assert references["offline-only"]["availability_status"] == "unknown"
    assert not references["offline-only"]["selectable"] and "local_available" not in references["offline-only"]
    assert roles["audio.foley"]["reference_models"][0]["profile"]["quality"] == "special"
    assert "reference_models" not in roles["video"] and catalog_worker.calls == 0

    catalog_worker.models = [{"model": "saved", "roles": ["image"], "available": True}]
    catalog_worker.status["status"] = "idle"
    webapp.production_catalog(project)
    catalog_worker.status["status"] = "busy"
    image = next(row for row in webapp.production_catalog(project)["roles"] if row["role"] == "image")
    assert "reference_models" not in image
    saved, = (item for item in image["candidates"] if item["provider"] == "wangp")
    assert saved["local_available"] is None and saved["profile"]["quality"] == 3 and not saved["selectable"]


@pytest.mark.parametrize("contents", [None, "not JSON", "[]"])
def test_catalog_does_not_require_the_static_profile_file(unconfigured_v2, catalog_worker, contents):
    if contents is not None:
        catalog_worker.profiles.write_text(contents, encoding="utf-8")
    catalog_worker.models = [{"model": "ready", "roles": ["image"], "available": True}]
    catalog = webapp.production_catalog(unconfigured_v2)
    candidate = _local_catalog_models(catalog)["image", "ready"]
    assert candidate["selectable"] and "profile" not in candidate
    assert all("reference_models" not in row for row in catalog["roles"])


@pytest.mark.parametrize(("mode", "vram", "ram", "capability", "low_memory_trial", "fit", "reason"), [
    ("standard", 12, 32, 7.5, False, "fits", "VRAM и ОЗУ"),
    ("standard", 8, 32, 7.5, False, "trial", "нижней границе"),
    ("standard", 12, 24, 7.5, False, "trial", "нижней границе"),
    ("standard", 6, 16, 7.5, True, "trial", "Возможна проба"),
    ("standard", 6, 15, 7.5, True, "heavy", "VRAM от 8 ГиБ и ОЗУ от 24 ГиБ"),
    ("standard", 12, 16, 7.5, False, "heavy", "ОЗУ от 24 ГиБ"),
    ("standard", 6, 32, 7.5, False, "heavy", "VRAM от 8 ГиБ"),
    ("standard", None, 32, None, False, "unknown", "объём VRAM и ОЗУ"),
    ("native-fp4", 24, 64, 8.6, False, "incompatible", "Blackwell"),
    ("native-fp4", 24, 64, 12.0, False, "fits", "VRAM и ОЗУ"),
    ("int4", 24, 64, 7.0, False, "incompatible", "Turing"),
    ("int4", 24, 64, 7.5, False, "fits", "VRAM и ОЗУ"),
    ("int4", 24, 64, None, False, "unknown", "вычислительная архитектура"),
    ("gguf", 24, 64, None, False, "fits", "VRAM и ОЗУ"),
])
def test_model_hardware_fit_is_an_estimate_in_both_memory_dimensions(mode, vram, ram, capability, low_memory_trial, fit, reason):
    from factory.wangp_model_profiles import _profile

    model = _reference_profile(roles={"image": {"quality": "unknown"}}, hardware=mode, low_memory_trial=low_memory_trial)
    profile = _profile(model, "image", {"vram_gb": vram, "ram_gb": ram, "compute_capability": capability})
    assert profile["fit"] == fit and reason in profile["fit_reason"]


def test_live_wangp_catalog_covers_all_media_roles_and_separates_available_from_compatible(
        unconfigured_v2, catalog_worker):
    project = unconfigured_v2
    brief = project / "project.json"
    original = brief.read_bytes()
    catalog_worker.models = [
        {"model": "ready", "roles": [role.removeprefix("audio.") for role in webapp.MODEL_ROLES],
         "available": True, "availability_status": "available", "version": "13.141"},
        {"model": "needs-weights", "roles": ["foley"], "available": False,
         "availability_status": "partial", "reason": "Не установлен файл веса"},
        {"model": "wrong-duration", "roles": ["video"], "available": True, "availability_status": "available",
         "capabilities": {"allowed_durations": [999]}},
        {"model": "without-confirmation", "roles": ["music"]},
    ]
    catalog = webapp.production_catalog(project)
    assert len(catalog["roles"]) == 7 and all(role["wangp_supported"] for role in catalog["roles"])
    candidates = _local_catalog_models(catalog)
    assert all(candidates[role, "ready"]["selectable"] for role in webapp.MODEL_ROLES)
    missing = candidates["audio.foley", "needs-weights"]
    assert missing["local_available"] is False and missing["compatible"] is True and not missing["selectable"]
    assert missing["availability_status"] == "partial" and missing["reason"] == "Не установлен файл веса"
    wrong_duration = candidates["video", "wrong-duration"]
    assert wrong_duration["local_available"] is True and wrong_duration["compatible"] is False
    assert not wrong_duration["selectable"] and "999" in wrong_duration["reason"]
    assert not candidates["audio.music", "without-confirmation"]["selectable"]
    assert "catalog_error" not in catalog["workers"]["wangp"] and catalog_worker.calls == 1
    assert brief.read_bytes() == original

    for role, model in [("video", "wrong-duration"), ("audio.foley", "needs-weights"),
                        ("audio.music", "without-confirmation"), ("image", "needs-weights")]:
        with pytest.raises(webapp.WebappError):
            webapp.set_project_models(project, {role: {"provider": "wangp", "model": model}}, KNOWLEDGE)
    assert brief.read_bytes() == original
    saved = webapp.set_project_models(project, {"audio.foley": {"provider": "wangp", "model": "ready"}}, KNOWLEDGE)
    assert saved["models"]["audio"]["foley"]["version"] == "13.141"


@pytest.mark.parametrize("status", ["busy", "stopped"])
def test_wangp_last_successful_catalog_is_view_only(unconfigured_v2, catalog_worker, status):
    project = unconfigured_v2
    catalog_worker.models = [{"model": "remembered", "roles": ["video"], "available": True,
                              "availability_status": "available"}]
    assert _local_catalog_models(webapp.production_catalog(project))["video", "remembered"]["selectable"]
    catalog_worker.status["status"] = status
    if status == "stopped":
        catalog_worker.status.pop("worker")
    catalog_worker.models[0]["model"] = "changed-after-snapshot"

    latest = webapp.production_catalog(project)
    assert latest["workers"]["wangp"]["cached"] is True and catalog_worker.calls == 1
    cached = _local_catalog_models(latest)["video", "remembered"]
    assert cached["availability_status"] == "available"
    assert cached["local_available"] is None and cached["compatible"] is True and not cached["selectable"]
    with pytest.raises(webapp.WebappError, match="каталог WanGP"):
        webapp.set_project_models(project, {"video": {"model": "remembered", "provider": "wangp"}}, KNOWLEDGE)
    assert catalog_worker.calls == 1


@pytest.mark.parametrize("changed", ["version", "session", "installation"])
def test_wangp_cache_is_discarded_when_the_installation_changes(unconfigured_v2, catalog_worker, monkeypatch, changed):
    project = unconfigured_v2
    catalog_worker.models = [{"model": "old", "roles": ["image"], "available": True}]
    webapp.production_catalog(project)
    catalog_worker.status["status"] = "busy"
    if changed == "version":
        catalog_worker.status["version"] = "13.150"
    elif changed == "session":
        catalog_worker.status["worker"] = "new-session"
    else:
        monkeypatch.setenv("CONTENT_FACTORY_WANGP_ROOT", "changed-installation-for-test")
    latest = webapp.production_catalog(project)
    assert not latest["workers"]["wangp"].get("cached") and not _local_catalog_models(latest)
    assert catalog_worker.calls == 1


def test_catalog_distinguishes_off_empty_and_failed_idle(unconfigured_v2, catalog_worker, monkeypatch):
    from factory.providers.base import ProviderError

    project = unconfigured_v2
    catalog_worker.status["status"] = "stopped"
    off = webapp.production_catalog(project)
    assert off["workers"]["wangp"]["status"] == "stopped" and catalog_worker.calls == 0
    assert "catalog_error" not in off["workers"]["wangp"] and not _local_catalog_models(off)

    catalog_worker.status["status"] = "idle"
    empty = webapp.production_catalog(project)
    assert "catalog_error" not in empty["workers"]["wangp"] and not _local_catalog_models(empty)
    assert catalog_worker.calls == 1

    token = "fake-secret-for-redaction-499"
    monkeypatch.setenv("CONTENT_FACTORY_TEST_TOKEN", token)
    catalog_worker.error = ProviderError(f"Сбой чтения каталога из C:\\private\\models.json\n{token}")
    failed = webapp.production_catalog(project)
    worker = failed["workers"]["wangp"]
    assert worker["status"] == "idle" and not worker.get("cached") and not _local_catalog_models(failed)
    assert "Сбой чтения каталога" in worker["catalog_error"] and "[локальный путь]" in worker["catalog_error"]
    assert token not in worker["catalog_error"] and "\n" not in worker["catalog_error"]


def test_saved_unconfirmed_wangp_pair_stays_visible_outside_catalog(unconfigured_v2, catalog_worker):
    project = unconfigured_v2
    brief = project / "project.json"
    config = json.loads(brief.read_bytes())
    config["models"]["image"] = {"provider": "wangp", "model": "archived", "version": "old"}
    brief.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    catalog = webapp.production_catalog(project)
    image = next(role for role in catalog["roles"] if role["role"] == "image")
    row = next(candidate for candidate in image["candidates"] if candidate["model"] == "archived")
    assert image["current"]["model"] == "archived" and not row["selectable"] and "local_available" not in row
    assert not _local_catalog_models(catalog)


def test_legacy_project_cannot_save_a_wangp_pair(project, catalog_worker):
    before = (project / "project.json").read_bytes()
    catalog_worker.models = [{"model": "ready", "roles": ["video"], "available": True}]
    roles = webapp.production_catalog(project)["roles"]
    assert len(roles) == 7 and all(not role["wangp_supported"] for role in roles)
    with pytest.raises(webapp.WebappError, match="версии 2"):
        webapp.set_project_models(project, {"video": {"provider": "wangp", "model": "ready"}}, KNOWLEDGE)
    assert catalog_worker.calls == 0 and (project / "project.json").read_bytes() == before


def test_v2_wangp_lipsync_respects_genre(unconfigured_v2, catalog_worker):
    project = unconfigured_v2
    brief = project / "project.json"
    config = json.loads(brief.read_bytes())
    config["genre"] = "educational"
    brief.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    catalog_worker.models = [{"model": "synchronizer", "roles": ["lipsync"], "available": True}]
    assert "audio.lipsync" not in {row["role"] for row in webapp.production_catalog(project)["roles"]}
    with pytest.raises(webapp.WebappError, match="жанра проекта"):
        webapp.set_project_models(project, {"audio.lipsync": {"provider": "wangp", "model": "synchronizer"}}, KNOWLEDGE)
