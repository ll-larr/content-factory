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
from factory import estimate, production, takes, webapp
from factory.manifest import Manifest
from factory.montage import build_edit_list, final_path, render_signature
from factory.production_plan import build_plan
from factory.providers import voicestudio, wangp
from factory.shots import load_shots
from factory.text import stages
from factory_cli_entry import _mod as cli


EMPTY, FILLED, LEGACY = "01-Новый проект", "02-Вечерний вокзал", "03-Архив"
EP = "ep01"
VOICE, REVIEW = f"{EP}/audio/v1", f"{EP}/audio/v2"
MUSIC = f"{EP}/audio/music"
ORIGINAL = "Поезд уже пришёл."
CHANGED = "Поезд задерживается на десять минут."
INSTALLED = [
    {"provider": "wangp", "model": "z_image_turbo", "version": "smoke-1", "name": "Тестовые кадры",
     "available": True, "roles": ["image"], "capabilities": {"supports_refs": True}},
    {"provider": "wangp", "model": "fixture-motion", "version": "smoke-1", "name": "Тестовые отрезки",
     "available": True, "roles": ["video", "lipsync"], "capabilities": {"supports_audio_input": True,
          "supports_video_input": True, "supports_start_frame": True, "fps": 24}},
]
PROFILES = [{"id": "narrator-smoke", "profile_id": "narrator-smoke", "name": "Тестовый диктор", "type": "profile"},
            {"id": "actor-smoke", "profile_id": "actor-smoke", "name": "Тестовый актёр", "type": "profile"}]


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


class NoTasks:
    def current(self):
        return None

    def is_running(self):
        return False

    start = fail_outside
    cancel = fail_outside


def install_safety_guards() -> None:
    # The server accepts localhost requests. It has no outgoing transport and
    # never reads .env, a key store, active jobs or the real projects directory.
    socket.socket.connect = fail_outside
    socket.socket.connect_ex = fail_outside
    socket.create_connection = fail_outside
    socket.getfqdn = lambda *_: "localhost"
    webapp.balances = lambda *_: []
    webapp.keys_state = lambda *_: []
    webapp.environment_state = lambda *_: []
    webapp.text_engines = lambda: {"engines": [], "models": []}
    webapp._installed_wangp = lambda: INSTALLED
    wangp.list_models = lambda: INSTALLED
    wangp.worker_status = lambda: {"status": "idle", "version": "smoke-1"}
    wangp.start_worker = fail_outside
    wangp.stop_worker = fail_outside
    voicestudio.catalog = lambda: {"engines": [{"id": "tts-fixture", "model": "tts-fixture",
        "provider": "voicestudio", "available": True, "name": "Тестовый движок", "roles": ["tts"],
        "capabilities": {"supports_direction": True}}], "profiles": PROFILES}
    production.get_provider = estimate.get_provider = lambda *_: PreviewPrice()
    serve.RUNNER = NoTasks()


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


def tables(root: Path) -> None:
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
    for path in ("bible/idea.md", "bible/season-arc.md", "bible/style-guide.md", script):
        if cli.cmd_approve(root, path) != 0:
            raise RuntimeError(f"Fixture approval failed: {path}")


def new_project(projects: Path, name: str, theme: str) -> Path:
    webapp.create_project(projects, {"name": name, "theme": theme, "genre": "live_action",
        "format": "wide_16x9", "language": "ru", "episodes": 1, "episode_duration_sec": 6})
    return projects / name


def prepare_filled(projects: Path, assets: Path) -> tuple[Path, dict]:
    root = new_project(projects, FILLED, "Вечерний вокзал")
    brief = json.loads((root / "project.json").read_bytes())
    image, motion = ({key: model[key] for key in ("model", "provider", "version", "capabilities")}
                     for model in INSTALLED)
    brief.update(fps=24, num_frames=73, resolution="320x192", budget_usd=2)
    brief["models"] = {"image": image, "video": motion, "audio": {"lipsync": motion,
            "music": {"model": "sonilo_music", "provider": "wavespeed"}}}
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
    sheet = build_edit_list(project, root, EP, load_shots(directory / "shots.json", root), manifest, production_plan=plan)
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


def serve_fixtures(work: Path) -> None:
    if not work.is_relative_to(Path(tempfile.gettempdir()).resolve()) or not work.name.startswith("content-factory-smoke-work-"):
        raise ValueError("The smoke server only accepts a work directory allocated in the system temp folder")
    projects, media = work / "projects", work / "fixtures"
    media.mkdir()
    platform = video(media / "platform.mp4", "color=c=0x14324d:s=320x192:r=24,drawbox=x=14:y=25:w=292:h=100:color=0x384f6a:t=fill,drawbox=x=28:y=53:w=28:h=30:color=0xd6a065:t=fill,drawbox=x=135:y=38:w=45:h=12:color=0xacbeda:t=fill,drawbox=x=0:y=142:w=320:h=4:color=0x89a1bb:t=fill")
    video(media / "window.mp4", "color=c=0x324760:s=320x192:r=24,drawbox=x=23:y=24:w=274:h=123:color=0x876951:t=fill,drawbox=x=34:y=33:w=250:h=101:color=0xd8ad7b:t=fill,drawbox=x=156:y=33:w=9:h=101:color=0x876951:t=fill,drawbox=x=203:y=86:w=23:h=48:color=0x3e4b54:t=fill", sound=True)
    for name, hz, duration in (("narrator", 880, 1.1), ("porter", 630, 1.2), ("porter-alt", 700, 1.2), ("music", 220, 5)):
        tone(media / f"{name}.wav", hz, duration)
    install_safety_guards()
    new_project(projects, EMPTY, "Новый проект без исполнителей")
    filled, expected = prepare_filled(projects, media)
    prepare_legacy(projects, platform)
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
            if path not in {"/api/production/edit", "/api/production/decide", "/api/models"}:
                return self._error(403, "This smoke server permits fixture edits and take decisions only")
            return super().do_POST()

        def log_message(self, _format, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), SmokeHandler) as server:
        print(json.dumps({"url": f"http://127.0.0.1:{server.server_port}", "empty": EMPTY, "filled": FILLED, "legacy": LEGACY,
                          "episode": EP, "voice": VOICE, "review": REVIEW, "music": MUSIC,
                          "original": ORIGINAL, "changed": CHANGED, **expected}, ensure_ascii=False), flush=True)
        server.serve_forever()


if __name__ == "__main__":
    serve_fixtures(Path(sys.argv[1]).resolve())
