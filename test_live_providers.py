import asyncio
import json
import time
import httpx
from versus_ai_engine.providers_registry import ALL_PROVIDERS, get_active_key

async def test_provider(p, client):
    key = get_active_key(p)
    # Only test if it's zero-key or has an active key
    if not key and p.requires_key:
        return {
            "id": p.id,
            "name": p.name,
            "slug": p.slug,
            "tier": p.tier.value,
            "status": "AWAITING_API_KEY",
            "latency_ms": 0,
            "model": p.default_model,
            "reply": "",
            "error": "No API key configured in .env"
        }

    start = time.perf_counter()
    status = "FAILED"
    err = ""
    reply = ""

    try:
        if p.slug == "pollinations_ai":
            r = await client.post("https://text.pollinations.ai/", json={
                "messages": [{"role": "user", "content": "Respond with the word: READY"}],
                "model": "openai",
                "seed": 42
            })
            if r.status_code == 200 and r.text.strip():
                status = "100% CONNECTED & RESPONDING"
                reply = r.text.strip().replace("\n", " ")[:80]
            else:
                err = f"HTTP {r.status_code}: {r.text[:80]}"

        elif p.slug == "github_models" and key:
            headers = {
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json"
            }
            payload = {
                "model": "gpt-4o",
                "messages": [{"role": "user", "content": "Respond with the word: READY"}],
                "max_tokens": 15
            }
            r = await client.post("https://models.inference.ai.azure.com/chat/completions", headers=headers, json=payload)
            if r.status_code == 200:
                d = r.json()
                status = "100% CONNECTED & RESPONDING"
                reply = d["choices"][0]["message"]["content"].strip().replace("\n", " ")[:80]
            else:
                err = f"HTTP {r.status_code}: {r.text[:80]}"

        elif p.protocol.value == "openai_compat":
            headers = {"Content-Type": "application/json"}
            if key and key != "ZERO_KEY_FREE":
                headers["Authorization"] = f"Bearer {key}"
            payload = {
                "model": p.default_model,
                "messages": [{"role": "user", "content": "Respond with the word: READY"}],
                "max_tokens": 15
            }
            url = f"{p.base_url.rstrip('/')}/chat/completions"
            r = await client.post(url, headers=headers, json=payload)
            if r.status_code == 200:
                d = r.json()
                status = "100% CONNECTED & RESPONDING"
                reply = d["choices"][0]["message"]["content"].strip().replace("\n", " ")[:80]
            else:
                err = f"HTTP {r.status_code}: {r.text[:80]}"

        elif p.protocol.value == "gemini_native" and key:
            url = f"{p.base_url}/models/{p.default_model}:generateContent?key={key}"
            r = await client.post(url, json={"contents": [{"parts": [{"text": "Respond with the word: READY"}]}]})
            if r.status_code == 200:
                d = r.json()
                status = "100% CONNECTED & RESPONDING"
                reply = d["candidates"][0]["content"]["parts"][0]["text"].strip().replace("\n", " ")[:80]
            else:
                err = f"HTTP {r.status_code}: {r.text[:80]}"

        else:
            # Custom zero key
            status = "SKIPPED_CUSTOM"
            err = "Custom protocol adapter needed"

    except httpx.TimeoutException:
        err = "Timeout (10s)"
    except Exception as e:
        err = str(e)[:100]

    latency = round((time.perf_counter() - start) * 1000)
    return {
        "id": p.id,
        "name": p.name,
        "slug": p.slug,
        "tier": p.tier.value,
        "status": status,
        "latency_ms": latency,
        "model": p.default_model,
        "reply": reply,
        "error": err
    }

async def main():
    async with httpx.AsyncClient(timeout=10.0, verify=False) as client:
        # Prioritize providers that have keys or are zero-key
        candidates = [p for p in ALL_PROVIDERS if get_active_key(p)]
        tasks = [test_provider(p, client) for p in candidates]
        results = await asyncio.gather(*tasks)
        print(json.dumps(results, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    asyncio.run(main())
