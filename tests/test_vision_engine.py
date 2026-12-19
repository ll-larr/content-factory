"""Проверка передачи кадров без вызова моделей или входа в аккаунт."""
import base64
import io
import json
import subprocess
import urllib.error
from pathlib import Path

import pytest

from factory.text import _codex_cli, catalog
from factory.text import engine as eng
from factory.text import codex_models as codex_catalog


@pytest.fixture
def images(tmp_path):
    # Декодирование на стороне подготовки кадров. Здесь проверяем сохранность байтов.
    frames = [tmp_path / "кадр, 3%.jpg", tmp_path / "кадр, 2%.jpg"]
    for path, content in zip(frames, (b"\xff\xd8first\xff\xd9", b"\xff\xd8second\xff\xd9")):
        path.write_bytes(content)
    return frames


def _encoded(image):
    return base64.b64encode(image.read_bytes()).decode("ascii")


def test_claude_code_gets_images_as_user_blocks(images, monkeypatch):
    monkeypatch.setattr(eng.shutil, "which", lambda name: "claude.exe")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "test-token")
    monkeypatch.setenv("OPENROUTER_API_KEY", "not-for-claude")
    working_dirs = []

    def run(cmd, **kwargs):
        working_dirs.append(kwargs["cwd"])
        assert kwargs["cwd"] != images[0].parent
        assert kwargs["env"]["ANTHROPIC_AUTH_TOKEN"] == "test-token"
        assert "OPENROUTER_API_KEY" not in kwargs["env"]
        assert cmd[cmd.index("--model") + 1] == "opus"
        assert cmd[cmd.index("--effort") + 1] == "max"
        assert cmd[cmd.index("--input-format") + 1] == "stream-json"
        assert cmd[cmd.index("--output-format") + 1] == "stream-json"
        assert cmd[cmd.index("--tools") + 1] == ""
        assert cmd[cmd.index("--permission-prompts") + 1] == "none"
        assert {"--safe-mode", "--strict-mcp-config", "--no-session-persistence"} <= set(cmd)
        assert json.loads((kwargs["cwd"] / "mcp.json").read_text(encoding="utf-8")) == {"mcpServers": {}}
        assert (kwargs["cwd"] / "system.txt").read_text(encoding="utf-8") == "Правила"
        assert not any(str(image) in str(cmd) or _encoded(image) in str(cmd) for image in images)
        assert kwargs["input"].endswith("\n")
        packet = json.loads(kwargs["input"])
        blocks = packet["message"]["content"]
        assert packet["type"] == packet["message"]["role"] == "user"
        assert blocks[0] == {"type": "text", "text": "Посмотри кадры"}
        assert blocks[1:] == [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                         "data": _encoded(image)}}
            for image in images
        ]
        stdout = json.dumps({
            "type": "result", "subtype": "success", "is_error": False,
            "result": "Готово", "num_turns": 1,
        })
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    answer = eng.ClaudeCodeEngine().complete_with_images(
        "Правила", "Посмотри кадры", images, model="opus", effort="max")
    assert answer == "Готово"
    assert len(working_dirs) == 1 and not working_dirs[0].exists()


def test_claude_code_limit_is_reported_without_echo_or_retry(images, monkeypatch, capsys):
    monkeypatch.setattr(eng.shutil, "which", lambda name: "claude.exe")
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        stdout = json.dumps({
            "type": "result", "subtype": "success", "is_error": True,
            "result": f"Session limit: {kwargs['input']}",
        })
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(eng.TextEngineError, match="лимит") as error:
        eng.ClaudeCodeEngine().complete_with_images("Правила", "Текст", images)
    assert _encoded(images[0]) not in str(error.value)
    assert len(calls) == 1
    assert capsys.readouterr() == ("", "")


@pytest.fixture
def codex_home(tmp_path, monkeypatch):
    monkeypatch.setattr(_codex_cli, "_find_executable", lambda: "codex.exe")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(eng, "codex_models", lambda: [])
    return tmp_path


