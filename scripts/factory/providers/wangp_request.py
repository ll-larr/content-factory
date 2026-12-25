"""Проверка и перевод одной операции в параметры WanGP Python API."""
from __future__ import annotations

from fractions import Fraction
import json
import math
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import subprocess
import sys
from types import ModuleType
import wave


try:
    from .local_state import attempt_key, digest, file_digest
    from .media_input import IMAGE_FORMATS, local_input_options
except ImportError:  # Отдельный процесс WanGP импортирует модули из каталога providers.
    from local_state import attempt_key, digest, file_digest
    from media_input import IMAGE_FORMATS, local_input_options


_FORMATS = {**IMAGE_FORMATS, ".mp4": "mov,mp4,m4a,3gp,3g2,mj2", ".wav": "wav"}
TEXT_AUDIO_ROLES = frozenset({"tts", "music", "sfx"})
_PRESETS = {"480p": (832, 480), "720p": (1280, 720), "1080p": (1920, 1080)}
_SAFE_DEFAULTS = {"settings_version", "seed", "negative_prompt", "num_inference_steps", "sample_solver",
                  "guidance_scale", "guidance2_scale", "guidance3_scale", "guidance_phases", "flow_shift",
                  "audio_guidance_scale", "embedded_guidance_scale", "sliding_window_size",
                  "sliding_window_overlap", "denoising_strength", "model_mode", "custom_settings"}


def result_source(state: Path, source: Path, attempt_id: str, extension: str) -> Path:
    """Принять единственный файл, именованный WanGP для этой попытки."""
    attempt_key(attempt_id)
    try:
        root = state.resolve() / "media"
        path = source.resolve()
    except (OSError, RuntimeError):
        raise RequestError("Не удалось проверить путь выходного файла WanGP") from None
    formats = IMAGE_FORMATS if extension == ".png" else {extension} & {".mp4", ".wav"}
    stem = rf"cf-{re.escape(attempt_id)}(?:\((?:[2-9]|[1-9]\d+)\))?"
    if (source.is_symlink() or path.parent != root or path.suffix.lower() not in formats
            or not re.fullmatch(stem, path.stem)):
        raise RequestError("Выходной файл WanGP не относится к этой попытке или имеет неожиданный тип")
    return path


def recover_record(state: Path, record_path: Path, record: dict) -> dict:
    if record["status"] == "queued":
        return {**record, "status": "cancelled", "phase": "cancelled",
                "error": "WanGP остановлен до начала задания. Для новой попытки нужен отдельный запуск"}
    receipt = _dict(record.get("result_receipt"))
    sha = receipt.get("sha256")
    try:
        relative = Path(receipt["source"])
        if relative.anchor or not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{64}", sha):
            raise ValueError
        constraints = record["prepared"]["media_constraints"]
        preference = constraints["extension"]
        source = result_source(state, state / relative, record["attempt_id"], preference)
        staged = record_path.with_suffix(source.suffix.lower())
        for path in (staged, source):
            try:
                if path.is_symlink() or not path.is_file() or file_digest(path) != sha:
                    continue
                if preference == ".wav":
                    _check_wav(path, constraints)
            except (OSError, RequestError):
                continue
            return {**record, "status": "completed", "phase": "ready", "sha256": sha,
                    "output": path.relative_to(state).as_posix()}
    except (OSError, KeyError, TypeError, ValueError):
        pass
    return {**record, "status": "unknown", "error": "Процесс WanGP прервался без подтверждения результата"}


class RequestError(ValueError):
    pass


def _check_wav(path: Path, constraints: dict) -> None:
    # WanGP 13.141 пишет PCM WAV. Читаем семплы целиком, чтобы обнаружить короткий блок данных.
    try:
        with wave.open(str(path), "rb") as sample:
            rate, frames = sample.getframerate(), sample.getnframes()
            channels, width = sample.getnchannels(), sample.getsampwidth()
            if min(rate, frames, channels, width) <= 0:
                raise ValueError
            remaining = frames
            while remaining:
                count = min(remaining, 65536)
                if len(sample.readframes(count)) != count * width * channels:
                    raise ValueError
                remaining -= count
    except (OSError, ValueError, wave.Error, EOFError):
        raise RequestError("WanGP вернул пустой или повреждённый WAV") from None
    duration = frames / rate
    if not constraints.get("min_duration_s", 0) <= duration <= constraints.get("max_duration_s", math.inf):
        raise RequestError(f"Длительность WAV ({duration:.3f} с) отличается от согласованной")


