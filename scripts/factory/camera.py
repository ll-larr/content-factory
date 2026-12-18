"""Намерение камеры для видеоподсказки или показа кадра в монтаже."""
from __future__ import annotations

import re


class CameraError(ValueError):
    pass


_CAMERA_IDS = {"static", "push_in", "pan", "orbit", "parallax"}
_MOTION_FIELDS = {"focus": ("subject", "target"), "direction": (),
                  "tempo": ("pace", "speed"), "end_composition": ("end",),
                  "foreground": (), "background": ()}
_FIELDS = {"id", "recipe", "recipe_id", "recipe_version", "zoom", "scale"}
_FIELDS.update(_MOTION_FIELDS)
_FIELDS.update(alias for aliases in _MOTION_FIELDS.values() for alias in aliases)

# Только явные команды камеры. «Герой смотрит в камеру» и движение героя
# по кадру сами по себе не задают перемещение камеры.
_FREE_CAMERA = re.compile(
    r"\b(?:camera[:\s]+(?:(?:\w+ly|must|should)\s+){0,3}"
    r"(?:stays|remains|moves|holds|pans?|tilts?|orbits?|zooms?|dollies|"
    r"tracks?|push(?:es)?|pulls?|follows?|circles?|sweeps?)\b|"
    r"(?:move|hold|pan|orbit|tilt|push|pull)\s+(?:the\s+)?camera\b|"
    r"(?:static|stationary|fixed|locked[- ]off)\s+camera\b|"
    r"(?:camera movement|pan (?:left|right)|dolly (?:in|out)|zoom (?:in|out)|"
    r"push[- ]in shot|tracking shot|orbit shot)\b|"
    r"камер[аы]\s+(?:(?:медленно|плавно|быстро)\s+)?"
    r"(?:движется|приближается|отъезжает|поворачивается|облетает|панорамирует|делает наезд|"
    r"следует|остается|остаётся|неподвижна|статична)\b|"
    r"(?:наезд|движение|обл[её]т)\s+камер[ыа]\b|"
    r"(?:неподвижная|статичная)\s+камера\b)", re.IGNORECASE,
)


def normalize_camera(value, *, still: bool = False) -> dict | None:
    if value is None:
        return None
    if not isinstance(value, dict) or not isinstance(value.get("id"), str):
        raise CameraError("камера: выберите приём в поле camera.id")
    camera_id = value["id"]
    if camera_id not in _CAMERA_IDS:
        raise CameraError(f"камера: неизвестный приём {camera_id!r}")
    unknown = value.keys() - _FIELDS
    if unknown:
        raise CameraError(f"камера: неизвестные параметры {', '.join(sorted(unknown))}")

    result = {"id": camera_id}
    for field, aliases in _MOTION_FIELDS.items():
        supplied = [value[key] for key in (field, *aliases) if key in value and value[key] is not None]
        if supplied:
            if not all(isinstance(item, str) and item.strip() for item in supplied):
                raise CameraError(f"камера: {field} должен быть непустым текстом")
            normalized = {item.strip() for item in supplied}
            if len(normalized) > 1:
                raise CameraError(f"камера: несколько разных значений {field}")
            result[field] = supplied[0].strip()

    recipe = value.get("recipe")
    if recipe is not None or "recipe_id" in value or "recipe_version" in value:
        if recipe is None:
            recipe = {"id": value.get("recipe_id"), "version": value.get("recipe_version")}
        if (not isinstance(recipe, dict)
                or not all(isinstance(recipe.get(k), (str, int)) and recipe[k]
                           and type(recipe[k]) is not bool for k in ("id", "version"))):
            raise CameraError("камера: укажите ссылку или ID рецепта и его версию")
        result["recipe"] = {key: recipe[key] for key in ("id", "version")}

    motions = result.keys() & _MOTION_FIELDS.keys()
    zoom = value.get("zoom", value.get("scale"))
    if "zoom" in value and "scale" in value and value["zoom"] != value["scale"]:
        raise CameraError("камера: масштабы zoom и scale конфликтуют")
    if still:
        if camera_id not in {"static", "push_in"}:
            raise CameraError(f"камера {camera_id}: для этого приёма нужен видеоряд или другой приём")
        if motions:
            raise CameraError(f"камера {camera_id}: показ кадра не поддерживает {', '.join(sorted(motions))}")
        low, high = (1, 1) if camera_id == "static" else (1, 2)
        if zoom is not None and (type(zoom) not in (int, float) or not low <= zoom <= high):
            raise CameraError(f"камера {camera_id}: масштаб должен быть в диапазоне {low}–{high}")
        result["zoom"] = zoom if zoom is not None else (1 if camera_id == "static" else 1.08)
        return result

    if zoom is not None:
        raise CameraError("камера: масштаб zoom задаётся при показе изображения")
    if camera_id == "static" and motions - {"focus", "end_composition"}:
        raise CameraError("камера static: уберите параметры движения")
    if camera_id in {"pan", "orbit"} and "direction" not in result:
        raise CameraError(f"камера {camera_id}: укажите направление")
    if camera_id == "orbit" and "focus" not in result:
        raise CameraError("камера orbit: укажите объект обхода")
    if camera_id == "parallax" and not {"foreground", "background"} <= result.keys():
        raise CameraError("камера parallax: опишите передний и дальний планы")
    if camera_id != "parallax" and {"foreground", "background"} & result.keys():
        raise CameraError(f"камера {camera_id}: передний и дальний планы задаются для parallax")
    if camera_id == "push_in" and "direction" in result:
        raise CameraError("камера push_in: задайте объект приближения вместо направления")
    return result


def video_prompt(prompt: str, action: str | None, camera: dict | None) -> str:
    parts = [prompt]
    if action:
        parts.append(f"Character action: {action}")
    if camera is None:
        return "\n".join(parts)
    legacy = _FREE_CAMERA.search("\n".join(parts))
    if legacy:
        raise CameraError(
            f"камера: «{legacy.group()}» в тексте пересекается с camera.id={camera['id']}. "
            "Уберите команду камеры из текста или измените выбранный приём")

    focus = camera.get("focus")
    direction = camera.get("direction")
    push = "Push" if camera.get("tempo") else "Slowly push"
    instruction = {
        "static": "Hold the camera fixed throughout the shot",
        "push_in": f"{push} the camera in toward {focus or 'the subject'}",
        "pan": f"Pan the camera {direction}",
        "orbit": f"Orbit the camera {direction} around {focus}",
        "parallax": (f"Move the camera {direction or 'laterally'} to separate the foreground "
                     f"({camera.get('foreground')}) from the background ({camera.get('background')})"),
    }[camera["id"]]
    if camera.get("tempo"):
        instruction += f" at the specified pace ({camera['tempo']})"
    parts.append(f"Camera: {instruction}.")
    if focus and camera["id"] not in {"push_in", "orbit"}:
        parts.append(f"Point of interest: {focus}.")
    if camera.get("end_composition"):
        parts.append(f"Final framing: {camera['end_composition']}.")
    return "\n".join(parts)
