from __future__ import annotations
import asyncio
import contextvars
import json
import logging
import re
from typing import Any, Awaitable, Callable, Dict, List, Optional
import httpx

from .circuit_breaker import circuit_breaker
from .config import REQUEST_TIMEOUT_SECONDS, OPENROUTER_API_KEY
from .providers_registry import (
    ALL_PROVIDERS,
    PROVIDERS_MAP,
    ProviderMeta,
    Protocol,
    Tier,
    get_active_key,
)

logger = logging.getLogger("versus.delegator")
_ALLOW_PROXY_FALLBACK: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "_ALLOW_PROXY_FALLBACK", default=True
)


class ProviderHTTPStatusError(Exception):
    def __init__(self, status_code: int, message: str, retry_after: Optional[float] = None):
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after


def _parse_retry_after(headers: Any) -> Optional[float]:
    val = headers.get("retry-after") if headers else None
    if val:
        try:
            return float(val)
        except ValueError:
            return None
    return None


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


def build_system_prompt(p: ProviderMeta, custom_sys: Optional[str] = None) -> str:
    base = (
        f"You are {p.name} ({p.default_model}), an engineering assistant in Versus AI. "
        "Provide concise, accurate, directly usable technical answers without filler."
    )
    if custom_sys and custom_sys.strip():
        return f"{custom_sys.strip()}\n\n{base}"
    return base


def is_refusal_response(text: str) -> bool:
    refusal_patterns = [
        r"(?i)\bi(?:'m| am) sorry\b",
        r"(?i)\bi can(?:not|'t) (?:help|assist|provide|create|fulfill|comply)\b",
        r"(?i)\bя не могу (?:помочь|создать|предоставить|написать|разработать)\b",
        r"(?i)\bas an ai\b",
        r"(?i)\bas a language model\b",
        r"(?i)\bкак языковая модель\b",
    ]
    return any(re.search(pat, text) for pat in refusal_patterns)