def check_result(path: Path, constraints: dict) -> None:
    extension = constraints["extension"]
    if extension == ".wav":
        _check_wav(path, constraints)
    else:
        _facts(path, "image" if extension == ".png" else "video")


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _number(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _choices(spec) -> list[str]:
    if isinstance(spec, dict):
        return list(dict.fromkeys(_choices(spec.get("choices")) + _choices(spec.get("selection"))))
    if not isinstance(spec, (list, tuple)):
        return []
    rows = [item[-1] if isinstance(item, (list, tuple)) and item else item for item in spec]
    return [value for value in rows if isinstance(value, str)]


def _single_audio_mode(definition: dict) -> str:
    if definition.get("multi_speakers_only"):
        return ""
    sources = definition.get("audio_prompt_type_sources")
    if (sources is None or isinstance(sources, dict) and not ({"selection", "choices"} & sources.keys())) \
            and definition.get("any_audio_prompt") is True:
        return "A"
    available = _choices(sources)
    return next((mode for mode in ("A", "AL") if mode in available), "")


def _fps(meta: dict, definition: dict):
    value = meta.get("fps")
    return value if _number(value) and value > 0 else definition.get("fps")


def _text_audio_role(meta: dict, definition: dict) -> str | None:
    if definition.get("audio_only") is not True:
        return None
    base = meta.get("base_model_type")
    if (base == "qwen3_tts_customvoice" and not definition.get("any_audio_prompt")
            and _choices(definition.get("model_modes"))):
        return "tts"
    if base == "stable_audio3_small" and "" in _choices(definition.get("audio_prompt_type_sources")):
        return {"small-music": "music", "small-sfx": "sfx"}.get(definition.get("stable_audio3_model_id"))
    return None


def capabilities(meta: dict, definition: dict | None = None) -> dict:
    definition = definition or {}
    media = _dict(meta.get("media_inputs"))
    image = _dict(media.get("image"))
    video = _dict(media.get("video"))
    audio = _dict(media.get("audio"))
    infinite = meta.get("base_model_type") == "infinitetalk"
    result = {"supports_start_frame": image.get("start") is True,
              "supports_end_frame": image.get("end") is True,
              "supports_refs": image.get("reference") is True,
              "supports_audio_input": audio.get("prompt") is True and bool(_single_audio_mode(definition)),
              "supports_video_input": video.get("control") is True,
              "supports_lora": definition.get("no_lora") is not True,
              "max_loras": definition.get("max_loras", 1)}
    if infinite and result["supports_refs"] and "KI" in _choices(definition.get("guide_custom_choices")):
        result["supports_start_frame"] = True  # Wan Handler направляет старт в image_refs для gen_video_with_speech.
    audio_role = _text_audio_role(meta, definition)
    if audio_role:
        result["supports_lora"] = result["supports_lora"] and definition.get("enabled_audio_lora") is True
        if audio_role == "tts":
            result.update(voices=_choices(definition.get("model_modes")), supports_direction=True)
    fps = _fps(meta, definition)
    if _number(fps) and fps > 0:
        result["fps"] = fps
    outputs = meta.get("main_output")
    if isinstance(outputs, (str, list, tuple)) and "video" in outputs:
        for key in ("frames_minimum", "frames_steps", "frames_offset", "frames_selection_maximum"):
            value = definition.get(key, 1 if key == "frames_offset" else meta.get(key))
            if type(value) is int:
                result[key] = value
    return result


def roles(meta: dict, caps: dict, definition: dict) -> list[str]:
    outputs = meta.get("main_output") or []
    if isinstance(outputs, str):
        outputs = [outputs]
    if not isinstance(outputs, (list, tuple)):
        return []
    result = ["image"] if "image" in outputs else []
    if "video" in outputs and caps["supports_start_frame"]:
        result.append("video")
    if ("video" in outputs and meta.get("base_model_type") == "infinitetalk"
            and caps["supports_video_input"] and caps["supports_audio_input"]
            and "GUV" in _choices(definition.get("guide_custom_choices"))):
        result.append("lipsync")
    if "audio" in outputs and (audio_role := _text_audio_role(meta, definition)):
        result.append(audio_role)
    return result


def _loaded_wgp(root: Path) -> ModuleType | None:
    module = sys.modules.get("wgp")
    if isinstance(module, ModuleType):
        origin = Path(vars(module).get("__file__") or "")
        if origin.is_absolute() and origin.resolve() == root.resolve() / "wgp.py":
            return module
    return None


def _partial_reason(missing) -> str:
    reason = "Неполный комплект файлов модели WanGP"
    if not isinstance(missing, (list, tuple)) or not missing:
        return reason
    names = [PureWindowsPath(path).name for path in missing if isinstance(path, str)]
    safe_names = dict.fromkeys(name for name in names if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,95}", name))
    examples = ", ".join(list(safe_names)[:3])
    detail = f" ({examples})" if examples else ""
    return f"{reason}. Отсутствует {len(missing)} из проверенных файлов{detail}"


def _runtime_availability(root: Path, meta: dict, definition: dict) -> tuple[str, str | None]:
    runtime = _loaded_wgp(root)
    audio = _text_audio_role(meta, definition) is not None
    config = _dict(getattr(runtime, "server_config", None))
    if audio and config.get("audio_stand_alone_output_codec", "wav") != "wav":
        return "unavailable", "В настройках вывода аудио WanGP требуется формат WAV"
    get_handler = getattr(runtime, "get_model_handler", None)
    if not callable(get_handler):
        return "available", None
    checking_assets = audio
    unconfirmed = "unknown", "Наличие всех локальных компонентов модели WanGP не подтверждено"
    try:
        handler = get_handler(meta["model_type"])
        checking_assets = audio or getattr(handler, "__module__", None) == "models.wan.wan_handler"
        query_files = getattr(handler, "query_model_files", None)
        if not checking_assets or not callable(query_files):
            return unconfirmed if audio else ("available", None)
        # В 13.141 индикатор модели не сканирует эти вспомогательные файлы.
        try:
            from shared.utils.download import download_def_missing_files
        except ImportError:
            return unconfirmed if audio else ("available", None)  # Совместимость со старым WanGP.
        assets = query_files(lambda name: [os.path.basename(name)] if name else [],
                             meta["base_model_type"], definition)
        if audio and not assets:
            return unconfirmed
        if missing := download_def_missing_files(assets):
            return "partial", _partial_reason(missing)
    except Exception:
        if checking_assets:
            return unconfirmed
    return "available", None


def model_availability(value, root: Path, meta: dict, definition: dict) -> dict:
    info = _dict(value)
    state = info.get("status")
    if state == "available" and info.get("available") is True and not info.get("missing_files"):
        state, reason = _runtime_availability(root, meta, definition)
    elif state == "missing":
        reason = "Файлы модели WanGP отсутствуют"
    elif state == "partial" or info.get("missing_files"):
        state, reason = "partial", _partial_reason(info.get("missing_files"))
    else:
        state, reason = "unknown", "Наличие обязательных файлов модели WanGP не подтверждено"
    return {"available": state == "available", "availability_status": state, "reason": reason}


def _facts(file: Path, expected: str) -> dict:
    formats = IMAGE_FORMATS if expected == "image" else {".mp4": _FORMATS[".mp4"]} if expected == "video" else {".wav": "wav"}
    suffix = file.suffix.lower()
    if suffix not in formats or not file.is_absolute() or not file.is_file():
        raise RequestError(f"Требуется читаемый локальный файл роли {expected}")
    try:
        constraints = local_input_options(file, formats[suffix])
        done = subprocess.run(["ffprobe", "-v", "error", *constraints, "-show_streams",
                               "-show_format", "-of", "json", str(file)],
                              capture_output=True, check=True, timeout=15)
        data = json.loads(done.stdout)
        codec = "audio" if expected == "audio" else "video"
        stream = next(row for row in data["streams"] if row["codec_type"] == codec)
        seconds = float(stream.get("duration") or data["format"].get("duration", 0))
        if expected != "image" and (not math.isfinite(seconds) or seconds <= 0):
            raise ValueError
        if expected != "audio" and any(type(stream.get(key)) is not int or stream[key] <= 0
                                       for key in ("width", "height")):
            raise ValueError
        return {**stream, "duration_s": seconds}
    except FileNotFoundError:
        raise RequestError("Установите локальный ffprobe для проверки входов WanGP") from None
    except (OSError, KeyError, ValueError, StopIteration, subprocess.SubprocessError):
        raise RequestError(f"Не удалось проверить файл роли {expected}") from None


def _dimensions(params: dict, definition: dict, meta: dict, source: dict | None) -> tuple[int, int]:
    chosen = params.get("resolution")
    aspect = params.get("aspect_ratio")
    if "width" in params or "height" in params:
        width, height = params.get("width"), params.get("height")
    elif isinstance(chosen, str) and chosen in _PRESETS:
        width, height = _PRESETS[chosen]
        if aspect == "9:16":
            width, height = height, width
    elif isinstance(chosen, str) and re.fullmatch(r"\d+x\d+", chosen):
        width, height = map(int, chosen.split("x"))
    elif source and chosen is None:
        width, height = source.get("width"), source.get("height")
    else:
        raise RequestError("Задайте точный размер кадра WanGP в формате ШИРИНАxВЫСОТА")
    if any(type(size) is not int or size <= 0 for size in (width, height)):
        raise RequestError("Ширина и высота должны быть положительными целыми числами")
    block = definition.get("vae_block_size", 16)
    if type(block) is not int or block <= 0:
        raise RequestError("WanGP: не подтверждён шаг сетки размеров модели")
    if width % block or height % block:
        raise RequestError(f"Размер {width}x{height} не попадает в сетку {block} пикселей. "
                         "Подтвердите совместимые ширину и высоту")
    locked = definition.get("lock_resolutions") is True
    presets = meta.get("allowed_resolutions") or _choices(definition.get("resolutions"))
    if locked and (not isinstance(presets, list) or f"{width}x{height}" not in presets):
        raise RequestError(f"Размер {width}x{height} отсутствует в разрешённых размерах модели")
    for axis, value in (("width", width), ("height", height)):
        limit = definition.get(f"max_{axis}")
        if _number(limit) and limit > 0 and value > limit:
            raise RequestError(f"Размер {width}x{height} превышает ограничение {axis}={limit:g}")
    if (aspect == "16:9" and width <= height) or (aspect == "9:16" and width >= height):
        raise RequestError(f"Размер {width}x{height} не соответствует ориентации {aspect}")
    if source and not locked:
        w, h = source["width"], source["height"]
        scale = math.sqrt(width * height / (w * h))
        fit = (round(scale * w / block) * block, round(scale * h / block) * block)
        if fit != (width, height):
            raise RequestError(f"Источник {w}x{h} изменит размер {width}x{height} примерно до "
                             f"{fit[0]}x{fit[1]}. Согласуйте вход или размер до запуска")
    return width, height


def _timing(params: dict, meta: dict, definition: dict, clip: dict | None) -> tuple[float, int, float]:
    try:
        source_fps = float(Fraction(clip["avg_frame_rate"])) if clip else None
    except (ValueError, KeyError, TypeError, ZeroDivisionError):
        raise RequestError("Не удалось измерить FPS исходного MP4") from None
    fps = params.get("fps", source_fps if clip else _fps(meta, definition))
    count = params.get("num_frames")
    if clip and count is None:
        count = int(clip.get("nb_frames") or round(clip["duration_s"] * source_fps))
    minimum = definition.get("frames_minimum", meta.get("frames_minimum") or 5)
    step = definition.get("frames_steps", meta.get("frames_steps") or 4)
    offset = definition.get("frames_offset", 1)
    if not _number(fps) or fps <= 0 or type(count) is not int or count < 1:
        raise RequestError("Подтвердите FPS и целое число кадров видео")
    if not all(type(value) is int for value in (minimum, step, offset)) or step < 1:
        raise RequestError("WanGP: не удалось подтвердить сетку количества кадров модели")
    if count < minimum or (count - offset) % step:
        next_count = max(count, minimum)
        next_count += (offset - next_count) % step
        raise RequestError(f"{count} кадров несовместимы с шагом {step} и смещением {offset}. "
                         f"Ближайшее большее допустимое число — {next_count}")
    maximum = definition.get("frames_selection_maximum")
    if maximum is None and not meta.get("sliding_window"):
        maximum = meta.get("frames_maximum")
    if _number(maximum) and maximum > 0 and count > maximum:
        raise RequestError(f"Модель допускает до {maximum:g} кадров, в плане {count}")
    duration = count / fps
    planned = params.get("duration", clip["duration_s"] if clip else duration)
    if not _number(planned) or abs(float(planned) - duration) > (0.5 / fps + 1e-6):
        raise RequestError(f"{count} кадров при {fps:g} FPS дают {duration:.3f} с. Согласуйте длительность")
    if clip and (abs(source_fps - fps) > 1e-6 or abs(clip["duration_s"] - duration) > 0.5 / fps):
        raise RequestError("При липсинке сохраните исходные FPS и длительность MP4")
    return fps, count, duration


def lora_collection(session, model: str, root: Path) -> Path:
    """Определить каталог модели по уже открытой сессии WanGP."""
    try:
        get_dir = getattr(session, "get_lora_dir", None)
        if get_dir is None:
            # В этой версии list_loras использует уже загруженный wgp.py.
            get_dir = getattr(_loaded_wgp(root), "get_lora_dir", None)
        if not callable(get_dir):
            raise ValueError
        directory = os.fspath(get_dir(model))
        if not isinstance(directory, str) or not directory.strip():
            raise ValueError
        return (root / directory).resolve()
    except Exception:
        raise RequestError("WanGP не подтвердил каталог LoRA для выбранной модели") from None


def _loras(session, model: str, root: Path, library: Path | None, entries, limit: int) -> tuple[list, str, dict]:
    if not entries:
        return [], "", {}
    if not isinstance(entries, list) or type(limit) is not int or len(entries) > limit or library is None:
        raise RequestError("Проверьте каталог и допустимое количество LoRA для выбранной модели")
    available = _dict(session.list_loras(model))
    if available.get("supported") is not True:
        raise RequestError("WanGP не подтверждает поддержку LoRA для выбранной модели")
    collection = lora_collection(session, model, root)
    declared = available.get("loras")
    known_files = None
    if "loras" in available:
        if not isinstance(declared, list) or not all(isinstance(value, str) for value in declared):
            raise RequestError("WanGP не подтвердил перечень LoRA для выбранной модели")
        known_files = {(collection / value).resolve() for value in declared}
    names, weights, hashes = [], [], {}
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("file"), str):
            raise RequestError("Укажите файл и параметры каждой LoRA")
        relative = Path(entry.get("file", ""))
        path = (library / relative).resolve()
        if (relative.anchor or not path.is_relative_to(library) or not path.is_relative_to(collection)
                or path.suffix.lower() not in {".sft", ".safetensors"} or not path.is_file()):
            raise RequestError("Файл LoRA должен находиться в локальной коллекции выбранной модели")
        if known_files is not None and path not in known_files:
            raise RequestError("Файл LoRA отсутствует в списке выбранной модели")
        weight = entry.get("strength")
        if not _number(weight) or not 0 <= weight <= 2:
            raise RequestError("Укажите подтверждённый множитель LoRA от 0 до 2")
        actual = file_digest(path)
        if entry.get("sha256") != actual:
            raise RequestError("Файл LoRA изменился. Подтвердите новую версию и контрольную сумму")
        names.append(path.relative_to(collection).as_posix())
        weights.append(f"{weight:g}")
        hashes[names[-1]] = actual
    return names, " ".join(weights), hashes


