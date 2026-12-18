"""shots.json — машиночитаемый план съёмки (спека §8).

Решение пользователя 2026-06-12: инвариант сцепки отрезков отменён.
Видео может содержать переходы между сценами, где start-кадр нового отрезка
НЕ совпадает с end-кадром предыдущего. Это сознательное отступление от спеки
§4/§8 — отрезки могут соединять ЛЮБЫЕ существующие кадры, их может быть
меньше N-1 (и даже 0).

Актуальные инварианты отрезков:
- номера отрезков 1..M без пропусков (пустой список допустим);
- start_frame обязателен и должен ссылаться на существующий кадр;
- end_frame НЕОБЯЗАТЕЛЕН; если задан — тоже должен ссылаться на существующий кадр;
- start_frame == end_frame допустим (статичный план; поведение на стороне видеомодели);

Отрезок без end_frame — движение ВНУТРИ одного плана: видеомодель получает только
первый кадр и никуда не интерполирует. Пара кадров РАЗНЫХ планов заставляет её
перетекать из локации в локацию — живой прогон 2026-09-03 дал дом, вырастающий
из ниоткуда, и лампу, чинящуюся саму. Стык планов — работа монтажа, а не
видеомодели, поэтому end_frame ставят только там, где оба кадра принадлежат
одному плану и переход между ними физически непрерывен.
- prompt непустой.
"""
from __future__ import annotations

import json
from pathlib import Path

from factory.safety import inside, is_safe_name


class ShotsError(ValueError):
    pass


def is_plan_id(value) -> bool:
    return (isinstance(value, str) and is_safe_name(value)
            and value == value.strip() and not value.endswith(".")
            and not any(c in value for c in ':<>"|?*')
            and not any(ord(c) < 32 for c in value))


def entry_id(entry: dict) -> str:
    """Постоянный ID записи. Старые планы адресуются прежним номером файла."""
    return entry["id"] if "id" in entry else f"{entry['n']:03d}"


def _validate_entries(entries, label: str) -> set[int | str]:
    if not isinstance(entries, list):
        raise ShotsError(f"{label}: expected a list")
    numbers, ids = set(), set()
    for entry in entries:
        if not isinstance(entry, dict) or "n" not in entry:
            raise ShotsError(f"{label} entry missing required key: 'n'")
        number = entry["n"]
        if type(number) is not int or number in numbers:
            raise ShotsError(f"{label} numbers must be 1..N without gaps or duplicates")
        numbers.add(number)
        item = entry_id(entry)
        if not is_plan_id(item):
            raise ShotsError(f"{label} {number}: invalid id {item!r}")
        if item in ids:
            raise ShotsError(f"{label}: duplicate id {item!r}")
        ids.add(item)
        if not isinstance(entry.get("prompt"), str) or not entry["prompt"].strip():
            raise ShotsError(f"{label} {number}: empty prompt")
    if numbers != set(range(1, len(entries) + 1)):
        raise ShotsError(f"{label} numbers must be 1..N without gaps")
    return numbers | ids


# Единая конвенция путей файлов эпизода (раньше дублировалась в generate_batch.py,
# mix_audio.py и assemble.py — теперь источник один). Меняешь схему — только тут.
def segment_path(episode_dir: Path, n: int) -> Path:
    """Путь к файлу видеоотрезка №n (`episodes/<ep>/segments/NNN.mp4`)."""
    return Path(episode_dir) / "segments" / f"{n:03d}.mp4"


def frame_path(episode_dir: Path, n: int) -> Path:
    """Путь к файлу кадра раскадровки №n (`episodes/<ep>/storyboard/NNN.png`)."""
    return Path(episode_dir) / "storyboard" / f"{n:03d}.png"


def stills_mode(shots: dict) -> bool:
    """Эпизод из кадров под озвучку: отрезков в плане нет вовсе.

    ЕДИНСТВЕННЫЙ ответ на вопрос «какой это режим» — и он свойство ПЛАНА, а не
    флага проекта. Флаг `visual_mode` говорит стадии раскадровки, что писать;
    дальше по конвейеру спрашивают уже написанное. Читателей четверо (приёмка,
    валидатор плана звука, смета, монтажный лист), и пока монтаж со сметой
    смотрели на флаг, а приёмка — на план, расхождение давало несобираемое:
    render требовал принятых отрезков, а лист собирался из кадров
    (ревью конвейера 2026-09-09).
    """
    return not (shots.get("segments") or [])