def test_codex_sends_each_frame_after_chatgpt_status(images, codex_home, monkeypatch):
    calls = []
    monkeypatch.setenv("OPENAI_API_KEY", "not-for-codex")

    def run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        if cmd[-2:] == ["login", "status"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="Logged in using ChatGPT\n", stderr="")
        cwd = kwargs["cwd"]
        attachments = [cmd[i + 1] for i, flag in enumerate(cmd) if flag == "--image"]
        assert attachments == ["reference-01.jpg", "reference-02.jpg"]
        assert [(cwd / name).read_bytes() for name in attachments] == [path.read_bytes() for path in images]
        assert not any(str(image) in cmd for image in images)
        assert cwd != codex_home
        assert "OPENAI_API_KEY" not in kwargs["env"]
        assert 'openai_base_url="https://chatgpt.com/backend-api/codex"' in cmd
        assert cmd[cmd.index("--sandbox") + 1] == "read-only"
        assert cmd[cmd.index("--model") + 1] == "gpt-6.3-astra"
        assert 'model_reasoning_effort="max"' in cmd
        assert 'web_search="disabled"' in cmd and 'web_search="live"' not in cmd
        assert "Правила\n\n---\n\nТекст" in kwargs["input"]
        assert "веб-поиск" not in kwargs["input"]
        Path(cmd[cmd.index("--output-last-message") + 1]).write_text("Разбор", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout='{"type":"turn.completed"}\n', stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    assert eng.CodexEngine().complete_with_images(
        "Правила", "Текст", images, model="gpt-6.3-astra", effort="max") == "Разбор"
    assert len(calls) == 2 and not calls[-1][1]["cwd"].exists()


@pytest.mark.parametrize(("problem", "explanation"), [
    ("session limit", "Лимит Codex"),
    ("Connection dropped", "Связь с Codex"),
    ("this model does not support image input", "не принимает изображения"),
])
def test_codex_failure_is_reported_without_echo_or_retry(
        problem, explanation, images, codex_home, monkeypatch, capsys):
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        if cmd[-2:] == ["login", "status"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="Logged in using ChatGPT\n", stderr="")
        message = f"{problem}: {images[0]} {_encoded(images[0])}"
        stdout = json.dumps({"type": "turn.failed", "error": {"message": message}})
        return subprocess.CompletedProcess(cmd, 1, stdout=stdout, stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(eng.TextEngineError, match=explanation) as error:
        eng.CodexEngine().complete_with_images("Правила", "Текст", images)
    assert _encoded(images[0]) not in str(error.value) and str(images[0]) not in str(error.value)
    assert len(calls) == 2
    assert capsys.readouterr() == ("", "")


def test_codex_rejects_a_text_only_model_before_launch(images, monkeypatch):
    monkeypatch.setattr(eng, "codex_models",
                        lambda: [{"id": "test-text-model", "supports_images": False}])
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("CLI was contacted"))
    with pytest.raises(eng.TextEngineError, match="не принимает изображения"):
        eng.CodexEngine().complete_with_images("", "", images, model="test-text-model")


@pytest.fixture
def router_catalog(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(eng.API_KEY_ENV, "test-key")
    monkeypatch.setattr(catalog, "_fetch", lambda: {"data": [
        {"id": "google/gemini-3.8-pro", "architecture": {"input_modalities": ["text", "image"]}},
        {"id": "deepseek/deepseek-v4-pro", "architecture": {"input_modalities": ["text"]}},
        {"id": "openai/gpt-6-astra", "architecture": {"modality": "text+image->text"}},
        {"id": "openai/gpt-6-sol", "architecture": {"modality": "text->text+image"}},
        {"id": "x-ai/grok-4.1", "architecture": {}},
    ]})


def test_openrouter_catalog_differentiates_image_input_and_output(router_catalog):
    assert {row["id"]: row["supports_images"] for row in catalog.text_models()} == {
        "google/gemini-3.8-pro": True,
        "deepseek/deepseek-v4-pro": False,
        "openai/gpt-6-astra": True,
        "openai/gpt-6-sol": False,
        "x-ai/grok-4.1": None,
    }


def test_openrouter_posts_jpeg_data_uris_in_order(images, router_catalog, monkeypatch):
    payloads = []

    def urlopen(request, *, timeout):
        assert request.full_url == eng.OPENROUTER_URL
        assert request.get_method() == "POST"
        assert request.get_header("Authorization") == "Bearer test-key"
        payloads.append(json.loads(request.data))
        return io.BytesIO(b'{"choices":[{"message":{"content":"Ready"}}]}')

    monkeypatch.setattr(eng.urllib.request, "urlopen", urlopen)
    assert eng.OpenRouterEngine().complete_with_images(
        "Правила", "Текст", images, model="google/gemini-3.8-pro") == "Ready"
    assert payloads == [{
        "model": "google/gemini-3.8-pro",
        "provider": {"allow_fallbacks": False},
        "messages": [
            {"role": "system", "content": "Правила"},
            {"role": "user", "content": [
                {"type": "text", "text": "Текст"},
                *[
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + _encoded(image)}}
                    for image in images
                ],
            ]},
        ],
    }]


