"""
Laptop Worker Agent:
Run this on your Windows laptop when the bot itself is hosted in the free cloud (Render/Koyeb).
It polls CLOUD_BRIDGE_URL for Browser (ChatGPT/Claude/Kimi/Qwen) & Local CLI (opencode/gemini/ollama) tasks.
"""
from __future__ import annotations

import asyncio
import logging
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import get_settings
from app.models import AIRequest
from app.providers.registry import build_provider_registry

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("laptop_worker")


async def _execute_and_report(
    client: httpx.AsyncClient,
    base_url: str,
    headers: dict[str, str],
    providers: dict,
    task: dict,
) -> None:
    task_id = task["task_id"]
    provider_id = task["provider_id"]
    req = AIRequest.model_validate(task["request"])
    logger.info("Executing task %s on local provider '%s'", task_id, provider_id)

    async def _post_result(payload_json: dict) -> None:
        for attempt in range(3):
            try:
                await client.post(f"{base_url}/bridge/result", headers=headers, json=payload_json)
                return
            except Exception as post_exc:
                logger.warning("Bridge result post attempt %d failed for %s: %s", attempt + 1, task_id, post_exc)
                if attempt < 2:
                    await asyncio.sleep(0.4)

    prov = providers.get(provider_id)
    if prov is None:
        await _post_result({"task_id": task_id, "error": f"Unknown provider '{provider_id}'"})
        return

    try:
        ai_resp = await prov.generate(req)
    except Exception as exc:
        err_msg = str(exc) or repr(exc) or exc.__class__.__name__
        logger.error("Task %s failed on provider '%s': %s", task_id, provider_id, err_msg, exc_info=True)
        await _post_result({"task_id": task_id, "error": err_msg})
        return

    logger.info("Task %s completed successfully (%d ms)", task_id, ai_resp.latency_ms)
    await _post_result({"task_id": task_id, "response": ai_resp.model_dump(mode="json")})


async def worker_loop() -> None:
    cfg = get_settings()
    providers = build_provider_registry(cfg)
    base_url = cfg.cloud_bridge_url.rstrip("/")
    inflight: set[asyncio.Task] = set()
    last_key_sync_ts = 0.0

    logger.info(
        "Laptop worker started. Polling %s (advertising %d local/API providers)",
        base_url,
        len([p for p in providers.values() if p.is_available()]),
    )
    async with httpx.AsyncClient(timeout=25.0) as client:
        while True:
            try:
                available_ids = ",".join(pid for pid, p in providers.items() if p.is_available())
                headers = {
                    "X-Bridge-Secret": cfg.bridge_secret,
                    "X-Worker-Providers": available_ids,
                }
                now = time.monotonic()
                if now - last_key_sync_ts > 60.0:
                    cloud_keys = cfg.export_cloud_sync_keys()
                    if cloud_keys:
                        try:
                            sresp = await client.post(
                                f"{base_url}/bridge/sync-keys",
                                headers=headers,
                                json={"keys": cloud_keys},
                                timeout=10.0,
                            )
                            if sresp.status_code == 200:
                                last_key_sync_ts = now
                        except Exception as sync_exc:
                            logger.debug("Cloud key sync skipped: %s", sync_exc)

                resp = await client.get(f"{base_url}/bridge/poll", headers=headers)
                if resp.status_code != 200:
                    logger.warning("Bridge poll returned %s: %s", resp.status_code, resp.text[:200])
                    last_key_sync_ts = 0.0
                    await asyncio.sleep(3.0)
                    continue

                task = resp.json().get("task")
                if not task:
                    continue

                bg = asyncio.create_task(
                    _execute_and_report(client, base_url, headers, providers, task)
                )
                inflight.add(bg)
                bg.add_done_callback(inflight.discard)
            except Exception as exc:
                logger.warning("Worker loop error: %s", exc)
                last_key_sync_ts = 0.0
                await asyncio.sleep(3.0)


if __name__ == "__main__":
    asyncio.run(worker_loop())
