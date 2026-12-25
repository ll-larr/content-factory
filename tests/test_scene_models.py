"""Автоподбор в плане, смете и отправке через реальный адаптер WaveSpeed."""

import json
import shutil
from pathlib import Path
from types import SimpleNamespace
from urllib import request

import pytest

from factory import estimate, production, takes
from factory.artifact import body_sha
from factory.manifest import Manifest
from factory.models import all_cards
from factory.production_plan import build_plan
from factory.project import WAVESPEED_AUTO_MODELS
from factory.providers.wavespeed import WaveSpeedProvider
from factory.scene_models import choose_scene_model
from test_production_plan import EP, accept, png, units, write


KNOWLEDGE = Path(__file__).resolve().parents[1] / "knowledge"
START = "https://fixture.invalid/first.png"
END = "https://fixture.invalid/last.png"
PORTRAIT = "bible/characters/hero"
FRAME = f"{EP}/storyboard/hero-shot"
CLIP = f"{EP}/segments/bridge"


@pytest.fixture(scope="module")
def pick():
    adapter = WaveSpeedProvider(KNOWLEDGE)
    cards = {(provider, card["id"]): card for card in all_cards(KNOWLEDGE)
             for provider in card.get("providers", {})}

    def choose(role, text, *, genre="live_action", fmt="wide_16x9", resolution="720p", duration=5,
               refs=0, end=False, camera=None, action=None, priority=None, cast_size=0, portrait=False):
        project = SimpleNamespace(genre=genre, format=fmt)
        aspect = "9:16" if fmt == "shorts_9x16" else "16:9"
        params = {"resolution": resolution, "aspect_ratio": aspect, "prompt": text,
                  "refs": [f"https://fixture.invalid/ref-{number}.png" for number in range(refs)]}
        if role == "video":
            params.update(duration=duration, start_frame=START, end_frame=END if end else None)
        entry = {"prompt": text, "camera": camera, "action": action, "priority": priority}
        return choose_scene_model(adapter, lambda *key: cards.get(key, {}), role, project, params,
                                  entries=(entry,), cast_size=cast_size, portrait=portrait)

    return choose


@pytest.mark.parametrize("role,text,context,expected,reason", [
    ("image", "Рисованный кот выглядывает из окна", {"genre": "animation"},
     "gpt_image_2_5_sunburst", "рисованной"),
    ("video", "A hand-drawn fox blinks in the moonlight", {"genre": "animation"},
     "pixverse_7", "рисованную"),
    ("video", "Stylized anime, rain slides down the window", {"genre": "anime"},
     "vidu_q4", "стилизация"),
    ("image", "Двое друзей ждут поезд за столом", {"cast_size": 2, "refs": 2, "priority": "consistency"},
     "nano_banana_3", "узнаваемую"),
    ("video", "Герои тихо разговаривают за кухонным столом", {"genre": "animation"},
     "muse_video_2", "разговор"),
    ("image", "Сложная мизансцена, три музыканта и реквизит в проходе", {"cast_size": 3, "refs": 4},
     "gpt_image_2_6_sunburst", "композиция"),
    ("video", "A dancer crosses the room", {"camera": {"id": "orbit"}, "action": "steps to the window"},
     "seedance_2_6", "движение камеры"),
    ("video", "Крупный план. Едва заметная мимика лица", {"resolution": "1920x1080"},
     "kling_4_5_preview", "выражение лица"),
    ("video", "Поворот между позами", {"end": True}, "kling_4_0", "конечный кадры"),
    ("image", "Вывеска с читаемой надписью «Марс»", {"genre": "educational"},
     "ideogram_4_6", "надпись"),
    ("image", "Схема гравитационного манёвра", {"genre": "educational", "fmt": "shorts_9x16"},
     "gpt_image_2_6_sunburst", "объяснить"),
    ("video", "Демонстрация движения зонда вокруг планеты", {"genre": "educational", "fmt": "shorts_9x16"},
     "gemini_omni_1_2_flash", "демонстрацию"),
    ("video", "Быстрая погоня по пустому коридору", {"genre": "educational", "fmt": "shorts_9x16"},
     "pixverse_7", "вертикального ролика"),
    ("video", "Погоня через поле астероидов", {"genre": "educational", "fmt": "shorts_9x16",
                                            "camera": {"id": "orbit"}},
     "seedance_2_6", "движение камеры"),
    ("video", "Непрерывный проезд вдоль станции", {"genre": "educational", "fmt": "shorts_9x16", "duration": 20},
     "happywan", "протяжённое движение"),
    ("video", "A budget announcement in an empty hall. No talking.", {"genre": "educational"},
     "gemini_omni_1_2_flash", "объясняющему"),
    ("video", "Рисованный космос без диалога", {"genre": "animation"},
     "pixverse_7", "рисованную"),
    ("image", "Комета на фоне звёзд, без надписей и субтитров", {"genre": "educational"},
     "gpt_image_2_6_sunburst", "объясняющего"),
    ("image", "Empty space for typography and room for subtitles", {"genre": "educational"},
     "gpt_image_2_6_sunburst", "объясняющего"),
    ("image", "Swap only the coat, keep the set", {"refs": 1, "priority": "local edit"},
     "mai_image_2_7", "локальная правка"),
    ("image", "Repeat the original framing with small variations", {"refs": 1},
     "seedream_5_5", "вариантов"),
])
def test_routes_use_scene_evidence_in_russian_and_english(pick, role, text, context, expected, reason):
    selection = pick(role, text, **context)
    assert not selection.problem
    assert selection.card["id"] == expected
    assert reason in selection.reason


