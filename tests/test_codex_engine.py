"""Подменяем CLI Codex, включая проверку входа, чтобы не расходовать лимит."""
import json
import os
import subprocess
from pathlib import Path

import pytest

from factory.text import _codex_cli
from factory.text import engine as eng


_LOGGED_IN = "Logged in using ChatGPT\n"
_COMPLETED = '{"type":"turn.completed","usage":{}}\n'
_SECRET = "sk-test-secret"


@pytest.fixture
def codex_home(tmp_path, monkeypatch):
    binary = tmp_path / "codex.exe"
    monkeypatch.setattr(eng.shutil, "which", lambda name: str(binary) if name == "codex" else None)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(_codex_cli, "_status_cache", None)
    return tmp_path


def _stub_cli(monkeypatch, *, auth=_LOGGED_IN, status_code=0, replies=()):
    calls = []
    responses = iter(replies)

    def run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        if cmd[-2:] == ["login", "status"]:
            return subprocess.CompletedProcess(cmd, status_code, stdout="", stderr=auth)
        code, stdout, stderr, output = next(responses)
        if output is not None:
            path = Path(cmd[cmd.index("--output-last-message") + 1])
            path.write_text(output, encoding="utf-8")
        return subprocess.CompletedProcess(cmd, code, stdout=stdout, stderr=stderr)

    monkeypatch.setattr(subprocess, "run", run)
    return calls


def test_uses_chatgpt_login_and_only_the_final_message(codex_home, monkeypatch):
    for name in ("OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN",
                 "OPENAI_BASE_URL", "OPENROUTER_API_KEY", "OPENAI_FEDERATION_RULE_ID"):
        monkeypatch.setenv(name, _SECRET)
    (codex_home / "config.toml").write_text(
        'cli_auth_credentials_store = "keyring"\n'
        'model_provider = "custom"\n'
        'openai_base_url = "https://invalid.example"\n'
        '[features]\nsecret_auth_storage = false\n',
        encoding="utf-8")
    (codex_home / ".env").write_text("EXPORT_DIRECTORY=/tmp/output\n", encoding="utf-8")
    output = "Итоговый сценарий 📝\n"
    stream = json.dumps({
        "type": "item.completed",
        "item": {"type": "agent_message", "text": "Промежуточный текст"},
    }) + '\n{"type":"error","message":"Reconnecting... 1/5"}\n' + _COMPLETED
    calls = _stub_cli(monkeypatch, replies=[(0, stream, "Журнал запуска", output)])
    monkeypatch.setenv(eng.TIMEOUT_ENV, "1234")

    answer = eng.CodexEngine().complete("СИСТЕМА", "ЗАДАЧА", model="gpt-6.3-astra",
                                        effort="xhigh")

    assert answer == output
    (status, status_kw), (cmd, kw) = calls
    assert status[-2:] == ["login", "status"]
    assert status_kw["cwd"] == kw["cwd"]
    assert kw["cwd"] != codex_home
    assert not kw["cwd"].exists()
    assert kw["timeout"] == 1234
    assert kw["encoding"] == "utf-8"
    assert "СИСТЕМА\n\n---\n\nЗАДАЧА" in kw["input"]
    assert status_kw["env"] == kw["env"]
    assert kw["env"]["CODEX_HOME"] == str(codex_home)
    assert _SECRET not in kw["env"].values()
    assert "--trust" not in cmd and "--dangerously-bypass-approvals-and-sandbox" not in cmd
    assert "--ephemeral" in cmd and "--ignore-user-config" in cmd and "--skip-git-repo-check" in cmd
    assert "--json" in cmd and cmd[-1] == "-"
    assert cmd[cmd.index("--sandbox") + 1] == "read-only"
    assert cmd[cmd.index("--model") + 1] == "gpt-6.3-astra"
    assert 'model_reasoning_effort="xhigh"' in cmd
    assert 'web_search="live"' in cmd and 'approval_policy="never"' in cmd
    assert "features.shell_tool=false" in cmd and "features.hooks=false" in cmd
    assert "features.unified_exec=false" in cmd
    configs = {'model_provider="openai"', 'cli_auth_credentials_store="keyring"',
               'openai_base_url="https://chatgpt.com/backend-api/codex"',
               'features.secret_auth_storage=false'}
    assert configs <= set(status) and configs <= set(cmd)
    assert "https://invalid.example" not in cmd


def test_no_explicit_model_or_effort_uses_codex_defaults(codex_home, monkeypatch):
    calls = _stub_cli(monkeypatch, replies=[(0, _COMPLETED, "", "готово")])
    assert eng.CodexEngine().complete("система", "задание") == "готово"
    cmd, _ = calls[-1]
    assert "--model" not in cmd
    assert not any(arg.startswith("model_reasoning_effort=") for arg in cmd)


