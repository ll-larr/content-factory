"""CLI ревью сгенерированных кадров и отрезков (спека ревью §5).

Для ревьюера — человека и Claude-режиссёра. Запускать из корня репозитория:
  python scripts/review.py --project projects/<проект> list --status generated
  python scripts/review.py --project projects/<проект> accept <id> [<id> ...]
  python scripts/review.py --project projects/<проект> accept-notes <id> --notes "..."
  python scripts/review.py --project projects/<проект> reject <id> --reason "..."
  python scripts/review.py --project projects/<проект> requeue <id>
  python scripts/review.py --project projects/<проект> import <id> <file>
  python scripts/review.py --project projects/<проект> history <id>
  python scripts/review.py --project projects/<проект> builds <episode>
  python scripts/review.py --project projects/<проект> restore <episode> <build_id>
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from factory import takes
from factory.env import load_env
from factory.manifest import Manifest, ManifestError


def _show(item_id: str, item: dict, status: str | None) -> bool:
    if status and item["status"] != status:
        return False
    take_id = item.get("take_id")
    details = f"\ttake={take_id}\tinput_sha={item.get('input_sha') or '-'}" if take_id else ""
    print(f"{item_id}\t{item['status']}\t"
          f"attempts={item.get('attempts', 0)}\t"
          f"reject_count={item.get('reject_count', 0)}\t{item.get('file') or '-'}{details}")
    return True


def _list(manifest: Manifest, status: str | None, episode: str | None) -> None:
    shown = 0
    versioned = takes.is_versioned(manifest)
    units = {}
    if versioned and episode is not None:
        from factory.production_plan import build_plan

        units = {unit["item_id"]: unit for unit in
                 build_plan(manifest.path.parent, episode, manifest=manifest)["units"]}
    for item_id, item in sorted(manifest.data["items"].items()):
        if episode is not None and not (item_id.startswith(f"{episode}/") or item_id in units):
            continue
        if versioned:
            candidates = takes.list_candidates(manifest, item_id, episode=episode)
            selected = takes.selected_item(manifest, item_id, episode=episode,
                                           input_sha=units.get(item_id, {}).get("input_sha"))
            if selected or candidates:
                for take in ([selected] if selected else []) + candidates:
                    shown += _show(item_id, {**item, **take}, status)
                continue
            if item["status"] in takes.ACCEPTED | {"generated"}:
                item = {**item, "status": "unavailable", "file": None}
        shown += _show(item_id, item, status)
    if not shown:
        where = f" со статусом {status}" if status else ""
        print(f"нечего показать: в манифесте нет ни одного item{where}")


def _print(data) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _plan_unit(manifest: Manifest, item_id: str, episode: str | None) -> tuple[str, str, str]:
    from factory.production_plan import build_plan

    project_dir = manifest.path.parent
    scope = item_id.split("/", 1)[0]
    if scope != "bible":
        if episode and episode != scope:
            raise ManifestError(f"{item_id}: выбрана другая серия")
        episode = scope
    elif not episode:
        episodes = [path.name for path in (project_dir / "episodes").glob("*") if path.is_dir()]
        if len(episodes) != 1:
            raise ManifestError(f"{item_id}: укажите --episode")
        episode = episodes[0]
    plan = build_plan(project_dir, episode, manifest=manifest)
    unit = next((unit for unit in plan["units"] if unit["item_id"] == item_id), None)
    if unit is None or not unit.get("input_sha"):
        raise ManifestError(f"{item_id}: в текущем плане нет проверяемой версии входов")
    return unit["kind"], unit["input_sha"], episode


def _decisions(manifest: Manifest, args) -> list[dict]:
    item_ids = args.ids if args.command == "accept" else [args.id]
    if len(item_ids) > 1 and (args.take or args.selection_revision is not None):
        raise ManifestError("--take и --selection-revision применимы к одной единице")
    decisions = []
    for item_id in item_ids:
        candidates = takes.list_candidates(manifest, item_id, episode=args.episode)
        if args.take:
            candidates = [candidate for candidate in candidates if candidate["take_id"] == args.take]
        elif args.command != "reject" and (manifest.path.parent / "project.json").is_file():
            attempts = takes._unit(manifest, item_id).get("attempts", {})
            episodes = {attempts.get(candidate["attempt_id"], {}).get("episode") for candidate in candidates} - {None}
            episode = args.episode or (next(iter(episodes)) if len(episodes) == 1 else None)
            _, input_sha, _ = _plan_unit(manifest, item_id, episode)
            candidates = [candidate for candidate in candidates if candidate["input_sha"] == input_sha]
        if len(candidates) != 1:
            raise ManifestError(f"{item_id}: " + ("укажите ID кандидата через --take" if candidates
                                                  else "нет доступного кандидата"))
        take = candidates[0]
        decisions.append({"item_id": item_id, "take_id": take["take_id"],
                          "input_sha": take["input_sha"], "actor": args.actor,
                          "episode": args.episode,
                          "decision": args.command, "selection_revision": args.selection_revision,
                          "reason": getattr(args, "notes", None) or getattr(args, "reason", "")})
    return decisions


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--project", required=True)
    sub = ap.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="показать items манифеста")
    p_list.add_argument("--status", help="фильтр по статусу")
    p_list.add_argument("--episode", help="выбор и история конкретной серии")

    p_accept = sub.add_parser("accept", help="generated -> done")
    p_accept.add_argument("ids", nargs="+")

    p_notes = sub.add_parser("accept-notes",
                             help="generated -> accepted_with_notes")
    p_notes.add_argument("id", help="один item id")
    p_notes.add_argument("--notes", required=True)

    p_reject = sub.add_parser("reject", help="generated -> rejected")
    p_reject.add_argument("id", help="один item id")
    p_reject.add_argument("--reason", required=True)

    p_requeue = sub.add_parser(
        "requeue", help="rejected | accepted_with_notes | done -> pending")
    p_requeue.add_argument("id", help="один item id")
    p_requeue.add_argument("--reason", default="")
    p_requeue.add_argument("--actor", default="user")
    p_requeue.add_argument("--episode")
    p_requeue.add_argument("--input-sha")
    p_requeue.add_argument("--selection-revision", type=int)

    for parser in (p_accept, p_notes, p_reject):
        parser.add_argument("--take", help="ID конкретного кандидата")
        parser.add_argument("--selection-revision", type=int, help="версия выбора из истории")
        parser.add_argument("--actor", default="user")
        parser.add_argument("--episode")

    sub.add_parser("migrate", help="зарегистрировать прежние файлы в истории")
    p_history = sub.add_parser("history", help="показать выбор, кандидатов и попытки")
    p_history.add_argument("id")
    p_history.add_argument("--episode")
    p_import = sub.add_parser("import", help="сохранить локальный файл как кандидат")
    p_import.add_argument("id")
    p_import.add_argument("file", type=Path)
    p_confirm = sub.add_parser("confirm-legacy", help="подтвердить соответствие файла текущим входам")
    p_confirm.add_argument("id")
    p_confirm.add_argument("--take")
    for parser in (p_import, p_confirm):
        parser.add_argument("--episode")
        parser.add_argument("--actor", default="user")
        parser.add_argument("--input-sha", help="отпечаток из проверенного плана")
        parser.add_argument("--selection-revision", type=int)
    p_confirm.add_argument("--plan-sha", help="версия проверенного плана")
    p_bind = sub.add_parser("bind-legacy", help="уточнить неоднозначное соответствие ID")
    p_bind.add_argument("id")
    p_bind.add_argument("target_id")
    p_bind.add_argument("--actor", default="user")
    p_builds = sub.add_parser("builds", help="показать сохранённые версии выпуска")
    p_builds.add_argument("episode")
    p_restore = sub.add_parser("restore", help="вернуть проверяемую версию выпуска")
    p_restore.add_argument("episode")
    p_restore.add_argument("build_id")

    args = ap.parse_args(argv)
    load_env(Path(__file__).resolve().parents[1])
    root = Path(args.project).resolve()
    try:
        manifest = Manifest(root / "manifest.json")
        if args.command == "list":
            _list(manifest, args.status, args.episode)
            return 0
        if args.command == "history":
            episode, input_sha = args.episode, None
            if takes.is_versioned(manifest):
                try:
                    _, input_sha, episode = _plan_unit(manifest, args.id, episode)
                except ManifestError:
                    episode = takes._episode(manifest, args.id, episode)
            _print(takes.item_history(manifest, args.id, episode=episode, input_sha=input_sha))
            return 0
        if args.command == "builds":
            _print(takes.list_builds(root, args.episode))
            return 0
        if args.command == "restore":
            _print(takes.restore_build(root, args.episode, args.build_id))
            return 0
        if args.command == "bind-legacy":
            _print(takes.bind_legacy(manifest, args.id, args.target_id, actor=args.actor))
            return 0
        if args.command in {"migrate", "import", "confirm-legacy"}:
            if args.command == "migrate":
                takes.activate_project_v2(manifest)
                return 0
            takes.upgrade(manifest)
            kind, input_sha, episode = _plan_unit(manifest, args.id, args.episode)
            if args.input_sha is not None and args.input_sha != input_sha:
                raise ManifestError(f"{args.id}: проверенная версия входов изменилась")
            if args.command == "import":
                _print(takes.import_take(manifest, args.id, kind, args.file,
                                         input_sha=input_sha, actor=args.actor, episode=episode,
                                         selection_revision=args.selection_revision))
            else:
                _print(takes.confirm_legacy(manifest, args.id, input_sha=input_sha,
                                             actor=args.actor, episode=episode, take_id=args.take,
                                             selection_revision=args.selection_revision, plan_sha=args.plan_sha))
            return 0
        if takes.is_versioned(manifest):
            if args.command == "requeue":
                episode, input_sha = args.episode, args.input_sha
                if input_sha is None and (root / "project.json").is_file():
                    _, input_sha, episode = _plan_unit(manifest, args.id, episode)
                takes.request_reshoot(manifest, args.id, reason=args.reason, actor=args.actor,
                                      episode=episode, input_sha=input_sha, selection_revision=args.selection_revision)
            else:
                takes.decide_many(manifest, _decisions(manifest, args))
            return 0

        # Все переходы старой приёмки сохраняются в одном манифесте.
        if args.command == "accept":
            for item_id in args.ids:
                manifest.set_status(item_id, "done")
        elif args.command == "accept-notes":
            manifest.set_status(args.id, "accepted_with_notes",
                                notes=args.notes)
        elif args.command == "reject":
            manifest.set_status(args.id, "rejected",
                                reject_reason=args.reason)
        elif args.command == "requeue":
            manifest.set_status(args.id, "pending")
        manifest.save()
    except (OSError, ValueError) as e:
        print(f"ОШИБКА: {e}", file=sys.stderr)
        if args.command == "accept" and len(args.ids) > 1:
            print("Ни один из переходов не сохранён.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    # Защита от кириллицы на legacy cp1251-консоли Windows
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
