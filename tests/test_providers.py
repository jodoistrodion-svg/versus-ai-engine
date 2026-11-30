from __future__ import annotations

import json
import httpx
import pytest

from app.config import Settings
from app.models import AIRequest
from app.providers.base import ProviderError
from app.providers.local_cli import LocalCLIProvider
from app.providers.registry import build_provider_registry


def _mock_client_factory(handler):
    transport = httpx.MockTransport(handler)
    return lambda: httpx.AsyncClient(transport=transport)


@pytest.mark.asyncio
async def test_pollinations_and_chinese_providers_registry():
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "model": body["model"],
                "choices": [{"message": {"content": f"reply from {body['model']}"}}],
            },
        )

    settings = Settings(
        pollinations_enabled=True,
        zhipu_api_key="zhipu-key",
        qwen_api_key="qwen-key",
        mimo_api_key="mimo-key",
        kolibri_api_key="kol-key",
        kolibri_base_url="https://kolibri.example/v1",
        munito_api_key="mun-key",
        munito_base_url="https://munito.example/v1",
        browser_enabled=False,
        local_cli_enabled=False,
    )
    reg = build_provider_registry(settings, client_factory=_mock_client_factory(handler))

    for pid in ("pollinations", "pollinations_fast", "zhipu_glm", "qwen_api", "mimo", "kolibri", "munito"):
        assert reg[pid].is_available(), f"{pid} should be available"
        resp = await reg[pid].generate(AIRequest(prompt="ping"))
        assert "reply from" in resp.text

    # Unconfigured provider should not be available
    assert not reg["deepseek_api"].is_available()
    # opencode_cli should use --prompt --auto for opencode v2.2.7+
    opencode_args = reg["opencode_cli"]._args_builder("opencode", "hello")
    assert "--prompt" in opencode_args and "hello" in opencode_args


@pytest.mark.asyncio
async def test_openai_compat_http_error_raises():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, text="rate limited")

    settings = Settings(pollinations_enabled=True)
    reg = build_provider_registry(settings, client_factory=_mock_client_factory(handler))
    with pytest.raises(ProviderError, match="HTTP 429"):
        await reg["pollinations"].generate(AIRequest(prompt="hi"))


@pytest.mark.asyncio
async def test_gemini_api_provider():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": "gemini ok"}]}}]},
        )

    settings = Settings(gemini_api_key="gem-key")
    reg = build_provider_registry(settings, client_factory=_mock_client_factory(handler))
    resp = await reg["gemini_api"].generate(AIRequest(prompt="hello"))
    assert resp.text == "gemini ok"


@pytest.mark.asyncio
async def test_local_cli_provider_executes_python():
    cli = LocalCLIProvider(
        provider_id="test_py",
        name="Test Python CLI",
        cmd_getter=lambda: "python",
        args_builder=lambda cmd, prompt: [cmd, "-c", f"print('echo:', {prompt!r})"],
        enabled_getter=lambda: True,
        strengths=[],
        description="test",
    )
    assert cli.is_available()
    resp = await cli.generate(AIRequest(prompt="hello_cli"))
    assert "echo: hello_cli" in resp.text


def test_delegator_provider_clean_output_and_availability(tmp_path):
    from app.providers.delegator import DelegatorProvider

    fake_cmd = tmp_path / "ai-delegate.cmd"
    fake_cmd.write_text("@echo off\r\n", encoding="utf-8")

    prov = DelegatorProvider(
        cmd_getter=lambda: str(fake_cmd),
        enabled_getter=lambda: True,
    )
    assert prov.is_available()
    assert DelegatorProvider._clean_output("##DELEGATOR_IMPROVE## {\"a\":1}\nClean answer") == "Clean answer"
    assert DelegatorProvider._clean_output("Clean answer\n##DELEGATOR_USAGE## {\"ok\":true}") == "Clean answer"
    assert DelegatorProvider._clean_output("  Plain answer  ") == "Plain answer"


@pytest.mark.asyncio
async def test_openai_compat_rejects_fake_200_budget_message():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": "openai-fast",
                "choices": [
                    {
                        "message": {
                            "content": "The API key used for this request has reached its budget. Please raise the key budget at enter.pollinations.ai/edit-key"
                        }
                    }
                ],
            },
        )

    settings = Settings(pollinations_enabled=True)
    reg = build_provider_registry(settings, client_factory=_mock_client_factory(handler))
    with pytest.raises(ProviderError, match="quota/budget exhausted"):
        await reg["pollinations_fast"].generate(AIRequest(prompt="hello"))