def _search_event(kind="item.completed", **details):
    return json.dumps({
        "type": kind,
        "item": {"id": "item_1", "type": "web_search", "query": "https://private.example/", **details},
    }) + "\n"


@pytest.mark.parametrize("event", [
    _search_event(),
    _search_event(action={"type": "search", "query": "лаборатории"}),
    _search_event(action={"type": "open_page"}, results=[
        {"url": "https://example.test/404", "error": {"status": 404}},
        {"url": "https://example.test/content", "content": "Открылись две лаборатории."},
    ]),
])
def test_codex_requiring_web_search_uses_its_completed_item(codex_home, monkeypatch, event):
    calls = _stub_cli(monkeypatch, replies=[(0, event + _COMPLETED, "", "Готово")])
    answer = eng.CodexEngine().complete_with_web_search("система", "задание", model="gpt-6.3-astra", effort="xhigh")
    assert answer == "Готово"
    cmd, _ = calls[-1]
    assert cmd[cmd.index("--model") + 1] == "gpt-6.3-astra"
    assert 'model_reasoning_effort="xhigh"' in cmd


@pytest.mark.parametrize("event", [
    "", _search_event("item.started"), _search_event(error={"message": _SECRET}),
    _search_event(action={"type": "search", "error": _SECRET}), _search_event(results=[]),
    _search_event(results=None), _search_event(results=[{}]),
    _search_event(results=[{"error": {"status": 404, "message": _SECRET}}]),
    _search_event(results=[{"url": "https://private.example/", "status": 404}]),
])
def test_codex_requiring_web_search_rejects_unconfirmed_search(codex_home, monkeypatch, event):
    calls = _stub_cli(monkeypatch, replies=[(0, event + _COMPLETED, _SECRET, "Непроверенный текст")])
    with pytest.raises(eng.TextEngineError, match="Codex не подтвердил веб-поиск") as error:
        eng.CodexEngine().complete_with_web_search("система", "задание")
    assert _SECRET not in str(error.value)
    assert "private.example" not in str(error.value)
    assert "Непроверенный текст" not in str(error.value)
    assert len(calls) == 2  # Проверка входа и единственная попытка выполнения.


def test_codex_requiring_web_search_ignores_search_from_failed_attempt(codex_home, monkeypatch):
    monkeypatch.setattr(eng.time, "sleep", lambda seconds: None)
    calls = _stub_cli(monkeypatch, replies=[
        (1, _search_event(), "connection reset", None),
        (0, _COMPLETED, "", "Непроверенный текст"),
    ])
    with pytest.raises(eng.TextEngineError, match="Codex не подтвердил веб-поиск"):
        eng.CodexEngine().complete_with_web_search("система", "задание")
    assert len(calls) == 4


@pytest.mark.parametrize(("code", "status"), [
    (0, f"API key configured - {_SECRET}"),
    (0, "Logged in using access token"),
    (0, "Logged in using personal access token"),
    (0, "Logged in using workload identity"),
    (1, _LOGGED_IN),
    (1, "Not logged in"),
])
def test_authentication_failures_stop_before_exec_and_never_switch_to_openrouter(
        codex_home, monkeypatch, code, status):
    monkeypatch.setenv(eng.API_KEY_ENV, "or-test")
    calls = _stub_cli(monkeypatch, auth=status, status_code=code)
    with pytest.raises(eng.TextEngineError, match="codex login") as error:
        eng.pick_engine("codex")
    assert _SECRET not in str(error.value)
    assert len(calls) == 1
    with pytest.raises(eng.TextEngineError, match="codex login"):
        eng.CodexEngine().complete("с", "з")
    assert len(calls) == 2
    assert all(cmd[-2:] == ["login", "status"] for cmd, _ in calls)
    assert eng.pick_engine().name == "openrouter"


def test_status_is_shared_by_the_panel_but_checked_again_before_generation(codex_home, monkeypatch):
    calls = _stub_cli(monkeypatch)
    state = next(state for state in eng.engine_states() if state["name"] == "codex")
    assert state == {"name": "codex", "label": "Codex", "available": True, "reason": ""}
    assert eng.pick_engine().name == "codex"
    assert len(calls) == 1

    new_calls = _stub_cli(monkeypatch, auth="Not logged in", status_code=1)
    with pytest.raises(eng.TextEngineError, match="codex login"):
        eng.CodexEngine().complete("с", "з")
    assert len(new_calls) == 1 and new_calls[0][0][-2:] == ["login", "status"]


