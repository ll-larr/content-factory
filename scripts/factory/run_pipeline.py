"""Штатный запуск версии 2. Решения по входам принадлежат плану и прогону."""
from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path
from threading import Thread

from factory import production, takes
from factory.manifest import Manifest
from factory.preprod import (PAID_STAGES, artifact_state, artifact_written, cli_stage, next_stage,
                             episode_cast, production_gate, project_artifacts, stage_problems, unit_stage)
from factory.production_plan import build_plan
from factory.providers.local_state import LockBusy, lock_file
from factory.safety import inside


SCRIPTS = Path(__file__).resolve().parents[1]


class PipelineError(ValueError):
    pass


class RunClosed(PipelineError):
    pass


def _active(root: Path, run_id: str) -> dict:
    run = production.get_run(root, run_id)
    if run["status"] != "active":
        raise RunClosed(f"Прогон {run['status']}")
    return run


def _invoke(root: Path, run_id: str, script: str, args: list[str]) -> None:
    """Тот же CLI и гейты, что у отдельного шага, с наблюдением отмены прогона."""
    _active(root, run_id)
    cmd = [sys.executable, str(SCRIPTS / script), *args]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, encoding="utf-8", errors="replace") as proc:
        def drain() -> None:
            for line in proc.stdout:
                print(production._safe(line), flush=True)

        reader = Thread(target=drain, daemon=True)
        reader.start()
        try:
            while True:
                try:
                    code = proc.wait(timeout=0.5)
                    break
                except subprocess.TimeoutExpired:
                    _active(root, run_id)
        except (RunClosed, KeyboardInterrupt):
            if proc.poll() is None:
                proc.terminate()
            raise
        finally:
            reader.join(timeout=2)
    _active(root, run_id)
    if code:
        raise PipelineError(f"Стадия завершилась с кодом {code}")


def _approve_texts(root: Path, run: dict) -> None:
    """Фиксирует авторство согласований в границах выбранных серий."""
    cast = {name for ep in run["episodes"] for name in episode_cast(root, ep)}
    for path in project_artifacts(root):
        rel = path.relative_to(root)
        if rel.parts[:2] == ("bible", "characters") and path.stem not in cast:
            continue
        if rel.parts[0] == "episodes":
            if rel.parts[1] not in run["episodes"]:
                continue
            if not run["bypass_permission"] and (path.parent / "shots.json").exists():
                continue
        if not artifact_written(path) or artifact_state(root, path) == "approved":
            continue
        if rel.name == "script.md":
            from factory.preprod import fact_check_problem

            if fact_check_problem(root, rel.parts[1]):
                continue
        _invoke(root, run["run_id"], "factory.py", ["approve", "--project", str(root), "--auto",
                                                    "--run-id", run["run_id"], rel.as_posix()])


def _bind(root: Path, episode: str, run: dict, *, assign: bool = False) -> dict:
    if run["mode"] == "full":
        production.bind_plan(root, episode, run["run_id"], apply_voice_assignments=assign)
    plan = build_plan(root, episode)
    active = _active(root, run["run_id"])
    if active["plan_shas"].get(episode) != plan["plan_sha"]:
        raise PipelineError(f"{episode}: план изменился, подтвердите новый запуск")
    return plan


def _accept(root: Path, episode: str, run: dict, item_id: str, candidate: dict) -> None:
    if run["mode"] != "full":
        return
    plan = _bind(root, episode, run)
    unit = next((unit for unit in plan["units"] if unit["item_id"] == item_id), None)
    if unit is None or unit["input_sha"] != candidate["input_sha"]:
        raise PipelineError(f"{item_id}: входы кандидата изменились")
    if not run["bypass_permission"] and takes.needs_manual_review(unit["kind"], unit.get("selected"), unit["input_sha"]):
        return
    checkpoint = {"item_id": item_id, "take_id": candidate["take_id"], "decision": "accept",
                  "input_sha": candidate["input_sha"], "selection_revision": candidate["selection_revision"],
                  "actor": "auto", "episode": episode, "run_id": run["run_id"], "plan_sha": plan["plan_sha"],
                  "reason": f"Проверки пройдены в прогоне {run['run_id']}"}
    _active(root, run["run_id"])
    takes.decide_many(Manifest(root / "manifest.json"), [checkpoint])


