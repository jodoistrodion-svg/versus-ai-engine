from __future__ import annotations
import logging
from typing import Dict, Any, Optional, List
from fastapi import APIRouter, HTTPException, BackgroundTasks, Request
from pydantic import BaseModel, Field

from .engine import onboarding_engine
from .vault import vault
from .catalog import ONBOARDING_CATALOG, get_onboarding_meta, PriorityGroup
from .browser_runner import browser_runner

logger = logging.getLogger("versus.onboarding.router")

onboarding_router = APIRouter(prefix="/api/onboarding", tags=["onboarding"])


class StartSingleRequest(BaseModel):
    slug: str
    headless: Optional[bool] = False


class StartBatchRequest(BaseModel):
    priority: Optional[str] = "A"  # "A", "B", "C", "ALL"
    headless: Optional[bool] = False


class ManualKeyRequest(BaseModel):
    slug: str
    api_key: str = Field(..., min_length=4)


class ContinueStepRequest(BaseModel):
    slug: str


@onboarding_router.get("/summary")
async def get_summary():
    """
    Returns high-level statistics across all 203 providers and onboarding pipeline.
    """
    return onboarding_engine.get_summary()


@onboarding_router.get("/providers")
async def list_providers(priority: Optional[str] = None, status: Optional[str] = None):
    """
    Returns full list of provider onboarding states with filtering.
    """
    return {"providers": onboarding_engine.get_all_states(priority=priority, status=status)}


@onboarding_router.get("/provider/{slug}")
async def get_provider(slug: str):
    """
    Returns state and catalog metadata for a specific provider.
    """
    state = onboarding_engine.get_state(slug)
    meta = get_onboarding_meta(slug)
    if not state or not meta:
        raise HTTPException(status_code=404, detail="Provider not found")
    return {
        "state": state,
        "metadata": {
            "id": meta.id,
            "name": meta.name,
            "website": meta.website,
            "signup_url": meta.signup_url,
            "api_keys_url": meta.api_keys_url,
            "docs_url": meta.docs_url,
            "auth_type": meta.auth_type,
            "priority": meta.priority.value,
            "free_tier": meta.free_tier,
            "free_credits_desc": meta.free_credits_desc,
            "required_actions": meta.required_actions,
            "default_model": meta.default_model,
            "supported_models": meta.supported_models
        }
    }


@onboarding_router.post("/start-single")
async def start_single(req: StartSingleRequest, background_tasks: BackgroundTasks):
    """
    Initiate automated browser onboarding flow for a single provider.
    """
    slug = req.slug.strip().lower()
    meta = get_onboarding_meta(slug)
    if not meta:
        raise HTTPException(status_code=404, detail=f"Provider '{slug}' not found")

    # Run browser flow in background
    background_tasks.add_task(browser_runner.run_provider_flow, slug, headless=req.headless)
    return {"status": "started", "slug": slug, "message": f"Automation launched for {meta.name}"}


@onboarding_router.post("/start-batch")
async def start_batch(req: StartBatchRequest, background_tasks: BackgroundTasks):
    """
    Sequential batch onboarding for all providers in selected priority tier.
    Priority A executes first (100% free / direct keys).
    Priority D is never executed without explicit billing confirmation.
    """
    prio = (req.priority or "A").upper()
    if prio == "D":
        raise HTTPException(
            status_code=400,
            detail="Массовый запуск группы D (платные подписки / биллинг) заблокирован. Подключайте платные сервисы индивидуально."
        )

    all_states = onboarding_engine.get_all_states()
    targets = []
    for s in all_states:
        if s["status"] in ("COMPLETED", "VERIFIED_ACTIVE"):
            continue
        if prio == "ALL" and s["priority"] in ("A", "B", "C"):
            targets.append(s["provider_slug"])
        elif s["priority"] == prio:
            targets.append(s["provider_slug"])

    async def batch_runner():
        for slug in targets:
            try:
                await browser_runner.run_provider_flow(slug, headless=req.headless)
            except Exception as e:
                logger.error("Error onboarding batch item %s: %s", slug, e)

    background_tasks.add_task(batch_runner)
    return {
        "status": "batch_started",
        "target_count": len(targets),
        "priority_group": prio,
        "targets": targets[:10]
    }


@onboarding_router.post("/manual-key")
async def submit_manual_key(req: ManualKeyRequest):
    """
    Safely store user-supplied API key directly into encrypted DPAPI Vault and verify.
    """
    slug = req.slug.strip().lower()
    res = onboarding_engine.record_manual_key(slug, req.api_key)
    # Trigger verification in background or inline
    ver_res = await onboarding_engine.verify_provider_api(slug)
    return {"vault_result": res, "verification": ver_res}


@onboarding_router.post("/verify/{slug}")
async def verify_endpoint(slug: str):
    """
    Execute live API probe against a provider.
    """
    res = await onboarding_engine.verify_provider_api(slug)
    return res


@onboarding_router.delete("/key/{slug}")
async def purge_key(slug: str):
    """
    Permanently delete secret from Vault.
    """
    clean_slug = slug.strip().lower()
    deleted = vault.delete_secret(clean_slug)
    onboarding_engine.update_step(clean_slug, "PENDING", "KEY_PURGED", test_result="REQUIRES_CREDENTIAL")
    return {"status": "deleted" if deleted else "not_found", "slug": clean_slug}


@onboarding_router.post("/step-continue")
async def step_continue(req: ContinueStepRequest, background_tasks: BackgroundTasks):
    """
    User indicates they have completed a manual human action (e.g. clicked confirmation link).
    Resumes automation.
    """
    slug = req.slug.strip().lower()
    onboarding_engine.update_step(slug, "IN_PROGRESS", "RESUMING_AFTER_HUMAN_ACTION")
    background_tasks.add_task(browser_runner.run_provider_flow, slug)
    return {"status": "resumed", "slug": slug}