@pytest.mark.parametrize("model", ["deepseek/deepseek-v4-pro", "x-ai/grok-4.1", "openrouter/auto", "missing"])
def test_openrouter_refuses_unconfirmed_models(images, router_catalog, model, monkeypatch):
    monkeypatch.setattr(eng.urllib.request, "urlopen",
                        lambda *args, **kwargs: pytest.fail("API was contacted"))
    with pytest.raises(eng.TextEngineError, match="поддержку изображений"):
        eng.OpenRouterEngine().complete_with_images("", "", images, model=model)


@pytest.mark.parametrize("status", [402, 413, 429])
def test_openrouter_error_does_not_echo_response_or_retry(
        images, router_catalog, status, monkeypatch, capsys):
    calls = []

    def urlopen(request, *, timeout):
        calls.append(request)
        body = io.BytesIO(request.data)
        raise urllib.error.HTTPError(request.full_url, status, "error", {}, body)

    monkeypatch.setattr(eng.urllib.request, "urlopen", urlopen)
    with pytest.raises(eng.TextEngineError, match=f"HTTP {status}") as error:
        eng.OpenRouterEngine().complete_with_images("", "", images, model="google/gemini-3.8-pro")
    assert _encoded(images[0]) not in str(error.value)
    assert len(calls) == 1
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("engine", eng.ENGINES)
@pytest.mark.parametrize("count", [0, 25])
def test_invalid_image_count_fails_before_external_calls(engine, count):
    with pytest.raises(eng.TextEngineError, match="от 1 до 24"):
        engine().complete_with_images("", "", [Path("not-a-real-path")] * count)


_LOCAL_MODELS = {"models": [
    {
        "slug": "codex-test-a", "display_name": "Test A", "visibility": "list",
        "supported_reasoning_levels": [{"effort": "high"}, {"effort": "max", "description": "Internal"}],
        "default_reasoning_level": "high", "input_modalities": ["text", "image"],
        "base_instructions": "Internal prompt",
    },
    {"slug": "codex-test-b", "visibility": "list", "input_modalities": ["text"]},
    {"slug": "codex-test-hidden", "visibility": "hide"},
]}
_PUBLIC_ROWS = [
    {"id": "codex-test-a", "label": "Test A", "efforts": ["high", "max"],
     "default_effort": "high", "supports_images": True},
    {"id": "codex-test-b", "label": "codex-test-b", "efforts": [],
     "default_effort": None, "supports_images": False},
]


def test_codex_models_reads_only_public_fields_from_cache(codex_home, monkeypatch):
    (codex_home / "models_cache.json").write_text(json.dumps(_LOCAL_MODELS), encoding="utf-8")
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("CLI was contacted"))
    assert codex_catalog.codex_models() == _PUBLIC_ROWS


@pytest.mark.parametrize("cached", [None, "{broken", '{"models": []}'])
def test_codex_models_only_uses_bundled_cli_and_caches_fallback(cached, codex_home, monkeypatch):
    if cached is not None:
        (codex_home / "models_cache.json").write_text(cached, encoding="utf-8")
    monkeypatch.setattr(codex_catalog, "_bundled_cache", None)
    monkeypatch.setenv("OPENAI_API_KEY", "not-for-catalog")
    calls = []

    def run(cmd, **kwargs):
        calls.append(Path(kwargs["cwd"]))
        assert cmd == ["codex.exe", "debug", "models", "--bundled"]
        assert kwargs["env"]["CODEX_HOME"] == kwargs["cwd"]
        assert "OPENAI_API_KEY" not in kwargs["env"]
        assert kwargs["timeout"] <= 5 and kwargs["stdin"] == subprocess.DEVNULL
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(_LOCAL_MODELS), stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    rows = codex_catalog.codex_models()
    assert rows == _PUBLIC_ROWS
    rows[0]["efforts"].clear()
    assert codex_catalog.codex_models() == _PUBLIC_ROWS
    assert len(calls) == 1 and not calls[0].exists()


def test_codex_models_without_executable_returns_empty(monkeypatch):
    monkeypatch.setattr(_codex_cli, "_find_executable", lambda: None)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("CLI was contacted"))
    assert codex_catalog.codex_models() == []
