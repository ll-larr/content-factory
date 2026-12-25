"""Разрешения и исполнение v0.2. Только заглушки и синтетические локальные медиа."""
import base64
import io
import json
import shutil
import wave
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event, Thread

import pytest

import generate_batch
from factory import estimate, production, takes
from factory.artifact import body_sha
from factory.ffmpeg_tools import run_ffmpeg
from factory.manifest import Manifest, ManifestError
from factory.production_plan import build_plan, current_input_sha
from factory.providers.base import ProviderError
from test_takes import _brief, _digest, _json

EP = "ep01"
MUSIC = f"{EP}/audio/m1"
VOICE = f"{EP}/audio/v1"
SAMPLE = "bible/voices/narrator"


class Stub:
    unit = "$"

    def __init__(self, source):
        self.source = source
        self.calls = []
        self.status = "completed"
        self.cost_usd = None
        self.no_receipt = False
        self.download_error = False
        self.cancel_status = "cancelled"
        self.job_status_reads = []
        self.progress = 24

    def preflight_problems(self, model, params):
        return []

    def estimate(self, model, params):
        return params.get("duration", 1)

    def prepare(self, unit, attempt_id):
        self.calls.append(("prepare", unit["item_id"], attempt_id))
        return {"params": unit["params"], "problems": [], "media_constraints": {}}

    def submit(self, model, params):
        self.calls.append(("submit", model, params))
        if self.no_receipt:
            raise ProviderError("lost receipt / do not repeat")
        return "wire-job"

    def poll(self, job_id):
        self.calls.append(("poll", job_id))
        return {"status": self.status, "cost_usd": self.cost_usd,
                "progress": self.progress, "phase": "decoding"}

    wait = poll

    def cancel(self, job_id):
        self.calls.append(("cancel", job_id))
        return {"status": self.cancel_status, "cost_usd": self.cost_usd}

    def job_status_snapshot(self, job_id):
        self.job_status_reads.append(job_id)
        return {"status": self.status, "phase": "worker-wait", "progress": self.progress}

    def download(self, job_id, dest):
        self.calls.append(("download", job_id))
        if self.download_error:
            raise ProviderError("download incomplete")
        shutil.copyfile(self.source, dest)
        return dest


@pytest.fixture(scope="module")
def tones(tmp_path_factory):
    files = tmp_path_factory.mktemp("production-tones")
    wav, mp3 = files / "voice.wav", files / "music.mp3"
    run_ffmpeg(["-f", "lavfi", "-i", "sine=frequency=880:duration=0.25", str(wav)])
    run_ffmpeg(["-f", "lavfi", "-i", "sine=frequency=440:duration=1", str(mp3)])
    return wav, mp3


@pytest.fixture
def work(tmp_path, tones, monkeypatch):
    import urllib.request

    def unexpected_network(*args, **kwargs):
        pytest.fail("Запрещён сетевой вызов теста")

    monkeypatch.setattr(urllib.request, "urlopen", unexpected_network)
    root = tmp_path / "production"
    ep = root / "episodes" / EP
    models = {"image": {"provider": "wangp", "model": "local-image"},
              "video": {"provider": "wangp", "model": "local-video"},
              "audio": {"music": {"provider": "wavespeed", "model": "same-id"}}}
    brief = _brief(schema_version=2, budget_usd=15, autonomy="full", bypass_permission=False,
                   models=models, style="handpainted", voice_profiles={
                       "narrator": {"engine": "tts-local", "profile_id": "speaker-001", "revision": "1"}})
    audio = {"voice_lines": [], "music_cues": [
        {"id": "m1", "segment_id": "intro", "prompt": "soft tune", "duration": 2}]}
    _json(root / "project.json", brief)
    _json(ep / "shots.json", {"episode": EP, "frames": [{"n": 1, "id": "intro", "prompt": "landscape"}]})
    _json(ep / "audio.json", audio)
    (ep / "script.md").write_text(f"---\nstatus: approved\ncontent_sha: {body_sha('Сценарий')}\n---\nСценарий",
                                  encoding="utf-8")

    local, cloud, other = Stub(tones[0]), Stub(tones[1]), Stub(tones[1])
    adapters = {"voicestudio": local, "wavespeed": cloud, "runware": other}
    monkeypatch.setattr(production, "get_provider", lambda name, _: adapters[name])
    return root, brief, audio, local, cloud, other


