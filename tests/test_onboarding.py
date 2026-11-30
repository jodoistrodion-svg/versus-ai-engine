import pytest
import os
import uuid
from fastapi.testclient import TestClient

from versus_ai_engine.config import BRIDGE_SECRET
from versus_ai_engine.server import app
from versus_ai_engine.onboarding.vault import SecretVault
from versus_ai_engine.onboarding.engine import OnboardingEngine
from versus_ai_engine.onboarding.catalog import get_onboarding_meta, PriorityGroup

client = TestClient(app, headers={"x-versus-secret": BRIDGE_SECRET} if BRIDGE_SECRET else {})


def test_secret_vault_encryption_and_masking(tmp_path):
    vault_db = str(tmp_path / "test_vault.db")
    v = SecretVault(db_path=vault_db)

    test_slug = "cerebras_test"
    test_key = "csk-9876543210abcdef012345"
    
    assert v.store_secret(test_slug, test_key, {"tier": "fast_exec"})
    assert v.has_secret(test_slug)
    
    decrypted = v.get_secret(test_slug)
    assert decrypted == test_key
    
    preview = v.get_preview(test_slug)
    assert preview is not None
    assert preview["masked_preview"] == "csk-9...2345"
    assert preview["fingerprint"] is not None
    assert test_key not in preview["masked_preview"]

    assert v.delete_secret(test_slug)
    assert not v.has_secret(test_slug)
    assert v.get_secret(test_slug) is None


def test_onboarding_engine_state_and_recovery(tmp_path):
    engine_db = str(tmp_path / "test_onboarding.db")
    eng = OnboardingEngine(db_path=engine_db)

    # Check total seeded providers
    summary = eng.get_summary()
    assert summary["total_providers"] == 203
    assert "A" in summary["priorities"]
    assert "B" in summary["priorities"]
    assert "D" in summary["priorities"]

    # Verify state persistence & updates
    test_slug = "sambanova"
    eng.set_awaiting_human(test_slug, "CONFIRM_EMAIL", "Check inbox for confirmation link")
    state = eng.get_state(test_slug)
    assert state["status"] == "AWAITING_HUMAN"
    assert state["manual_action_type"] == "CONFIRM_EMAIL"
    assert "Check inbox" in state["manual_instructions"]

    # Simulate crash and resume: reopen same database
    resumed_eng = OnboardingEngine(db_path=engine_db)
    resumed_state = resumed_eng.get_state(test_slug)
    assert resumed_state["status"] == "AWAITING_HUMAN"
    assert resumed_state["manual_action_type"] == "CONFIRM_EMAIL"


def test_onboarding_manual_key_and_vault_integration(tmp_path):
    engine_db = str(tmp_path / "test_eng2.db")
    eng = OnboardingEngine(db_path=engine_db)

    test_slug = "mistral_ai"
    dummy_key = "mistral_sec_1234567890abcdef"
    res = eng.record_manual_key(test_slug, dummy_key)
    assert res["status"] == "ok"
    assert res["slug"] == test_slug

    state = eng.get_state(test_slug)
    assert state["status"] == "CREDENTIAL_OBTAINED"
    assert state["has_vault_key"] is True


def test_onboarding_api_summary_and_providers():
    resp = client.get("/api/onboarding/summary")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total_providers"] == 203
    assert "completed" in data
    assert "priorities" in data

    resp2 = client.get("/api/onboarding/providers?priority=A")
    assert resp2.status_code == 200
    provs = resp2.json()["providers"]
    assert len(provs) > 0
    assert all(p["priority"] == "A" for p in provs)


def test_onboarding_api_provider_detail():
    resp = client.get("/api/onboarding/provider/google_ai_studio")
    assert resp.status_code == 200
    data = resp.json()
    assert "state" in data
    assert "metadata" in data
    assert data["metadata"]["name"] == "Google AI Studio"
    assert "aistudio.google.com" in data["metadata"]["signup_url"]


def test_onboarding_api_blocks_mass_priority_d():
    # Priority D is paid billing only, batch start must be rejected
    resp = client.post("/api/onboarding/start-batch", json={"priority": "D"})
    assert resp.status_code == 400
    assert "заблокирован" in resp.json()["detail"]


def test_onboarding_api_manual_key_submission():
    slug = "siliconflow"
    test_key = "sk-test-siliconflow-key-999"
    resp = client.post("/api/onboarding/manual-key", json={"slug": slug, "api_key": test_key})
    assert resp.status_code == 200
    data = resp.json()
    assert data["vault_result"]["status"] == "ok"

    # Delete key
    del_resp = client.delete(f"/api/onboarding/key/{slug}")
    assert del_resp.status_code == 200
    assert del_resp.json()["status"] == "deleted"
