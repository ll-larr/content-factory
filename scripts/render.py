"""Монтаж эпизода: склейка, звук и оформление одной командой (спека 2026-08-31 §8).

Запускать из корня репозитория:
  python scripts/render.py --project projects/<проект> --episode ep01
  python scripts/render.py --project projects/<проект> --episode ep01 --format 9x16
  python scripts/render.py --project projects/<проект> --episode ep01 --audio-only
  python scripts/render.py --project projects/<проект> --episode ep01 --studio

Заменяет прежнюю пару mix_audio.py + assemble.py: склейка и сведение больше не
два процесса, Remotion делает их за один проход, поэтому промежуточного mix.m4a
в обычном пути нет — он остаётся только как предпрослушка (--audio-only).

Гейт: все отрезки И все аудио-единицы эпизода приняты ревью, иначе общий список
и exit 3. Раньше это были два разных скрипта, и человек узнавал о второй проблеме,
только починив первую.

Коды выхода: 0 успех; 1 ошибка данных или рендера; 3 не принято ревью.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from factory import environment, montage, takes
from factory.audio_plan import AudioPlanError
from factory.env import load_env
from factory.ffmpeg_tools import (FfmpegError,
                                  GAIN_EPSILON_DB, apply_gain, measure_loudness, run_ffmpeg)
from factory.manifest import Manifest, ManifestError
from factory.preprod import fact_check_problem, production_gate
from factory.project import ProjectError, load_project
from factory.safety import inside
from factory.shots import ShotsError, load_shots

# Корень репозитория от файла, а не от текущего каталога: `montage/node_modules`
# принадлежит РЕПОЗИТОРИЮ, и спрашивать про них у случайного cwd бессмысленно.
ROOT = Path(__file__).resolve().parent.parent
MONTAGE_DIR = ROOT / "montage"
COMPOSITIONS = {"16x9": "Episode16x9", "9x16": "Episode9x16"}


def run_node(cmd: list[str], cwd: Path = MONTAGE_DIR) -> int:
    """Выполнить команду Remotion. Вывод идёт напрямую в консоль пользователя:
    рендер длинный, прогресс важнее аккуратного захвата."""
    if environment.macos_profile() is not None:
        command = [str(ROOT / environment.MACOS_NODE), str(cwd / environment.REMOTION_CLI),
                   *cmd[1:], "--bundle-cache=false"]
        if cmd[1] == "render":
            browser = environment.macos_browser()
            if browser is None:
                raise OSError("Для монтажа установите Google Chrome в папку «Программы».")
            command.extend([f"--browser-executable={browser}", "--chrome-mode=chrome-for-testing"])
        return subprocess.run(command, cwd=cwd, stdin=subprocess.DEVNULL).returncode
    if os.environ.get(environment.DESKTOP_FLAG) == "1":
        command = [str(ROOT / environment.DESKTOP_NODE), str(cwd / environment.REMOTION_CLI), *cmd[1:]]
        browser = os.environ.get(environment.DESKTOP_BROWSER)
        if browser and cmd[1] == "render":
            command.extend([f"--browser-executable={browser}", "--chrome-mode=chrome-for-testing"])
        return subprocess.run(command, cwd=str(cwd), stdin=subprocess.DEVNULL,
                              env=environment.desktop_tool_env(ROOT, ROOT / "runtime/cache")).returncode
    npx = shutil.which("npx") or "npx"
    return subprocess.run([npx] + cmd, cwd=str(cwd)).returncode


def _fail(header: str, lines) -> int:
    print(header)
    for line in lines:
        print(f"  - {line}")
    return 1


def _master(dest: Path, target_lufs: float) -> int:
    """Привести громкость готового файла к целевому уровню.

    Измеряем — считаем поправку — применяем. Ошибка мастеринга НЕ отменяет уже
    отрендеренный эпизод: файл на месте, ему просто не поправили уровень, и
    сказать об этом честнее, чем вернуть провал всего рендера.
    """
    try:
        measured = measure_loudness(dest)
    except FfmpegError as e:
        print(f"ВНИМАНИЕ: громкость не измерена ({e}); файл оставлен как есть.")
        return 0
    if not math.isfinite(measured):
        return 0  # Тишина не имеет конечного измерения в LUFS.
    gain = target_lufs - measured
    if abs(gain) < GAIN_EPSILON_DB:
        print(f"Громкость {measured:.1f} LUFS — поправка {gain:+.1f} dB не нужна.")
        return 0
    tmp = dest.with_name(dest.stem + "-master" + dest.suffix)
    try:
        apply_gain(dest, tmp, gain)
        tmp.replace(dest)
    except (FfmpegError, OSError) as e:
        tmp.unlink(missing_ok=True)
        print(f"ВНИМАНИЕ: мастеринг не выполнен ({e}); файл оставлен как есть.")
        return 0
    print(f"Громкость: {measured:.1f} -> {target_lufs:.1f} LUFS "
          f"(поправка {gain:+.1f} dB).")
    return 0


def _legacy_signature(manifest: Manifest, episode: str, fmt: str) -> str:
    root = manifest.path.parent
    directory = root / "episodes" / episode
    project = load_project(root / "project.json")
    shots = load_shots(directory / "shots.json", root, episode)
    edit_list = montage.build_edit_list(project, root, episode, shots, manifest, fmt=fmt,
                                        knowledge_dir=ROOT / "knowledge")
    return montage.render_signature(project, root, edit_list)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--project", required=True)
    ap.add_argument("--episode", required=True)
    ap.add_argument("--run-id", help="ID согласованного производственного прогона")
    # Без флага формат берётся ИЗ ПРОЕКТА. Раньше дефолт был «16x9», и шортс,
    # собранный из панели, выходил горизонтальным: кадры приходили 9:16, а
    # рамка оставалась 16:9, и заметить это можно было только глазами.
    ap.add_argument("--format", choices=list(COMPOSITIONS), default=None,
                    help="перебить формат проекта (по умолчанию — как в брифе)")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--audio-only", action="store_true",
                    help="свести только звук в audio/mix.m4a (предпрослушка)")
    mode.add_argument("--dry-run", action="store_true",
                    help="напечатать монтажный лист и выйти; Node не нужен")
    mode.add_argument("--studio", action="store_true",
                    help="открыть эпизод в Remotion Studio вместо рендера")
    args = ap.parse_args(argv)
    load_env(ROOT)

    # Чего не хватает на машине — ДО чтения проекта и до любой работы. Без
    # этой проверки отсутствующий ffmpeg вылезал трейсбеком посреди сборки, уже
    # после того, как за съёмку заплатили. `--dry-run` печатает лист и ничего
    # не запускает, поэтому его проверка не касается.
    if not args.dry_run:
        blockers = environment.problems(ROOT)
        if blockers:
            return _fail("НА ЭТОЙ МАШИНЕ НЕ ХВАТАЕТ ИНСТРУМЕНТОВ:", blockers)

    project_dir = Path(args.project).resolve()
    try:
        episode_dir = takes._episode_dir(project_dir, args.episode)
        manifest = Manifest(project_dir / "manifest.json")
        versioned = takes.is_versioned(manifest)
        project = (takes.load_episode_project(project_dir, args.episode, manifest)
                   if versioned else load_project(project_dir / "project.json"))
    except (ProjectError, OSError, ValueError) as e:
        return _fail("ПРОЕКТ НЕ ПРОШЁЛ ПРОВЕРКУ:", str(e).splitlines())
    problem = fact_check_problem(project_dir, args.episode)
    if problem:
        return _fail("ФАКТЫ НЕ ПРОВЕРЕНЫ:", [problem])
    if args.run_id and (not versioned or args.dry_run or args.studio or args.audio_only):
        return _fail("ОШИБКА:", ["ID прогона применяется к сборке выпуска в формате проекта версии 2"])
    production_plan = None
    plan_files = None
    fmt = args.format or (takes.restored_format(manifest, args.episode) if versioned else None)
    fmt = fmt or montage.format_for(project)

    if versioned:
        from factory.production_plan import build_plan

        try:
            plan_files = takes.capture_plan_files(project_dir, args.episode)
            production_plan = build_plan(project_dir, args.episode, manifest=manifest)
        except (OSError, ValueError) as e:
            return _fail("ПЛАН НЕ ПРОШЁЛ ПРОВЕРКУ:", str(e).splitlines())
        shots, plan = {}, production_plan
    else:
        try:
            shots = load_shots(episode_dir / "shots.json", project_dir, args.episode)
        except ShotsError as e:
            return _fail("ПЛАН СЪЁМКИ НЕ ПРОШЁЛ ПРОВЕРКУ:", str(e).splitlines())
        try:
            plan = montage.load_plan(episode_dir, shots)
        except AudioPlanError as e:
            return _fail("ПЛАН ЗВУКА НЕ ПРОШЁЛ ПРОВЕРКУ:", str(e).splitlines())

    problems = montage.review_problems(manifest, args.episode, shots, plan,
                                       production_plan=production_plan)
    if problems:
        print("НЕ ПРИНЯТО РЕВЬЮ — монтаж заблокирован:")
        for item_id in sorted(problems):
            print(f"  - {item_id}: {problems[item_id]}")
        return 3

    if production_plan is not None and not (args.dry_run or args.studio):
        if blockers := production_gate(project_dir, "render", args.episode, snapshot=production_plan):
            return _fail("МОНТАЖ ЗАБЛОКИРОВАН:", blockers)

    try:
        edit_list = montage.build_edit_list(
            project=project, project_dir=project_dir, episode=args.episode,
            shots=shots, manifest=manifest, fmt=fmt, plan=plan,
            knowledge_dir=ROOT / "knowledge", production_plan=production_plan)
    except montage.MontageError as e:
        return _fail("МОНТАЖНЫЙ ЛИСТ НЕ СОБРАН:", str(e).splitlines())

    if args.dry_run:
        print(json.dumps(edit_list, ensure_ascii=False, indent=2))
        return 0

    if args.run_id:
        try:
            with manifest.edit() as live:
                latest, _, _ = takes.verify_build_inputs(live, args.episode, project,
                                                         production_plan, edit_list, plan_files)
                takes.verify_build_run(live, args.episode, latest, fmt, args.run_id)
        except (OSError, ManifestError) as e:
            return _fail("ПРОГОН НЕ ДОПУЩЕН К МОНТАЖУ:", [str(e)])

    # Лист живёт во временном файле: он бывает длинным, а командная строка
    # Windows ограничена. Каталог проекта отдаётся как --public-dir, поэтому
    # все пути внутри листа относительные и рендер видит ровно то, что можно.
    with tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8") as fh:
        json.dump(edit_list, fh, ensure_ascii=False)
        props_path = Path(fh.name)

    public_dir = project_dir.resolve()
    composition = COMPOSITIONS[fmt]
    flags = [f"--props={props_path}", f"--public-dir={public_dir}"]
    try:
        if args.studio:
            code = run_node(["remotion", "studio", *flags])
            what = "Studio"
        else:
            dest = episode_dir / "audio" / "mix.m4a" if args.audio_only else montage.final_path(episode_dir, fmt)
            if not inside(project_dir, dest):
                raise montage.MontageError("каталог выпуска должен находиться внутри проекта")
            dest.parent.mkdir(parents=True, exist_ok=True)
            signature = montage.render_signature(project, project_dir, edit_list)
            with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
                output = Path(tmp) / dest.name
                rendered = output.with_suffix(".aac") if args.audio_only else output
                codec = ["--codec=aac"] if args.audio_only else []
                code = run_node(["remotion", "render", composition,
                                 str(rendered.resolve()), *flags, *codec])
                if code == 0:
                    if not rendered.is_file() or not rendered.stat().st_size:
                        return _fail("ОШИБКА:", ["рендер не создал файл"])
                    if args.audio_only:
                        takes.inspect_media(rendered, "audio_preview")
                        run_ffmpeg(["-nostdin", "-xerror", "-protocol_whitelist", "file", "-f", "aac",
                                    "-i", str(rendered), "-map", "0:a:0", "-c:a",
                                    "copy", "-movflags", "+faststart", str(output)])
                        takes.inspect_media(output, "audio_preview")
                    target = montage.mix_settings(project)["target_lufs"]
                    if not args.audio_only and target is not None:
                        code = _master(output, float(target))
                    if code == 0:
                        if versioned and not args.audio_only:
                            takes.record_build(manifest, args.episode, project,
                                               production_plan, edit_list, output,
                                               plan_files=plan_files, signature=signature, run_id=args.run_id)
                        else:
                            digest = takes._sha(output)
                            with manifest.edit() as live:
                                if versioned:
                                    takes.verify_build_inputs(live, args.episode, project,
                                                              production_plan, edit_list, plan_files)
                                elif _legacy_signature(live, args.episode, fmt) != signature:
                                    raise montage.MontageError("входы изменились во время монтажа")
                                if args.audio_only:
                                    live.stage_file(dest, output, expected_sha=digest)
                                else:
                                    takes._stage_final(live, args.episode, fmt, output, signature, digest)
            what = str(dest)
    except (OSError, ValueError, FfmpegError) as e:
        return _fail("ОШИБКА РЕНДЕРА:", [str(e)])
    finally:
        props_path.unlink(missing_ok=True)

    if code != 0:
        print(f"ОШИБКА: рендер завершился с кодом {code}.")
        return 1

    print(f"Готово: {what}")
    return 0


if __name__ == "__main__":
    # Защита от кириллицы на legacy cp1251-консоли Windows
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