def _run(root, *, limit=10, provider="wavespeed", mode="checkpoints", inputs=None, **options):
    grants = [{"provider": provider, "model": "same-id", "roles": ["music"], "inputs": inputs}]
    return production.start_run(root, [EP], grants=grants, limit_usd=limit, mode=mode,
                                **options)["run_id"]


def _submissions(stub):
    return [call for call in stub.calls if call[0] == "submit"]


def test_ac02_same_model_id_at_different_provider_needs_new_grant(work):
    root, brief, _, _, cloud, other = work
    shown = production.preview(root, EP)
    run_id = _run(root)
    brief["models"]["audio"]["music"]["provider"] = "runware"
    _json(root / "project.json", brief)
    with pytest.raises(production.ProductionConflict, match="смета|плана"):
        _run(root, provider="runware", expected_plans={EP: shown["plan_sha"]})
    with pytest.raises(production.ProductionConflict, match="плана"):
        production.execute_unit(root, EP, MUSIC, run_id)
    with pytest.raises(production.ProductionError, match="нет разрешения"):
        production.execute_unit(root, EP, MUSIC, _run(root))
    assert _submissions(cloud) == _submissions(other) == []
    assert production.execute_unit(root, EP, MUSIC, _run(root, provider="runware"))["status"] == "published"
    assert [call[1] for call in _submissions(other)] == ["same-id"]


def test_ac04_and_ac06_lost_receipt_retry_download_and_cost_are_idempotent(work):
    root, _, _, _, cloud, _ = work
    run_id = _run(root, limit=2)
    cloud.no_receipt = True
    result = production.execute_unit(root, EP, MUSIC, run_id)
    assert result["status"] == "unknown"
    key = result["attempt_id"]
    assert production.get_run(root, run_id)["budget"]["reserved"] == 2
    with pytest.raises(ManifestError):
        production.execute_unit(root, EP, MUSIC, run_id)
    assert production.reconcile_attempt(root, EP, MUSIC, key)["status"] == "unknown"
    assert len(_submissions(cloud)) == 1
    production.resolve_unknown(root, EP, MUSIC, key, outcome="job_known", external_id="wire-job")
    cloud.download_error = True
    copy_failed = production.reconcile_attempt(root, EP, MUSIC, key)
    assert copy_failed["status"] == "copy_failed"
    assert production.get_run(root, run_id)["budget"]["estimated"] == 2
    cloud.download_error = False
    ready = production.reconcile_attempt(root, EP, MUSIC, key)
    assert ready["status"] == "published" and ready["take"]["file"].endswith(".mp3")
    assert production.reconcile_attempt(root, EP, MUSIC, key)["take"] == ready["take"]
    assert len(_submissions(cloud)) == 1
    assert len([call for call in cloud.calls if call[0] == "download"]) == 2
    production.resolve_unknown(root, EP, MUSIC, key, outcome="cost_confirmed", actual_cost_usd=1)
    assert production.get_run(root, run_id)["budget"] == {
        "limit": 2, "spent": 1, "reserved": 0, "estimated": 0, "left": 1}
    assert Manifest(root / "manifest.json").credits_total() == 1


def test_run_reservations_use_publication_time_for_completed_attempts(work, monkeypatch):
    root, _, _, _, cloud, _ = work
    timestamp = "2026-12-24T09:00:00+00:00"
    monkeypatch.setattr(takes, "_now", lambda: timestamp)
    run_id = _run(root)
    attempt = production.execute_unit(root, EP, MUSIC, run_id, wait=False)
    reservation, = production.get_run(root, run_id)["reservations"]
    assert reservation["stage"] == "audio" and reservation["episode"] == EP
    assert reservation["started_at"] == reservation["updated_at"] == timestamp
    assert reservation["status"] == "running" and reservation["finished_at"] is None

    timestamp = "2026-12-24T09:03:00+00:00"
    published = production.reconcile_attempt(root, EP, MUSIC, attempt["attempt_id"])
    assert published["status"] == "published"
    assert published["take"]["created_at"] == timestamp
    published_at = timestamp

    timestamp = "2026-12-24T10:00:00+00:00"
    production.resolve_unknown(root, EP, MUSIC, attempt["attempt_id"], outcome="cost_confirmed", actual_cost_usd=1)
    monkeypatch.setattr(production, "build_plan", lambda *args, **kwargs: pytest.fail("Опрос прогона прочитал план"))
    reservation, = production.get_run(root, run_id)["reservations"]
    assert reservation["started_at"] == "2026-12-24T09:00:00+00:00"
    assert reservation["updated_at"] == timestamp
    assert reservation["finished_at"] == published_at


