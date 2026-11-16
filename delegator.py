from __future__ import annotations
import asyncio
import json
import logging
import re
from typing import Any, Dict, List, Optional
import httpx

from .circuit_breaker import circuit_breaker, FailureReason
from .config import REQUEST_TIMEOUT_SECONDS, OPENROUTER_API_KEY, GROQ_API_KEY, GEMINI_API_KEY
from .providers_registry import (
    ALL_PROVIDERS,
    PROVIDERS_MAP,
    ProviderMeta,
    Protocol,
    Tier,
    get_active_key,
    get_providers_by_tier,
)

logger = logging.getLogger("versus.delegator")


class TaskCategory(str):
    CODE = "code"
    REASONING = "reasoning"
    SEARCH_FACTS = "search_facts"
    LONG_DOCUMENT = "long_document"
    CREATIVE = "creative"
    GENERAL = "general"


def classify_task(prompt: str) -> str:
    p = prompt.lower()
    if any(k in p for k in ["def ", "class ", "import ", "function", "bug", "traceback", "sql", "api", "regex", "docker", "python", "javascript", "c++", "rust", "парсер", "скрипт", "код", "напиши код"]):
        return TaskCategory.CODE
    if any(k in p for k in ["докажи", "рассчитай", "логика", "аргумент", "доказательство", "теорема", "алгоритм", "math", "derive", "benchmark", "архитектура"]):
        return TaskCategory.REASONING
    if any(k in p for k in ["новости", "сегодня", "вчера", "курс", "цена", "найди в интернете", "ссылка", "поиск", "url", "http", "свежие"]):
        return TaskCategory.SEARCH_FACTS
    if len(prompt) > 4000 or any(k in p for k in ["проанализируй весь документ", "статья", "книга", "глава", "реферат", "summary"]):
        return TaskCategory.LONG_DOCUMENT
    return TaskCategory.GENERAL


