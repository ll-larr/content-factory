"""Disposable localhost server for panel_browser_smoke.cjs."""
from __future__ import annotations

import json
import math
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import wave
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from urllib.parse import urlparse


REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import serve
from factory import estimate, keys, production, takes, webapp
from factory.manifest import Manifest
from factory.montage import build_edit_list, final_path, render_signature
from factory.production_plan import build_plan
from factory.providers import voicestudio, wangp
from factory.shots import load_shots
from factory.tasks import TaskRunner
from factory.text import engine, stages
from factory.timeline import Timeline
from factory_cli_entry import _mod as cli


EMPTY, FILLED, LEGACY, EDUCATIONAL = "01-Новый проект", "02-Вечерний вокзал", "03-Архив", "04-Источники"
WIDE_MANUAL = "05-Рассвет над каналом"
CREATED = "Проверка короткого ролика"
EP = "ep01"
VOICE, REVIEW = f"{EP}/audio/v1", f"{EP}/audio/v2"
MUSIC = f"{EP}/audio/music"
ORIGINAL = "Поезд уже пришёл."
CHANGED = "Поезд задерживается на десять минут."
REFERENCE_INSTRUCTIONS = "Палитра холодного синего и тёплого янтарного. Начинайте движение камеры плавно."
INSTALLED = [
    {"provider": "wangp", "model": "z_image_turbo", "version": "smoke-1", "name": "Тестовые кадры",
     "available": True, "roles": ["image"], "capabilities": {"supports_refs": True}},
    {"provider": "wangp", "model": "fixture-motion", "version": "smoke-1", "name": "Тестовые отрезки",
     "available": True, "roles": ["video", "lipsync"], "capabilities": {"supports_audio_input": True,
          "supports_video_input": True, "supports_start_frame": True, "fps": 24}},
]
PROFILES = [{"id": "narrator-smoke", "profile_id": "narrator-smoke", "name": "Тестовый диктор", "type": "profile"},
            {"id": "actor-smoke", "profile_id": "actor-smoke", "name": "Тестовый актёр", "type": "profile"}]
BALANCE_REASONS = {
    "WaveSpeed": "ключ не задан",
    "Runware": "провайдер не отдаёт баланс через API",
    "OpenRouter": "провайдер не отдаёт баланс через API",
    "Jev": "Проверка фактов. Лимиты и расходы указаны в кабинете TypeSafe.",
}


def fail_outside(*_args, **_kwargs):
    raise RuntimeError("Network, provider submissions and task launches are disabled in this browser smoke test")


class PreviewPrice:
    unit = "$"

    @staticmethod
    def estimate(_model, _params):
        return 0.24

    submit = fail_outside
    prepare = fail_outside
    poll = fail_outside
    download = fail_outside


NO_NETWORK = """
import socket

def fail(*args, **kwargs):
    raise RuntimeError('No network or provider tasks are allowed in smoke fixture workers')

socket.socket.connect = socket.socket.connect_ex = socket.create_connection = fail
"""


REFERENCE_PROCESS = NO_NETWORK + """
import sys
import time
from pathlib import Path

script, signal, answer = sys.argv[1:4]
sys.path.insert(0, str(Path(script).parent))
import analyze_references
from factory.text import codex_models, engine

class FixtureModel:
    name = 'codex'

    def complete_with_images(self, system, user, images, *, model=None, effort=None):
        assert images and all(Path(image).read_bytes().startswith(b'\\xff\\xd8') for image in images)
        run = int(Path(signal).stem.rsplit('-', 1)[1])
        if run == 1:
            assert 'Цвет из первого, движение камеры из второго' in user and len(images) > 2
            assert (model, effort) == ('smoke-codex-vision', 'xhigh')
        elif run == 2:
            assert 'Сохранить осторожный темп' in user
            assert (model, effort) == ('smoke-codex-vision', 'medium')
        else:
            assert 'Автор не добавил пожеланий' in user and len(images) == 1
            assert (model, effort) == (None, None)
        deadline = time.monotonic() + 25
        while not Path(signal).exists():
            if time.monotonic() > deadline:
                raise RuntimeError('Smoke test did not release its local analysis task')
            time.sleep(0.05)
        return answer

engine.pick_engine = lambda chosen: FixtureModel()
codex_models.codex_models = lambda: []
analyze_references.load_env = lambda *args, **kwargs: None
raise SystemExit(analyze_references.main(sys.argv[4:]))
"""