def test_duration_resolution_and_reference_limits_filter_creative_preferences(pick):
    close = pick("video", "Close-up on an actor's facial expression", duration=5)
    assert close.card["id"] == "kling_4_0"
    assert "720p" in close.reason and "Kling 4.5" in close.reason

    length = pick("video", "A dialogue over a long meal", duration=31)
    assert length.card["id"] != "muse_video_2" and "31" in length.reason
    assert pick("video", "A dialogue", resolution="887x677").card is None

    text = pick("image", 'Sign reads "Fruit Stand"', refs=6)
    assert text.card["id"] == "gpt_image_2_6_sunburst"
    assert "референсов" in text.reason
    assert pick("image", 'Sign reads "Fruit Stand"', refs=17).card is None

    extra = pick("video", "Flight over sand dunes", refs=2)
    assert extra.card["providers"]["wavespeed"]["supports_refs"] is True
    impossible = pick("video", "Flight over sand dunes", refs=2, end=True)
    assert impossible.card is None and "конечным кадром" in impossible.problem


def _project(tmp_path, *, genre="animation", cast=True):
    root = tmp_path / "film"
    episode = root / "episodes" / EP
    brief = {
        "name": "Станция", "type": "animated_series", "audience": "family", "genre": genre,
        "format": "wide_16x9", "episodes": 1, "episode_duration_sec": 5, "theme": "Поездка",
        "schema_version": 2, "autonomy": "full", "bypass_permission": True, "style": "Ink and watercolor",
        "models": {role: {"provider": "wavespeed", "model": model} for role, model in WAVESPEED_AUTO_MODELS.items()},
        "character_profiles": {"hero": {"name": "Мира", "appearance": "Girl with a cobalt scarf"}},
    }
    write(root / "project.json", brief)
    episode.mkdir(parents=True)
    script = "Мира ждёт поезд.\n"
    (episode / "script.md").write_text(
        f"---\ncharacters: {'[hero]' if cast else '[]'}\nstatus: approved\ncontent_sha: {body_sha(script)}\n---\n{script}",
        encoding="utf-8",
    )
    return root, episode, brief


def _plans(*, frame_prompt="Мира смотрит на мост", clip_prompt="A bird flaps its wings over the bridge",
           frame_options=None, clip_options=None, voice_lines=()):
    shots = {"episode": EP, "frames": [{"n": 1, "id": "hero-shot", "prompt": frame_prompt,
                                       "characters": ["hero"], **(frame_options or {})}],
             "segments": [{"n": 1, "id": "bridge", "start_frame_id": "hero-shot", "prompt": clip_prompt,
                           **(clip_options or {})}]}
    return shots, {"voice_lines": list(voice_lines)}


def _items(root):
    return {item["item_id"]: item for item in production.preview(root, EP)["items"]}


