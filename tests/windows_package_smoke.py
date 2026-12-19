"""Проверка ручного монтажа на отдельном профиле готового пакета Windows."""

import argparse
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import hashlib
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import stat
import subprocess
from threading import Thread
import time
from urllib.parse import quote, urlencode
from uuid import UUID, uuid4


class SmokeError(RuntimeError):
    pass


def require(condition, error):
    if not condition:
        raise SmokeError(error)


def checked_path(path, *, missing=False):
    for entry in [*reversed(path.parents), path]:
        try:
            info = entry.lstat()
        except FileNotFoundError:
            require(missing and entry == path, "profile_path_missing")
            return
        require(not stat.S_ISLNK(info.st_mode) and
                not (info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT), "profile_path_link")
    return info


def check_profile(app):
    require(os.name == "nt", "windows_required")
    require(app.is_absolute() and len(app.drive) == 2 and ".." not in app.parts and len(app.parts) >= 5,
            "smoke_profile_required")
    profile, session = app.parent, app.parent.parent
    try:
        session_id = str(UUID(session.name))
    except ValueError:
        session_id = None
    require(app.name == "app" and profile.name == "profile" and session_id == session.name and
            session.parent.name == "ContentFactory-Smoke", "smoke_profile_required")
    require(stat.S_ISDIR(checked_path(app).st_mode), "smoke_profile_required")
    report_file = session / "report.json"
    require(stat.S_ISREG(checked_path(report_file).st_mode), "launcher_report_missing")
    report = json.loads(report_file.read_text(encoding="utf-8"))
    require(isinstance(report, dict) and report.get("success") is True and report.get("webPanel") is True and
            report.get("projectsApi") is True,
            "launcher_smoke_required")
    env_file = checked_path(app / ".env", missing=True)
    require(env_file is None or (stat.S_ISREG(env_file.st_mode) and env_file.st_size == 0), "smoke_env_not_empty")
    for name in ("runtime/python/python.exe", "runtime/node/node.exe", "scripts/desktop_runtime.py",
                 "runtime/ffmpeg/bin/ffmpeg.exe", "runtime/ffmpeg/bin/ffprobe.exe"):
        info = checked_path(app / name)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "smoke_binary_required")
    checked_path(app / "projects", missing=True)


@contextmanager
def exclusive_profile(profile):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.ReleaseMutex.argtypes = kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    token = hashlib.sha256(str(profile).upper().encode("utf-8")).hexdigest().upper()
    mutex = kernel.CreateMutexW(None, False, f"Global\\ContentFactory-{token}")
    require(mutex, "smoke_lock_unavailable")
    try:
        require(kernel.WaitForSingleObject(mutex, 0) in (0, 0x80), "smoke_profile_running")
        try:
            yield
        finally:
            kernel.ReleaseMutex(mutex)
    finally:
        kernel.CloseHandle(mutex)


def clean_environment(app):
    profile = app.parent
    env = {name: os.environ[name] for name in ("SystemRoot", "windir", "COMSPEC", "ProgramFiles",
                                               "ProgramFiles(x86)", "ProgramW6432") if name in os.environ}
    require("SystemRoot" in env, "windows_environment_missing")
    for name, child in (("LOCALAPPDATA", "Local"), ("APPDATA", "Roaming"), ("TEMP", "Temp")):
        directory = profile / child
        checked_path(directory, missing=True)
        directory.mkdir(exist_ok=True)
        env[name] = str(directory)
    env.update(USERPROFILE=str(profile), TMP=env["TEMP"], TMPDIR=env["TEMP"], PATH=os.pathsep.join(
        str(path) for path in (app / "runtime/python", app / "runtime/node", Path(env["SystemRoot"]) / "System32")))
    return env