def test_active_reservations_average_recent_matching_history_without_a_plan(tmp_path, monkeypatch):
    now = datetime(2026, 12, 24, 10, tzinfo=timezone.utc)
    units = {}

    def record(key, *, unit="ep01/storyboard/intro", kind="frame", status="published", run_id="previous",
               episode=EP, provider="wavespeed", model="fixture", size=(832, 480), finished=now, duration=500, started=None):
        entry = units.setdefault(unit, {"kind": kind, "attempts": {}, "takes": {}})
        take_id = f"take-{key}"
        start = started or (finished - timedelta(seconds=duration)).isoformat()
        attempt = {"attempt_id": key, "item_id": unit, "run_id": run_id, "episode": episode, "provider": provider,
                   "model": model, "status": status, "credits_spent": 0, "take_id": take_id, "started_at": start}
        if size is not None:
            attempt["media_constraints"] = {"width": size[0], "height": size[1]}
        entry["attempts"][key] = attempt
        entry["takes"][take_id] = {"created_at": finished.isoformat()}

    for number in (12, 2, 9, 3, 4, 5, 6, 1, 8, 7, 11, 10):
        record(f"history-{number}", finished=now - timedelta(minutes=13 - number), duration=number * 10)
    record("other-episode", episode="ep02")
    record("other-provider", provider="runware")
    record("other-model", model="different")
    record("other-stage", unit="ep01/segments/intro", kind="segment")
    record("older-resolution", size=(1280, 720))
    record("missing-resolution", size=None, duration=30)
    record("current-run", run_id="current")
    record("failed", status="failed")
    record("bad-timestamp", started="invalid")
    record("zero-time", duration=0)
    record("negative-time", duration=-5)
    record("unrelated", model="other-current-model", status="running", run_id="current")
    record("live", status="running", run_id="current")
    record("queued", status="queued", run_id="current")
    record("submitted", status="submitted", run_id="current")
    record("unknown-resolution", size=None, status="running", run_id="current")
    run = {"run_id": "current", "status": "active", "limit_usd": 0}
    _json(tmp_path / "manifest.json", {"runs": {"current": run}, "units": units})
    monkeypatch.setattr(production, "build_plan", lambda *args, **kwargs: pytest.fail("Опрос прогона прочитал план"))

    reservations = {attempt["attempt_id"]: attempt for attempt in production.get_run(tmp_path, "current")["reservations"]}
    assert [reservations[key]["history_seconds"] for key in ("live", "queued", "submitted")] == [75, 75, 75]
    assert reservations["unknown-resolution"]["history_seconds"] == 30
    assert "history_seconds" not in reservations["unrelated"]
    assert "history_seconds" not in reservations["current-run"]


def test_ac05_cancel_during_wait_keeps_completed_candidate_and_stops_followups(work):
    root, _, audio, _, cloud, _ = work
    audio["music_cues"].append({**audio["music_cues"][0], "id": "m2"})
    _json(root / "episodes/ep01/audio.json", audio)
    run_id = _run(root)
    waiting, release = Event(), Event()
    result = []

    def slow_wait(job):
        waiting.set()
        assert release.wait(10)
        return cloud.poll(job)

    cloud.wait = slow_wait
    cloud.cancel_status = "completed"
    thread = Thread(target=lambda: result.append(production.execute_unit(root, EP, MUSIC, run_id)))
    thread.start()
    try:
        assert waiting.wait(10)
        assert production.cancel_run(root, run_id)["status"] == "cancelled"
        assert takes.list_candidates(Manifest(root / "manifest.json"), MUSIC)
        with pytest.raises(production.ProductionConflict, match="остановлен"):
            production.execute_unit(root, EP, f"{EP}/audio/m2", run_id)
    finally:
        release.set()
        thread.join(10)
    assert result[0]["status"] == "published"
    assert len(_submissions(cloud)) == 1
    assert len([call for call in cloud.calls if call[0] == "download"]) == 1


