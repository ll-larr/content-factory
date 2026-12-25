"""Офлайн-проверка запросов и тарифов подборки WaveSpeed от 24.12.2026."""
from decimal import Decimal
from pathlib import Path

import pytest

from factory.providers.wavespeed import WaveSpeedError, WaveSpeedProvider
from factory.providers.wavespeed_contract import resolve_contract


KNOWLEDGE = Path(__file__).resolve().parents[1] / "knowledge"
API = "https://api.wavespeed.ai/api/v3"
START = "https://example.invalid/start.png"
END = "https://example.invalid/end.png"
REFS = [f"https://example.invalid/ref-{index}.png" for index in range(1, 4)]
PROMPT = "The green cube rotates slowly."


@pytest.fixture
def wave(monkeypatch):
    provider = WaveSpeedProvider(KNOWLEDGE)
    calls = []

    def request(method, url, *, json_body):
        calls.append((method, url, json_body))
        return {"data": {"id": "offline-test"}}

    monkeypatch.setattr(provider, "_request", request)
    monkeypatch.setenv("WAVESPEED_API_KEY", "offline-test-key")
    return provider, calls


IMAGE_CASES = {
    "nano_banana_3": ("google/nano-banana-3", True, {}, "0.036", "0.0414"),
    "gpt_image_2_6_sunburst": ("openai/gpt-image-2.6-sunburst", True,
                               {"quality": "max"}, "0.225", "0.2655"),
    "mai_image_2_7": ("microsoft/mai-image-2.7", True, {}, "0.07", "0.0596"),
    "gpt_image_2_5_sunburst": ("openai/gpt-image-2.5-sunburst", True,
                               {"quality": "max"}, "0.36", "0.405"),
    "kling_image_4_0": ("kwaivgi/kling-image-v4.0", True, {"resolution": "2k"}, "0.063", "0.072"),
    "flux_image_3_1": ("black-forest-labs/flux-3.1-image", True,
                      {"mode": "quality", "output_format": "png"}, "0.03", "0.03"),
    "seedream_5_5": ("bytedance/seedream-v5.5", False, {}, "0.019", "0.0418"),
    "muse_image_2": ("meta/muse-image-2", True, {"output_format": "png"}, "0.01", "0.01"),
    "ideogram_4_6": ("ideogram-ai/ideogram-v4.6", False, {"quality": "high"}, "0.1", "0.22"),
    "krea_3": ("krea/v3", True, {"model": "berry"}, "0.026368", "0.105469"),
}


@pytest.mark.parametrize("model", IMAGE_CASES)
@pytest.mark.parametrize("with_refs,aspect", [(False, "16:9"), (True, "9:16")])
def test_image_paths_payload_and_price(wave, model, with_refs, aspect):
    provider, calls = wave
    prefix, text_suffix, options, text_price, edit_price = IMAGE_CASES[model]
    params = {"prompt": PROMPT, "resolution": "720p", "aspect_ratio": aspect,
              "refs": REFS if with_refs else [], "duration": 30}
    expected = {"prompt": PROMPT, "aspect_ratio": aspect, "resolution": "1k", **options}
    if model == "krea_3":
        del expected["aspect_ratio"], expected["resolution"]
        expected["size"] = "720*1280" if with_refs else "1280*720"
    if with_refs:
        path = prefix + "/edit"
        if model == "ideogram_4_6":
            expected.update(image=REFS[0], reference_images=REFS[1:])
        else:
            expected["images"] = REFS
        if model == "mai_image_2_7":
            del expected["aspect_ratio"], expected["resolution"]
    else:
        path = prefix + ("/text-to-image" if text_suffix else "")

    card = provider._card(model)
    assert card["status"] == "catalog"
    assert provider.preflight_problems(model, params) == []
    expected_price = Decimal(edit_price if with_refs else text_price)
    assert resolve_contract(card, params).estimate() == expected_price
    assert provider.estimate(model, params) == pytest.approx(float(expected_price))
    assert calls == []
    assert provider.submit(model, params) == "offline-test"
    assert calls == [("POST", f"{API}/{path}", expected)]