BUILD_PROCESS = NO_NETWORK + """
import sys
from pathlib import Path

script, directory = sys.argv[1:3]
sys.path.insert(0, str(Path(script).parent))
import timeline_worker

timeline_worker.generate = fail
raise SystemExit(timeline_worker.main([directory]))
"""


class SmokeTasks(TaskRunner):
    def __init__(self, work: Path) -> None:
        super().__init__()
        self.work = work
        self.starts = 0

    def start(self, cmd, meta=None, *, finalize=None):
        metadata = meta or {}
        if (metadata.get("kind") == "references" and len(cmd) >= 2 and cmd[0] == sys.executable
                and Path(cmd[1]).resolve() == REPO / "scripts" / "analyze_references.py"):
            self.starts += 1
            signal = self.work / f"reference-{self.starts}.ready"
            local = [sys.executable, "-c", REFERENCE_PROCESS, cmd[1], str(signal), REFERENCE_INSTRUCTIONS, *cmd[2:]]
            return super().start(local, meta, finalize=finalize)
        if metadata.get("kind") == "timeline":
            return self.start_build(cmd, metadata, finalize)
        fail_outside()

    def start_build(self, cmd, meta, finalize):
        worker = REPO / "scripts" / "timeline_worker.py"
        prefix = [sys.executable, "-I", "-X", "utf8", str(worker)]
        project_name = meta.get("project")
        if (meta.get("timeline_action") != "build" or project_name not in {CREATED, WIDE_MANUAL} or meta.get("episode") != EP
                or len(cmd) != 6 or cmd[:5] != prefix):
            fail_outside()
        directory = Path(cmd[5]).resolve(strict=True)
        if directory.parent != self.work / "jobs" or not directory.name.startswith("factory-timeline-job-"):
            fail_outside()
        job = json.loads((directory / "job.json").read_bytes())
        project = self.work / "projects" / project_name
        if job.get("action") != "build" or not job.get("clips") or any(
                not Path(clip["path"]).resolve(strict=True).is_relative_to(project) for clip in job["clips"]):
            fail_outside()
        local = [*prefix[:4], "-c", BUILD_PROCESS, str(worker), str(directory)]
        return super().start(local, meta, finalize=finalize)

    def cancel(self, *args, **kwargs):
        if (self.current() or {}).get("kind") != "references":
            fail_outside()
        return super().cancel(*args, **kwargs)


def install_safety_guards(work: Path) -> None:
    # The server accepts localhost requests. It has no outgoing transport and
    # never reads .env, a key store, active jobs or the real projects directory.
    socket.socket.connect = fail_outside
    socket.socket.connect_ex = fail_outside
    socket.create_connection = fail_outside
    socket.getfqdn = lambda *_: "localhost"
    serve.load_env = cli.load_env = fail_outside
    webapp.balances = lambda *_: [{"provider": name, "balance": None, "reason": reason,
                                   "console_url": keys.PROVIDERS[name].get("console_url")}
                                  for name, reason in BALANCE_REASONS.items()]
    webapp.keys_state = lambda *_: [{"provider": name, **spec,
                                    "set": False, "mask": None} for name, spec in keys.PROVIDERS.items()]
    webapp.environment_state = lambda *_: []
    webapp.text_engines = lambda: {"engines": [], "models": []}
    engine.engine_states = lambda: []
    real_engine = type("FixtureEngine", (), {"name": "codex"})()
    engine.pick_engine = lambda name: real_engine if name == "codex" else fail_outside()
    from factory.text import codex_models
    codex_models.codex_models = lambda: []
    webapp._installed_wangp = lambda: INSTALLED
    wangp.list_models = lambda: INSTALLED
    wangp.worker_status = lambda: {"status": "idle", "version": "smoke-1"}
    wangp.start_worker = fail_outside
    wangp.stop_worker = fail_outside
    voicestudio.catalog = lambda: {"engines": [{"id": "tts-fixture", "model": "tts-fixture",
        "provider": "voicestudio", "available": True, "name": "Тестовый движок", "roles": ["tts"],
        "capabilities": {"supports_direction": True}}], "profiles": PROFILES}
    production.get_provider = estimate.get_provider = lambda *_: PreviewPrice()
    serve.RUNNER = SmokeTasks(work)


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def ffmpeg(*args) -> None:
    subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *map(str, args)],
                   check=True, capture_output=True)