def test_portrait_frame_and_segment_share_the_resolved_plan_and_dispatch(tmp_path, monkeypatch, make_clip):
    root, episode, _ = _project(tmp_path)
    image = png(tmp_path / "frame.png")
    clip_file = make_clip(tmp_path / "clip.mp4", 5)
    posts = []

    def no_network(*args, **kwargs):
        pytest.fail("Сетевой вызов запрещён")

    def wire(_self, method, url, **kwargs):
        if method == "POST":
            posts.append((url, kwargs["json_body"]))
            return {"data": {"id": f"stub-{len(posts)}"}}
        assertion_index = int(url.split("/predictions/stub-")[1].split("/")[0])
        suffix = ".mp4" if "image-to-video" in posts[assertion_index - 1][0] else ".png"
        return {"data": {"status": "completed", "outputs": [f"https://fixture.invalid/result{suffix}"]}}

    def download(_self, url, out):
        shutil.copyfile(clip_file if url.endswith(".mp4") else image, out)

    monkeypatch.setenv("WAVESPEED_API_KEY", "test-key")
    monkeypatch.setattr(request, "urlopen", no_network)
    monkeypatch.setattr(WaveSpeedProvider, "_request", wire)
    monkeypatch.setattr(WaveSpeedProvider, "_download_file", download)

    initial = production.preview(root, EP)
    assert {unit["item_id"] for unit in initial["items"]} == {PORTRAIT}
    assert initial["items"][0]["model"] == "gpt_image_2_5_sunburst"
    assert initial["items"][0]["model_reason"]
    assert not posts

    full = production.start_run(root, [EP], mode="full", limit_usd=10, grants=[
        {"provider": "wavespeed", "model": WAVESPEED_AUTO_MODELS["image"],
         "roles": ["portrait", "image"], "inputs": ["text", "refs"]},
        {"provider": "wavespeed", "model": WAVESPEED_AUTO_MODELS["video"],
         "roles": ["video"], "inputs": ["text", "start_frame"]},
    ], expected_inputs={EP: initial["approval_sha"]})
    run_id = full["run_id"]
    shots, audio = _plans()
    for stage, filename, value in (("storyboard", "shots.json", shots), ("audio_plan", "audio.json", audio)):
        with Manifest(root / "manifest.json").edit() as live:
            production.stage_text_files(live, run_id, {episode / filename: json.dumps(value).encode()},
                                        episode=EP, stage=stage)
        production.bind_plan(root, EP, run_id)

    prospective = _items(root)
    signatures = build_plan(root, EP)
    assert prospective[FRAME]["status"] == prospective[CLIP]["status"] == "waiting"
    assert prospective[FRAME]["estimate_usd"] > prospective[PORTRAIT]["estimate_usd"]
    assert prospective[CLIP]["model"] == "pixverse_7"
    manifest = Manifest(root / "manifest.json")
    models = ["gpt_image_2_5_sunburst", "gpt_image_2_5_sunburst", "pixverse_7"]
    for item_id, expected in zip((PORTRAIT, FRAME, CLIP), models):
        shown = _items(root)[item_id]
        assert shown["status"] == "ready"
        assert shown["model"] == expected and shown["model_label"] and shown["model_reason"]
        assert shown["estimate_exact"] == prospective[item_id]["estimate_exact"]
        assert shown["model_auto"] == prospective[item_id]["model_auto"]
        assert build_plan(root, EP)["plan_sha"] == signatures["plan_sha"]
        result = production.execute_unit(root, EP, item_id, run_id)
        assert result["model"] == expected and result["status"] == "published"
        assert result["estimate"] == shown["estimate_usd"]
        take = result["take"]
        takes.decide(manifest, item_id, take["take_id"], "accept", input_sha=shown["input_sha"],
                     selection_revision=take["selection_revision"], episode=EP)

    assert [url.rsplit("/api/v3/", 1)[1] for url, _ in posts] == [
        "openai/gpt-image-2.5-sunburst/text-to-image", "openai/gpt-image-2.5-sunburst/edit",
        "pixverse/pixverse-v7/image-to-video",
    ]
    assert "images" not in posts[0][1] and posts[1][1]["images"][0].startswith("data:image/")
    assert posts[2][1]["image"].startswith("data:image/")
    assert "pending.invalid" not in repr(posts)


def test_frame_uses_linked_dialogue_and_manual_choice_overrides_auto(tmp_path):
    root, episode, brief = _project(tmp_path, genre="live_action")
    shots, audio = _plans(
        frame_prompt="Мира у окна", clip_prompt="Тихий вечер",
        voice_lines=({"id": "line", "segment_id": "bridge", "speaker_id": "hero", "text": "Уже темнеет."},),
    )
    write(episode / "shots.json", shots)
    write(episode / "audio.json", audio)
    plan = units(build_plan(root, EP))
    assert plan[PORTRAIT]["model"] == "kling_image_4_0"
    assert plan[FRAME]["model"] == "nano_banana_3"
    assert "репликой" in plan[FRAME]["model_reason"]
    assert plan[CLIP]["model"] == "muse_video_2"

    brief["models"]["image"] = {"model": "flux_image_3_1", "provider": "wavespeed"}
    brief["models"]["video"] = {"model": "seedance_2_6", "provider": "wavespeed"}
    write(root / "project.json", brief)
    manual = units(build_plan(root, EP))
    assert manual[FRAME]["model"] == manual[PORTRAIT]["model"] == "flux_image_3_1"
    assert manual[CLIP]["model"] == "seedance_2_6"
    assert "model_reason" not in manual[FRAME]
    assert plan[PORTRAIT]["input_sha"] != manual[PORTRAIT]["input_sha"]