VIDEO_CASES = {
    "seedance_2_6": ("bytedance/seedance-2.6", "720p", {"resolution": "720p", "generate_audio": False},
                     (4, 30), "1.71", True),
    "kling_4_5_preview": ("kwaivgi/kling-v4.5-preview", "1080p", {"resolution": "1080p"},
                          (3, 45), "1.1685", True),
    "muse_video_2": ("meta/muse-video-2", "720p", {"aspect_ratio": "9:16"},
                     (4, 30), "0.4", False),
    "pixverse_7": ("pixverse/pixverse-v7", "720p", {"resolution": "720p", "generate_audio": False},
                   (3, 60), "0.4", False),
    "kling_4_0": ("kwaivgi/kling-v4.0", "720p", {"resolution": "720p", "aspect_ratio": "9:16"},
                  (3, 30), "0.7065", True),
    "happywan": ("alibaba/happywan", "720p",
                 {"resolution": "720p", "aspect_ratio": "9:16", "generate_audio": False},
                 (2, 45), "0.475", True),
    "vidu_q4": ("vidu/q4", "720p", {"resolution": "720p", "generate_audio": False},
                (3, 16), "0.4", True),
    "magi_2": ("sand-ai/magi-2", "1080p", {"aspect_ratio": "9:16", "generate_audio": False},
               (4, 30), "0.4", True),
    "minimax_hailuo": ("wavespeed-ai/minimax-h3", "720p", {"resolution": "768p"},
                       (3, 15), "0.2", True),
    "gemini_omni_1_2_flash": ("google/gemini-omni-1.2-flash", "720p",
                              {"resolution": "720p", "aspect_ratio": "9:16"},
                              (3, 15), "0.35", True),
}


@pytest.mark.parametrize("model", VIDEO_CASES)
def test_video_paths_payload_grids_and_price(wave, model):
    provider, calls = wave
    prefix, resolution, options, (minimum, maximum), quoted, supports_end = VIDEO_CASES[model]
    card = provider._card(model)
    params = {"prompt": PROMPT, "resolution": resolution, "aspect_ratio": "9:16",
              "start_frame": START, "duration": 5, "fps": 30}
    expected = {"prompt": PROMPT, "duration": 5, "image": START, **options}
    path = prefix + "/image-to-video"

    assert card["status"] == "catalog"
    assert provider.preflight_problems(model, params) == []
    assert resolve_contract(card, params).estimate() == Decimal(quoted)
    for length in (minimum, maximum):
        plan = resolve_contract(card, dict(params, duration=length))
        assert plan.fields["duration"] == length
        assert plan.estimate() == Decimal(quoted) * length / 5
    for length in (minimum - 1, maximum + 1, 5.5):
        with pytest.raises(WaveSpeedError, match="длительность"):
            resolve_contract(card, dict(params, duration=length))
    assert calls == []
    assert provider.submit(model, params) == "offline-test"
    assert calls.pop() == ("POST", f"{API}/{path}", expected)

    params["end_frame"] = END
    if supports_end:
        expected["last_image"] = END
        if model == "vidu_q4":
            path = prefix + "/start-end-to-video"
            expected["aspect_ratio"] = "9:16"
        provider.submit(model, params)
        assert calls.pop() == ("POST", f"{API}/{path}", expected)
    else:
        assert any("конечный кадр" in problem for problem in provider.preflight_problems(model, params))
        with pytest.raises(WaveSpeedError, match="конечный кадр"):
            provider.submit(model, params)
    assert calls == []


