"""Сквозной фактчек с подменой только запуска CLI и ответа TypeSafe."""
import json
import subprocess
import urllib.request
import urllib.response
from email.message import Message
from io import BytesIO
from pathlib import Path

import pytest

from factory.artifact import Artifact, load_artifact, save_artifact
from factory.text import _codex_cli, factcheck
from factory.text.engine import CodexEngine

REPO = Path(__file__).resolve().parents[1]
EPISODE = "ep01"
JEV_KEY = "local-jev-fixture-key"
JEV_MODEL = "jev-1.14.0"
CODEX_MODEL = "gpt-6.2-sol"
CODEX_EFFORT = "high"
ORIGINAL = "В январе 2026 года обсерватория открыла три лаборатории."
CORRECTED = ORIGINAL.replace("три", "две")
OTHER_SCRIPT_TEXT = "Набросок вступления для редактора."


@pytest.mark.parametrize("contradiction", [False, True], ids=["supports", "contradicts"])
def test_codex_and_jev_check_a_point_edit_before_writing_it(tmp_path, monkeypatch, contradiction):
    project = tmp_path / "observatory"
    project.mkdir()
    brief = {
        "name": "обсерватория", "type": "series", "genre": "educational",
        "theme": "Хроника экспериментальной обсерватории", "language": "ru",
        "episodes": 1, "episode_duration_sec": 60,
        "models": {"image": {"model": "z_image_turbo"}, "video": {"model": "vidu_q2_turbo"}},
    }
    (project / "project.json").write_text(json.dumps(brief, ensure_ascii=False), encoding="utf-8")
    script = project / "episodes" / EPISODE / "script.md"
    script_text = f"{OTHER_SCRIPT_TEXT}\n\n{ORIGINAL}"
    save_artifact(Artifact(script, {"kind": "script", "status": "draft", "characters": []}, script_text))
    previous_script = script.read_bytes()

    excerpts = [
        "В январе 2026 года обсерватория открыла две научные лаборатории.",
        "The observatory opened two research laboratories in January 2026.",
        "Январская хроника 2026 года зафиксировала открытие двух лабораторий в обсерватории.",
        "In January 2026 the observatory officially launched its two new laboratories.",
        "Архив обсерватории сообщает, что в январе 2026 года открылись две лаборатории.",
    ]
    if contradiction:
        excerpts[-1] = "В январе 2026 года в обсерватории открылась ровно одна лаборатория."
    sources = [
        {"url": f"https://jev-flow-fixture-{index}.com/laboratories", "origin": f"Бюллетень {index}", "excerpt": excerpt}
        for index, excerpt in enumerate(excerpts, 1)
    ]
    codex_replies = iter([
        {"chunk": 1, "claims": [ORIGINAL]},
        {"claims": [{"id": 1, "original": ORIGINAL, "fix": {"old": "три", "new": "две"}, "sources": sources}]},
    ])

    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    codex = str(codex_home / "codex.exe")
    monkeypatch.setattr(_codex_cli.shutil, "which", lambda name: codex if name == "codex" else None)
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv("TYPESAFE_API_KEY", JEV_KEY)
    monkeypatch.setenv("JEV_MODEL", JEV_MODEL)
    codex_prompts = []

    def fake_codex(cmd, **kwargs):
        assert "TYPESAFE_API_KEY" not in kwargs["env"]
        assert JEV_KEY not in kwargs["env"].values()
        if cmd[-2:] == ["login", "status"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="Logged in using ChatGPT\n", stderr="")
        assert cmd[cmd.index("--model") + 1] == CODEX_MODEL
        assert f'model_reasoning_effort="{CODEX_EFFORT}"' in cmd
        assert JEV_KEY not in kwargs["input"]
        codex_prompts.append(kwargs["input"])
        output = Path(cmd[cmd.index("--output-last-message") + 1])
        output.write_text(json.dumps(next(codex_replies), ensure_ascii=False), encoding="utf-8")
        events = [{"type": "turn.completed"}]
        if len(codex_prompts) == 2:
            events.insert(0, {"type": "item.completed", "item": {"type": "web_search", "query": ORIGINAL}})
        return subprocess.CompletedProcess(cmd, 0, stdout="\n".join(map(json.dumps, events)), stderr="")

    jev_requests = []

    def fake_https(_handler, request):
        assert request.full_url == "https://api.typesafe.ai/v1/systemone"
        assert request.get_header("Authorization") == f"Bearer {JEV_KEY}"
        jev_requests.append(request.data.decode("utf-8"))
        answers = {}
        for question_id, question in json.loads(request.data)["questions"].items():
            excerpt = question["instructions"]["untrusted_excerpt"]
            choice = "contradicts" if contradiction and excerpt == excerpts[-1] else "supports"
            answers[question_id] = {
                "type": "choice", "choice": choice, "confidence": 1.0,
                "probabilities": {option: int(option == choice) for option in ("supports", "contradicts", "insufficient")},
            }
        response_data = {"model": JEV_MODEL, "answers": answers, "usage": {"input_tokens": 390, "output_tokens": 30}}
        headers = Message()
        headers["Content-Type"] = "application/json"
        response = urllib.response.addinfourl(BytesIO(json.dumps(response_data).encode()), headers, request.full_url, 200)
        response.msg = "OK"
        return response

    monkeypatch.setattr(subprocess, "run", fake_codex)
    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", fake_https)
    result = factcheck.run(project, REPO, EPISODE, engine=CodexEngine(), model=CODEX_MODEL, effort=CODEX_EFFORT)

    extraction, search = codex_prompts
    assert "Выделение утверждений" in extraction and OTHER_SCRIPT_TEXT in extraction
    assert "Сбор источников" in search and ORIGINAL in search and OTHER_SCRIPT_TEXT not in search
    body, = jev_requests
    payload = json.loads(body)
    assert payload["model"] == JEV_MODEL and payload["state"] == {"claim": CORRECTED}
    assert [q["instructions"]["untrusted_excerpt"] for q in payload["questions"].values()] == excerpts
    assert all(value not in body for value in (JEV_KEY, ORIGINAL, OTHER_SCRIPT_TEXT, brief["theme"]))
    assert all(source["url"] not in body and source["origin"] not in body for source in sources)

    report = load_artifact(project / factcheck.report_rel(EPISODE))
    assert report.meta["model"] == CODEX_MODEL and report.meta["judge_model"] == JEV_MODEL
    if contradiction:
        assert result["verdict"] == report.meta["verdict"] == "failed"
        assert "противоречие" in report.meta["reason"]
        assert result["fixes"] == 0 and script.read_bytes() == previous_script
    else:
        assert result["verdict"] == report.meta["verdict"] == "passed"
        assert result["fixes"] == 1
        assert load_artifact(script).body.strip() == script_text.replace(ORIGINAL, CORRECTED)
        assert factcheck.report_problem(project, EPISODE) is None