@pytest.mark.asyncio
async def test_inception_multikey_rotates_past_401_and_munito_new_models():
    seen_auth: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        auth = request.headers.get("Authorization", "")
        seen_auth.append(auth)
        body = json.loads(request.content.decode("utf-8"))
        if auth == "Bearer bad-inc-key":
            return httpx.Response(401, json={"error": {"message": "Incorrect API key"}})
        return httpx.Response(
            200,
            json={
                "model": body["model"],
                "choices": [{"message": {"content": f"ok:{body['model']}"}}],
            },
        )

    settings = Settings(
        inception_api_keys="bad-inc-key,good-inc-key",
        munito_api_keys="m1,m2",
        pollinations_enabled=False,
        browser_enabled=False,
        local_cli_enabled=False,
    )
    reg = build_provider_registry(settings, client_factory=_mock_client_factory(handler))
    resp = await reg["inception_mercury"].generate(AIRequest(prompt="hi"))
    assert resp.text == "ok:mercury-3"
    assert "Bearer bad-inc-key" in seen_auth
    assert "Bearer good-inc-key" in seen_auth

    for pid in ("munito_cygnet", "munito_v4", "pool_qwen", "pool_glm"):
        assert pid in reg


def test_chrome_accounts_pool_completeness_and_non_destructive_seed(tmp_path, monkeypatch):
    from app.providers import web_conductor

    ids = {a["id"] for a in web_conductor.CHROME_ACCOUNTS_POOL}
    assert "00_hub_main" in ids
    assert all(not a.get("email") for a in web_conductor.CHROME_ACCOUNTS_POOL)
    assert web_conductor.resolve_chrome_account("unknown_id")["id"] == "00_hub_main"

    # Existing populated Cookies DB (> 28 KB) must never be overwritten by seeding
    target = tmp_path / "cdp_test"
    cookies_file = target / "Default" / "Network" / "Cookies"
    cookies_file.parent.mkdir(parents=True, exist_ok=True)
    original_bytes = b"SQLITE_OK" * 4000
    cookies_file.write_bytes(original_bytes)

    src_ud = tmp_path / "src_ud"
    (src_ud / "Profile 12").mkdir(parents=True, exist_ok=True)
    (src_ud / "Profile 12" / "Preferences").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(web_conductor, "USER_DATA_ROOT", str(src_ud))

    web_conductor._seed_cdp_profile_from_user_data({"id": "12_don", "dir": "Profile 12"}, target)
    assert cookies_file.read_bytes() == original_bytes


@pytest.mark.asyncio
async def test_web_pool_prioritizes_manifest_verified_accounts(tmp_path, monkeypatch):
    from app.providers import web_conductor
    from app.providers.web_pool import WebMultiAccountPoolProvider

    manifest_file = tmp_path / "sessions_manifest.json"
    monkeypatch.setattr(web_conductor, "SESSIONS_MANIFEST_PATH", manifest_file)

    web_conductor.save_sessions_manifest(
        {
            "profiles": {
                "acc_two": {"ready_services": ["chatgpt"]},
            }
        }
    )

    used_accounts: list[str] = []

    async def fake_dispatch(service: str, account_info: dict, prompt: str, timeout: float = 120.0) -> str:
        used_accounts.append(account_info["id"])
        return f"ok:{account_info['id']}"

    pool = WebMultiAccountPoolProvider(
        service_id="chatgpt",
        service_name="ChatGPT",
        accounts=[
            {"id": "acc_one", "name": "One", "port": 9401},
            {"id": "acc_two", "name": "Two", "port": 9402},
        ],
        cdp_dispatch_func=fake_dispatch,
    )
    resp = await pool.generate(AIRequest(prompt="ping", user_id=7))
    assert resp.text == "ok:acc_two"
    assert used_accounts == ["acc_two"]


