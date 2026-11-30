"""
Opens Chrome with the bot's persistent profile (CHROME_USER_DATA_DIR), opens a
convenient AI Services Dashboard and initial tabs for ChatGPT, Claude, Kimi, Qwen, DeepSeek.
Saves session state and cookies automatically on exit.
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeoutError
from app.config import get_settings
from app.providers.browser_web import WEB_CHAT_PROFILES

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("login_chrome")


async def safe_goto(page, url: str, timeout_ms: int = 12000) -> bool:
    try:
        await page.goto(url, wait_until="commit", timeout=timeout_ms)
        return True
    except PlaywrightTimeoutError:
        logger.warning("Timeout navigating to %s, page remains open for manual login.", url)
        return False
    except Exception as exc:
        logger.warning("Error navigating to %s: %s (page remains open).", url, exc)
        return False


async def main() -> None:
    cfg = get_settings()
    user_data_dir = os.path.abspath(cfg.chrome_user_data_dir)
    os.makedirs(user_data_dir, exist_ok=True)
    chrome_path = cfg.chrome_executable_path.strip() or None

    dashboard_path = Path(__file__).resolve().parent / "dashboard.html"

    logger.info("Launching Chrome with persistent profile: %s", user_data_dir)
    print("==========================================================================")
    print("Открывается Chrome с локальным профилем сессий.")
    print("Авторизуйтесь в нужных сервисах. По завершении закройте окно браузера.")
    print("==========================================================================")

    async with async_playwright() as p:
        kwargs = {
            "user_data_dir": user_data_dir,
            "headless": False,
            "args": [
                "--disable-blink-features=AutomationControlled",
                "--no-first-run",
                "--no-default-browser-check",
            ],
        }
        if chrome_path and os.path.exists(chrome_path):
            kwargs["executable_path"] = chrome_path

        context = await p.chromium.launch_persistent_context(**kwargs)

        # 1. Open Dashboard as main page
        dashboard_page = context.pages[0] if context.pages else await context.new_page()
        if dashboard_path.exists():
            await dashboard_page.goto(dashboard_path.as_uri(), wait_until="domcontentloaded")

        # 2. Open tabs for each provider with safe non-blocking goto
        for profile in WEB_CHAT_PROFILES.values():
            try:
                new_page = await context.new_page()
                await safe_goto(new_page, profile.url, timeout_ms=8000)
            except Exception as exc:
                logger.warning("Could not open tab for %s: %s", profile.name, exc)

        # Wait until user closes all browser pages
        while True:
            await asyncio.sleep(1.0)
            # Check if any non-closed pages remain
            open_pages = [p for p in context.pages if not p.is_closed()]
            if not open_pages:
                break

        # Save portable storage state snapshot
        try:
            auth_state_file = os.path.join(user_data_dir, "auth_state.json")
            await context.storage_state(path=auth_state_file)
            logger.info("Session state saved cleanly to %s", auth_state_file)
        except Exception as exc:
            logger.warning("Could not export storage_state: %s", exc)

        await context.close()
        logger.info("Chrome closed. All sessions preserved.")


if __name__ == "__main__":
    asyncio.run(main())
