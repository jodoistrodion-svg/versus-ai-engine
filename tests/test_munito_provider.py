import pytest
from app.models import AIRequest, TaskType
from app.providers.munito import MunitoAIProvider

@pytest.mark.asyncio
async def test_munito_provider_key_pool_and_availability():
    keys = ["key1", "key2", "key3"]
    p = MunitoAIProvider(api_keys=keys)
    assert p.is_available() is True
    assert p.info.id == "munito_ai"
    assert len(p.api_keys) == 3

    # Test key rotation in pool
    k1 = p._get_active_keys()[p._key_index % len(p.api_keys)]
    p._key_index += 1
    k2 = p._get_active_keys()[p._key_index % len(p.api_keys)]
    assert k1 == "key1"
    assert k2 == "key2"

@pytest.mark.asyncio
async def test_munito_empty_keys_unavailable():
    p = MunitoAIProvider(api_keys=[])
    assert p.is_available() is False