def test_dotenv_cannot_restore_an_api_key_after_the_environment_is_filtered(
        codex_home, monkeypatch):
    (codex_home / ".env").write_text(f"export OPENAI_API_KEY={_SECRET}\n", encoding="utf-8")
    calls = _stub_cli(monkeypatch)
    with pytest.raises(eng.TextEngineError, match="CODEX_HOME/.env") as error:
        eng.CodexEngine().complete("система", "задание")
    assert _SECRET not in str(error.value)
    assert not calls


@pytest.mark.parametrize(("code", "stream", "output"), [
    (0, '{"type":"item.completed","item":{"type":"agent_message"}}\n', "недописанный"),
    (0, _COMPLETED, None),
    (0, _COMPLETED, " \n"),
    (0, '{"type":"turn.failed","error":{"message":"internal error"}}\n', "недописанный"),
    (1, _COMPLETED, "недописанный"),
    (0, _COMPLETED + '{"type":"error","message":', "недописанный"),
    (0, _COMPLETED + '{"type":"error","message":"Fatal error"}\n', "недописанный"),
])
def test_incomplete_output_is_an_error(codex_home, monkeypatch, code, stream, output):
    _stub_cli(monkeypatch, replies=[(code, stream, _SECRET, output)])
    with pytest.raises(eng.TextEngineError) as error:
        eng.CodexEngine().complete("система", "задание")
    assert _SECRET not in str(error.value)
    assert "недописанный" not in str(error.value)


def test_codex_retries_a_usage_limit_from_a_failed_event(codex_home, monkeypatch, capsys):
    wait = []
    monkeypatch.setenv(eng.LIMIT_WAIT_ENV, "77")
    monkeypatch.setattr(eng, "wait_for_limit", lambda message: 45)
    monkeypatch.setattr(eng.time, "sleep", wait.append)
    stream = json.dumps({
        "type": "turn.failed",
        "error": {"message": f"You've hit your usage limit. Extra data {_SECRET}"},
    })
    calls = _stub_cli(monkeypatch, replies=[(1, stream, "", None),
                                          (0, _COMPLETED, "", "готово")])

    assert eng.CodexEngine().complete("с", "з") == "готово"
    assert wait == [45]
    assert len(calls) == 4  # По проверке входа и запросу на каждую попытку.
    assert _SECRET not in capsys.readouterr().out


def test_codex_limit_respects_the_wait_budget(codex_home, monkeypatch):
    monkeypatch.setenv(eng.LIMIT_WAIT_ENV, "0")
    calls = _stub_cli(monkeypatch, replies=[(1, "", f"usage limit {_SECRET}", None)])
    with pytest.raises(eng.TextEngineError, match=eng.LIMIT_WAIT_ENV) as error:
        eng.CodexEngine().complete("с", "з")
    assert _SECRET not in str(error.value)
    assert len(calls) == 2


def test_codex_gives_up_on_repeated_connection_drops(codex_home, monkeypatch, capsys):
    waited = []
    monkeypatch.setattr(eng.time, "sleep", waited.append)
    calls = _stub_cli(monkeypatch, replies=[(1, "", f"connection reset {_SECRET}", None)]
                      * eng.TRANSIENT_ATTEMPTS)
    with pytest.raises(eng.TextEngineError, match="Связь с Codex") as error:
        eng.CodexEngine().complete("с", "з")
    assert _SECRET not in str(error.value)
    assert _SECRET not in capsys.readouterr().out
    assert len(calls) == 2 * eng.TRANSIENT_ATTEMPTS
    assert waited == [eng.TRANSIENT_PAUSE_SECONDS] * (eng.TRANSIENT_ATTEMPTS - 1)


def test_codex_timeout_never_surfaces_partial_output(codex_home, monkeypatch):
    def timeout(cmd, **kwargs):
        if cmd[-2:] == ["login", "status"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr=_LOGGED_IN)
        raise subprocess.TimeoutExpired(cmd, timeout=1, output=_SECRET)

    monkeypatch.setenv(eng.TIMEOUT_ENV, "1")
    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(eng.TextEngineError, match=eng.TIMEOUT_ENV) as error:
        eng.CodexEngine().complete("с", "з")
    assert _SECRET not in str(error.value)


@pytest.mark.skipif(os.name != "nt", reason="npm на Windows использует codex.cmd")
def test_windows_npm_shim_resolves_to_the_native_cli(tmp_path, monkeypatch):
    shim = tmp_path / "codex.cmd"
    shim.touch()
    native = (tmp_path / "node_modules/@openai/codex/node_modules/@openai/"
              "codex-win32-x64/vendor/x86_64-pc-windows-msvc/bin/codex.exe")
    native.parent.mkdir(parents=True)
    native.touch()
    monkeypatch.setattr(_codex_cli.platform, "machine", lambda: "AMD64")
    monkeypatch.setattr(_codex_cli.shutil, "which", lambda name: str(shim))
    assert _codex_cli._find_executable() == str(native)