def test_ac10_mixed_cli_keeps_local_voice_and_requires_explicit_music_permission(work, tones, capsys, monkeypatch):
    root, _, audio, local, cloud, _ = work
    audio["voice_lines"].append({"id": "v1", "speaker_id": "narrator", "segment_id": "intro", "text": "Свет"})
    _json(root / "episodes/ep01/audio.json", audio)
    m = Manifest(root / "manifest.json")
    fingerprint = current_input_sha(root, EP, SAMPLE)
    sample = takes.import_take(m, SAMPLE, "voice_sample", tones[0], input_sha=fingerprint, episode=EP)
    takes.decide(m, SAMPLE, sample["take_id"], "done", input_sha=fingerprint)
    monkeypatch.setattr("builtins.input", lambda *args: pytest.fail("CLI запросил подтверждение сметы"))
    args = ["--project", str(root), "--episode", EP, "--stage", "audio"]
    assert generate_batch.main([*args, "--dry-run"]) == 0
    assert "approval_sha" in capsys.readouterr().out
    assert _submissions(local) == _submissions(cloud) == []
    assert generate_batch.main(args) == 3
    assert len(_submissions(local)) == 1 and _submissions(cloud) == []
    assert takes.list_candidates(Manifest(m.path), VOICE)
    assert generate_batch.main([*args, "--allow-external", "wavespeed/same-id:music", "--limit-usd", "2"]) == 0
    assert len(_submissions(cloud)) == 1
    assert _submissions(cloud)[0][2] == {"duration": 2, "prompt": "soft tune"}
    assert len(_submissions(local)) == 1


def test_ac15_and_ac18_full_scope_is_pinned_and_unknown_provider_halts(work):
    root, brief, _, _, cloud, _ = work
    with pytest.raises(production.ProductionError, match="выключен"):
        _run(root, mode="full", bypass_permission=True)
    run = production.start_run(root, [EP], mode="full")
    brief["bypass_permission"] = True
    _json(root / "project.json", brief)
    assert production.get_run(root, run["run_id"])["bypass_permission"] is False
    with pytest.raises(production.ProductionError, match="нет разрешения"):
        production.execute_unit(root, EP, MUSIC, run["run_id"])
    assert _submissions(cloud) == []
    brief["autonomy"] = "checkpoints"
    _json(root / "project.json", brief)
    with pytest.raises(production.ProductionError, match="не включён"):
        _run(root, mode="full")


@pytest.mark.parametrize("project_cap", [False, True])
def test_ac24_batch_checks_total_against_both_caps_before_first_order(work, project_cap):
    root, brief, audio, _, cloud, _ = work
    audio["music_cues"] = [{**audio["music_cues"][0], "duration": 1},
                            {**audio["music_cues"][0], "id": "m2", "duration": 2},
                            {**audio["music_cues"][0], "id": "pending", "duration": 1}]
    _json(root / "episodes/ep01/audio.json", audio)
    if project_cap:
        brief["budget_usd"] = 3
        _json(root / "project.json", brief)
    run_id = _run(root, limit=10 if project_cap else 3)
    pending = production.execute_unit(root, EP, f"{EP}/audio/pending", run_id, wait=False)
    assert pending["status"] == "running"
    batch = production.execute_batch(root, EP, [MUSIC, f"{EP}/audio/m2"], run_id)
    assert [item["status"] for item in batch] == ["blocked", "blocked"]
    assert all("3.0 USD" in item["problem"] and "2.0 USD" in item["problem"] for item in batch)
    assert len(_submissions(cloud)) == 1
    assert production.get_run(root, run_id)["budget"]["reserved"] == 1
    assert estimate.episode_estimate(root, EP)["budget"]["reserved"] == 1


def test_ac19_control_values_do_not_reach_cloud_or_user_journal(work, monkeypatch):
    root, _, audio, _, cloud, _ = work
    marker = "PRIVATE-SECRET-VOICE"
    machine = r"C:\Secret\machine-settings"
    monkeypatch.setenv("CONTENT_FACTORY_VOICESTUDIO_KEY", marker)
    monkeypatch.setenv("CONTENT_FACTORY_WANGP_ROOT", machine)
    audio["music_cues"][0]["prompt"] = f"text {marker} {machine}"
    _json(root / "episodes/ep01/audio.json", audio)
    snapshot = json.dumps(production.preview(root, EP), ensure_ascii=False)
    assert marker not in snapshot and machine not in snapshot
    with pytest.raises(production.ProductionError, match="локальные настройки"):
        production.execute_unit(root, EP, MUSIC, _run(root))
    assert _submissions(cloud) == []
    assert marker not in (root / "manifest.json").read_text(encoding="utf-8")