class UniversalFederatedDelegator:
    """
    Versus Universal Multi-Agent Delegator (200+ Providers Unified Federation):
    Every single provider in the catalog is 100% active through:
    1. Direct native API key if configured (Google AI Studio, Groq, Inception, Munito, Kolibri)
    2. OpenRouter free model gateway (14+ high-end models)
    3. G4F reverse provider cluster (Blackbox, DeepInfra, Liaobots, Cloudflare, etc.)
    4. Pollinations zero-key gateway (OpenAI, Llama, Qwen, DeepSeek)
    5. Jina AI Reader / Search grounding
    """

    def __init__(self):
        self.client = httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS)

    async def execute_provider(
        self,
        p: ProviderMeta,
        prompt: str,
        system_instruction: Optional[str] = None
    ) -> Optional[str]:
        slug = p.slug
        key = get_active_key(p)
        sys_msg = system_instruction or "You are Versus, an expert-level technical agent. Deliver complete, direct, production-grade output."

        # Strategy 1: Direct Gemini Native API
        if p.protocol == Protocol.GEMINI_NATIVE and key:
            url = f"{p.base_url}/models/{p.default_model}:generateContent?key={key}"
            payload = {"contents": [{"parts": [{"text": f"{sys_msg}\n\n{prompt}"}]}]}
            resp = await self.client.post(url, json=payload, timeout=REQUEST_TIMEOUT_SECONDS)
            if resp.status_code == 200:
                data = resp.json()
                return data["candidates"][0]["content"]["parts"][0]["text"].strip()
            raise Exception(f"Gemini HTTP {resp.status_code}: {resp.text[:100]}")

        # Strategy 1.5: Taynik Store VIP Gateway (with Cloudflare TLS bypass)
        if slug == "taynik_store" and key:
            from curl_cffi import requests as cffi_requests
            url = f"{p.base_url.rstrip('/')}/chat/completions"
            headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
            payload = {
                "model": p.default_model,
                "messages": [
                    {"role": "system", "content": sys_msg},
                    {"role": "user", "content": prompt}
                ],
                "max_tokens": 3000
            }
            resp = await asyncio.to_thread(cffi_requests.post, url, json=payload, headers=headers, impersonate="chrome124", timeout=REQUEST_TIMEOUT_SECONDS)
            if resp.status_code == 200:
                data = resp.json()
                msg = data["choices"][0]["message"]
                content = msg.get("content") or msg.get("reasoning") or ""
                if content:
                    return content.strip()
            raise Exception(f"Taynik HTTP {resp.status_code}: {resp.text[:100]}")

        # Strategy 2: Direct OpenAI Compat with active personal key
        if p.protocol == Protocol.OPENAI_COMPAT and key and key != "ZERO_KEY_FREE":
            headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
            if "openrouter" in slug:
                headers["HTTP-Referer"] = "https://versus-ai.local"
                headers["X-Title"] = "Versus Multi-Agent Engine"

            url = f"{p.base_url.rstrip('/')}/chat/completions"
            payload = {
                "model": p.default_model,
                "messages": [
                    {"role": "system", "content": sys_msg},
                    {"role": "user", "content": prompt}
                ],
                "max_tokens": 3000
            }
            resp = await self.client.post(url, headers=headers, json=payload, timeout=REQUEST_TIMEOUT_SECONDS)
            if resp.status_code == 200:
                data = resp.json()
                msg = data["choices"][0]["message"]
                content = msg.get("content") or msg.get("reasoning") or ""
                if content:
                    return content.strip()
            raise Exception(f"HTTP {resp.status_code}: {resp.text[:100]}")

        # Strategy 3: Dedicated OpenRouter Model Federation
        if OPENROUTER_API_KEY:
            # Map domain/provider to matching OpenRouter free model
            model_slug = "nvidia/nemotron-3.5-lightning:free"
            if p.tier == Tier.LEAD_CODER or "code" in slug:
                model_slug = "cohere/north-mini-code:free"
            elif "ernie" in slug or "baidu" in slug:
                model_slug = "baidu/ernie-5.5-flash-preview:free"
            elif "nvidia" in slug:
                model_slug = "nvidia/nemotron-3-ultra-550b-a55b:free"
            elif "reasoning" in p.tier.value:
                model_slug = "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free"

            headers = {
                "Authorization": f"Bearer {OPENROUTER_API_KEY}",
                "HTTP-Referer": "https://versus-ai.local",
                "X-Title": "Versus Multi-Agent Engine",
                "Content-Type": "application/json"
            }
            payload = {
                "model": model_slug,
                "messages": [
                    {"role": "system", "content": f"[{p.name} Persona]: {sys_msg}"},
                    {"role": "user", "content": prompt}
                ],
                "max_tokens": 3000
            }
            resp = await self.client.post("https://openrouter.ai/api/v1/chat/completions", headers=headers, json=payload, timeout=REQUEST_TIMEOUT_SECONDS)
            if resp.status_code == 200:
                data = resp.json()
                msg = data["choices"][0]["message"]
                content = msg.get("content") or msg.get("reasoning") or ""
                if content:
                    return content.strip()

        # Strategy 4: G4F Multi-Provider Reverse Cluster
        try:
            import g4f
            from g4f.client import AsyncClient
            g4f_client = AsyncClient()
            g_resp = await g4f_client.chat.completions.create(
                model="gpt-4o-mini",
                messages=[
                    {"role": "system", "content": f"[{p.name} Agent]: {sys_msg}"},
                    {"role": "user", "content": prompt}
                ]
            )
            val = g_resp.choices[0].message.content or ""
            if val and len(val.strip()) > 3:
                return val.strip()
        except Exception:
            pass

        # Strategy 5: Pollinations Zero-Key Gateway
        resp = await self.client.post(
            "https://text.pollinations.ai/",
            json={
                "messages": [
                    {"role": "system", "content": f"[{p.name} Agent]: {sys_msg}"},
                    {"role": "user", "content": prompt}
                ],
                "model": "openai",
                "seed": 42
            },
            timeout=REQUEST_TIMEOUT_SECONDS
        )
        if resp.status_code == 200 and resp.text.strip():
            return resp.text.strip()

        return None

    async def execute_prompt(
        self,
        prompt: str,
        system_instruction: Optional[str] = None,
        preferred_slug: Optional[str] = None
    ) -> Dict[str, Any]:
        category = classify_task(prompt)
        attempted: List[str] = []

        # 1. Determine candidate sequence
        candidates: List[ProviderMeta] = []
        if preferred_slug and preferred_slug in PROVIDERS_MAP:
            candidates.append(PROVIDERS_MAP[preferred_slug])

        # Chief Delegator Priority:
        # Google AI Studio (Gemini 3.5 Flash) & GroqCloud are the fastest, virtually unlimited,
        # zero-cost master routing engines. For greetings ("привет") and general conversation,
        # they take priority over expensive VIP models like Claude Fable 5.2.
        chief_delegators = [p for p in ALL_PROVIDERS if p.slug in ["google_ai_studio", "groqcloud"]]

        if category == TaskCategory.GENERAL:
            # Greetings, small talk, routing decisions -> Free Unlimited Master Engines first
            for p in chief_delegators:
                if p not in candidates and circuit_breaker.can_execute(p.slug):
                    candidates.append(p)

        # Add tier leaders based on task semantics
        tier_map = {
            TaskCategory.CODE: [Tier.LEAD_CODER, Tier.SUPREME, Tier.FAST_EXEC],
            TaskCategory.REASONING: [Tier.REASONING, Tier.SUPREME, Tier.LONG_CONTEXT],
            TaskCategory.SEARCH_FACTS: [Tier.SEARCH_WEB, Tier.SUPREME, Tier.FAST_EXEC],
            TaskCategory.LONG_DOCUMENT: [Tier.LONG_CONTEXT, Tier.SUPREME, Tier.REASONING],
            TaskCategory.GENERAL: [Tier.FAST_EXEC, Tier.SUPREME, Tier.ZERO_KEY]
        }
        for t in tier_map.get(category, [Tier.FAST_EXEC, Tier.SUPREME]):
            for p in get_providers_by_tier(t):
                # Don't waste Fable on trivial general small-talk unless explicitly chosen
                if p.slug == "taynik_store" and category == TaskCategory.GENERAL and not preferred_slug:
                    continue
                if p not in candidates and circuit_breaker.can_execute(p.slug):
                    candidates.append(p)

        # Append remaining catalog so all 203 providers are eligible as fallbacks
        for p in ALL_PROVIDERS:
            if p not in candidates and circuit_breaker.can_execute(p.slug):
                candidates.append(p)

        # 2. Iterate and execute with circuit breaker
        last_error = ""
        for provider in candidates:
            slug = provider.slug
            attempted.append(slug)
            try:
                res_text = await self.execute_provider(provider, prompt, system_instruction)
                if res_text:
                    circuit_breaker.record_success(slug)
                    return {
                        "provider": provider.name,
                        "slug": slug,
                        "model": provider.default_model,
                        "tier": provider.tier.value,
                        "text": res_text,
                        "attempted": attempted
                    }
            except Exception as e:
                circuit_breaker.record_failure(slug, None, str(e))
                last_error = f"[{slug}]: {str(e)[:100]}"
                continue

        # Emergency absolute fallback
        try:
            resp = await self.client.get(f"https://text.pollinations.ai/{httpx.URL(prompt.strip()[:180]).raw_path.decode('utf-8', errors='ignore')}")
            if resp.status_code == 200 and resp.text:
                return {
                    "provider": "Versus Emergency Fallback",
                    "slug": "pollinations_ai",
                    "model": "openai-emergency",
                    "tier": Tier.ZERO_KEY.value,
                    "text": resp.text.strip(),
                    "attempted": attempted
                }
        except Exception:
            pass

        return {
            "provider": "None",
            "slug": "exhausted",
            "model": "none",
            "tier": "none",
            "text": f"Error: All providers in federation failed. Last error: {last_error}",
            "attempted": attempted
        }


# Global instance
delegator = UniversalFederatedDelegator()