def load_shots(path: Path, project_dir: Path, episode: str | None = None,
               *, check_ref_files: bool = True) -> dict:
    """Загрузить и проверить план съёмки эпизода.

    Всё, что мешает загрузить план, поднимается своим типом ошибки: вызывающий
    код ловит ShotsError и отвечает кодом возврата, а не трейсбеком (D-4 первого
    живого прогона). Отсутствующий файл и битый JSON — такая же непригодность
    входных данных, как нарушенный инвариант.

    `episode` — серия, для которой план читают. Совпадение с полем `episode`
    внутри файла проверяется ЗДЕСЬ, потому что из этого поля строятся id единиц
    манифеста, а файлы кладутся по каталогу серии: скопированный в ep02 план с
    `episode: ep01` оплачивал бы генерацию в манифест первой серии, а картинки
    складывал во вторую (ревью конвейера 2026-09-09).
    """
    path = Path(path)
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as e:
        raise ShotsError(f"{path}: cannot read — {e}") from None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ShotsError(f"{path}: not valid JSON — {e}") from None

    if not isinstance(data, dict):
        raise ShotsError(f"{path}: ждали объект, получили {type(data).__name__}")

    declared = data.get("episode")
    if not isinstance(declared, str) or not declared.strip():
        raise ShotsError(
            f"{path}: нет поля episode — по нему строятся id единиц манифеста")
    if episode is not None and declared != episode:
        raise ShotsError(
            f"{path}: план серии {declared!r}, а читают его для {episode!r} — "
            "проверь, не скопирован ли он из другой серии")

    frames = data.get("frames", [])
    frame_keys = _validate_entries(frames, "frame")
    if not frames:
        raise ShotsError("shots.json has no frames")
    frame_numbers = {entry_id(frame): frame["n"] for frame in frames}

    # Отсутствующие референсы собираются РАЗОМ, а не роняют загрузку на первом же:
    # на серии из тринадцати кадров чинить по одному — против устоявшегося в репо
    # поведения (все остальные гейты показывают список проблем целиком). Строки
    # разделены переводом строки: вызывающий печатает их по одной под своей шапкой.
    missing_refs = []
    for f in frames:
        refs = f.get("refs", [])
        if not isinstance(refs, list) or not all(isinstance(ref, str) and ref for ref in refs):
            raise ShotsError(f"frame {f['n']}: refs must be a list of paths")
        for ref in refs:
            # Существование файла НЕ означает права его читать: refs уезжают
            # провайдеру — _media читает файл и base64-кодирует его в тело
            # запроса. Ссылка ../../secrets существует и проходила проверку
            # существования, отправляя чужой файл наружу (ревью безопасности
            # 2026-09-05). Сначала containment, потом существование: сообщать
            # «нет такого файла» про файл снаружи — подсказка, чего там нет.
            if not inside(project_dir, Path(project_dir) / ref):
                missing_refs.append(
                    f"frame {f['n']}: ref вне проекта: {ref}")
                continue
            if check_ref_files and not (Path(project_dir) / ref).exists():
                missing_refs.append(f"frame {f['n']}: missing ref {ref}")
    if missing_refs:
        raise ShotsError("\n".join(missing_refs))

    segments = data.get("segments", [])

    _validate_entries(segments, "segment")

    for s in segments:
        for field in ("start_frame", "end_frame"):
            alias = f"{field}_id"
            if alias not in s and field not in s:
                if field == "start_frame":
                    raise ShotsError("segment entry missing required key: 'start_frame'")
                continue
            ref = s.get(alias, s.get(field))
            if type(ref) not in (int, str) or ref not in frame_keys:
                raise ShotsError(f"segment {s['n']}: {field} {ref} references missing frame")
            if alias in s and not isinstance(ref, str):
                raise ShotsError(f"segment {s['n']}: {alias} must be a stable frame ID")
            if isinstance(ref, str):
                if isinstance(s.get(field), str) and s[field] != ref:
                    raise ShotsError(f"segment {s['n']}: conflicting stable frame IDs in {field} and {alias}")
                # После перестановки постоянная ссылка определяет видимый номер.
                s[alias], s[field] = ref, frame_numbers[ref]

    # Ключи нормализуются здесь, а не у каждого потребителя: смета, генерация и
    # монтаж читают `shots["segments"]` напрямую, и в режиме кадров отсутствие
    # ключа означало бы KeyError в трёх местах вместо пустого списка в одном.
    data["frames"] = frames
    data["segments"] = segments
    return data