def test_auth_wizard_api_endpoints_and_manifest(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app.providers import web_conductor
    import scripts.auth_wizard as auth_wizard

    manifest_file = tmp_path / "sessions_manifest.json"
    monkeypatch.setattr(web_conductor, "SESSIONS_MANIFEST_PATH", manifest_file)
    monkeypatch.setattr(auth_wizard, "SESSIONS_MANIFEST_PATH", manifest_file)

    called: dict[str, object] = {}

    async def fake_launch(profile_id: str, urls: list[str], custom_port=None):
        called["launch"] = (profile_id, len(urls), custom_port)
        return {
            "profile_id": profile_id,
            "name": "00 Hub",
            "port": custom_port or 9300,
            "pages": len(urls),
            "focused": True,
            "opened_urls": urls,
        }

    async def fake_focus(profile_id: str, custom_port=None):
        return {"profile_id": profile_id, "port": custom_port or 9300, "pages": 2, "hwnd_count": 1, "cdp_focused": True}

    async def fake_inspect(profile_id: str, custom_port=None, service_ids=None, open_missing: bool = False):
        data = web_conductor.load_sessions_manifest()
        data.setdefault("profiles", {})[profile_id] = {
            "profile_id": profile_id,
            "ready_services": ["chatgpt"],
            "total_cookies": 12,
            "checked_at": "2026-11-13T12:00:00+00:00",
        }
        web_conductor.save_sessions_manifest(data)
        return data["profiles"][profile_id]

    async def fake_close(profile_id: str, custom_port=None):
        return {"profile_id": profile_id, "port": 9300, "closed_gracefully": True}

    monkeypatch.setattr(auth_wizard, "launch_wizard_browser", fake_launch)
    monkeypatch.setattr(auth_wizard, "focus_wizard_browser", fake_focus)
    monkeypatch.setattr(auth_wizard, "inspect_and_save_profile", fake_inspect)
    monkeypatch.setattr(auth_wizard, "close_wizard_browser", fake_close)

    client = TestClient(auth_wizard.create_wizard_app())
    r_home = client.get("/")
    assert r_home.status_code == 200
    assert "Chrome Multi-Account Wizard" in r_home.text

    r_open = client.post("/api/wizard/open", json={"profile_id": "00_hub_main", "service_ids": ["chatgpt"]})
    assert r_open.status_code == 200
    assert called["launch"][0] == "00_hub_main"

    r_check = client.post("/api/wizard/check", json={"profile_id": "00_hub_main", "service_ids": ["chatgpt"]})
    assert r_check.status_code == 200
    assert r_check.json()["ready_services"] == ["chatgpt"]

    r_state = client.get("/api/wizard/state")
    assert r_state.status_code == 200
    hub = next(p for p in r_state.json()["profiles"] if p["id"] == "00_hub_main")
    assert hub["ready_services"] == ["chatgpt"]

    r_close = client.post("/api/wizard/close", json={"profile_id": "00_hub_main"})
    assert r_close.status_code == 200
    assert r_close.json()["closed_gracefully"] is True

    r_focus = client.post("/api/wizard/focus", json={"profile_id": "00_hub_main"})
    assert r_focus.status_code == 200
    assert r_focus.json()["pages"] == 2


@pytest.mark.asyncio
async def test_launch_wizard_browser_raises_if_chrome_exits_without_cdp(tmp_path, monkeypatch):
    import scripts.auth_wizard as auth_wizard

    monkeypatch.setattr(auth_wizard, "CHROME_EXE", str(tmp_path / "chrome.exe"))
    (tmp_path / "chrome.exe").write_text("stub", encoding="utf-8")
    monkeypatch.setattr(auth_wizard, "_get_cdp_user_data_dir", lambda _acc: str(tmp_path / "profile"))
    (tmp_path / "profile").mkdir()

    async def fake_targets(_port: int):
        return []

    monkeypatch.setattr(auth_wizard, "_cdp_http_targets", fake_targets)
    monkeypatch.setattr(auth_wizard, "_cleanup_stale_profile_locks", lambda _d: None)

    class DeadProc:
        pid = 9999
        returncode = 21
        stderr = None

        def poll(self):
            return 21

    monkeypatch.setattr(auth_wizard.subprocess, "Popen", lambda *a, **kw: DeadProc())

    with pytest.raises(RuntimeError, match="завершился сразу"):
        await auth_wizard.launch_wizard_browser("00_hub_main", ["https://chatgpt.com/"], custom_port=9599)



