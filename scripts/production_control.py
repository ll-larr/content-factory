"""Действия автора Content Factory. Использует те же проверки, что панель.

  python scripts/production_control.py --project projects/demo --episode ep01 edits
  python scripts/production_control.py --project projects/demo --episode ep01 history --item-id ep01/audio/v1
  python scripts/production_control.py --project projects/demo --episode ep01 import --item-id ep01/audio/v1 --input-sha SHA --file v1.wav
  python scripts/production_control.py --project projects/demo --episode ep01 edit --payload-file edit.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from factory.env import load_env
from factory.production import _safe
from factory.production_web import (READ_ACTIONS, WRITE_ACTIONS, import_path, read_action,
                                    write_action)
from factory.providers.base import ProviderError


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--episode", required=True)
    parser.add_argument("action", choices=sorted(READ_ACTIONS | WRITE_ACTIONS))
    body = parser.add_mutually_exclusive_group()
    body.add_argument("--payload", help="JSON с параметрами действия")
    body.add_argument("--payload-file", type=Path, help="файл JSON с параметрами действия")
    parser.add_argument("--item-id")
    parser.add_argument("--input-sha")
    parser.add_argument("--plan-sha")
    parser.add_argument("--file", type=Path, help="локальный путь для импорта")
    parser.add_argument("--build-id")
    parser.add_argument("--take-id")
    parser.add_argument("--target-id", help="постоянный ID для подтверждения прежнего материала")
    parser.add_argument("--selection-revision", type=int)
    parser.add_argument("--decision", choices=("accept", "accept-notes", "reject"))
    parser.add_argument("--reason")
    parser.add_argument("--attempt-id")
    parser.add_argument("--outcome", choices=("not_sent", "job_known", "cost_confirmed", "allow_retry"))
    parser.add_argument("--acknowledge-duplicate", action="store_true", default=None,
                        help="подтвердить риск повторного заказа и списания")
    parser.add_argument("--external-id")
    parser.add_argument("--actual-cost-usd", type=float)
    parser.add_argument("--model")
    parser.add_argument("--operation", choices=("start", "stop"))
    args = parser.parse_args(argv)
    load_env(Path(__file__).resolve().parents[1])
    try:
        values = (json.loads(args.payload_file.read_bytes()) if args.payload_file else
                  json.loads(args.payload) if args.payload else {})
        if not isinstance(values, dict):
            raise ValueError("параметры должны быть JSON-объектом")
        values.update({key: value for key, value in vars(args).items() if value is not None
                       and key not in {"action", "episode", "project", "payload", "payload_file", "file"}})
        if args.action == "import" and args.file:
            result = import_path(args.project, args.episode, values.get("item_id"), args.file,
                                 input_sha=values.get("input_sha"), selection_revision=values.get("selection_revision"))
        elif args.action in READ_ACTIONS and not (args.action == "worker" and values.get("operation")):
            result = read_action(args.project, args.episode, args.action, values)
        else:
            result = write_action(args.project, args.episode, args.action, values)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ProviderError, ValueError) as exc:
        print(f"ОШИБКА: {_safe(exc)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