def _prepare_audio(plan: dict, pending: dict, role: str, caps: dict, defaults: dict,
                   definition: dict, settings: dict) -> dict:
    if any(plan.get(field) or pending.get(field) for field in ("start_frame", "end_frame", "video", "audio", "refs")):
        raise RequestError("Для выбранного аудиорежима передайте только текстовые входы")
    if plan.get("response_format", "wav") != "wav":
        raise RequestError("Аудиозадание WanGP требует формат WAV")
    is_speech = role == "tts"
    prompt = plan.get("input" if is_speech else "prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise RequestError("Введите текст реплики" if is_speech else "Укажите подсказку для звуковой дорожки")
    settings.update(prompt=prompt, multi_prompts_gen_type="FG", video_length=0)
    if is_speech:
        voice = plan.get("voice")
        if voice not in caps["voices"]:
            raise RequestError("Выберите точный пресет голоса Qwen3 Custom Voice")
        instructions = plan.get("instructions", "")
        if not isinstance(instructions, str):
            raise RequestError("Введите ремарку к реплике отдельным текстом")
        settings.update(model_mode=voice, alt_prompt=instructions)
        for key in ("temperature", "top_k"):
            if key in defaults:
                settings[key] = defaults[key]
    else:
        if "negative_prompt" in plan:
            if not isinstance(plan["negative_prompt"], str):
                raise RequestError("Отрицательная подсказка должна быть текстом")
            settings["negative_prompt"] = plan["negative_prompt"]
        # SageAttention искажает короткие окна декодера SAME-S у Stable Audio 3 Small.
        settings.update(alt_prompt="", override_attention="sdpa")
    limits = _dict(definition.get("duration_slider"))
    minimum, maximum = limits.get("min"), limits.get("max")
    if not _number(minimum) or not _number(maximum) or not 0 < minimum <= maximum:
        raise RequestError("WanGP не подтвердил ограничения длительности аудио")
    duration = plan.get("duration", defaults.get("duration_seconds") if is_speech else None)
    if not _number(duration) or not minimum <= duration <= maximum:
        raise RequestError(f"Укажите длительность от {minimum:g} до {maximum:g} с для выбранной аудиомодели")
    settings["duration_seconds"] = duration
    if "seed" in plan:
        seed = plan["seed"]
        if type(seed) is not int or seed < -1:
            raise RequestError("Укажите целое начальное число WanGP или -1 для случайного")
        settings["seed"] = seed
    constraints = {"extension": ".wav"}
    if not is_speech:
        # Stable Audio обрезает до заданного числа семплов.
        constraints.update(min_duration_s=duration - 0.01, max_duration_s=duration + 0.01)
    elif "duration" in plan:
        # У Qwen3 это предел по токенам речи. Допускаем округление одного шага кодека.
        constraints["max_duration_s"] = duration + 0.1
    return constraints


def prepare_request(session, root: Path, library: Path | None, state: Path,
                    version: str, unit: dict, attempt_id: str, *, validate_resolution=None) -> dict:
    model, role = unit.get("model"), unit.get("role")
    attempt_key(attempt_id)
    if not isinstance(model, str) or not model.strip():
        raise RequestError("Выберите точную модель WanGP для этой роли")
    schema = _dict(session.get_model_schema(model))
    meta = _dict(schema.get("metadata"))
    if meta.get("model_type") != model:
        raise RequestError("Модель отсутствует в каталоге установленного WanGP")
    definition = _dict(session.get_model_def(model))
    caps = capabilities(meta, definition)
    if role not in roles(meta, caps, definition):
        raise RequestError(f"Модель WanGP не подтверждает роль {role}. Выберите совместимую пару")
    availability = model_availability(session.get_model_availability(model), root, meta, definition)
    if not availability["available"]:
        reason = availability["reason"]
        if availability["availability_status"] == "partial":
            detail = reason[0].lower() + reason[1:]
            raise RequestError(f"WanGP/{model} ({role}): {detail}. "
                               "Откройте модель в WanGP и проверьте установку её весов и компонентов")
        raise RequestError(reason)
    defaults = _dict(session.get_default_settings(model))
    plan = _dict(unit.get("params"))
    declared_version = definition.get("version") or version
    if unit.get("version") not in (None, declared_version):
        raise RequestError("Версия выбранной модели изменилась. Обновите выбор в проекте")
    settings = {key: defaults[key] for key in _SAFE_DEFAULTS if key in defaults}
    settings.update(model_type=model, image_mode=1 if role == "image" else 0,
                    image_prompt_type="", video_prompt_type="", audio_prompt_type="",
                    prompt_enhancer="", repeat_generation=1, batch_size=1,
                    output_filename=f"cf-{attempt_id}")
    input_hashes = {}
    checking_future = attempt_id == "preflight" and "pending_media" in unit
    pending = _dict(unit.get("pending_media")) if checking_future else {}

    def finalize(constraints):
        if plan.get("lora") and not caps["supports_lora"]:
            raise RequestError("Модель не поддерживает выбранные LoRA")
        adapters, weights, lora_hashes = _loras(session, model, root, library, plan.get("lora"), caps["max_loras"])
        settings.update(activated_loras=adapters, loras_multipliers=weights)
        if shutil.disk_usage(state).free <= 0:
            raise RequestError("Недостаточно места в рабочем каталоге WanGP для вывода")
        identity = digest({"runtime": version, "model_version": declared_version, "request": settings,
                           "files": input_hashes, "loras": lora_hashes, "constraints": constraints})
        return {"settings": settings, "request_sha": identity, "media_constraints": constraints,
                "version": declared_version}

    if role in TEXT_AUDIO_ROLES:
        return finalize(_prepare_audio(plan, pending, role, caps, defaults, definition, settings))

    prompt = plan.get("prompt", "")
    if not isinstance(prompt, str) or (role != "lipsync" and not prompt.strip()):
        raise RequestError("Укажите итоговую подсказку для WanGP")
    settings["prompt"] = prompt
    media = {}
    sentinels = set()

    def planned(field, number=0):
        name = f"planned:{field}:{number}"
        sentinels.add(name)
        return name

    def checked(path, media_type):
        if not isinstance(path, str):
            raise RequestError(f"Не передан принятый файл роли {media_type}")
        if path in sentinels:
            return path
        if not Path(path).is_absolute():
            raise RequestError(f"Не передан принятый файл роли {media_type}")
        source = Path(path).resolve()
        media[path] = _facts(source, media_type)
        input_hashes[str(source)] = file_digest(source)
        return str(source)

    start, end, guide, audio = (plan.get(key) for key in ("start_frame", "end_frame", "video", "audio"))
    start = start or (planned("start_frame") if pending.get("start_frame") else None)
    end = end or (planned("end_frame") if pending.get("end_frame") else None)
    guide = guide or (planned("video") if pending.get("video") else None)
    audio = audio or (planned("audio") if pending.get("audio") else None)
    references = plan.get("refs", [])
    if not isinstance(references, list):
        raise RequestError("Референсы должны быть списком локальных изображений")
    references = references + [planned("refs", i) for i in range(pending.get("refs", 0))]
    if (start and not caps["supports_start_frame"]) or (role == "video" and not start):
        raise RequestError("Выбранный режим требует подтверждённой поддержки стартового кадра")
    if (end and not caps["supports_end_frame"]) or ("E" in str(defaults.get("image_prompt_type", "")) and not end):
        raise RequestError("План и модель расходятся по конечному кадру. Измените план или выбор модели")
    infinite = meta.get("base_model_type") == "infinitetalk"
    reference_count = len(references) + int(bool(start and infinite and audio))
    if definition.get("one_image_ref_needed") and reference_count != 1:
        raise RequestError("Выбранный режим требует ровно один принятый референс")
    if (references and not caps["supports_refs"]) or (reference_count > 1 and definition.get("one_image_ref_only")):
        raise RequestError("Выбранный режим не поддерживает указанное количество референсов")
    if not reference_count and definition.get("at_least_one_image_ref_needed"):
        raise RequestError("Модель требует принятый референс для этого режима")
    if guide and role != "lipsync" or role == "lipsync" and not (guide and audio):
        raise RequestError("Липсинк требует готовый MP4 и отдельный WAV выбранной реплики")
    if audio and not caps["supports_audio_input"]:
        raise RequestError("Модель не поддерживает аудиовход выбранного отрезка")
    reference_paths = [checked(path, "image") for path in references]
    if start:
        start_path = checked(start, "image")
        if infinite and audio:
            if "KI" not in _choices(definition.get("guide_custom_choices")):
                raise RequestError("WanGP не подтвердил режим InfiniteTalk со стартовым изображением")
            reference_paths.insert(0, start_path)
            settings["video_prompt_type"] = "KI"
        else:
            settings.update(image_start=start_path, image_prompt_type="S")
    if end:
        settings["image_end"] = checked(end, "image")
        settings["image_prompt_type"] += "E"
    if reference_paths:
        settings["image_refs"] = reference_paths
        if not settings["video_prompt_type"]:
            options = _choices(definition.get("image_ref_choices"))
            options += _choices(_dict(definition.get("guide_custom_choices")))
            ref_mode = next((mode for mode in options if "I" in mode and "F" not in mode and "V" not in mode), "")
            if not ref_mode:
                raise RequestError("WanGP не сообщил подтверждённый режим обычных референсов")
            settings["video_prompt_type"] = ref_mode
    if guide:
        settings["video_guide"] = checked(guide, "video")
        if "GUV" not in _choices(definition.get("guide_custom_choices")):
            raise RequestError("Для этой модели не подтверждён V2V-режим липсинка InfiniteTalk")
        settings["video_prompt_type"] = "GUV"
    if audio:
        if not checking_future and plan.get("audio_offset", 0) != 0:
            raise RequestError("Передайте подготовленный WAV с начальной паузой и нулевым смещением")
        settings.update(audio_guide=checked(audio, "audio"), audio_prompt_type=_single_audio_mode(definition))

    fit_source = media.get(start) or media.get(guide) or (
        media.get(references[0]) if references and "K" in settings["video_prompt_type"] else None)
    constraints = {"extension": ".png" if role == "image" else ".mp4"}
    if guide not in sentinels or any(key in plan for key in ("resolution", "width", "height")):
        width, height = _dimensions(plan, definition, meta, fit_source)
        settings["resolution"] = f"{width}x{height}"
        constraints.update(width=width, height=height)
    if validate_resolution is not None and "resolution" in settings:
        try:
            validate_resolution(definition, settings["resolution"], settings.get("guidance_phases", 1),
                                settings["video_prompt_type"])
        except ValueError:
            raise RequestError(f"Модель WanGP отклоняет размер {settings['resolution']} для выбранной "
                               "конфигурации. Проверьте допустимые размеры модели") from None
    if role != "image" and not (guide in sentinels and "num_frames" not in plan):
        fps, count, duration = _timing(plan, meta, definition, media.get(guide))
        settings.update(force_fps=f"{fps:g}", video_length=count)
        constraints.update(fps=fps, nb_frames=count, min_duration_s=duration - 0.5 / fps,
                           max_duration_s=duration + 0.5 / fps)
        if audio and audio in media:
            length = media[audio]["duration_s"] + plan.get("audio_offset", 0)
            if length > duration + 1e-6:
                raise RequestError(f"Запись с паузой {length:.3f} с не помещается в {duration:.3f} с видео")

    return finalize(constraints)