def test_ac07_transfer_uses_future_voice_then_pins_selected_take_and_applies_offset_once(
        work, tones, tmp_path, make_jpeg, make_clip):
    root, brief, audio, local, cloud, _ = work
    audio["music_cues"] = []
    audio["voice_lines"] = [{"id": "v1", "speaker_id": "narrator", "segment_id": "scene",
                             "text": "Свет", "offset": 0.125}]
    ep = root / "episodes/ep01"
    _json(ep / "audio.json", audio)
    _json(ep / "shots.json", {"episode": EP, "frames": [{"n": 1, "id": "intro", "prompt": "a"}],
                             "segments": [{"n": 1, "id": "scene", "start_frame_id": "intro",
                                           "prompt": "talk", "duration": 1, "fps": 8,
                                           "sync": "lipsync", "voice_line_id": "v1"}]})
    brief["models"]["audio"]["lipsync"] = {"provider": "wavespeed", "model": "lip-test"}
    _json(root / "project.json", brief)
    m = Manifest(root / "manifest.json")
    key = f"{EP}/lipsync/scene"
    base = make_clip(tmp_path / "base.mp4", 1)
    cloud.source = base

    def accept(item_id, kind, source):
        fingerprint = current_input_sha(root, EP, item_id)
        assert fingerprint, build_plan(root, EP)
        take = takes.import_take(m, item_id, kind, source, input_sha=fingerprint, episode=EP)
        return takes.decide(m, item_id, take["take_id"], "accept", input_sha=fingerprint)

    accept(f"{EP}/storyboard/intro", "frame", make_jpeg(tmp_path / "still.jpg"))
    accept(f"{EP}/segments/scene", "segment", base)
    accept(SAMPLE, "voice_sample", tones[0])
    route = {"provider": "wavespeed", "model": "lip-test", "roles": ["lipsync"]}
    initial = production.preview(root, EP)
    assert next(item["status"] for item in initial["items"] if item["item_id"] == key) == "waiting"
    run = production.start_run(root, [EP], grants=[route], limit_usd=5)
    voice = accept(VOICE, "audio_unit", tones[0])
    original = _digest(voice["file"])
    preflights = []
    cloud.preflight_problems = lambda model, params: preflights.append(params) or []
    result = production.execute_unit(root, EP, key, run["run_id"])
    assert result["status"] == "published"
    wire = _submissions(cloud)[0][2]
    assert preflights and all(request == wire for request in preflights)
    assert wire["video"].startswith("data:video/") and wire["audio"].startswith("data:audio/")
    assert str(root) not in repr(wire) and "audio_offset" not in wire
    with wave.open(io.BytesIO(base64.b64decode(wire["audio"].split(",", 1)[1])), "rb") as padded:
        assert padded.getnframes() / padded.getframerate() == pytest.approx(0.375, abs=0.001)
        prefix = padded.readframes(round(padded.getframerate() * 0.123))
        assert prefix == b"\x00" * len(prefix)
    assert _digest(voice["file"]) == original

    # Same text and same WAV bytes. Replacing the chosen take still invalidates
    # approval for a transfer whose file was known at the time of agreement.
    prospective = production.preview(root, EP)
    pinned = production.start_run(root, [EP], grants=[route], limit_usd=5)
    accept(VOICE, "audio_unit", tones[0])
    with pytest.raises(production.ProductionConflict, match="выбранные дубли"):
        production.start_run(root, [EP], grants=[route], limit_usd=5,
                             expected_inputs={EP: prospective["approval_sha"]})
    takes.request_reshoot(m, key)
    with pytest.raises(production.ProductionConflict, match="согласованный дубль"):
        # Review of the first sync result has not happened. Reject it to make
        # the reshoot ready under the old estimate and force the grant check.
        pending = takes.list_candidates(m, key)[0]
        takes.decide(m, key, pending["take_id"], "reject", input_sha=pending["input_sha"], reason="test")
        production.execute_unit(root, EP, key, pinned["run_id"])
    denied = production.start_run(root, [EP], grants=[{**route, "inputs": []}], limit_usd=5)
    with pytest.raises(production.ProductionError, match="передача входа"):
        production.execute_unit(root, EP, key, denied["run_id"])
    assert len(_submissions(cloud)) == 1 and _submissions(local) == []


