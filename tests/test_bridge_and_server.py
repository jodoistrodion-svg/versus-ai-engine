from __future__ import annotations

import asyncio
import httpx
import pytest

from app.bridge import LaptopBridge
from app.config import Settings
from app.db_sync import load_synced_keys, save_synced_keys
from app.models import AIRequest
from app.providers.base import ProviderError
from app.server import create_app


@pytest.mark.asyncio
async def test_health_and_bridge_auth():
    settings = Settings(
        telegram_bot_token="",
        bot_role="cloud",
        bridge_secret="topsecret",
        pollinations_enabled=True,
    )
    app = create_app(settings)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.get("/health")
        assert r.status_code == 200
        data = r.json()
        assert data["status"] == "ok"
        assert "pollinations" in data["available_providers"]

        unauth = await client.get("/bridge/poll")
        assert unauth.status_code == 401

        # Test WebApp HTML endpoint and /api/status
        res_webapp = await client.get("/webapp")
        assert res_webapp.status_code == 200
        assert "Antigravity AI Hub" in res_webapp.text
        assert "Telegram.WebApp" in res_webapp.text

        unauth_status = await client.get("/api/status")
        assert unauth_status.status_code == 401

        res_status = await client.get("/api/status", headers={"X-Bridge-Secret": "topsecret"})
        assert res_status.status_code == 200
        status_json = res_status.json()
        assert status_json["status"] == "ok"
        assert "providers" in status_json
        assert "laptop_worker_online" in status_json

        # Test selecting a provider persists in status
        res_sel = await client.post(
            "/api/select-provider",
            headers={"X-Bridge-Secret": "topsecret"},
            json={"provider_id": "pollinations"},
        )
        assert res_sel.status_code == 200
        assert res_sel.json()["selected"] == "pollinations"

        res_status2 = await client.get("/api/status", headers={"X-Bridge-Secret": "topsecret"})
        assert res_status2.json()["active_provider"] == "pollinations"




@pytest.mark.asyncio
async def test_bridge_roundtrip_and_offline():
    bridge = LaptopBridge(worker_ttl_seconds=10.0)
    with pytest.raises(ProviderError, match="offline"):
        await bridge.dispatch("web_chatgpt", AIRequest(prompt="hi"))

    bridge.mark_worker_alive()
    assert bridge.is_worker_online()

    async def simulate_worker():
        task = await bridge.poll_next(wait_seconds=2.0)
        assert task is not None
        assert task["provider_id"] == "web_chatgpt"
        accepted = bridge.submit_result(
            task_id=task["task_id"],
            response={
                "provider_id": "web_chatgpt",
                "provider_name": "ChatGPT",
                "model": "web-ui",
                "text": "from chrome",
                "task_type": "quick_chat",
                "latency_ms": 120,
            },
        )
        assert accepted

    worker_task = asyncio.create_task(simulate_worker())
    resp = await bridge.dispatch("web_chatgpt", AIRequest(prompt="hello"))
    await worker_task
    assert resp.text == "from chrome"


@pytest.mark.asyncio
async def test_cloud_routes_worker_advertised_api_providers_via_bridge():
    settings = Settings(
        telegram_bot_token="",
        bot_role="cloud",
        bridge_secret="topsecret",
        pollinations_enabled=False,
        munito_api_keys="",
        munito_api_key="",
    )
    app = create_app(settings)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        poll_task = asyncio.create_task(
            client.get(
                "/bridge/poll",
                headers={
                    "X-Bridge-Secret": "topsecret",
                    "X-Worker-Providers": "munito_ai,inception_mercury,tokenharbor",
                },
            )
        )
        await asyncio.sleep(0.1)
        st = (await client.get("/api/status", headers={"X-Bridge-Secret": "topsecret"})).json()
        assert "munito_ai" in st["available_providers"]
        assert "inception_mercury" in st["available_providers"]

        probe_task = asyncio.create_task(
            client.post(
                "/api/test-provider",
                headers={"X-Bridge-Secret": "topsecret"},
                json={"provider_id": "munito_ai", "prompt": "ping"},
            )
        )
        poll_data = (await poll_task).json()
        task = poll_data["task"]
        assert task is not None
        assert task["provider_id"] == "munito_ai"

        await client.post(
            "/bridge/result",
            headers={"X-Bridge-Secret": "topsecret"},
            json={
                "task_id": task["task_id"],
                "response": {
                    "provider_id": "munito_ai",
                    "provider_name": "Munito AI · DeepSeek V4.1 Flash",
                    "model": "deepseek-ai/deepseek-v4.1-flash-1017",
                    "text": "bridged munito ok",
                    "task_type": "quick_chat",
                    "latency_ms": 300,
                },
            },
        )
        probe_res = (await probe_task).json()
        assert probe_res["status"] == "ok"
        assert probe_res["text"] == "bridged munito ok"


@pytest.mark.asyncio
async def test_cloud_sync_keys_and_local_direct_flags():
    settings = Settings(
        telegram_bot_token="",
        bot_role="cloud",
        bridge_secret="topsecret",
        pollinations_enabled=True,
        munito_api_keys="",
        munito_api_key="",
        inception_api_key="",
        enable_db_sync=False,
    )
    app = create_app(settings)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        st0 = (await client.get("/api/status", headers={"X-Bridge-Secret": "topsecret"})).json()
        provs0 = {p["id"]: p for p in st0["providers"]}
        assert provs0["munito_ai"]["local_direct"] is False
        # Chrome pool requires laptop, so on cloud it must NOT be local_direct
        assert provs0["pool_chatgpt"]["local_direct"] is False
        assert provs0["pool_chatgpt"]["is_available"] is False

        sync_res = await client.post(
            "/bridge/sync-keys",
            headers={"X-Bridge-Secret": "topsecret"},
            json={
                "keys": {
                    "munito_api_keys": "mkey1,mkey2",
                    "inception_api_key": "inc_key_1",
                }
            },
        )
        assert sync_res.status_code == 200
        assert sync_res.json()["updated"] >= 2

        st1 = (await client.get("/api/status", headers={"X-Bridge-Secret": "topsecret"})).json()
        provs1 = {p["id"]: p for p in st1["providers"]}
        assert provs1["munito_ai"]["local_direct"] is True
        assert provs1["munito_ai"]["is_available"] is True
        assert provs1["inception_mercury"]["local_direct"] is True
        assert provs1["inception_coder"]["local_direct"] is True
        assert provs1["pool_chatgpt"]["local_direct"] is False


def test_save_and_load_synced_keys_sqlite(tmp_path):
    save_synced_keys(tmp_path, {"munito_api_keys": "k1,k2", "inception_api_key": "inc1"})
    loaded = load_synced_keys(tmp_path)
    assert loaded == {"munito_api_keys": "k1,k2", "inception_api_key": "inc1"}



