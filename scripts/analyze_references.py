"""Разобрать визуальные референсы проекта одним запросом выбранной модели."""
from __future__ import annotations

import argparse
import tempfile
from pathlib import Path

from factory.env import load_env
from factory.production import _safe
from factory.project import ProjectError, TEXT_ENGINES
from factory.references import MAX_PROMPT_CHARS, ReferenceError
from factory.text.engine import TextEngineError
from factory.text.references import analyze, prepare_analysis

ROOT = Path(__file__).resolve().parent.parent


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--id", required=True)
    parser.add_argument("--revision", required=True, type=int)
    parser.add_argument("--episode")
    parser.add_argument("--engine", required=True, choices=TEXT_ENGINES)
    parser.add_argument("--model")
    parser.add_argument("--effort")
    parser.add_argument("--codex-override", action="store_true")
    prompts = parser.add_mutually_exclusive_group()
    prompts.add_argument("--prompt", default="")
    prompts.add_argument("--prompt-file", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--result-file", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    load_env(ROOT)

    prompt = args.prompt
    try:
        if args.prompt_file is not None:
            with args.prompt_file.open("rb") as source:
                prompt = source.read(4 * MAX_PROMPT_CHARS + 1).decode("utf-8")
        prepared = prepare_analysis(
            args.project, args.id, args.revision, prompt=prompt, episode=args.episode,
            engine=args.engine, model=args.model, effort=args.effort,
            codex_override=args.codex_override, inherit_brief=args.result_file is None)
    except (ProjectError, ReferenceError, TextEngineError) as error:
        print(f"Разбор не начат. {_safe(error)}")
        return 2
    except (OSError, ValueError):
        print("Разбор не начат. Не удалось прочитать проект или пояснения.")
        return 2

    print("Изучаю изображения и последовательности кадров…")
    previous_tempdir = tempfile.tempdir
    try:
        if args.result_file is not None:
            # Панель удаляет временный каталог даже после принудительной
            # остановки, включая рабочие копии кадров, созданные движком.
            tempfile.tempdir = str(args.result_file.resolve().parent)
        instructions = analyze(prepared)
        if args.result_file is None:
            prepared.save(instructions)
        else:
            with args.result_file.open("xb") as target:
                target.write(instructions.encode("utf-8"))
    except (ReferenceError, TextEngineError) as error:
        print(f"Разбор не сохранён. {_safe(error)}")
        return 1
    except (OSError, ValueError):
        print("Разбор не сохранён. Не удалось записать инструкции.")
        return 1
    finally:
        tempfile.tempdir = previous_tempdir

    print("Инструкции сохранены." if args.result_file is None else "Визуальный разбор получен.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
