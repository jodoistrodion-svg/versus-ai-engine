from __future__ import annotations
import os
import sys
import time
import json
import logging
import asyncio
from pathlib import Path
from typing import Optional, Dict, Any, List

from playwright.async_api import async_playwright, BrowserContext, Page

from .catalog import get_onboarding_meta, PriorityGroup
from .engine import onboarding_engine
from .vault import vault

logger = logging.getLogger("versus.onboarding.browser")


class BrowserAutomationRunner:
    """
    Automated Web Navigation & Account Onboarding Engine.
    Uses Playwright persistent contexts to retain cookies, auth sessions, and state.
    """

    def __init__(self, sessions_dir: Optional[str] = None):
        if not sessions_dir:
            base_dir = Path(__file__).resolve().parent.parent.parent
            sessions_dir = str(base_dir / "data" / "browser_sessions")
        self.sessions_dir = Path(sessions_dir)
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        self.active_contexts: Dict[str, BrowserContext] = {}

    def _get_profile_dir(self, slug: str) -> str:
        pdir = self.sessions_dir / slug.lower()
        pdir.mkdir(parents=True, exist_ok=True)
        return str(pdir)

    async def run_provider_flow(
        self,
        slug: str,
        user_email: str = "versus_architect@versus.ai",
        headless: bool = False
    ) -> Dict[str, Any]:
        """
        Execute automated onboarding flow for a single provider.
        """
        clean_slug = slug.strip().lower()
        meta = get_onboarding_meta(clean_slug)
        if not meta:
            return {"status": "error", "message": f"Provider {slug} not found"}

        # Check if already has secret in vault
        if vault.has_secret(clean_slug):
            onboarding_engine.update_step(clean_slug, "COMPLETED", "VERIFIED_ACTIVE", test_result="PASS")
            return {"status": "already_completed", "slug": clean_slug}

        # Check if Priority D (Paid / Billing)
        if meta.priority == PriorityGroup.D:
            onboarding_engine.set_awaiting_human(
                clean_slug,
                "BILLING_CONFIRMATION",
                f"Провайдер {meta.name} требует платной подписки или привязки банковской карты. "
                "Автоматическое подключение приостановлено согласно протоколу безопасности. "
                "Если у вас уже есть готовый API-ключ, введите его вручную в панели."
            )
            return {"status": "awaiting_human", "action": "BILLING_CONFIRMATION"}

        onboarding_engine.update_step(clean_slug, "IN_PROGRESS", "OPENING_BROWSER_SESSION")
        user_data_dir = self._get_profile_dir(clean_slug)

        try:
            async with async_playwright() as pw:
                # Launch Chromium with persistent context
                context = await pw.chromium.launch_persistent_context(
                    user_data_dir=user_data_dir,
                    headless=headless,
                    viewport={"width": 1280, "height": 800},
                    args=["--disable-blink-features=AutomationControlled"]
                )

                page = context.pages[0] if context.pages else await context.new_page()

                # Step 1: Open Signup / Landing Page
                onboarding_engine.update_step(clean_slug, "IN_PROGRESS", "NAVIGATING_SIGNUP")
                target_url = meta.signup_url or meta.website
                logger.info("Navigating to %s for %s", target_url, clean_slug)
                
                try:
                    await page.goto(target_url, timeout=30000, wait_until="domcontentloaded")
                except Exception as nav_err:
                    logger.warning("Navigation timeout/warning on %s: %s", target_url, nav_err)

                await asyncio.sleep(2)

                # Step 2: Detect Bot / CAPTCHA / Cloudflare Check
                content = await page.content()
                is_cf_challenge = any(term in content.lower() for term in [
                    "turnstile", "cf-challenge", "checking your browser", "just a moment...", "recaptcha", "hcaptcha"
                ])
                if is_cf_challenge:
                    onboarding_engine.set_awaiting_human(
                        clean_slug,
                        "SOLVE_CAPTCHA",
                        f"Сайт {meta.name} запросил проверку 'Verify you are human' или CAPTCHA. "
                        "Пожалуйста, пройдите проверку в открытом окне браузера и нажмите 'Продолжить' в панели Versus."
                    )
                    await context.close()
                    return {"status": "awaiting_human", "action": "SOLVE_CAPTCHA"}

                # Step 3: Inspect page for API keys or pre-existing login
                if "api" in page.url.lower() or "keys" in page.url.lower() or "token" in page.url.lower():
                    # Check if API key is visible
                    extracted_key = await self._try_extract_api_key(page)
                    if extracted_key:
                        vault.store_secret(clean_slug, extracted_key, {"source": "playwright_auto_extract"})
                        onboarding_engine.update_step(clean_slug, "CREDENTIAL_OBTAINED", "KEY_EXTRACTED_FROM_UI")
                        await context.close()
                        # Run live verification
                        await onboarding_engine.verify_provider_api(clean_slug)
                        return {"status": "completed", "slug": clean_slug}

                # Step 4: Check if Email confirmation is pending
                if any(w in content.lower() for w in ["check your email", "verification link sent", "confirm your account", "подтвердите email"]):
                    onboarding_engine.set_awaiting_human(
                        clean_slug,
                        "CONFIRM_EMAIL",
                        f"На указанный адрес отправлена ссылка для подтверждения аккаунта {meta.name}. "
                        "Перейдите по ссылке из письма и нажмите 'Продолжить'."
                    )
                    await context.close()
                    return {"status": "awaiting_human", "action": "CONFIRM_EMAIL"}

                # Step 5: Guidance for Key Generation
                onboarding_engine.set_awaiting_human(
                    clean_slug,
                    "CREATE_API_KEY",
                    f"Автоматизация открыла официальный портал {meta.name}: {meta.api_keys_url}. "
                    "Войдите в аккаунт, нажмите 'Create API Key' (Создать ключ) и скопируйте его в форму Versus AI."
                )
                await context.close()
                return {"status": "awaiting_human", "action": "CREATE_API_KEY"}

        except Exception as exc:
            logger.exception("Error in browser flow for %s: %s", clean_slug, exc)
            onboarding_engine.update_step(clean_slug, "FAILED", "BROWSER_ERROR", error_message=str(exc))
            return {"status": "error", "error": str(exc)}

    async def _try_extract_api_key(self, page: Page) -> Optional[str]:
        """
        Attempts to read newly generated API key from inputs or copy-code boxes.
        """
        selectors = [
            'input[value^="sk-"]', 'input[value^="csk-"]', 'input[value^="gsk_"]',
            'code:has-text("sk-")', 'pre:has-text("sk-")', 'input[readonly]'
        ]
        for sel in selectors:
            try:
                el = await page.query_selector(sel)
                if el:
                    val = await el.get_attribute("value") or await el.inner_text()
                    val = val.strip()
                    if len(val) >= 20 and any(val.startswith(pfx) for pfx in ["sk-", "csk-", "gsk_", "hf_", "nvapi-"]):
                        return val
            except Exception:
                continue
        return None


# Global instance
browser_runner = BrowserAutomationRunner()
