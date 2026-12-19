"""Изолированный исполнитель ручного монтажа. Результат публикует панель."""
from __future__ import annotations

import json
import math
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from factory import references, timeline  # noqa: E402
from factory.ffmpeg_tools import FfmpegError, run_ffmpeg  # noqa: E402
from factory.production import _safe  # noqa: E402
from factory.providers.base import ProviderError  # noqa: E402
from factory.providers.local_state import PENDING, StateError, read_record, write_atomic  # noqa: E402
from factory.providers.wangp import WanGPProvider  # noqa: E402


def progress(number: int, message: str) -> None:
    print(f"TIMELINE_PROGRESS {number} {message}", flush=True)


def assemble(job: dict, work: Path) -> None:
    fmt, clips = job["format"], job["clips"]
    width, height, fps = fmt["width"], fmt["height"], fmt["fps"]
    pieces, processed = [], 0
    duration = sum(clip["ticks"] for clip in clips)
    for index, clip in enumerate(clips, 1):
        progress(94 * processed // duration, f"Обрабатываем кадр {index} из {len(clips)}")
        image = work / "image.png"
        write_atomic(image, Path(clip["path"]), expected_sha=clip["sha256"])
        frames = clip["ticks"] * fps // 10
        resize = f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2"
        fit = f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,tpad=stop_mode=clone:stop={frames - 1}"
        name = f"part-{index:03d}.mp4"
        run_ffmpeg(["-nostdin", "-xerror", "-filter_threads", "1", "-protocol_whitelist", "file",
                    "-framerate", str(fps), "-threads", "1", "-f", "image2", "-pattern_type", "none",
                    "-i", str(image), "-an", "-sn", "-dn", "-map_metadata", "-1",
                    "-vf", f"{resize},{fit}", "-frames:v", str(frames), "-c:v", "libx264",
                    "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-threads", "2",
                    "-bf", "0", "-video_track_timescale", "30000", str(work / name)])
        pieces.append(f"file {name}\n")
        processed += clip["ticks"]
    manifest = work / "clips.txt"
    manifest.write_text("".join(pieces), encoding="ascii")
    output = work / "video.mp4"
    progress(95, "Записываем MP4")
    run_ffmpeg(["-nostdin", "-xerror", "-protocol_whitelist", "file", "-f", "concat", "-safe", "1",
                "-i", str(manifest), "-map", "0:v:0", "-c:v", "copy", "-an", "-map_metadata", "-1",
                "-video_track_timescale", "30000", "-movflags", "+faststart", str(output)])
    meta = references._run(["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-select_streams", "v:0",
                            "-show_entries", "stream=codec_name,width,height,nb_frames,duration", "-of", "json",
                            str(output)], work, timeout=15, capture=True)
    stream = next(iter(json.loads(meta).get("streams", [])), {})
    if (stream.get("codec_name") != "h264" or (stream.get("width"), stream.get("height")) != (width, height)
            or stream.get("nb_frames") != str(duration * fps // 10)
            or not math.isclose(float(stream.get("duration", 0)), job["duration_sec"], abs_tol=0.001)):
        raise timeline.TimelineError("Параметры записанного видео не совпали с дорожкой.")
    progress(99, "Видео записано. Сохраняем сборку")


def generate(job: dict, work: Path) -> None:
    provider = WanGPProvider()
    unit, attempt = job["unit"], job["attempt"]
    if provider.worker_status().get("status") != "idle":
        raise timeline.TimelineError("Запустите WanGP и дождитесь готовности процесса.")
    progress(0, "Проверяем модель и её веса")
    available = any(row.get("model") == unit["model"] and "image" in row.get("roles", [])
                    and row.get("available") is True for row in provider.list_models())
    if not available:
        raise timeline.TimelineError("Выбранная модель изображений недоступна. Проверьте её веса в WanGP.")
    preparation = provider.prepare(unit, attempt)
    if preparation["problems"]:
        raise timeline.TimelineError(preparation["problems"][0])
    if preparation["media_constraints"].get("extension") != ".png":
        raise timeline.TimelineError("WanGP не подтвердил генерацию изображения.")
    job_id = provider.submit(unit["model"], preparation["params"])
    deadline, previous = time.monotonic() + 1800, None
    messages = {"loading_model": "Загружаем локальную модель", "encoding_text": "Готовим запрос",
                "inference": "Генерируем кадр", "decoding": "Декодируем изображение",
                "downloading_output": "Получаем изображение"}
    while (status := provider.poll(job_id)).get("status") in PENDING:
        phase = status.get("phase")
        value = status.get("progress")
        number = min(95, max(0, int(value))) if type(value) in (float, int) and math.isfinite(value) else 0
        current = (number, messages.get(phase, "Кадр в работе WanGP"))
        if current != previous:
            progress(*current)
            previous = current
        if time.monotonic() >= deadline:
            raise timeline.TimelineError("Время ожидания генерации истекло.")
        time.sleep(0.5)
    if status.get("status") != "completed":
        raise timeline.TimelineError(status.get("error") or "WanGP не вернул готовый кадр.")
    progress(96, "Проверяем готовый кадр")
    source = provider.download(job_id, work / "generated-image")
    with source.open("rb") as file:
        timeline.normalize_image(file.read(timeline.MAX_FILE_BYTES + 1), work)
    progress(99, "Кадр готов. Сохраняем на дорожку")


def main(argv: list[str]) -> int:
    try:
        work = Path(argv[0]).resolve(strict=True)
        job = read_record(work / "job.json")
        if job["action"] == "build":
            assemble(job, work)
        elif job["action"] == "generate":
            generate(job, work)
        else:
            raise timeline.TimelineError("Неизвестная задача дорожки.")
    except FfmpegError:
        print("Не удалось собрать видео. Проверьте наличие ffmpeg с кодировщиком H.264 и свободное место.")
        return 2
    except (OSError, KeyError, TypeError, ValueError, ProviderError, StateError) as exc:
        print(_safe(exc))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