def test_full_binds_new_artifacts_and_assigned_voices_without_widening_scope(work):
    root, brief, _, _, _, _ = work
    ep = root / "episodes/ep01"
    (ep / "shots.json").unlink()
    (ep / "audio.json").unlink()
    (ep / "script.md").write_text("---\nstatus: draft\n---\n", encoding="utf-8")
    brief["bypass_permission"] = True
    brief["voice_queue"] = [{"engine": "tts-local", "profile_id": "voice-next", "revision": "1"}]
    brief["character_profiles"] = {"ann": {"name": "Анна", "appearance": "Человек"}}
    _json(root / "project.json", brief)
    run = production.start_run(root, [EP], mode="full")
    assert run["bypass_permission"]

    def generated(stage, path, text):
        with Manifest(root / "manifest.json").edit() as live:
            production.stage_text_files(live, run["run_id"], {path: text.encode("utf-8")}, episode=EP, stage=stage)

    generated("script", ep / "script.md", f"---\nstatus: approved\ncontent_sha: {body_sha('История')}\n---\nИстория")
    production.bind_plan(root, EP, run["run_id"])
    shots = {"episode": EP, "frames": [{"n": 1, "id": "intro", "prompt": "landscape"}]}
    generated("storyboard", ep / "shots.json", json.dumps(shots))
    production.bind_plan(root, EP, run["run_id"])
    generated("audio_plan", ep / "audio.json", json.dumps({"voice_lines": [
        {"id": "a1", "segment_id": "intro", "speaker_id": "ann", "text": "Слова"}]}))
    bound = production.bind_plan(root, EP, run["run_id"], apply_voice_assignments=True)
    raw = json.loads((root / "project.json").read_bytes())
    assert raw["voice_profiles"]["ann"]["profile_id"] == "voice-next"
    assert raw["voice_profiles"]["narrator"] == brief["voice_profiles"]["narrator"]
    assert bound["plan_shas"][EP] == build_plan(root, EP)["plan_sha"]
    assert not bound["grants"]
    _json(ep / "shots.json", {**shots, "frames": [{"n": 1, "id": "intro", "prompt": "unauthorised"}]})
    with pytest.raises(production.ProductionConflict, match="авторские входы|согласованный план"):
        production.bind_plan(root, EP, run["run_id"])


def test_price_and_autopilot_changes_make_confirmation_stale(work):
    root, brief, _, _, cloud, _ = work
    shown = production.preview(root, EP)
    cloud.estimate = lambda model, params: 3
    with pytest.raises(production.ProductionConflict, match="смет"):
        _run(root, expected_inputs={EP: shown["approval_sha"]})
    shown = production.preview(root, EP)
    brief["bypass_permission"] = True
    _json(root / "project.json", brief)
    with pytest.raises(production.ProductionConflict, match="смет|режим"):
        _run(root, mode="full", expected_inputs={EP: shown["approval_sha"]})
    assert _submissions(cloud) == []


def test_failing_preflight_blocks_entire_paid_batch_before_first_submit(work):
    root, _, audio, _, cloud, _ = work
    other = f"{EP}/audio/second"
    audio["music_cues"].append({**audio["music_cues"][0], "id": "second", "prompt": "invalid"})
    _json(root / "episodes/ep01/audio.json", audio)
    cloud.preflight_problems = lambda model, params: ["несовместимый запрос"] if params["prompt"] == "invalid" else []
    run_id = _run(root)
    results = production.execute_batch(root, EP, [MUSIC, other], run_id)
    assert [row["status"] for row in results] == ["blocked", "blocked"], results
    assert _submissions(cloud) == []
    assert production.get_run(root, run_id)["budget"]["reserved"] == 0


def test_crash_after_reservation_provably_never_submits_and_releases_budget(work, monkeypatch):
    root, _, _, _, cloud, _ = work
    run_id = _run(root, limit=2)

    def interrupt(*args):
        raise SystemExit(4)

    with monkeypatch.context() as patch:
        patch.setattr(production, "_claim_dispatch", interrupt)
        with pytest.raises(SystemExit):
            production.execute_unit(root, EP, MUSIC, run_id)
    old_attempt = production.get_run(root, run_id)["reservations"][0]
    assert old_attempt["status"] == "queued"
    after = production.reconcile_attempt(root, EP, MUSIC, old_attempt["attempt_id"])
    assert after["status"] == "cancelled"
    assert production.get_run(root, run_id)["budget"]["left"] == 2
    assert _submissions(cloud) == []
    assert production.execute_unit(root, EP, MUSIC, run_id)["status"] == "published"