def video(path: Path, filter_: str, *, sound: bool = False) -> Path:
    audio = ("-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000:duration=3.05", "-c:a", "aac") if sound else ()
    ffmpeg("-f", "lavfi", "-i", filter_, *audio, "-frames:v", "73", "-c:v", "libx264",
           "-pix_fmt", "yuv420p", "-threads", "1", path)
    return path


def tone(path: Path, frequency: int, duration: float) -> Path:
    rate = 8000
    with wave.open(str(path), "wb") as sample:
        sample.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        sample.writeframes(b"".join(struct.pack("<h", round(1600 * math.sin(2 * math.pi * frequency * i / rate)))
                                    for i in range(round(duration * rate))))
    return path


def tables(root: Path, *, approve_script: bool = True) -> None:
    story = {
        "bible/idea.md": "---\nkind: idea\n---\n\nРазговор у окна вокзала.",
        "bible/season-arc.md": "---\nkind: season-arc\n---\n\nДве короткие сцены ожидания.",
        "bible/style-guide.md": "---\nkind: style-guide\n---\n\n<!-- canonical:style -->Evening blue and warm lamps<!-- /canonical:style -->",
        "bible/craft-notes.md": "Держать план достаточно долго для реплики.",
    }
    script = f"episodes/{EP}/script.md"
    stages.write_files("story", root, story)
    stages.write_files("script", root, {script: "---\nkind: script\ncharacters: []\n---\n\nДиктор сообщает о поезде.\n"
        "Второй голос отвечает из соседнего зала."}, episode=EP)
    for path in ("bible/idea.md", "bible/season-arc.md", "bible/style-guide.md", *((script,) if approve_script else ())):
        if cli.cmd_approve(root, path) != 0:
            raise RuntimeError(f"Fixture approval failed: {path}")


def new_project(projects: Path, name: str, theme: str) -> Path:
    webapp.create_project(projects, {"name": name, "theme": theme, "genre": "live_action",
        "format": "shorts_9x16", "language": "ru", "duration_sec": 6})
    return projects / name


