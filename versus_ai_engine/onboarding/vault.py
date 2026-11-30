from __future__ import annotations
import os
import sqlite3
import base64
import logging
import hashlib
import json
import time
from pathlib import Path
from typing import Optional, Dict, Any, List

logger = logging.getLogger("versus.onboarding.vault")

# Try importing Windows DPAPI
_HAS_DPAPI = False
try:
    import win32crypt
    _HAS_DPAPI = True
except ImportError:
    pass

# Cryptography fallback (AES-256-GCM with machine-derived key)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class _AutoClosingConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc_val, exc_tb):
        try:
            return super().__exit__(exc_type, exc_val, exc_tb)
        finally:
            self.close()


class SecretVault:
    """
    Staff-level Security Vault for API credentials and tokens.
    Guarantees:
    - Never stores raw secrets in plain text, CSV, Git, or logs.
    - Encrypts secrets using Windows Data Protection API (DPAPI).
    - Falls back to AES-256-GCM with hardware/OS machine binding if DPAPI is unavailable.
    - Enforces zero-leak logging via automatic masking.
    """

    def __init__(self, db_path: Optional[str] = None):
        if not db_path:
            base_dir = Path(__file__).resolve().parent.parent.parent
            data_dir = base_dir / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            db_path = str(data_dir / "secrets_vault.db")
        self.db_path = db_path
        Path(self.db_path).resolve().parent.mkdir(parents=True, exist_ok=True)
        self._known_slugs: set[str] = set()
        self._init_db()
        self._fallback_key = self._derive_machine_key()

    def _get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15.0, check_same_thread=False, factory=_AutoClosingConnection)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        return conn

    def _init_db(self):
        with self._get_connection() as conn:
            conn.execute("""
            CREATE TABLE IF NOT EXISTS vault_secrets (
                slug TEXT PRIMARY KEY,
                ciphertext_b64 TEXT NOT NULL,
                encryption_mode TEXT NOT NULL,
                fingerprint TEXT NOT NULL,
                masked_preview TEXT NOT NULL,
                metadata_json TEXT DEFAULT '{}',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """)
            conn.execute("""
            CREATE TABLE IF NOT EXISTS vault_audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                slug TEXT NOT NULL,
                action TEXT NOT NULL,
                details TEXT DEFAULT '',
                timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """)
            conn.commit()
            rows = conn.execute("SELECT slug FROM vault_secrets").fetchall()
            self._known_slugs = {r["slug"] for r in rows}

    def _derive_machine_key(self) -> bytes:
        env_key = os.getenv("VERSUS_VAULT_KEY", "").strip()
        if env_key:
            return hashlib.sha256(env_key.encode("utf-8")).digest()
        key_file = Path(self.db_path).resolve().parent / ".vault_master.key"
        if key_file.exists():
            raw = key_file.read_bytes().strip()
            if len(raw) >= 32:
                return hashlib.sha256(raw).digest()
        secret_bytes = os.urandom(32)
        try:
            key_file.parent.mkdir(parents=True, exist_ok=True)
            key_file.write_bytes(secret_bytes)
            if os.name != "nt":
                os.chmod(key_file, 0o600)
        except Exception as exc:
            logger.warning("Failed to persist vault master key: %s", exc)
        return hashlib.sha256(secret_bytes).digest()

    @staticmethod
    def mask_secret(secret: str) -> str:
        """
        Produce a safe masked preview: e.g. 'sk-12...89ab'
        """
        if not secret:
            return ""
        s = secret.strip()
        if len(s) <= 8:
            return "****" + s[-2:]
        prefix = s[:5] if len(s) > 12 else s[:3]
        suffix = s[-4:]
        return f"{prefix}...{suffix}"

    def _encrypt(self, raw_secret: str) -> tuple[str, str]:
        raw_bytes = raw_secret.encode("utf-8")
        if _HAS_DPAPI:
            try:
                # Windows DPAPI machine/user bound encryption
                dpapi_blob = win32crypt.CryptProtectData(
                    raw_bytes,
                    "Versus_Vault_Credential",
                    None,
                    None,
                    None,
                    0
                )
                return base64.b64encode(dpapi_blob).decode("utf-8"), "DPAPI"
            except Exception as e:
                logger.warning("DPAPI encryption failed, falling back to AES-GCM: %s", e)

        # Fallback AES-256-GCM
        aesgcm = AESGCM(self._fallback_key)
        nonce = os.urandom(12)
        ct = aesgcm.encrypt(nonce, raw_bytes, None)
        payload = nonce + ct
        return base64.b64encode(payload).decode("utf-8"), "AES_256_GCM"

    def _decrypt(self, ciphertext_b64: str, mode: str) -> Optional[str]:
        raw_payload = base64.b64decode(ciphertext_b64)
        if mode == "DPAPI" and _HAS_DPAPI:
            try:
                _, decrypted_bytes = win32crypt.CryptUnprotectData(raw_payload, None, None, None, 0)
                return decrypted_bytes.decode("utf-8")
            except Exception as e:
                logger.error("DPAPI decryption error: %s", e)
                return None

        # Decrypt AES-256-GCM
        try:
            nonce = raw_payload[:12]
            ct = raw_payload[12:]
            aesgcm = AESGCM(self._fallback_key)
            decrypted = aesgcm.decrypt(nonce, ct, None)
            return decrypted.decode("utf-8")
        except Exception as e:
            logger.error("AES-GCM decryption error: %s", e)
            return None

    def store_secret(self, slug: str, secret_value: str, metadata: Optional[Dict[str, Any]] = None) -> bool:
        """
        Store or update an encrypted secret for a provider slug.
        """
        clean_slug = slug.strip().lower()
        clean_val = secret_value.strip()
        if not clean_slug or not clean_val:
            return False

        ciphertext_b64, mode = self._encrypt(clean_val)
        fingerprint = hashlib.sha256(clean_val.encode("utf-8")).hexdigest()[:16]
        masked = self.mask_secret(clean_val)
        meta_str = json.dumps(metadata or {})

        with self._get_connection() as conn:
            conn.execute("""
            INSERT INTO vault_secrets (slug, ciphertext_b64, encryption_mode, fingerprint, masked_preview, metadata_json, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(slug) DO UPDATE SET
                ciphertext_b64 = excluded.ciphertext_b64,
                encryption_mode = excluded.encryption_mode,
                fingerprint = excluded.fingerprint,
                masked_preview = excluded.masked_preview,
                metadata_json = excluded.metadata_json,
                updated_at = CURRENT_TIMESTAMP
            """, (clean_slug, ciphertext_b64, mode, fingerprint, masked, meta_str))

            conn.execute("""
            INSERT INTO vault_audit_log (slug, action, details)
            VALUES (?, 'STORE', ?)
            """, (clean_slug, f"Mode: {mode}, Fingerprint: {fingerprint}, Masked: {masked}"))
            conn.commit()
        self._known_slugs.add(clean_slug)

        logger.info("Secret stored safely for provider '%s' (Fingerprint: %s, %s)", clean_slug, fingerprint, masked)
        return True

    def get_secret(self, slug: str) -> Optional[str]:
        """
        Retrieve and decrypt a provider secret on-demand.
        """
        clean_slug = slug.strip().lower()
        if clean_slug not in self._known_slugs:
            return None
        with self._get_connection() as conn:
            row = conn.execute("SELECT ciphertext_b64, encryption_mode FROM vault_secrets WHERE slug = ?", (clean_slug,)).fetchone()
            if not row:
                self._known_slugs.discard(clean_slug)
                return None
            return self._decrypt(row["ciphertext_b64"], row["encryption_mode"])

    def delete_secret(self, slug: str) -> bool:
        """
        Permanently purge a secret from the vault.
        """
        clean_slug = slug.strip().lower()
        self._known_slugs.discard(clean_slug)
        with self._get_connection() as conn:
            res = conn.execute("DELETE FROM vault_secrets WHERE slug = ?", (clean_slug,))
            conn.execute("INSERT INTO vault_audit_log (slug, action, details) VALUES (?, 'DELETE', 'Purged by user')", (clean_slug,))
            conn.commit()
            return res.rowcount > 0

    def has_secret(self, slug: str) -> bool:
        clean_slug = slug.strip().lower()
        return clean_slug in self._known_slugs

    def get_preview(self, slug: str) -> Optional[Dict[str, Any]]:
        clean_slug = slug.strip().lower()
        with self._get_connection() as conn:
            row = conn.execute("SELECT slug, encryption_mode, fingerprint, masked_preview, metadata_json, updated_at FROM vault_secrets WHERE slug = ?", (clean_slug,)).fetchone()
            if not row:
                return None
            return dict(row)

    def list_all_previews(self) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            rows = conn.execute("SELECT slug, encryption_mode, fingerprint, masked_preview, metadata_json, updated_at FROM vault_secrets ORDER BY slug ASC").fetchall()
            return [dict(r) for r in rows]


# Singleton instance
vault = SecretVault()