def _media(root: Path, episode: str, run: dict, stage: str | None, item_id: str | None,
           declined: dict[str, str]) -> None:
    plan = _bind(root, episode, run, assign=run["bypass_permission"])
    if stage == "render":
        active = Manifest(root / "manifest.json")
        production._check_selection(production._run(active, run["run_id"]), episode, plan)
        if blockers := production_gate(root, "render", episode, snapshot=plan):
            raise PipelineError(". ".join(blockers))
        _invoke(root, run["run_id"], "render.py", ["--project", str(root), "--episode", episode,
                                                   "--run-id", run["run_id"]])
        return

    if stage == "production_review":
        waiting = [unit["item_id"] for unit in plan["units"] if unit["required"] and unit["status"] == "review"]
        raise PipelineError(". ".join(["Материалы ожидают приёмки: " + ", ".join(waiting), *declined.values()]))

    candidates = [unit for unit in plan["units"] if unit["required"] and unit["status"] == "ready"
                  and unit["item_id"] not in declined
                  and (item_id is None or unit["item_id"] == item_id)
                  and (stage is None or unit_stage(unit) == stage)]
    if not candidates:
        blocked = [f"{unit['item_id']}: " + ". ".join(unit["problems"])
                   for unit in plan["units"] if unit["required"] and unit["status"] in {"blocked", "unknown", "waiting"}]
        raise PipelineError(". ".join(plan["problems"] + blocked + list(declined.values()))
                            or "Подходящая работа ждёт входов или приёмки")
    stage = stage or unit_stage(candidates[0])
    if blockers := production_gate(root, stage, episode, snapshot=plan):
        raise PipelineError(". ".join(blockers))
    batch = [unit["item_id"] for unit in candidates if unit_stage(unit) == stage]
    failures = []
    for outcome in production.execute_batch(root, episode, batch, run["run_id"], wait=True):
        item = outcome["item_id"]
        print(f"{item} · {outcome['status']}", flush=True)
        if outcome["status"] != "published":
            message = f"{item}: {outcome.get('problem') or outcome['status']}"
            declined[item] = message
            failures.append(message)
        elif not run["bypass_permission"]:
            try:
                _accept(root, episode, run, item, outcome["take"])
            except (production.ProductionConflict, takes.TakeConflict) as exc:
                declined[item] = production._safe(exc)
    if failures and run["mode"] == "checkpoints":
        raise PipelineError(". ".join(failures))


def drive(project_dir: Path, run_id: str, *, stage: str | None = None,
          item_id: str | None = None, episode: str | None = None) -> dict:
    """Продвигает только уже подтверждённый прогон и оставляет его итог на диске."""
    root = Path(project_dir).resolve()
    identifier = hashlib.sha256(run_id.encode("utf-8")).hexdigest()
    lock = root / ".production-runs" / f"{identifier}.lock"
    if not inside(root, lock):
        raise PipelineError("Журнал прогонов должен находиться внутри проекта")
    lock.parent.mkdir(parents=True, exist_ok=True)
    try:
        with lock_file(lock, timeout=0):
            return _drive(root, run_id, stage, item_id, episode)
    except LockBusy as exc:
        raise PipelineError("Этот прогон уже ведёт другой процесс") from exc


def _drive(root: Path, run_id: str, stage: str | None,
           item_id: str | None, episode: str | None) -> dict:
    try:
        run = _active(root, run_id)
        if run["mode"] == "checkpoints":
            if episode is None:
                episode = run["episodes"][0]
            if episode not in run["episodes"]:
                raise PipelineError("Серия не входит в подтверждённый прогон")
            run = production.claim_checkpoint(root, run_id, episode, stage, item_id)
            recovered = _recover(root, run)
            if not recovered or any(outcome["status"] != "published" for outcome in recovered):
                _media(root, episode, run, run.get("stage"), run.get("item_id"), {})
            else:
                plan = _bind(root, episode, run)
                if any(unit["required"] and unit["status"] == "ready" and unit_stage(unit) == run.get("stage")
                       and run.get("item_id") in (None, unit["item_id"]) for unit in plan["units"]):
                    _media(root, episode, run, run["stage"], run["item_id"], {})
        else:
            if stage is not None or item_id is not None or episode is not None:
                raise PipelineError("полный прогон использует сохранённый список работ и серий")
            _recover(root, run)
            _drive_full(root, run)
        return production.finish_run(root, run_id)
    except RunClosed:
        return production.get_run(root, run_id)
    except KeyboardInterrupt:
        return production.cancel_run(root, run_id)
    except (OSError, ValueError) as exc:
        latest = production.get_run(root, run_id)
        if latest["status"] != "active":
            return latest
        return production.finish_run(root, run_id, status="stopped", reason=production._safe(exc))