def prepare_filled(projects: Path, assets: Path) -> tuple[Path, dict]:
    root = new_project(projects, FILLED, "Вечерний вокзал")
    brief = json.loads((root / "project.json").read_bytes())
    image, motion = ({key: model[key] for key in ("model", "provider", "version", "capabilities")}
                     for model in INSTALLED)
    brief.update(fps=24, num_frames=73, resolution="180x320", budget_usd=2)
    brief["models"] = {"image": image, "video": motion, "audio": {"lipsync": motion,
            "music": {"model": "sonilo_music", "provider": "wavespeed"}},
            "text": {"engine": "claude-code", "model": "sonnet", "effort": "high"}}
    brief["voice_profiles"] = {
        "narrator": {"provider": "voicestudio", "engine": "tts-fixture", "profile_id": "narrator-smoke",
                     "revision": 1, "supports_direction": True},
        "porter": {"provider": "voicestudio", "engine": "tts-fixture", "profile_id": "actor-smoke",
                   "revision": 1, "supports_direction": True},
    }
    brief["character_profiles"] = {"porter": {"name": "Проводник", "appearance": "An adult in a blue coat"}}
    write_json(root / "project.json", brief)
    tables(root)
    shots = {"episode": EP, "schema_version": 2,
             "frames": [{"n": 1, "id": "platform", "prompt": "Пустая вечерняя платформа"},
                        {"n": 2, "id": "window", "prompt": "Тёплый свет в окне вагона"}],
             "segments": [{"n": 1, "id": "arrival", "start_frame_id": "platform", "prompt": "На платформе падает снег",
                           "camera": {"id": "push_in", "focus": "край платформы"}, "sync": "none"},
                          {"n": 2, "id": "announcement", "start_frame_id": "window", "prompt": "Проводник ждёт у окна",
                           "camera": {"id": "static"}, "voice_line_id": "v2", "sync": "lipsync"}]}
    audio = {"schema_version": 2, "voice_lines": [
        {"id": "v1", "speaker_id": "narrator", "segment_id": "arrival", "text": ORIGINAL,
         "direction": "Спокойно", "offset": 0.25},
        {"id": "v2", "speaker_id": "porter", "segment_id": "announcement", "text": "Сейчас проверю расписание.",
         "offset": 0.4}], "music_cues": [{"id": "music", "segment_id": "arrival", "duration": 5,
                                         "prompt": "Тихая вокзальная музыка", "offset": 0}]}
    directory = root / "episodes" / EP
    write_json(directory / "shots.json", shots)
    write_json(directory / "audio.json", audio)
    media1 = assets / "platform.mp4"
    media2 = assets / "window.mp4"
    ffmpeg("-i", media1, "-frames:v", "1", "-threads", "1", assets / "platform.png")
    ffmpeg("-i", media2, "-frames:v", "1", "-threads", "1", assets / "window.png")

    sources = {f"{EP}/storyboard/platform": assets / "platform.png", f"{EP}/storyboard/window": assets / "window.png",
               f"{EP}/segments/arrival": media1, f"{EP}/segments/announcement": media2,
               "bible/voices/narrator": assets / "narrator.wav", "bible/voices/porter": assets / "porter.wav",
               VOICE: assets / "narrator.wav", REVIEW: assets / "porter.wav", f"{EP}/lipsync/announcement": media2,
               MUSIC: assets / "music.wav"}
    manifest = Manifest(root / "manifest.json")

    def offer(item_id: str, source: Path) -> dict:
        unit = next(unit for unit in build_plan(root, EP)["units"] if unit["item_id"] == item_id)
        if not unit["input_sha"]:
            raise RuntimeError(f"Fixture has unresolved inputs for {item_id}: {unit['problems']}")
        return takes.import_take(manifest, item_id, unit["kind"], source, input_sha=unit["input_sha"], episode=EP)

    selected = {}
    for item_id, source in sources.items():
        candidate = offer(item_id, source)
        selected[item_id] = takes.decide(manifest, item_id, candidate["take_id"], "accept", input_sha=candidate["input_sha"],
                                         selection_revision=candidate["selection_revision"])["take_id"]
    plan = build_plan(root, EP)
    project = takes.load_episode_project(root, EP, manifest)
    sheet = build_edit_list(project, root, EP, load_shots(directory / "shots.json", root), manifest,
                            fmt="9x16", production_plan=plan)
    takes.record_build(manifest, EP, project, plan, sheet, media1,
                       plan_files=takes.capture_plan_files(root, EP), signature=render_signature(project, root, sheet))
    candidate = offer(REVIEW, assets / "porter-alt.wav")
    takes.request_reshoot(manifest, MUSIC, reason="Сравнить две музыкальные подложки")
    return root, {"candidate": candidate["take_id"], "old_voice": selected[REVIEW],
                  "model": image, "scene_a": f"{EP}/segments/arrival"}


def prepare_legacy(projects: Path, media: Path) -> Path:
    root = projects / LEGACY
    directory = root / "episodes" / EP
    write_json(root / "project.json", {"name": LEGACY, "type": "series", "theme": "Архив старого проекта",
        "episodes": 1, "episode_duration_sec": 3, "language": "ru",
        "models": {"image": "z_image_turbo", "video": "seedance_2_0"}})
    write_json(directory / "shots.json", {"episode": EP, "frames": [{"n": 1, "prompt": "Old station"}],
        "segments": [{"n": 1, "start_frame": 1, "prompt": "Wait"}]})
    write_json(directory / "audio.json", {})
    output = final_path(directory, "16x9")
    output.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(media, output)
    manifest = Manifest(root / "manifest.json")
    manifest.add(f"{EP}/segments/001", "segment")
    manifest.set_status(f"{EP}/segments/001", "generating")
    manifest.set_status(f"{EP}/segments/001", "generated", file=output.relative_to(root).as_posix())
    manifest.set_status(f"{EP}/segments/001", "done")
    manifest.save()
    return root


def prepare_educational(projects: Path) -> None:
    webapp.create_project(projects, {"name": EDUCATIONAL, "theme": "Проверка источников", "genre": "educational",
        "format": "shorts_9x16", "language": "ru", "duration_sec": 6})
    root = projects / EDUCATIONAL
    brief = json.loads((root / "project.json").read_bytes())
    brief["models"]["text"] = {"engine": "openrouter", "model": "custom/openrouter", "effort": None}
    brief["autonomy"] = "full"
    write_json(root / "project.json", brief)
    research = "---\nkind: research\n---\n\nПроверяем источники.\n"
    stages.write_files("research", root, {"research.md": research})
    if cli.cmd_approve(root, "research.md") != 0:
        raise RuntimeError("Fixture approval failed: research.md")
    tables(root, approve_script=False)


