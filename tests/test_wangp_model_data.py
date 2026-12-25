"""Сверка встроенного справочника со снимком каталога WanGP."""
import json
import re
from collections import Counter
from pathlib import Path

import pytest


KNOWLEDGE = Path(__file__).resolve().parents[1] / "knowledge"
AUDIO = {
    "qwen3_tts_customvoice": ("TTS Qwen3 Custom Voice (12Hz) 1.7B", "tts"),
    "stable_audio3_small": ("Music Stable Audio 3 Small Music", "music"),
    "stable_audio3_small_sfx": ("Music Stable Audio 3 Small SFX", "sfx"),
}
HARDWARE = {"standard", "native-fp4", "int4", "gguf", "conversion", "nf4"}


def unique_object(entries):
    result = dict(entries)
    assert len(result) == len(entries), "Повторяющийся ключ JSON"
    return result


@pytest.fixture(scope="module")
def profiles():
    return json.loads((KNOWLEDGE / "wangp-models.json").read_text(encoding="utf-8"),
                      object_pairs_hook=unique_object)


def test_reference_preserves_each_model_and_role(profiles):
    html = (KNOWLEDGE / "wangp-models.html").read_text(encoding="utf-8")
    embedded = re.search(r"^const data = (\{[^\n]+\});$", html, re.MULTILINE)
    assert embedded, "В отдельном справочнике пропал снимок каталога"
    models = json.loads(embedded[1])["models"]
    expected = {row["id"]: (row["name"], set(row["roles"])) for row in models}
    assert len(expected) == len(models) == 171
    assert sum(len(roles) for _, roles in expected.values()) == 203
    expected.update({identifier: (name, {role}) for identifier, (name, role) in AUDIO.items()})

    assert {identifier: (row["name"], set(row["roles"])) for identifier, row in profiles.items()} == expected
    assert Counter(role for row in profiles.values() for role in row["roles"]) == {
        "image": 115, "video": 85, "foley": 2, "lipsync": 1, "tts": 1, "music": 1, "sfx": 1,
    }


def test_profiles_have_distinct_plain_language_notes(profiles):
    descriptions = [row["description"] for row in profiles.values()]
    assert len(set(descriptions)) == len(descriptions) == 174
    for identifier, row in profiles.items():
        assert row["name"].strip() and row["family"].strip(), identifier
        assert len(row["description"].split()) >= 10, identifier
        assert "заводск" not in row["description"].casefold(), identifier
        assert row["hardware"] in HARDWARE and type(row["low_memory_trial"]) is bool, identifier
        for key in ("vram", "ram"):
            low, high = row[key]
            assert type(low) is int and type(high) is int and 0 < low <= high, (identifier, key)
        for role in row["roles"].values():
            quality = role["quality"]
            assert type(quality) is int and 1 <= quality <= 4 or quality in ("special", "unknown"), identifier


def test_quality_and_format_caveats_stay_separate(profiles):
    for identifier, (_, role) in AUDIO.items():
        assert profiles[identifier]["roles"][role]["quality"] == "unknown"
    assert profiles["sensenova_u1_5_8b_mot"]["roles"]["image"]["quality"] == "unknown"
    assert profiles["infinitetalk"]["roles"]["lipsync"]["quality"] == "special"
    assert profiles["minimax_h3_fl2va"]["roles"]["image"]["quality"] == 2
    assert profiles["minimax_h3_fl2va"]["roles"]["video"]["quality"] == 4
    assert not profiles["minimax_h3_fl2va"]["low_memory_trial"]

    fp4 = profiles["z_image_nunchaku_r128_fp4"]
    int4 = profiles["z_image_nunchaku_r256_int4"]
    assert fp4["hardware"] == "native-fp4" and "Blackwell" in fp4["warning"]
    assert not fp4["low_memory_trial"]
    assert int4["hardware"] == "int4" and "Turing" in int4["warning"]
    assert int4["low_memory_trial"]


@pytest.mark.parametrize(("identifier", "details"), [
    ("flux2_klein_4b", ("4 шага", "дистиллированная")),
    ("flux2_klein_base_4b", ("30 шаг", "без дистилляции")),
    ("hunyuan_1_5_480_i2v", ("480p", "30 шаг")),
    ("hunyuan_1_5_480_i2v_step_distilled", ("480p", "8 шаг")),
    ("z_image", ("8 шаг", "Turbo")),
    ("z_image_base", ("30 шаг", "негативного промпта")),
    ("z_image_twinflow_turbo", ("2 шага", "Turbo")),
    ("ltx2_22B_1_1", ("второй стадии", "LoRA 1.1")),
    ("ltx2_22B_distilled_1_1", ("HDR", "8 шаг")),
    ("ltx2_22B_distilled_gguf_q4_k_m", ("Q4_K_M", "Компоненты связи аудио и видео")),
    ("ltx2_22B_distilled_gguf_q6_k", ("Q6_K", "больше точности")),
    ("ltx2_22B_distilled_gguf_q8_0", ("Q8_0", "крупнее")),
    ("minimax_h3_fl2va_pruned_pdd", ("20B", "8 проходов", "кадров")),
    ("minimax_h3_ref2va", ("33B", "референсам")),
    ("minimax_h3_vdn", ("оконное и линейное", "Triton")),
])
def test_variants_describe_their_own_distinctions(profiles, identifier, details):
    assert all(part in profiles[identifier]["description"] for part in details)
