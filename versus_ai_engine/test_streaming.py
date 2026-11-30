from __future__ import annotations

import json

import httpx
import pytest

from versus_ai_engine import server
from versus_ai_engine.delegator import UniversalFederatedDelegator
from versus_ai_engine.providers_registry import Protocol, ProviderMeta, Tier


@pytest.mark.asyncio
async def test_openai_compatible_provider_forwards_sse_deltas(monkeypatch):
    deltas = ["First ", "token ", "третий"]
    request_seen = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal request_seen
        request_seen = True
        payload = json.loads(request.content.decode("utf-8"))
        assert payload["stream"] is True
        assert payload["model"] == "test-model"
        assert request.headers["Authorization"] == "Bearer test-provider-key"

        frames = []
        for delta in deltas:
            frames.append(
                "data: "
                + json.dumps({"choices": [{"delta": {"content": delta}}]}, ensure_ascii=False)
                + "\n\n"
            )
        frames.append("data: [DONE]\n\n")
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content="".join(frames).encode("utf-8"),
        )

    monkeypatch.setattr("versus_ai_engine.delegator.get_active_key", lambda _provider: "test-provider-key")
    provider = ProviderMeta(
        999,
        "test_openai_stream",
        "Test OpenAI Stream",
        "provider.invalid",
        "https://provider.invalid/v1",
        Protocol.OPENAI_COMPAT,
        Tier.SUPREME,
        "test-model",
    )
    delegator = UniversalFederatedDelegator()
    await delegator.close()
    delegator.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    received: list[str] = []

    async def on_delta(delta: str) -> None:
        received.append(delta)

    try:
        result = await delegator.execute_provider(provider, "stream this", on_delta=on_delta)
    finally:
        await delegator.close()

    assert request_seen
    assert received == deltas
    assert result == "".join(deltas).strip()


@pytest.mark.asyncio
async def test_chat_completion_endpoint_emits_openai_compatible_sse(monkeypatch):
    async def fake_execute_prompt(*, prompt, system_instruction, preferred_slug, client_env, on_delta):
        await on_delta("Поток ")
        await on_delta("работает")
        return {
            "provider": "Test Provider",
            "slug": "test_provider",
            "model": "test-model",
            "tier": "supreme",
            "text": "Поток работает",
            "attempted": ["test_provider"],
        }

    monkeypatch.setattr(server.delegator, "execute_prompt", fake_execute_prompt)
    request = server.ChatCompletionRequest(
        model="auto",
        messages=[server.ChatMessage(role="user", content="Проверь поток")],
        stream=True,
    )
    response = await server.chat_completions(request)
    assert response.media_type == "text/event-stream"

    chunks = [chunk async for chunk in response.body_iterator]
    body = "".join(chunk.decode("utf-8") if isinstance(chunk, bytes) else chunk for chunk in chunks)
    frames = [
        line[6:]
        for line in body.splitlines()
        if line.startswith("data: ")
    ]
    assert frames[-1] == "[DONE]"
    decoded = [json.loads(frame) for frame in frames[:-1]]
    deltas = [frame["choices"][0]["delta"]["content"] for frame in decoded if frame["choices"][0]["delta"]]
    assert deltas == ["Поток ", "работает"]
    final = decoded[-1]
    assert final["model"] == "test-model"
    assert final["_versus_meta"]["provider"] == "test_provider"
    assert final["usage"]["completion_tokens"] > 0
