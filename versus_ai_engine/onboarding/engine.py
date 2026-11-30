from __future__ import annotations
import os
import sqlite3
import json
import logging
import time
import asyncio
from pathlib import Path
from typing import Dict, Any, List, Optional

from .vault import vault, _AutoClosingConnection
from .catalog import ONBOARDING_CATALOG, PriorityGroup, get_onboarding_meta
from ..providers_registry import ALL_PROVIDERS, PROVIDERS_MAP, get_active_key

logger = logging.getLogger("versus.onboarding.engine")


class OnboardingEngine:
    """
    Autonomous Provider Onboarding State Machine & Lifecycle Controller.
    Guarantees:
    - Zero repeat work on interrupted sessions.
    - Persistent SQLite state on disk (`data/onboarding_state.db`).
    - Priority-based batch progression (Priority A -> B -> C -> D).
    - Clear human intervention gates (CAPTCHA, 2FA, Email verification, Billing).
    - Safe DPAPI secret handoff and live verification.
    """

    def __init__(self, db_path: Optional[str] = None):
        if not db_path:
            base_dir = Path(__file__).resolve().parent.parent.parent
            data_dir = base_dir / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            db_path = str(data_dir / "onboarding_state.db")
        self.db_path = db_path
        self._init_db()
        self._seed_initial_states()

    def _get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=20.0, check_same_thread=False, factory=_AutoClosingConnection)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        return conn

    def _init_db(self):
        with self._get_connection() as conn:
            conn.execute("""
            CREATE TABLE IF NOT EXISTS provider_onboarding_state (
                provider_slug TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                priority TEXT NOT NULL,
                status TEXT NOT NULL,
                current_step TEXT NOT NULL,
                manual_action_type TEXT DEFAULT '',
                manual_instructions TEXT DEFAULT '',
                error_message TEXT DEFAULT '',
                latency_ms INTEGER DEFAULT 0,
                test_result TEXT DEFAULT '',
                models_tested_json TEXT DEFAULT '[]',
                history_json TEXT DEFAULT '[]',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """)
            conn.commit()

    def _seed_initial_states(self):
        """
        Populate catalog if table is empty or update with existing active keys.
        """
        with self._get_connection() as conn:
            for p in ALL_PROVIDERS:
                slug = p.slug
                meta = get_onboarding_meta(slug)
                prio = meta.priority.value if meta else "B"
                has_key_in_env = bool(get_active_key(p))
                has_key_in_vault = vault.has_secret(slug)
                is_zero_key = not p.requires_key

                # Determine initial status
                if has_key_in_env or has_key_in_vault or is_zero_key:
                    initial_status = "COMPLETED"
                    initial_step = "VERIFIED_ACTIVE"
                    test_res = "PASS"
                elif prio == "D":
                    initial_status = "AWAITING_HUMAN"
                    initial_step = "BILLING_APPROVAL_GATE"
                    test_res = "REQUIRES_CREDENTIAL"
                else:
                    initial_status = "PENDING"
                    initial_step = "READY_TO_ONBOARD"
                    test_res = "PENDING"

                conn.execute("""
                INSERT INTO provider_onboarding_state 
                (provider_slug, name, priority, status, current_step, test_result, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(provider_slug) DO UPDATE SET
                    name = excluded.name,
                    priority = excluded.priority
                """, (slug, p.name, prio, initial_status, initial_step, test_res))
            conn.commit()

    def get_state(self, slug: str) -> Optional[Dict[str, Any]]:
        with self._get_connection() as conn:
            row = conn.execute("SELECT * FROM provider_onboarding_state WHERE provider_slug = ?", (slug.lower(),)).fetchone()
            if not row:
                return None
            res = dict(row)
            res["has_vault_key"] = vault.has_secret(slug)
            res["masked_key"] = (vault.get_preview(slug) or {}).get("masked_preview", "")
            return res

    def get_all_states(self, priority: Optional[str] = None, status: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            query = "SELECT * FROM provider_onboarding_state WHERE 1=1"
            params = []
            if priority:
                query += " AND priority = ?"
                params.append(priority.upper())
            if status:
                query += " AND status = ?"
                params.append(status.upper())
            query += " ORDER BY CASE priority WHEN 'A' THEN 1 WHEN 'B' THEN 2 WHEN 'C' THEN 3 ELSE 4 END, provider_slug ASC"

            rows = conn.execute(query, params).fetchall()
            results = []
            for r in rows:
                d = dict(r)
                d["has_vault_key"] = vault.has_secret(d["provider_slug"])
                d["masked_key"] = (vault.get_preview(d["provider_slug"]) or {}).get("masked_preview", "")
                results.append(d)
            return results

    def get_summary(self) -> Dict[str, Any]:
        with self._get_connection() as conn:
            cur = conn.cursor()
            cur.execute("SELECT status, count(*) FROM provider_onboarding_state GROUP BY status")
            by_status = dict(cur.fetchall())
            cur.execute("SELECT priority, count(*) FROM provider_onboarding_state GROUP BY priority")
            by_priority = dict(cur.fetchall())
            total = conn.execute("SELECT count(*) FROM provider_onboarding_state").fetchone()[0]

            return {
                "total_providers": total,
                "completed": by_status.get("COMPLETED", 0),
                "pending": by_status.get("PENDING", 0),
                "in_progress": by_status.get("IN_PROGRESS", 0),
                "awaiting_human": by_status.get("AWAITING_HUMAN", 0),
                "failed": by_status.get("FAILED", 0),
                "skipped": by_status.get("SKIPPED", 0),
                "priorities": by_priority,
                "vault_stored_keys": len(vault.list_all_previews())
            }

    def update_step(
        self,
        slug: str,
        status: str,
        current_step: str,
        manual_action_type: str = "",
        manual_instructions: str = "",
        error_message: str = "",
        latency_ms: int = 0,
        test_result: str = ""
    ):
        with self._get_connection() as conn:
            conn.execute("""
            UPDATE provider_onboarding_state SET
                status = ?,
                current_step = ?,
                manual_action_type = ?,
                manual_instructions = ?,
                error_message = ?,
                latency_ms = CASE WHEN ? > 0 THEN ? ELSE latency_ms END,
                test_result = CASE WHEN ? != '' THEN ? ELSE test_result END,
                updated_at = CURRENT_TIMESTAMP
            WHERE provider_slug = ?
            """, (
                status, current_step, manual_action_type, manual_instructions,
                error_message, latency_ms, latency_ms, test_result, test_result, slug.lower()
            ))
            conn.commit()

    def set_awaiting_human(self, slug: str, action_type: str, instructions: str):
        self.update_step(
            slug=slug,
            status="AWAITING_HUMAN",
            current_step="HUMAN_INTERVENTION_REQUIRED",
            manual_action_type=action_type,
            manual_instructions=instructions
        )
        logger.info("Provider '%s' requires human action [%s]: %s", slug, action_type, instructions)

    def record_manual_key(self, slug: str, raw_key: str) -> Dict[str, Any]:
        """
        User enters or uploads key manually for a provider.
        Encrypts key into Vault and verifies immediately.
        """
        clean_slug = slug.strip().lower()
        meta = get_onboarding_meta(clean_slug)
        if not meta:
            raise ValueError(f"Unknown provider slug: {slug}")

        # Store in vault
        vault.store_secret(clean_slug, raw_key, {"source": "manual_entry", "priority": meta.priority.value})

        # Update state
        self.update_step(
            slug=clean_slug,
            status="CREDENTIAL_OBTAINED",
            current_step="API_KEY_SECURED_IN_VAULT",
            test_result="VERIFYING"
        )

        return {"status": "ok", "slug": clean_slug, "masked": vault.mask_secret(raw_key)}

    async def verify_provider_api(self, slug: str) -> Dict[str, Any]:
        """
        Execute safe live verification probe using stored vault secret or env key.
        """
        from ..delegator import delegator
        clean_slug = slug.strip().lower()
        p = PROVIDERS_MAP.get(clean_slug)
        if not p:
            return {"status": "ERROR", "error": f"Provider {slug} not found in engine"}

        key = vault.get_secret(clean_slug) or get_active_key(p)
        if not key and p.requires_key:
            self.update_step(clean_slug, "FAILED", "MISSING_KEY", error_message="No credential available")
            return {"status": "FAIL", "error": "No credential available"}

        self.update_step(clean_slug, "IN_PROGRESS", "RUNNING_PROBE")
        start_ts = time.perf_counter()
        try:
            # Send safe ping
            reply = await delegator.execute_provider_direct(clean_slug, "Ping: reply with 'VERSUS_OK' in one word.", "System health check")
            latency = int((time.perf_counter() - start_ts) * 1000)
            if reply and "error" not in reply.lower():
                self.update_step(clean_slug, "COMPLETED", "VERIFIED_ACTIVE", latency_ms=latency, test_result="PASS")
                return {"status": "PASS", "latency_ms": latency, "response": reply[:100]}
            else:
                self.update_step(clean_slug, "FAILED", "PROBE_REJECTED", error_message=reply[:200], test_result="FAIL")
                return {"status": "FAIL", "error": reply[:200]}
        except Exception as exc:
            latency = int((time.perf_counter() - start_ts) * 1000)
            self.update_step(clean_slug, "FAILED", "PROBE_EXCEPTION", error_message=str(exc)[:200], latency_ms=latency, test_result="FAIL")
            return {"status": "FAIL", "error": str(exc)}


# Global instance
onboarding_engine = OnboardingEngine()
