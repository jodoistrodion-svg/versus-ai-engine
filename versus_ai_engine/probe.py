from __future__ import annotations
import asyncio
import time
from typing import Dict, List
import httpx

from .circuit_breaker import circuit_breaker
from .providers_registry import ALL_PROVIDERS, ProviderMeta, Protocol, get_active_key


async def probe_single_provider(client: httpx.AsyncClient, p: ProviderMeta) -> dict:
    key = get_active_key(p)
    result = {
        "id": p.id,
        "slug": p.slug,
        "name": p.name,
        "domain": p.domain,
        "tier": p.tier.value,
        "free_tier": p.free_tier,
        "requires_key": p.requires_key,
        "has_active_key": bool(key),
        "status": "UNCONFIGURED",
        "latency_ms": 0,
        "error": None
    }

    if not key and p.requires_key:
        result["status"] = "NEEDS_KEY"
        return result

    start = time.perf_counter()
    try:
        # For zero-key custom endpoints like Pollinations
        if p.slug == "pollinations_ai":
            resp = await client.get("https://text.pollinations.ai/ping", timeout=8.0)
            result["latency_ms"] = int((time.perf_counter() - start) * 1000)
            if resp.status_code == 200:
                result["status"] = "ONLINE_FREE"
            else:
                result["status"] = f"HTTP_{resp.status_code}"
            return result

        # For Gemini native endpoints with configured key
        if p.protocol == Protocol.GEMINI_NATIVE and key:
            resp = await client.get(
                f"{p.base_url.rstrip('/')}/models",
                headers={"x-goog-api-key": key},
                timeout=8.0,
            )
            result["latency_ms"] = int((time.perf_counter() - start) * 1000)
            if resp.status_code == 200:
                result["status"] = "ONLINE_ACTIVE"
            elif resp.status_code in (401, 403):
                result["status"] = "AUTH_OR_GEO_BLOCK"
                result["error"] = f"HTTP {resp.status_code}"
            elif resp.status_code == 429:
                result["status"] = "RATE_LIMITED"
            else:
                result["status"] = f"ALIVE_HTTP_{resp.status_code}"
            return result

        # For OpenAI-compatible endpoints with configured key
        if p.protocol == Protocol.OPENAI_COMPAT and key:
            headers = {"Authorization": f"Bearer {key}"}
            # Probe models list or quick ping
            resp = await client.get(f"{p.base_url.rstrip('/')}/models", headers=headers, timeout=8.0)
            result["latency_ms"] = int((time.perf_counter() - start) * 1000)
            if resp.status_code == 200:
                result["status"] = "ONLINE_ACTIVE"
            elif resp.status_code in (401, 403):
                result["status"] = "AUTH_OR_GEO_BLOCK"
                result["error"] = f"HTTP {resp.status_code}"
            elif resp.status_code == 429:
                result["status"] = "RATE_LIMITED"
            else:
                # Some providers don't have /models, but base URL is alive
                result["status"] = f"ALIVE_HTTP_{resp.status_code}"
            return result

        # For unauthenticated or placeholder endpoints, do shallow HEAD/GET to domain
        resp = await client.get(f"https://{p.domain}", timeout=5.0)
        result["latency_ms"] = int((time.perf_counter() - start) * 1000)
        if resp.status_code < 500:
            result["status"] = "DOMAIN_UP_KEY_NEEDED" if p.requires_key else "READY_ZERO_KEY"
        else:
            result["status"] = f"DOMAIN_ERR_{resp.status_code}"

    except httpx.TimeoutException:
        result["status"] = "TIMEOUT"
        result["error"] = "Connection timed out"
    except Exception as e:
        result["status"] = "UNREACHABLE"
        result["error"] = str(e)[:100]

    return result


async def run_full_probe(concurrency: int = 25) -> List[dict]:
    """Runs concurrent probe across all registered providers."""
    semaphore = asyncio.Semaphore(concurrency)
    async with httpx.AsyncClient(verify=True, follow_redirects=True) as client:
        async def bounded_probe(p: ProviderMeta):
            async with semaphore:
                return await probe_single_provider(client, p)

        tasks = [bounded_probe(p) for p in ALL_PROVIDERS]
        results = await asyncio.gather(*tasks)
        return sorted(results, key=lambda x: x["id"])


if __name__ == "__main__":
    import json
    print(f"Starting probe of {len(ALL_PROVIDERS)} providers...")
    res = asyncio.run(run_full_probe())
    online = [r for r in res if "ONLINE" in r["status"] or "READY" in r["status"]]
    print(f"Total: {len(res)} | Online/Ready: {len(online)}")
    print(json.dumps(res[:10], indent=2))