@contextmanager
def panel(app, env):
    command = [str(app / "runtime/python/python.exe"), "-I", "-B", "-X", "utf8", "-u",
               str(app / "scripts/desktop_runtime.py")]
    with subprocess.Popen(command, cwd=app, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, encoding="utf-8", errors="replace",
                          creationflags=subprocess.CREATE_NO_WINDOW) as process:
        ready = Queue()

        def read_protocol():
            for line in process.stdout:
                if line.startswith("CF_READY "):
                    ready.put(line.rstrip("\r\n"))
                elif line.startswith("CF_ERROR "):
                    ready.put(None)
            ready.put(None)

        reader = Thread(target=read_protocol, daemon=True)
        reader.start()
        try:
            try:
                line = ready.get(timeout=180)
            except Empty:
                raise SmokeError("runtime_ready_timeout") from None
            address = re.fullmatch(r"CF_READY http://127\.0\.0\.1:([1-9][0-9]{0,4})/", line or "")
            require(address, "runtime_ready_failed")
            port = int(address[1])
            require(port < 65536 and port != 8765, "runtime_port_invalid")

            def request(route, body=None, *, headers=None, expect=200):
                header = dict(headers or {})
                if isinstance(body, dict):
                    header["Content-Type"] = "application/json"
                    body = json.dumps(body).encode("utf-8")
                client = HTTPConnection("127.0.0.1", port, timeout=15)
                try:
                    client.request("GET" if body is None else "POST", route, body, header)
                    response = client.getresponse()
                    data = response.read()
                    require(response.status == expect, f"http_{response.status}_{route.split('?')[0].rsplit('/', 1)[-1]}")
                    content_type = response.headers.get_content_type()
                    return json.loads(data) if content_type == "application/json" else (content_type, data)
                finally:
                    client.close()

            yield request
        finally:
            if process.poll() is None:
                try:
                    process.stdin.write("CF_STOP\n")
                    process.stdin.flush()
                except OSError:
                    pass
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    try:
                        subprocess.run([str(Path(env["SystemRoot"]) / "System32/taskkill.exe"),
                                        "/PID", str(process.pid), "/T", "/F"], env=env, check=False, timeout=10,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       creationflags=subprocess.CREATE_NO_WINDOW)
                    finally:
                        if process.poll() is None:
                            process.kill()
                    raise SmokeError("runtime_stop_timeout") from None
            reader.join(timeout=3)
            require(process.returncode == 0, "runtime_stop_failed")


def tools_output(app, env, name, *args, source=None):
    tool = app / "runtime/ffmpeg/bin" / (name + ".exe")
    return subprocess.run([str(tool), *args], env=env, cwd=app, timeout=30, check=True,
                          input=source, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=subprocess.CREATE_NO_WINDOW).stdout


def frames(app, env):
    for color, suffix, codec in (("red", "jpg", "mjpeg"), ("blue", "png", "png")):
        data = tools_output(app, env, "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                            f"color=c={color}:s=64x36", "-frames:v", "1", "-threads", "1", "-c:v", codec,
                            "-f", "image2pipe", "pipe:1")
        require(data, "synthetic_image_empty")
        yield f"{color}.{suffix}", data


def verify_movie(app, env, video):
    info = json.loads(tools_output(app, env, "ffprobe", "-v", "error", "-show_streams", "-of", "json", "pipe:0", source=video))
    streams = info.get("streams", [])
    require(len(streams) == 1, "video_stream_count")
    stream = streams[0]
    require(stream["codec_name"] == "h264" and stream["width"] > stream["height"] > 0 and
            abs(float(stream["duration"]) - 0.6) < 0.03, "video_stream_invalid")
    return {"codec": stream["codec_name"], "width": stream["width"], "height": stream["height"],
            "bytes": len(video)}


def wait_build(request, task_id):
    deadline = time.monotonic() + 150
    while time.monotonic() < deadline:
        task = request("/api/task")["task"]
        require(task and task["id"] == task_id and task["kind"] == "timeline", "timeline_task_replaced")
        if task["status"] == "done":
            return
        require(task["status"] in ("running", "queued"), "timeline_task_failed")
        time.sleep(0.2)
    try:
        request("/api/cancel", {"task_id": task_id})
    except (SmokeError, OSError, HTTPException):
        pass
    raise SmokeError("timeline_task_timeout")