def _recover(root: Path, run: dict) -> list[dict]:
    """Продолжает сверку ранее записанных попыток. Новых отправок здесь нет."""
    outcomes = []
    for row in run["reservations"]:
        episode, item = row["episode"], row["item_id"]
        _active(root, run["run_id"])
        if row["status"] in takes.ACTIVE:
            try:
                row = production.reconcile_attempt(root, episode, item, row["attempt_id"])
            except (OSError, ValueError):
                continue
        outcomes.append(row)
        if row["status"] == "published" and run["mode"] == "full" and not run["bypass_permission"]:
            manifest = Manifest(root / "manifest.json")
            candidate = next((take for take in takes.list_candidates(manifest, item)
                              if take["attempt_id"] == row["attempt_id"]), None)
            if candidate:
                try:
                    _accept(root, episode, run, item, candidate)
                except (production.ProductionConflict, takes.TakeConflict):
                    continue
    return outcomes


def _drive_full(root: Path, run: dict) -> None:
    seen = set()
    declined: dict[str, str] = {}
    run_id = run["run_id"]
    while True:
        _active(root, run_id)
        if run["bypass_permission"]:
            _approve_texts(root, run)
        for episode in run["episodes"]:
            directory = root / "episodes" / episode
            if ((directory / "shots.json").is_file()
                    or run["bypass_permission"] and artifact_state(root, directory / "script.md") == "approved"):
                _bind(root, episode, run, assign=run["bypass_permission"] and (directory / "audio.json").is_file())
        review_problems = {}
        if run["bypass_permission"]:
            changed = False
            for episode in run["episodes"]:
                accepted, review_problems[episode] = production.accept_pending(root, episode, run_id)
                changed = changed or bool(accepted)
                for item in accepted:
                    print(f"{item} · принят автоматически", flush=True)
            if changed:
                continue
        else:
            _approve_texts(root, run)
        step = next_stage(root, episodes=run["episodes"], excluded_units=set(declined),
                          ignore_selected_review=run["bypass_permission"])
        if step is None:
            unfinished = [ep for ep in run["episodes"] if build_plan(root, ep)["assembly"]["status"] != "ready"]
            if unfinished:
                raise PipelineError("Подтвердите незавершённые входы серий: " + ", ".join(unfinished))
            return
        stage, episode = step
        production.set_run_stage(root, run_id, stage, episode)
        plan = build_plan(root, episode) if episode is not None else None
        state = (stage, episode, plan["plan_sha"] if plan else None, frozenset(declined), tuple(
            (unit["item_id"], unit["status"], unit["input_sha"]) for unit in (plan["units"] if plan else [])))
        if state in seen:
            raise PipelineError(f"Стадия {stage} не завершилась. Проверьте её входы и журнал")
        seen.add(state)
        if stage == "production_review" and run["bypass_permission"]:
            issues = [*review_problems[episode].values(), *declined.values()]
            raise PipelineError(". ".join(issues) or f"{episode}: нет актуальных дублей для автоматической приёмки")
        if stage in PAID_STAGES or stage in {"production_review", "production_blocked"}:
            _media(root, episode, run, stage, None, declined)
            continue
        blockers, _ = stage_problems(root, stage, episode)
        if blockers:
            raise PipelineError(". ".join(blockers))
        production.check_text_stage(root, run_id, cli_stage(stage), episode)
        args = ["--project", str(root), "--stage", cli_stage(stage), "--autonomous", "--run-id", run_id]
        if episode is not None:
            args += ["--episode", episode]
        _invoke(root, run_id, "text_stage.py", args)
        if stage in {"storyboard", "audio_plan"}:
            _bind(root, episode, run, assign=stage == "audio_plan" and run["bypass_permission"])