def test_queue_and_unrecognized_wire_state_are_not_running(work):
    root, _, _, _, cloud, _ = work
    run_id = _run(root)
    cloud.status = "queued"
    retry = production.execute_unit(root, EP, MUSIC, run_id, wait=False)
    key = retry["attempt_id"]
    assert production.reconcile_attempt(root, EP, MUSIC, key)["status"] == "queued"
    cloud.status = "starting"
    assert production.reconcile_attempt(root, EP, MUSIC, key)["status"] == "running"
    cloud.status = "alien-state"
    assert production.reconcile_attempt(root, EP, MUSIC, key)["status"] == "unknown"
    assert len(_submissions(cloud)) == 1


def test_checkpoint_bound_to_one_item_cannot_submit_another(work):
    root, _, audio, _, cloud, _ = work
    other = f"{EP}/audio/second"
    audio["music_cues"].append({**audio["music_cues"][0], "id": "second"})
    _json(root / "episodes/ep01/audio.json", audio)
    run_id = _run(root, stage="audio", item_id=MUSIC)
    with pytest.raises(production.ProductionError, match="границ|согласован"):
        production.execute_unit(root, EP, other, run_id)
    assert _submissions(cloud) == []
    assert production.execute_unit(root, EP, MUSIC, run_id)["status"] == "published"


def test_known_downstream_failure_blocks_only_the_paid_branch(work, monkeypatch):
    root, brief, _, _, cloud, _ = work
    ep = root / "episodes/ep01"
    brief["models"]["image"] = {"provider": "wavespeed", "model": "paid-image"}
    _json(root / "project.json", brief)
    _json(ep / "shots.json", {"episode": EP, "frames": [{"n": 1, "id": "intro", "prompt": "a"}],
                             "segments": [{"n": 1, "id": "intro", "start_frame_id": "intro",
                                           "prompt": "b", "duration": 2}]})
    local_video = Stub(None)
    local_video.prepare = lambda unit, key: {"problems": ["WanGP: не установлены веса видео"]}
    factory = production.get_provider
    monkeypatch.setattr(production, "get_provider", lambda name, path: local_video if name == "wangp" else factory(name, path))
    grants = [{"provider": "wavespeed", "model": "paid-image", "roles": ["image"]},
              {"provider": "wavespeed", "model": "same-id", "roles": ["music"]}]
    run_id = production.start_run(root, EP, grants=grants, limit_usd=5)["run_id"]
    with pytest.raises(production.ProductionError, match="не установлены веса видео"):
        production.execute_unit(root, EP, f"{EP}/storyboard/intro", run_id)
    assert _submissions(cloud) == _submissions(local_video) == []
    assert production.execute_unit(root, EP, MUSIC, run_id)["status"] == "published"


def test_checkpoint_checks_downstream_provider_without_approving_its_transfer(work, make_jpeg, tmp_path):
    root, brief, _, _, cloud, _ = work
    ep = root / "episodes/ep01"
    brief["models"]["image"] = {"provider": "wavespeed", "model": "paid-image"}
    brief["models"]["video"] = {"provider": "runware", "model": "paid-video"}
    _json(root / "project.json", brief)
    _json(ep / "shots.json", {"episode": EP, "frames": [{"n": 1, "id": "intro", "prompt": "a"}],
                             "segments": [{"n": 1, "id": "intro", "start_frame_id": "intro",
                                           "prompt": "b", "duration": 2}]})
    cloud.source = make_jpeg(tmp_path / "frame.jpg")
    item = f"{EP}/storyboard/intro"
    grants = [{"provider": "wavespeed", "model": "paid-image", "roles": ["image"]}]
    strict = production.start_run(root, EP, grants=grants, limit_usd=1, mode="full")["run_id"]
    with pytest.raises(production.ProductionError, match="нет разрешения"):
        production.execute_unit(root, EP, item, strict)
    assert _submissions(cloud) == []
    step = production.start_run(root, EP, grants=grants, limit_usd=1,
                                stage="storyboard_generate", item_id=item)["run_id"]
    assert production.execute_unit(root, EP, item, step)["status"] == "published"
    assert [call[1] for call in _submissions(cloud)] == ["paid-image"]