def exercise(app, report):
    env = clean_environment(app)
    name = f"windows-smoke-{uuid4().hex[:12]}"
    renamed = name + "-edited"
    episode = {"project": name, "episode": "ep01"}
    query = "?" + urlencode({"project": name})
    route = "/api/timeline?" + urlencode(episode)
    created = False
    original = set()

    def remove_fixture(request):
        if name in request("/api/projects")["projects"]:
            target = request("/api/delete" + query)
            require(target["project"] == name and target["name"] in (name, renamed), "fixture_identity_changed")
            deleted = request("/api/delete", {"project": name, "confirm": target["name"], "revision": target["revision"]})
            require(deleted["deleted"] == name and not deleted.get("cleanup_pending"), "fixture_cleanup_incomplete")
        require(set(request("/api/projects")["projects"]) == original, "project_index_changed")

    try:
        report["stage"] = "first_start"
        with panel(app, env) as request:
            original = set(request("/api/projects")["projects"])
            require(name not in original, "fixture_name_exists")
            tools = {row["id"]: row["found"] for row in request("/api/environment")["tools"]}
            require(all(tools.get(tool) for tool in ("ffmpeg", "node", "montage_modules")), "runtime_tools_missing")
            require(any(genre["id"] == "animation" for genre in request("/api/new")["genres"]), "new_project_options_missing")

            report["stage"] = "manual_project"
            created = True
            project = request("/api/new", {"name": name, "theme": "Тест ручного монтажа", "genre": "animation",
                                           "format": "wide_16x9", "audience": "6–9", "language": "ru",
                                           "episodes": 1, "episode_duration_sec": 60})
            require(project["project"] == name, "fixture_project_invalid")
            saved = request("/api/settings", {"project": name, "autonomy": "manual"})
            require(saved["autonomy"] == "manual", "manual_mode_not_saved")
            view = request(route)
            require(view["revision"] == 0 and not view["clips"], "timeline_not_empty")
            for filename, data in frames(app, env):
                upload = "/api/timeline/upload?" + urlencode({**episode, "revision": view["revision"], "name": filename})
                view = request(upload, data, headers={"Content-Type": "application/octet-stream"})

            def edit(action, **fields):
                return request("/api/timeline", {**episode, "action": action, "revision": view["revision"], **fields})

            first, second = (clip["id"] for clip in view["clips"])
            view = edit("edit", clip_id=first, duration_sec=0.2)
            view = edit("edit", clip_id=second, duration_sec=0.4)
            view = edit("move", clip_id=second, before_id=first)

            report["stage"] = "timeline_build"
            wait_build(request, edit("build")["task"]["id"])
            view = request(route)
            build = view["build"]
            require(build["fresh"] and [clip["id"] for clip in view["clips"]] == [second, first], "timeline_build_invalid")
            media = "/api/timeline/media?" + urlencode({**episode, "kind": "build", "id": build["id"]})
            mime, video = request(media)
            require(mime == "video/mp4" and request(media, headers={"Range": "bytes=4-11"}, expect=206)[1] == video[4:12],
                    "video_download_invalid")
            report["video"] = verify_movie(app, env, video)

            report["stage"] = "edit_before_restart"
            view = edit("edit", clip_id=second, duration_sec=0.3)
            brief = request("/api/project-edit" + query)
            request("/api/project-edit", {"project": name, "revision": brief["revision"],
                                          "fields": {"name": renamed, "retention_mode": "enhanced"}})

        report["stage"] = "restart"
        with panel(app, env) as request:
            require(request("/api/projects")["names"][name] == renamed, "project_name_not_preserved")
            require(request("/api/project/" + quote(name))["autonomy"] == "manual", "manual_mode_not_preserved")
            brief = request("/api/project-edit" + query)
            fresh = request(route)
            require(brief["fields"]["retention_mode"] == "enhanced" and fresh["revision"] == view["revision"] and
                    [(clip["id"], clip["duration_sec"]) for clip in fresh["clips"]] == [(second, 0.3), (first, 0.2)] and
                    fresh["build"]["id"] == build["id"] and not fresh["build"]["fresh"] and request(media)[1] == video,
                    "timeline_or_brief_not_preserved")

            report["stage"] = "cleanup"
            remove_fixture(request)
            created = False
            report["fixtureRemoved"] = True
    finally:
        if created:
            try:
                with panel(app, env) as request:
                    remove_fixture(request)
                    report["fixtureRemoved"] = True
            except (SmokeError, OSError, ValueError, KeyError, subprocess.SubprocessError, HTTPException):
                report["fixtureRemoved"] = False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", type=Path, required=True)
    args = parser.parse_args()
    report = {"success": False, "stage": "profile_guard"}
    try:
        check_profile(args.app)
        with exclusive_profile(args.app.parent):
            exercise(args.app, report)
        report.update(success=True, stage="complete")
    except SmokeError as error:
        report["error"] = str(error)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, HTTPException):
        report["error"] = "check_failed"
    print(json.dumps(report, ensure_ascii=True))
    return 0 if report["success"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