@pytest.mark.parametrize("model,field,opening,max_refs,price", [
    ("seedance_2_6", "reference_images", "@Image 1", 29, "1.71"),
    ("muse_video_2", "reference_images", "@Image1", 19, "0.4"),
    ("vidu_q4", "images", "@1", 14, "0.4"),
])
def test_video_references_prepend_first_frame_and_select_the_correct_endpoint(
        wave, model, field, opening, max_refs, price):
    provider, calls = wave
    params = {"prompt": PROMPT, "resolution": "720p", "aspect_ratio": "9:16",
              "start_frame": START, "refs": REFS, "duration": 5}
    card = provider._card(model)
    assert card["providers"]["wavespeed"]["max_refs"] == max_refs
    assert provider.preflight_problems(model, params) == []
    assert resolve_contract(card, params).estimate() == Decimal(price)
    assert provider.submit(model, params) == "offline-test"
    prefix = VIDEO_CASES[model][0]
    expected = {"prompt": f"Start the shot with the framing and composition of {opening}.\n{PROMPT}",
                "duration": 5, "aspect_ratio": "9:16", field: [START, *REFS]}
    if model != "muse_video_2":
        expected.update(resolution="720p", generate_audio=False)
    assert calls.pop() == ("POST", f"{API}/{prefix}/reference-to-video", expected)
    assert provider.preflight_problems(model, dict(params, refs=[REFS[0]] * max_refs)) == []
    with pytest.raises(WaveSpeedError, match="референсов"):
        provider.submit(model, dict(params, refs=[REFS[0]] * (max_refs + 1)))
    with pytest.raises(WaveSpeedError, match="конечный кадр"):
        provider.submit(model, dict(params, end_frame=END))
    with pytest.raises(WaveSpeedError, match="стартовый кадр"):
        provider.submit(model, dict(params, start_frame=None))
    assert calls == []


@pytest.mark.parametrize("model,params,match", [
    ("kling_4_5_preview", {"resolution": "720p"}, "разрешение"),
    ("muse_video_2", {"resolution": "1080p"}, "разрешение"),
    ("magi_2", {"resolution": "720p"}, "разрешение"),
    ("vidu_q4", {"duration": 16, "end_frame": END}, "длительность"),
    ("vidu_q4", {"resolution": "540p", "end_frame": END}, "разрешение"),
    ("magi_2", {"refs": REFS}, "референсы"),
    ("ideogram_4_6", {"refs": REFS * 2}, "референсов"),
    ("ideogram_4_6", {"tier": "very_low", "resolution": "4k"}, "качество"),
    ("ideogram_4_6", {"resolution": "720x1280", "aspect_ratio": "16:9"}, "соответствует 9:16"),
])
def test_preflight_and_estimate_reject_unsupported_requests(wave, model, params, match):
    provider, calls = wave
    assert any(match in problem for problem in provider.preflight_problems(model, params))
    with pytest.raises(WaveSpeedError, match=match):
        provider.estimate(model, params)
    assert calls == []


@pytest.mark.parametrize("size,preset,aspect", [
    ("1280x720", "720p", "16:9"), ("720x1280", "720p", "9:16"),
    ("1920x1080", "1080p", "16:9"), ("1080x1920", "1080p", "9:16"),
])
@pytest.mark.parametrize("model", ["krea_3", "nano_banana_3", "happywan"])
def test_exact_project_size_matches_preset(wave, model, size, preset, aspect):
    provider, calls = wave
    card = provider._card(model)
    exact = resolve_contract(card, {"resolution": size})
    equivalent = resolve_contract(card, {"resolution": preset, "aspect_ratio": aspect})
    assert exact.fields == equivalent.fields
    assert exact.estimate() == equivalent.estimate()
    assert calls == []


def test_tier_and_higher_video_resolution_use_actual_rates(wave):
    provider, calls = wave
    assert provider.estimate("gpt_image_2_6_sunburst", {"tier": "medium", "refs": REFS}) == pytest.approx(0.0855)
    assert provider.estimate("ideogram_4_6", {"resolution": "1080p", "refs": REFS}) == pytest.approx(0.22)
    assert provider.estimate("seedance_2_6", {"resolution": "1080p", "duration": 10}) == pytest.approx(8.55)
    assert provider.estimate("kling_4_5_preview", {"resolution": "480p", "duration": 5}) == pytest.approx(0.3135)
    assert provider.estimate("minimax_hailuo", {"resolution": "1080p", "duration": 5}) == pytest.approx(0.4)
    assert calls == []


def test_submit_encodes_local_ideogram_primary_reference_as_a_single_image(wave, tmp_path):
    provider, calls = wave
    file = tmp_path / "ref.png"
    params = {"prompt": PROMPT, "refs": [file]}
    assert provider.preflight_problems("ideogram_4_6", params) == []
    file.write_bytes(b"PNG")
    provider.submit("ideogram_4_6", params)
    body = calls.pop()[2]
    assert body["image"] == "data:image/png;base64,UE5H"
    assert "reference_images" not in body
    assert "images" not in body