def prepare_wide_manual(projects: Path, media: Path) -> None:
    webapp.create_project(projects, {"name": WIDE_MANUAL, "theme": "Лодка на канале в раннем утреннем свете",
        "genre": "animation", "format": "wide_16x9", "language": "ru", "audience": "6+",
        "episodes": 1, "episode_duration_sec": 6})
    root = projects / WIDE_MANUAL
    brief = json.loads((root / "project.json").read_bytes())
    brief["autonomy"] = "manual"
    brief["models"]["text"] = {"engine": "codex", "model": None, "effort": None}
    write_json(root / "project.json", brief)

    timeline = Timeline(root, EP)
    revision = timeline.view()["revision"]
    for label, boat in (("Лодка у берега.png", 140), ("Лодка на середине канала.png", 360)):
        shot = media / label
        ffmpeg("-f", "lavfi", "-i", "color=c=0x29354e:s=640x360,"
            "drawbox=x=0:y=142:w=640:h=36:color=0xc28b6b:t=fill,"
            "drawbox=x=0:y=178:w=640:h=182:color=0x224760:t=fill,"
            "drawbox=x=0:y=114:w=155:h=93:color=0x182b3e:t=fill,"
            "drawbox=x=22:y=141:w=104:h=6:color=0xe6b680:t=fill,"
            "drawbox=x=466:y=98:w=174:h=109:color=0x182b3e:t=fill,"
            "drawbox=x=495:y=134:w=109:h=6:color=0xe6b680:t=fill,"
            "drawbox=x=35:y=231:w=570:h=3:color=0x537a83:t=fill,"
            "drawbox=x=75:y=297:w=490:h=4:color=0x537a83:t=fill,"
            f"drawbox=x={boat}:y=255:w=123:h=14:color=0xf0b77a:t=fill,"
            f"drawbox=x={boat + 29}:y=242:w=58:h=13:color=0xeddace:t=fill",
            "-frames:v", "1", "-threads", "1", shot)
        revision = timeline.upload(label, shot.read_bytes(), revision)["revision"]