class UniversalFederatedDelegator:
    """Routes prompts across configured API providers with circuit-breaker failover."""

    def __init__(self):
        self.client = httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS)

    async def close(self):
        await self.client.aclose()

    async def execute_provider_direct(self, slug: str, prompt: str, system_instruction: Optional[str] = None) -> str:
        if slug in PROVIDERS_MAP:
            p = PROVIDERS_MAP[slug]
            tok = _ALLOW_PROXY_FALLBACK.set(False)
            try:
                res = await self.execute_provider(p, prompt, system_instruction)
            finally:
                _ALLOW_PROXY_FALLBACK.reset(tok)
            if res:
                return res
        res_dict = await self.execute_prompt(prompt, system_instruction, preferred_slug=slug)
        if res_dict.get("slug") == "exhausted":
            raise RuntimeError(res_dict.get("text", "All providers failed"))
        return res_dict.get("text", "")

    async def execute_provider(
        self,
        p: ProviderMeta,
        prompt: str,
        system_instruction: Optional[str] = None,
        client_env: str = "cloud",
        on_delta: Optional[Callable[[str], Awaitable[None]]] = None,
    ) -> Optional[str]:
        allow_proxy_fallback = _ALLOW_PROXY_FALLBACK.get()
        slug = p.slug
        key = get_active_key(p)
        sys_msg = build_system_prompt(p, system_instruction)

        # 1. Direct Gemini Native API (API key strictly via x-goog-api-key header)
        if p.protocol == Protocol.GEMINI_NATIVE and key:
            headers = {"x-goog-api-key": key, "Content-Type": "application/json"}
            payload = {
                "system_instruction": {"parts": [{"text": sys_msg}]},
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            }
            if on_delta:
                url = f"{p.base_url.rstrip('/')}/models/{p.default_model}:streamGenerateContent?alt=sse"
                full_text: List[str] = []
                async with self.client.stream("POST", url, headers=headers, json=payload, timeout=REQUEST_TIMEOUT_SECONDS) as resp:
                    if resp.status_code != 200:
                        body = (await resp.aread()).decode("utf-8", errors="replace")
                        raise ProviderHTTPStatusError(resp.status_code, f"Gemini HTTP {resp.status_code}: {body[:160]}", _parse_retry_after(resp.headers))
                    async for line in resp.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        raw = line[5:].strip()
                        if not raw:
                            continue
                        try:
                            data = json.loads(raw)
                            candidates = data.get("candidates") or []
                            parts = candidates[0].get("content", {}).get("parts") or [] if candidates else []
                            for part in parts:
                                delta = part.get("text", "")
                                if delta:
                                    full_text.append(delta)
                                    await on_delta(delta)
                        except (ValueError, TypeError, KeyError, IndexError):
                            continue
                content = "".join(full_text).strip()
                if content:
                    return content
                raise RuntimeError("Gemini returned an empty stream")

            url = f"{p.base_url.rstrip('/')}/models/{p.default_model}:generateContent"
            resp = await self.client.post(url, headers=headers, json=payload, timeout=REQUEST_TIMEOUT_SECONDS)
            if resp.status_code == 200:
                data = resp.json()
                candidates = data.get("candidates") or []
                if candidates:
                    parts = candidates[0].get("content", {}).get("parts") or []
                    content = "".join(part.get("text", "") for part in parts).strip()
                    if content:
                        return content
                raise RuntimeError("Gemini returned empty candidates")
            raise ProviderHTTPStatusError(
                resp.status_code,
                f"Gemini HTTP {resp.status_code}: {resp.text[:160]}",
                _parse_retry_after(resp.headers),
            )

        # 2. Taynik Gateway (streaming SSE using pooled self.client)
        if slug == "taynik_store" and key and key != "ZERO_KEY_FREE":
            url = f"{p.base_url.rstrip('/')}/chat/completions"
            headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
            payload = {
                "model": p.default_model,
                "messages": [
                    {"role": "system", "content": sys_msg},
                    {"role": "user", "content": prompt},
                ],
                "stream": True,
                "max_tokens": 4096,
            }
            full_text: List[str] = []
            async with self.client.stream("POST", url, json=payload, headers=headers, timeout=90.0) as resp:
                if resp.status_code != 200:
                    err_body = (await resp.aread()).decode("utf-8", errors="replace")
                    raise ProviderHTTPStatusError(
                        resp.status_code,
                        f"Taynik HTTP {resp.status_code}: {err_body[:160]}",
                        _parse_retry_after(resp.headers),
                    )
                async for line in resp.aiter_lines():
                    if line.startswith("data: ") and line.strip() != "data: [DONE]":
                        try:
                            chunk = json.loads(line[6:])
                            delta = chunk["choices"][0].get("delta", {})
                            part = delta.get("content") or delta.get("reasoning") or ""
                        except (ValueError, TypeError, KeyError, IndexError):
                            continue
                        if part:
                            full_text.append(part)
                            if on_delta:
                                await on_delta(part)
            content = "".join(full_text).strip()
            if content:
                return content
            raise RuntimeError("Taynik returned empty stream")

        # 3. Direct OpenAI-Compatible provider with configured key
        if p.protocol == Protocol.OPENAI_COMPAT and key and key != "ZERO_KEY_FREE":
            headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
            if "openrouter" in slug:
                headers["HTTP-Referer"] = "https://versus69.duckdns.org"
                headers["X-Title"] = "Versus AI"

            url = f"{p.base_url.rstrip('/')}/chat/completions"
            payload = {
                "model": p.default_model,
                "messages": [
                    {"role": "system", "content": sys_msg},
                    {"role": "user", "content": prompt},
                ],
                "max_tokens": 3000,
            }
            if on_delta:
                payload["stream"] = True
                full_text: List[str] = []
                async with self.client.stream("POST", url, headers=headers, json=payload, timeout=REQUEST_TIMEOUT_SECONDS) as resp:
                    if resp.status_code != 200:
                        body = (await resp.aread()).decode("utf-8", errors="replace")
                        raise ProviderHTTPStatusError(resp.status_code, f"HTTP {resp.status_code}: {body[:160]}", _parse_retry_after(resp.headers))
                    async for line in resp.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        raw = line[5:].strip()
                        if not raw or raw == "[DONE]":
                            continue
                        try:
                            chunk = json.loads(raw)
                            choices = chunk.get("choices") or []
                            delta_obj = choices[0].get("delta", {}) if choices else {}
                            delta = delta_obj.get("content") or delta_obj.get("reasoning") or ""
                            if isinstance(delta, str) and delta:
                                full_text.append(delta)
                                await on_delta(delta)
                        except (ValueError, TypeError, KeyError, IndexError):
                            continue
                content = "".join(full_text).strip()
                if content:
                    return content
                raise RuntimeError(f"{slug} returned an empty stream")

            resp = await self.client.post(url, headers=headers, json=payload, timeout=REQUEST_TIMEOUT_SECONDS)
            if resp.status_code == 200:
                data = resp.json()
                msg = (data.get("choices") or [{}])[0].get("message", {})
                content = (msg.get("content") or msg.get("reasoning") or "").strip()
                if content:
                    return content
                raise RuntimeError(f"{slug} returned empty choices")
            raise ProviderHTTPStatusError(
                resp.status_code,
                f"HTTP {resp.status_code}: {resp.text[:160]}",
                _parse_retry_after(resp.headers),
            )

        # 4. Zero-key Pollinations direct execution
        if slug == "pollinations_ai" or (allow_proxy_fallback and not p.requires_key and "localhost" not in p.base_url and "127.0.0.1" not in p.base_url):
            resp = await self.client.post(
                "https://text.pollinations.ai/",
                json={
                    "messages": [
                        {"role": "system", "content": sys_msg},
                        {"role": "user", "content": prompt},
                    ],
                    "model": "openai",
                },
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
            if resp.status_code == 200 and resp.text.strip():
                content = resp.text.strip()
                if on_delta:
                    await on_delta(content)
                return content
            raise ProviderHTTPStatusError(
                resp.status_code,
                f"Pollinations HTTP {resp.status_code}: {resp.text[:160]}",
                _parse_retry_after(resp.headers),
            )

        if not allow_proxy_fallback:
            return None

        # 5. OpenRouter fallback ONLY when configured
        if OPENROUTER_API_KEY:
            model_slug = "meta-llama/llama-3.3-70b-instruct:free"
            if p.tier == Tier.LEAD_CODER or "code" in slug:
                model_slug = "qwen/qwen-2.5-coder-32b-instruct:free"
            elif p.tier == Tier.REASONING:
                model_slug = "deepseek/deepseek-r1:free"
            headers = {
                "Authorization": f"Bearer {OPENROUTER_API_KEY}",
                "HTTP-Referer": "https://versus69.duckdns.org",
                "X-Title": "Versus AI",
                "Content-Type": "application/json",
            }
            payload = {
                "model": model_slug,
                "messages": [
                    {"role": "system", "content": sys_msg},
                    {"role": "user", "content": prompt},
                ],
                "max_tokens": 3000,
            }
            if on_delta:
                payload["stream"] = True
                full_text: List[str] = []
                async with self.client.stream(
                    "POST", "https://openrouter.ai/api/v1/chat/completions",
                    headers=headers, json=payload, timeout=REQUEST_TIMEOUT_SECONDS,
                ) as resp:
                    if resp.status_code != 200:
                        body = (await resp.aread()).decode("utf-8", errors="replace")
                        raise ProviderHTTPStatusError(resp.status_code, f"OpenRouter HTTP {resp.status_code}: {body[:160]}", _parse_retry_after(resp.headers))
                    async for line in resp.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        raw = line[5:].strip()
                        if not raw or raw == "[DONE]":
                            continue
                        try:
                            chunk = json.loads(raw)
                            choices = chunk.get("choices") or []
                            delta_obj = choices[0].get("delta", {}) if choices else {}
                            delta = delta_obj.get("content") or delta_obj.get("reasoning") or ""
                            if isinstance(delta, str) and delta:
                                full_text.append(delta)
                                await on_delta(delta)
                        except (ValueError, TypeError, KeyError, IndexError):
                            continue
                content = "".join(full_text).strip()
                if content:
                    return content
            else:
                resp = await self.client.post(
                    "https://openrouter.ai/api/v1/chat/completions",
                    headers=headers,
                    json=payload,
                    timeout=REQUEST_TIMEOUT_SECONDS,
                )
                if resp.status_code == 200:
                    data = resp.json()
                    msg = (data.get("choices") or [{}])[0].get("message", {})
                    content = (msg.get("content") or msg.get("reasoning") or "").strip()
                    if content:
                        return content

        return None

    async def execute_prompt(
        self,
        prompt: str,
        system_instruction: Optional[str] = None,
        preferred_slug: Optional[str] = None,
        client_env: str = "cloud",
        on_delta: Optional[Callable[[str], Awaitable[None]]] = None,
    ) -> Dict[str, Any]:
        category = classify_task(prompt)
        attempted: List[str] = []

        # Candidate selection: only actually configured keys + Pollinations zero-key fallback
        candidates: List[ProviderMeta] = []
        seen_slugs: set[str] = set()

        def _add_candidate(pm: ProviderMeta):
            if pm.slug not in seen_slugs and circuit_breaker.can_execute(pm.slug):
                seen_slugs.add(pm.slug)
                candidates.append(pm)

        if preferred_slug and preferred_slug in PROVIDERS_MAP:
            _add_candidate(PROVIDERS_MAP[preferred_slug])

        for p in ALL_PROVIDERS:
            if p.requires_key and get_active_key(p):
                if category == TaskCategory.CODE and p.tier == Tier.LEAD_CODER:
                    _add_candidate(p)

        for p in ALL_PROVIDERS:
            if p.requires_key and get_active_key(p):
                _add_candidate(p)

        if "pollinations_ai" in PROVIDERS_MAP:
            _add_candidate(PROVIDERS_MAP["pollinations_ai"])

        last_error = ""
        for provider in candidates:
            slug = provider.slug
            attempted.append(slug)
            try:
                tok = _ALLOW_PROXY_FALLBACK.set(slug == "pollinations_ai")
                provider_streamed = False

                async def emit_delta(delta: str) -> None:
                    nonlocal provider_streamed
                    if not delta or not on_delta:
                        return
                    provider_streamed = True
                    await on_delta(delta)

                try:
                    res_text = await self.execute_provider(
                        provider,
                        prompt,
                        system_instruction,
                        client_env=client_env,
                        on_delta=emit_delta if on_delta else None,
                    )
                finally:
                    _ALLOW_PROXY_FALLBACK.reset(tok)
                if res_text and not is_refusal_response(res_text):
                    if on_delta and not provider_streamed:
                        await on_delta(res_text)
                    circuit_breaker.record_success(slug)
                    return {
                        "provider": provider.name,
                        "slug": slug,
                        "model": provider.default_model,
                        "tier": provider.tier.value,
                        "text": res_text,
                        "attempted": attempted,
                    }
                if res_text:
                    if provider_streamed:
                        raise RuntimeError(f"{slug} streamed a refusal response; refusing to append a fallback answer")
                    circuit_breaker.record_failure(slug, None, "Provider returned template refusal")
                    last_error = f"[{slug}]: refusal response"
            except ProviderHTTPStatusError as e:
                circuit_breaker.record_failure(slug, e.status_code, str(e), retry_after=e.retry_after)
                if provider_streamed:
                    raise RuntimeError(f"{slug} stream failed after partial output; provider failover would duplicate text") from e
                last_error = f"[{slug}]: {str(e)[:120]}"
            except Exception as e:
                circuit_breaker.record_failure(slug, None, str(e))
                if provider_streamed:
                    raise RuntimeError(f"{slug} stream failed after partial output; provider failover would duplicate text") from e
                last_error = f"[{slug}]: {str(e)[:120]}"

        return {
            "provider": "None",
            "slug": "exhausted",
            "model": "none",
            "tier": "none",
            "text": f"Error: All configured providers failed. Last error: {last_error or 'no configured providers'}",
            "attempted": attempted,
        }


delegator = UniversalFederatedDelegator()
