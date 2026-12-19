"""Текстовая стадия одной командой: промпт из скилла, модель, файлы.

Запускать из корня репозитория:
  python scripts/text_stage.py --project projects/<проект> --stage story
  python scripts/text_stage.py --project projects/<проект> --stage script \
      --episode ep01 --request "больше про ворону"

  python scripts/text_stage.py --project projects/<проект> --stage factcheck \
      --episode ep01

Тот же путь использует панель: она запускает эту команду подпроцессом и
показывает её вывод. Логика стадии живёт в `factory/text`, здесь только разбор
аргументов и печать — как и у остальных CLI конвейера.

Коды выхода: 0 успех; 1 сбой движка или негодные данные стадии; 2 гейт стадии
не пускает (проверять нечего — сначала предыдущий этап); 3 проверка фактов не
пройдена (сценарий не одобрить).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from factory.env import load_env                               # noqa: E402
from factory.manifest import ManifestError                     # noqa: E402
from factory.production import _safe, check_text_stage         # noqa: E402
from factory.project import (TEXT_ENGINES, ProjectError, checked_fact_check_choice,
                             checked_text_choice, load_project)  # noqa: E402
from factory.text import factcheck as text_factcheck           # noqa: E402
from factory.text import stages as text_stages                 # noqa: E402
from factory.text.engine import TextEngineError, pick_engine   # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def _run_factcheck(args, project_dir: Path) -> int:
    """Собрать утверждения и источники через Codex и получить вердикт Jev."""
    if not args.episode:
        print("проверка фактов идёт по серии: добавь --episode")
        return 1
    try:
        engine = pick_engine(args.engine)
    except TextEngineError as e:
        print(f"проверка фактов недоступна: {_safe(e)}")
        return 1

    print(_said_engine(engine, args))
    print(f"стадия: проверка фактов · серия {args.episode}")
    print("Codex + Jev. Утверждения и отрывки источников передаются в TypeSafe. "
          "Проверка расходует лимиты обоих сервисов.")
    if args.request.strip():
        # Пожелание автора до проверяющего не доезжает СОЗНАТЕЛЬНО: он не верит
        # источнику автора по правилу жанра, и «эту дату проверять не надо»
        # было бы ровно тем указанием, ради которого проверку и заводили.
        # Молча проглотить строку нельзя — человек решит, что она учтена.
        print("текст запроса проверяющему не передан: у него пустой контекст "
              "по правилу жанра")
    try:
        result = text_factcheck.run(project_dir, ROOT, args.episode,
                                    engine=engine, model=args.model,
                                    effort=args.effort, run_id=args.run_id,
                                    log=lambda text: print(_safe(text)))
    except text_factcheck.FactCheckBlocked as e:
        # Код 2 — отказ по контракту входных данных, та же дисциплина, что у
        # ShotsError в generate_batch: техническим сбоем (1) это не является, и
        # путать их нельзя — лечится оно не повтором, а предыдущим этапом.
        print(f"проверка не начата: {_safe(e)}")
        return 2
    except text_factcheck.FactCheckError as e:
        print(f"проверка не проведена: {_safe(e)}")
        return 1

    for rel in result["written"]:
        print(f"записан {rel}")
    print(f"вердикт: {result['verdict']} (утверждений: {result['claims']})")
    if result["verdict"] != "passed":
        print("сценарий не одобрится, пока проверка не пройдена: "
              "почини факты и проверь заново")
        return 3
    print("готово. Одобрять сценарий — factory.py approve, "
          "status: approved стадия себе не ставит.")
    return 0


def _fill_from_brief(args, project_dir: Path) -> None:
    """Учесть настройки брифа при разовом или автономном запуске."""
    try:
        brief = load_project(project_dir / "project.json")
    except (ProjectError, OSError, ValueError):
        brief = None
    choice = checked_fact_check_choice if args.stage == text_factcheck.STAGE_ID else checked_text_choice
    args.engine, args.model, args.effort = choice(
        args.engine, args.model, args.effort, project=brief, codex_override=args.codex_override)


def _said_approval(written: list[str], autonomous: bool) -> str:
    """Кому и что делать с записанным — по факту, а не одной фразой на всё.

    Совет «одобряй артефакты» печатался после ЛЮБОЙ стадии. После раскадровки
    он отправлял человека искать в панели то, чего там быть не может:
    `shots.json` — не артефакт одобрения, у него нет ни frontmatter, ни статуса,
    его читает съёмка. А в автономном режиме совет одобрять руками — прямая
    дезинформация: одобряет сам режим (живой прогон 2026-09-10).
    """
    approvable = [rel for rel in written if rel.endswith(".md")]
    if not approvable:
        return ("готово. Одобрять нечего: это не артефакт одобрения — "
                "статуса у него нет, его читает следующая стадия.")
    if autonomous:
        return ("готово. Одобрит автономный режим сам — в файле останется "
                "approved_by: auto.")
    return ("готово. Одобрять артефакты — factory.py approve, "
            "status: approved стадия себе не ставит.")


def _said_engine(engine, args) -> str:
    """Строка журнала: чем именно пишется эта стадия."""
    parts = [f"движок: {engine.label}"]
    if args.model:
        parts.append(f"модель {args.model}")
    if args.effort:
        parts.append(f"усилие {args.effort}")
    return " · ".join(parts)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--project", required=True)
    ap.add_argument("--stage", required=True)
    ap.add_argument("--episode")
    ap.add_argument("--model", help="модель выбранного движка")
    ap.add_argument("--engine", help=", ".join(TEXT_ENGINES))
    ap.add_argument("--effort", help="уровень усилия Claude Code или Codex")
    ap.add_argument("--codex-override", action="store_true",
                    help="с --engine codex использовать заданные модель и усилие или настройки CLI")
    ap.add_argument("--request", default="")
    ap.add_argument("--autonomous", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--run-id", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)

    if (args.stage == text_factcheck.STAGE_ID and args.engine is not None
            and args.engine.strip() != "codex"):
        print("Проверка фактов использует Codex + Jev. Укажите --engine codex или опустите --engine.")
        return 2

    load_env(ROOT)

    project_dir = Path(args.project)
    # Чем писать — из БРИФА, если не сказано иначе флагом. Один источник на
    # панель, автономный режим и терминал: иначе «чем написан сценарий»
    # зависело бы от того, кто запустил стадию.
    try:
        _fill_from_brief(args, project_dir)
    except ProjectError as error:
        print(f"некорректные настройки текстового движка: {_safe(error)}")
        return 1

    if args.stage == text_factcheck.STAGE_ID:
        return _run_factcheck(args, project_dir)

    try:
        expected = (text_stages.stage_versions(project_dir, args.stage, args.episode)
                    if load_project(project_dir / "project.json").schema_version == 2 else None)
        if args.run_id:
            check_text_stage(project_dir, args.run_id, args.stage, args.episode)
        prompt = text_stages.build_prompt(
            args.stage, project_dir, ROOT,
            request=args.request, episode=args.episode)
        if expected is not None:
            text_stages.check_stage_versions(project_dir, expected)
    except (OSError, ProjectError, ManifestError, text_stages.StageError) as e:
        print(f"стадия не собрана: {_safe(e)}")
        return 1

    try:
        engine = pick_engine(args.engine)
    except TextEngineError as e:
        print(f"нечем писать: {_safe(e)}")
        return 1

    print(_said_engine(engine, args))
    print(f"стадия: {prompt.stage.label}"
          + (f" · серия {args.episode}" if args.episode else ""))
    if prompt.outputs:
        print("ожидаются файлы: " + ", ".join(prompt.outputs))
    print("думает…")

    try:
        # Через stages.ask, а не напрямую: он же кладёт сырой ответ рядом с
        # проектом. Ответ стоит токенов, и терять его из-за неверного формата
        # или закрытой вкладки нельзя.
        answer = text_stages.ask(engine, prompt.system, prompt.user,
                                 project_dir=project_dir, stage_id=args.stage,
                                 episode=args.episode, model=args.model,
                                 effort=args.effort)
    except TextEngineError as e:
        print(f"движок отказал: {_safe(e)}")
        return 1

    if not prompt.stage.outputs:
        # Питч ничего не записывает: пока вариант не выбран, записывать нечего.
        if expected is not None:
            try:
                text_stages.check_stage_versions(project_dir, expected)
            except (OSError, ManifestError, text_stages.StageError) as error:
                print(f"ответ устарел: {_safe(error)}")
                return 1
        print()
        from factory.production import _redact

        print(_redact(answer.strip()))
        return 0

    try:
        files = text_stages.parse_files(answer)
        written = text_stages.write_files(
            args.stage, project_dir, files, episode=args.episode, run_id=args.run_id, expected=expected)
    except (OSError, ManifestError, text_stages.StageError) as e:
        print(f"ответ модели не разложить: {_safe(e)}")
        # Ответ печатаем целиком: за него уже заплачено токенами, и терять его
        # из-за неверного формата — значит платить второй раз. Журнал панели
        # при этом ограничен, поэтому называем и файл, где ответ лежит целиком.
        draft = Path("episodes", args.episode, text_stages.LAST_ANSWER) if args.episode else Path(text_stages.LAST_ANSWER)
        print(f"черновик ответа сохранён в проекте: {draft.as_posix()}")
        return 1

    for rel in written:
        print(f"записан {rel}")
    print(_said_approval(written, args.autonomous))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