def serve_fixtures(work: Path) -> None:
    if not work.is_relative_to(Path(tempfile.gettempdir()).resolve()) or not work.name.startswith("content-factory-smoke-work-"):
        raise ValueError("The smoke server only accepts a work directory allocated in the system temp folder")
    projects, media = work / "projects", work / "fixtures"
    jobs = work / "jobs"
    jobs.mkdir()
    tempfile.tempdir = str(jobs)
    media.mkdir()
    wide = video(media / "wide.mp4", "color=c=0x14324d:s=320x180:r=24,drawbox=x=0:y=138:w=320:h=4:color=0x89a1bb:t=fill")
    video(media / "platform.mp4", "color=c=0x14324d:s=180x320:r=24,"
          "drawbox=x=11:y=55:w=158:h=150:color=0x384f6a:t=fill,"
          "drawbox=x=18:y=125:w=28:h=38:color=0xd6a065:t=fill,"
          "drawbox=x=85:y=94:w=45:h=12:color=0xacbeda:t=fill,"
          "drawbox=x=0:y=252:w=180:h=4:color=0x89a1bb:t=fill")
    video(media / "window.mp4", "color=c=0x324760:s=180x320:r=24,"
          "drawbox=x=19:y=57:w=142:h=174:color=0x876951:t=fill,"
          "drawbox=x=24:y=63:w=132:h=163:color=0xd8ad7b:t=fill,"
          "drawbox=x=94:y=63:w=7:h=163:color=0x876951:t=fill,"
          "drawbox=x=120:y=151:w=21:h=60:color=0x3e4b54:t=fill", sound=True)
    ref_photo = media / "Палитра вокзала.jpg"
    ffmpeg("-i", media / "platform.mp4", "-frames:v", 1, "-threads", 1, ref_photo)
    ref_video = video(media / "Камера у окна.mp4", "color=c=0x20344d:s=180x320:r=24[hall];"
        "color=c=0x96673f:s=76x128:r=24,drawbox=x=2:y=2:w=72:h=124:color=0xc49b64:t=5,"
        "drawbox=x=33:y=4:w=4:h=120:color=0xc49b64:t=fill[window];"
        "[hall][window]overlay=x='21+15*t':y='70+5*t',drawbox=x=0:y=255:w=180:h=3:color=0x869eae:t=fill", sound=True)
    for name, hz, duration in (("narrator", 880, 1.1), ("porter", 630, 1.2), ("porter-alt", 700, 1.2), ("music", 220, 5)):
        tone(media / f"{name}.wav", hz, duration)
    install_safety_guards(work)
    new_project(projects, EMPTY, "Новый проект без исполнителей")
    filled, expected = prepare_filled(projects, media)
    prepare_legacy(projects, wide)
    prepare_educational(projects)
    prepare_wide_manual(projects, media)
    serve.PROJECTS_ROOT = projects
    audit = []
    lock = Lock()

    class SmokeHandler(serve.Handler):
        def do_GET(self):
            if self.path != "/__smoke/state":
                return super().do_GET()
            plan = build_plan(filled, EP)
            settings = json.loads((filled / "project.json").read_bytes())
            latest = takes.active_build(filled, EP)
            with lock:
                changes = list(audit)
            self._json({"model": settings["models"]["image"], "posts": changes, "build": latest["build_id"],
                        "mode": settings["autonomy"], "bypass_permission": settings["bypass_permission"],
                        "sound": {scene["id"]: scene["sound"]["mode"] for scene in plan["segments"]},
                        "units": {unit["item_id"]: {"status": unit["status"], "current": unit["current"],
                            "take_id": (unit.get("selected") or {}).get("take_id")} for unit in plan["units"]},
                        "text": next(row["text"] for row in plan["voice_lines"] if row["id"] == "v1")})

        def do_POST(self):
            path = urlparse(self.path).path
            with lock:
                audit.append(path)
            if path not in {"/api/production/edit", "/api/production/decide", "/api/models",
                            "/api/references/upload", "/api/references", "/api/cancel",
                            "/api/new", "/api/project-edit", "/api/delete", "/api/settings",
                            "/api/timeline", "/api/timeline/upload"}:
                return self._error(403, "This smoke server only permits fixture edits, local references and local assembly")
            return super().do_POST()

        def _post_json(self, path, payload):
            project = payload.get("project")
            action = payload.get("action")
            timeline_edit = (project == CREATED and action in {"add", "edit", "move", "build"}
                             or project == WIDE_MANUAL and action == "build")
            if ((path == "/api/new" and payload.get("name") != CREATED)
                    or (path in {"/api/project-edit", "/api/delete"} and project != CREATED)
                    or (path == "/api/settings" and (project not in {CREATED, FILLED, EDUCATIONAL}
                        or not set(payload) <= {"project", "autonomy", "bypass_permission"}))
                    or (path == "/api/timeline" and (not timeline_edit or payload.get("episode") != EP))):
                return self._error(403, "This operation is outside the browser fixture")
            return super()._post_json(path, payload)

        def _upload_timeline(self, query, data):
            options = self._reference_query(query, {"project", "episode", "name", "revision", "clip_id"})
            if options.get("project") != CREATED or options.get("episode") != EP:
                return self._error(403, "Manual montage only uses the disposable browser project")
            return super()._upload_timeline(query, data)

        def log_message(self, _format, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), SmokeHandler) as server:
        print(json.dumps({"url": f"http://127.0.0.1:{server.server_port}", "empty": EMPTY, "filled": FILLED, "legacy": LEGACY,
                          "educational": EDUCATIONAL, "created": CREATED, "wide_manual": WIDE_MANUAL,
                          "second_frame": str(media / "window.png"),
                          "episode": EP, "voice": VOICE, "review": REVIEW, "music": MUSIC,
                          "original": ORIGINAL, "changed": CHANGED, "ref_photo": str(ref_photo), "ref_video": str(ref_video),
                          "reference_instructions": REFERENCE_INSTRUCTIONS, **expected}, ensure_ascii=False), flush=True)
        server.serve_forever()


if __name__ == "__main__":
    serve_fixtures(Path(sys.argv[1]).resolve())