def test_future_references_keep_the_same_model_and_price_on_acceptance(tmp_path):
    root, episode, _ = _project(tmp_path)
    refs = []
    for n in range(5):
        source = png(root / f"asset-{n}.png")
        refs.append(source.name)
    shots, audio = _plans(
        frame_prompt='Sign reads "Station"', frame_options={"refs": refs},
        clip_prompt="A bird glides",
        clip_options={"refs": ["bible/characters/hero-ref.png"]},
    )
    write(episode / "shots.json", shots)
    write(episode / "audio.json", audio)
    initial = _items(root)
    assert initial[FRAME]["model"] == "gpt_image_2_6_sunburst"
    assert "референсов" in initial[FRAME]["model_reason"]
    assert initial[CLIP]["model"] in {"vidu_q4", "seedance_2_6", "muse_video_2"}
    assert any("приблизительное" in warning for warning in units(build_plan(root, EP))[CLIP]["warnings"])
    assert initial[FRAME]["estimate_usd"] and initial[CLIP]["estimate_usd"]

    accept(root, PORTRAIT, png(tmp_path / "hero.png"))
    ready = _items(root)
    for item_id in (FRAME, CLIP):
        assert ready[item_id]["model"] == initial[item_id]["model"]
        assert ready[item_id]["estimate_exact"] == initial[item_id]["estimate_exact"]
    summary = estimate.episode_estimate(root, EP)
    rows = {row["stage"]: row for row in summary["rows"]}
    assert rows["storyboard"]["model"] == ready[FRAME]["model"]
    assert rows["segments"]["model"] == ready[CLIP]["model"]


def test_expanded_project_style_does_not_override_the_scene(tmp_path):
    root, episode, brief = _project(tmp_path, genre="educational", cast=False)
    brief.update(type="shorts", format="shorts_9x16", duration_sec=15, resolution="720x1280",
                 style="Scientific infographic, diagram overlays, generous negative space for typography")
    write(root / "project.json", brief)
    plans = [
        ("Аппарат рядом с колбой", "Демонстрация изменения уровня воды",
         "gpt_image_2_6_sunburst", "gemini_omni_1_2_flash"),
        ("Зонд у кромки кратера", "Быстрая погоня двух аппаратов",
         "nano_banana_3", "pixverse_7"),
        ("Читаемая надпись «Вход»", "Спокойный план шлюза",
         "ideogram_4_6", "gemini_omni_1_2_flash"),
    ]
    write(episode / "shots.json", {"episode": EP, "frames": [
        {"n": n, "id": f"f{n}", "prompt": f"{{{{style}}}} {frame}"} for n, (frame, _, _, _) in enumerate(plans, 1)
    ], "segments": [
        {"n": n, "id": f"s{n}", "start_frame_id": f"f{n}", "prompt": f"{{{{style}}}} {segment}"}
        for n, (_, segment, _, _) in enumerate(plans, 1)
    ]})
    write(episode / "audio.json", {})
    plan = units(build_plan(root, EP))
    for n, (_, _, image_model, video_model) in enumerate(plans, 1):
        frame, video = plan[f"{EP}/storyboard/f{n}"], plan[f"{EP}/segments/s{n}"]
        assert frame["model"] == image_model and video["model"] == video_model
        assert frame["params"]["prompt"].startswith(brief["style"])
        assert video["params"]["prompt"].startswith(brief["style"])


def test_forecast_uses_a_real_card_before_there_are_shots(tmp_path):
    root, _, _ = _project(tmp_path, cast=False)
    forecast = estimate.forecast(root, KNOWLEDGE)
    visual = {row["stage"]: row for row in forecast["rows"]}
    assert visual["storyboard"]["model"] == "gpt_image_2_5_sunburst"
    assert visual["segments"]["model"] == "pixverse_7"
    assert all(row["cost"] > 0 for row in visual.values())


def test_auto_grant_needs_its_role_and_does_not_approve_manual_or_other_models():
    automatic = WAVESPEED_AUTO_MODELS["image"]
    grant = {"provider": "wavespeed", "model": automatic, "roles": ["image"], "item_ids": [FRAME],
             "inputs": ["text", "refs"]}
    run = {"grants": production._grants([grant], [EP])}
    unit = {"provider": "wavespeed", "model": "nano_banana_3", "role": "image", "item_id": FRAME}
    assert production._match(run, EP, unit) is None
    unit["model_auto"] = automatic
    assert production._match(run, EP, unit)
    assert production._match(run, "ep02", unit) is None
    assert production._match(run, EP, {**unit, "model": "grok_image"}) is None
    assert production._match(run, EP, {**unit, "item_id": "other"}) is None
    with pytest.raises(production.ProductionError, match="автоподбор"):
        production._grants([{**grant, "roles": ["video"]}], [EP])