def test_partial_charges_and_lost_cancellation_keep_reserve(work):
    root, _, _, _, cloud, _ = work
    run_id = _run(root, limit=2)
    cloud.status = "queued"
    cloud.cost_usd = 0
    sent = production.execute_unit(root, EP, MUSIC, run_id, wait=False)
    key = sent["attempt_id"]
    assert production.reconcile_attempt(root, EP, MUSIC, key)["status"] == "queued"
    assert production.get_run(root, run_id)["budget"] == {"limit": 2, "spent": 0, "reserved": 2,
                                                           "estimated": 0, "left": 0}
    cloud.cost_usd = 0.5
    cloud.status = "running"
    assert production.reconcile_attempt(root, EP, MUSIC, key)["credits_spent"] == 0.5
    assert production.get_run(root, run_id)["budget"]["reserved"] == 1.5
    def lost_cancel(job_id):
        raise ProviderError("no response")

    cloud.cancel = lost_cancel
    assert production.cancel_attempt(root, EP, MUSIC, key)["status"] == "unknown"
    assert production.get_run(root, run_id)["budget"]["reserved"] == 1.5
    cloud.cancel = lambda job_id: {"status": "cancelled", "cost_usd": 0.5}
    assert production.reconcile_attempt(root, EP, MUSIC, key)["status"] == "cancelled"
    assert production.get_run(root, run_id)["budget"]["left"] == 1.5


def test_unknown_retry_requires_acknowledgement_and_retains_possible_charge(work):
    root, _, _, _, cloud, _ = work
    first = _run(root, limit=2)
    old_run = _run(root, limit=2)
    cloud.no_receipt = True
    unknown = production.execute_unit(root, EP, MUSIC, first)
    with pytest.raises(production.ProductionError, match="риск дублирования"):
        production.resolve_unknown(root, EP, MUSIC, unknown["attempt_id"], outcome="allow_retry")
    result = production.resolve_unknown(root, EP, MUSIC, unknown["attempt_id"], outcome="allow_retry",
                                        acknowledge_duplicate=True)
    assert result["status"] == "unknown"
    assert production.get_run(root, first)["status"] == "stopped"
    assert production.get_run(root, first)["budget"]["reserved"] == 2
    with pytest.raises(production.ProductionConflict, match="отдельный прогон"):
        production.execute_unit(root, EP, MUSIC, old_run)
    assert len(_submissions(cloud)) == 1
    cloud.no_receipt = False
    assert production.execute_unit(root, EP, MUSIC, _run(root))["status"] == "published"
    assert len(_submissions(cloud)) == 2


def test_reshoot_after_start_requires_new_explicit_run(work, tones):
    root, _, _, _, cloud, _ = work
    manifest = Manifest(root / "manifest.json")
    fingerprint = current_input_sha(root, EP, MUSIC)
    candidate = takes.import_take(manifest, MUSIC, "audio_unit", tones[1], input_sha=fingerprint, episode=EP)
    takes.decide(manifest, MUSIC, candidate["take_id"], "accept", input_sha=fingerprint)
    run_id = _run(root)
    takes.request_reshoot(manifest, MUSIC, reason="Новый вариант по просьбе автора")
    with pytest.raises(production.ProductionConflict, match="пересъёмка требует нового"):
        production.execute_unit(root, EP, MUSIC, run_id)
    assert _submissions(cloud) == []
    assert production.execute_unit(root, EP, MUSIC, _run(root))["status"] == "published"


def test_receipt_id_cannot_be_linked_to_two_attempts(work):
    root, _, audio, _, cloud, _ = work
    audio["music_cues"].append({**audio["music_cues"][0], "id": "second"})
    _json(root / "episodes/ep01/audio.json", audio)
    other_item = f"{EP}/audio/second"
    run_id = _run(root)
    cloud.cost_usd = 2
    first = production.execute_unit(root, EP, MUSIC, run_id)
    cloud.no_receipt = True
    later = production.execute_unit(root, EP, other_item, run_id)
    assert first["external_id"] and later["status"] == "unknown"
    with pytest.raises(production.ProductionConflict, match="сопоставлен с другой попыткой"):
        production.resolve_unknown(root, EP, other_item, later["attempt_id"], outcome="job_known",
                                   external_id=first["external_id"])
    budget = production.get_run(root, run_id)["budget"]
    assert (budget["spent"], budget["reserved"]) == (2, 2)
