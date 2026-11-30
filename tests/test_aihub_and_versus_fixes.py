from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.bridge import LaptopBridge
from app.config import Settings
from app.db_sync import _safe_target_under
from app.rich_ui import _split_html_safe
from versus_ai_engine.bot import _is_authorized
from versus_ai_engine.circuit_breaker import CircuitBreakerManager, CircuitState
from versus_ai_engine.db import (
    DB_PATH as VERSUS_DB_PATH,
    create_project,
    delete_knowledge_source,
    get_connection,
    get_history,
    init_db,
    save_message,
    search_knowledge_chunks,
)
from versus_ai_engine.knowledge import ingest_document
from versus_ai_engine.onboarding.vault import SecretVault
from versus_ai_engine.providers_registry import PROVIDERS_MAP


def test_hub_settings_sync_allowlist_blocks_sensitive_fields():
    s = Settings(bridge_secret="keep_me", allowed_user_ids="111")
    updated = s.apply_cloud_sync_keys(
        {
            "bridge_secret": "hacked",
            "allowed_user_ids": "99999",
            "groq_api_key": "gsk_test_123",
        }
    )
    assert s.bridge_secret == "keep_me"
    assert s.allowed_user_ids == "111"
    assert s.groq_api_key == "gsk_test_123"
    assert updated == 1


def test_db_sync_path_traversal_guard(tmp_path):
    assert _safe_target_under(tmp_path, "sub/file.json") is not None
    assert _safe_target_under(tmp_path, "../../etc/passwd") is None
    assert _safe_target_under(tmp_path, "/abs/path") is None


@pytest.mark.asyncio
async def test_bridge_offline_initially_and_skips_timed_out_tasks():
    from app.models import AIRequest
    from app.providers.base import ProviderError

    bridge = LaptopBridge()
    assert bridge.is_worker_online() is False

    bridge.mark_worker_alive()
    assert bridge.is_worker_online() is True

    with pytest.raises(ProviderError, match="timed out"):
        await bridge.dispatch("pool_chat", AIRequest(prompt="hello", timeout_seconds=0.05))

    polled = await bridge.poll_next(wait_seconds=0.05)
    assert polled is None


def test_split_html_safe_preserves_content():
    chunks = _split_html_safe("<b>Hello</b> " * 400, limit=1000)
    assert len(chunks) > 1
    assert all(len(c) <= 1000 for c in chunks)


def test_versus_circuit_breaker_half_open_single_flight():
    cb = CircuitBreakerManager(failure_threshold=3, recovery_time=0.01)
    cb.record_failure("test_node", status_code=429, retry_after=0.01)
    assert cb.get_stats("test_node").state == CircuitState.OPEN

    import time
    time.sleep(0.03)
    assert cb.can_execute("test_node") is True
    assert cb.get_stats("test_node").state == CircuitState.HALF_OPEN
    # Second concurrent caller must be blocked while probe is in-flight
    assert cb.can_execute("test_node") is False
    # Failure in HALF_OPEN must immediately re-open
    cb.record_failure("test_node", status_code=500, retry_after=60.0)
    assert cb.get_stats("test_node").state == CircuitState.OPEN


def test_versus_db_history_isolation_and_fts_cleanup(tmp_path, monkeypatch):
    import versus_ai_engine.db as vdb
    monkeypatch.setattr(vdb, "DB_PATH", tmp_path / "versus_test.db")
    init_db()

    for i in range(5):
        save_message("telegram", "user_a", "user", f"msg_{i}")
    save_message("telegram", "user_b", "user", "secret_b")

    hist_a = get_history("user_a", limit=3)
    assert [m["content"] for m in hist_a] == ["msg_2", "msg_3", "msg_4"]
    assert all(m["user_id"] == "user_a" for m in hist_a)

    create_project("proj_test", "Test", user_id="user_a")
    res = ingest_document("proj_test", "doc.txt", b"unique_keyword_alpha beta gamma", source_id="src_1")
    assert res["status"] == "INDEXED"
    assert len(search_knowledge_chunks("proj_test", "unique_keyword_alpha")) >= 1

    delete_knowledge_source("src_1")
    assert search_knowledge_chunks("proj_test", "unique_keyword_alpha") == []
    with get_connection() as conn:
        fts_left = conn.execute("SELECT COUNT(*) FROM knowledge_fts WHERE project_id='proj_test'").fetchone()[0]
    assert fts_left == 0


def test_versus_vault_generates_unique_master_key(tmp_path, monkeypatch):
    monkeypatch.delenv("VERSUS_VAULT_KEY", raising=False)
    v1 = SecretVault(str(tmp_path / "v1" / "vault.db"))
    v2 = SecretVault(str(tmp_path / "v2" / "vault.db"))
    assert v1._fallback_key != v2._fallback_key
    assert v1.store_secret("groqcloud", "gsk_super_secret_key") is True
    assert v1.get_secret("groqcloud") == "gsk_super_secret_key"


def test_versus_swarm_slugs_exist_and_acl_fail_closed():
    assert "inception_ai" in PROVIDERS_MAP
    assert "openrouter" in PROVIDERS_MAP
    assert "groqcloud" in PROVIDERS_MAP
    assert "google_ai_studio" in PROVIDERS_MAP
    assert _is_authorized(None) is False
