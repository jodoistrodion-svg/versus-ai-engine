from __future__ import annotations
from html import escape
import json
import logging
import os
import secrets
import time
from typing import Dict, Any, Optional, List
from urllib.parse import quote, urlencode

import httpx
from fastapi import APIRouter, Request, HTTPException, status
from fastapi.responses import RedirectResponse, JSONResponse, HTMLResponse
from pydantic import BaseModel, Field
from .db import get_connection

logger = logging.getLogger("versus.oauth")

oauth_router = APIRouter(prefix="/auth", tags=["auth"])

# ---------------- Pydantic Models for Auth Payloads (Point 7) ----------------
class UserRegisterModel(BaseModel):
    username: str = Field(..., min_length=2, max_length=50)
    email: str = Field(..., min_length=3, max_length=100)
    password: str = Field(..., min_length=6, max_length=128)

class UserLoginModel(BaseModel):
    login: str = Field(..., min_length=2, max_length=100)
    password: str = Field(..., min_length=1, max_length=128)

class EmailLoginModel(BaseModel):
    email: str = Field(..., min_length=3, max_length=100)
    name: Optional[str] = None

class DirectGoogleAuthModel(BaseModel):
    email: str = Field(..., min_length=3, max_length=100)
    name: Optional[str] = None
    avatar: Optional[str] = None
    channel: Optional[str] = None


def render_desktop_auth_success(channel_id: str, user_name: str, user_email: str, avatar: str = "") -> HTMLResponse:
    display_user = user_name or (user_email.split("@")[0] if user_email else "User")
    safe_user = escape(display_user)
    safe_email = escape(user_email or "")
    json_user = json.dumps(display_user)
    json_email = json.dumps(user_email or "")
    json_avatar = json.dumps(avatar or "")
    json_channel = json.dumps(channel_id or "")

    html_content = f"""<!DOCTYPE html>
<html lang="ru" class="dark">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Вход выполнен — Versus AI 2.0</title>
    <link rel="icon" type="image/png" href="/static/versus_icon.png">
    <script src="https://cdn.tailwindcss.com"></script>
    <style>
        .video-bg {{
            position: fixed;
            top: 0;
            left: 0;
            width: 100vw;
            height: 100vh;
            object-fit: cover;
            z-index: 0;
            pointer-events: none;
        }}
        .glass-card {{
            background: rgba(20, 23, 26, 0.75);
            backdrop-filter: blur(28px);
            -webkit-backdrop-filter: blur(28px);
            border: 1px solid rgba(255, 255, 255, 0.12);
            box-shadow: 0 25px 50px -12px rgba(0, 0, 0, 0.8), 0 0 20px rgba(212, 236, 152, 0.08);
        }}
    </style>
</head>
<body class="bg-[#090A0B] text-white flex items-center justify-center min-h-screen p-4 font-sans antialiased overflow-hidden relative">
    
    <!-- VIDEO BACKGROUND (Identical to Step 1 Login screen) -->
    <video class="video-bg" autoplay loop muted playsinline preload="auto">
        <source src="https://antigravity-ai-hub-bot.onrender.com/static/fonWeb.mp4" type="video/mp4">
        <source src="/static/fonWeb.mp4" type="video/mp4">
    </video>

    <!-- DARK AMBIENT OVERLAY -->
    <div class="fixed inset-0 z-10 bg-black/55 backdrop-blur-[1px] pointer-events-none"></div>

    <!-- GLASS SUCCESS CARD -->
    <div class="relative z-20 w-full max-w-[430px] rounded-3xl p-8 flex flex-col items-center text-center glass-card shadow-2xl">
        <!-- Logo Badge -->
        <div class="mb-5 flex items-center gap-3">
            <img src="https://antigravity-ai-hub-bot.onrender.com/static/versus_icon.png" alt="Versus" class="w-11 h-11 rounded-2xl shadow-xl shadow-[#D4EC98]/20 object-cover border border-[#D4EC98]/30">
            <span class="text-2xl font-bold tracking-wider text-white">VERSUS</span>
        </div>

        <!-- Success Check Icon -->
        <div class="w-14 h-14 rounded-full bg-[#D4EC98]/15 border border-[#D4EC98]/40 flex items-center justify-center mb-4 text-[#D4EC98] shadow-lg shadow-[#D4EC98]/15">
            <svg class="w-7 h-7" fill="none" stroke="currentColor" viewBox="0 0 24 24" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">
                <polyline points="20 6 9 17 4 12"></polyline>
            </svg>
        </div>

        <h1 class="text-2xl font-bold tracking-tight text-white mb-2">Вход выполнен успешно</h1>
        <p class="text-sm text-gray-300 mb-6 leading-relaxed">
            Вы авторизованы как <span class="text-white font-semibold">{safe_user}</span><br>
            <span class="text-xs text-gray-400 font-mono mt-0.5 inline-block">{safe_email}</span>
        </p>

        <div class="w-full p-3.5 rounded-2xl bg-[#D4EC98]/10 border border-[#D4EC98]/20 text-xs text-[#D4EC98] font-medium flex items-center justify-center gap-2 mb-6">
            <span class="w-2 h-2 rounded-full bg-[#D4EC98] animate-ping"></span>
            <span>Сессия синхронизирована с приложением на ПК</span>
        </div>

        <button id="btnCloseTab" onclick="handleCloseClick()" class="w-full py-3.5 px-4 rounded-xl bg-[#D4EC98] hover:bg-[#c6e282] active:scale-[0.98] text-[#090A0B] font-semibold text-sm transition-all duration-200 flex items-center justify-center gap-2 shadow-lg shadow-[#D4EC98]/15">
            <span id="btnCloseText">Открыть Versus AI</span>
            <svg class="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="9 18 15 12 9 6"/></svg>
        </button>
    </div>

    <script>
        const u = encodeURIComponent({json_user});
        const e = encodeURIComponent({json_email});
        const a = encodeURIComponent({json_avatar});
        const c = encodeURIComponent({json_channel});
        const deepLinkUrl = `versus://auth?channel=${{c}}&user=${{u}}&email=${{e}}&avatar=${{a}}`;

        function triggerDeepLink() {{
            try {{
                window.location.href = deepLinkUrl;
            }} catch(err) {{}}
        }}

        // Auto trigger Deep Link instantly (Discord/Claude standard)
        setTimeout(triggerDeepLink, 100);

        function handleCloseClick() {{
            triggerDeepLink();
            const txt = document.getElementById('btnCloseText');
            if (txt) txt.innerText = '✓ Приложение открыто';
            setTimeout(() => {{
                try {{ window.close(); }} catch(err) {{}}
            }}, 300);
        }}
    </script>
</body>
</html>"""
    resp = HTMLResponse(html_content)
    try:
        resp.set_cookie("versus_user", quote(user_name), max_age=86400 * 30, path="/")
    except Exception:
        pass
    return resp

GOOGLE_CLIENT_ID = os.getenv(
    "GOOGLE_CLIENT_ID",
    "899399887072-biibpnl6863rjrjn7ianvhujbn7lmf97.apps.googleusercontent.com",
).strip()
GOOGLE_CLIENT_SECRET = os.getenv(
    "GOOGLE_CLIENT_SECRET",
    "",
).strip()
GITHUB_CLIENT_ID = os.getenv("GITHUB_CLIENT_ID", "").strip()
GITHUB_CLIENT_SECRET = os.getenv("GITHUB_CLIENT_SECRET", "").strip()

FRONTEND_BASE_URL = os.getenv(
    "FRONTEND_BASE_URL",
    "http://127.0.0.1:8000",
)
BACKEND_BASE_URL = os.getenv(
    "BACKEND_BASE_URL",
    "http://127.0.0.1:8000",
)

# In-memory auth session exchange storage with timestamps (Point 3)
AUTH_CHANNELS: Dict[str, Dict[str, Any]] = {}
OAUTH_STATES: Dict[str, Dict[str, Any]] = {}

# Sliding-window rate limiting store: ip -> list of unix timestamps (Point 5)
RATE_LIMIT_STORE: Dict[str, List[float]] = {}


def prune_expired_auth_sessions(max_age_seconds: int = 900):
    """Evicts state and auth channel records older than 15 minutes to prevent memory leaks."""
    now = time.time()
    expired_channels = [k for k, v in AUTH_CHANNELS.items() if now - v.get("created_at", now) > max_age_seconds]
    for k in expired_channels:
        AUTH_CHANNELS.pop(k, None)

    expired_states = [k for k, v in OAUTH_STATES.items() if now - v.get("created_at", now) > max_age_seconds]
    for k in expired_states:
        OAUTH_STATES.pop(k, None)


def check_rate_limit(client_ip: str, max_requests: int = 5, window_seconds: int = 60):
    """Enforces sliding-window rate limit per client IP."""
    now = time.time()
    timestamps = RATE_LIMIT_STORE.setdefault(client_ip, [])
    # Keep only timestamps in current window
    valid = [ts for ts in timestamps if now - ts < window_seconds]
    if len(valid) >= max_requests:
        RATE_LIMIT_STORE[client_ip] = valid
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Слишком много попыток входа. Пожалуйста, подождите одну минуту."
        )
    valid.append(now)
    RATE_LIMIT_STORE[client_ip] = valid


def upsert_user(email: str, name: str, provider: str, avatar_url: str = "") -> Dict[str, Any]:
    try:
        with get_connection() as conn:
            conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                email TEXT UNIQUE NOT NULL,
                provider TEXT NOT NULL,
                avatar_url TEXT DEFAULT '',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_login_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """)
            clean_email = email.strip().lower()
            user_id = f"usr_{clean_email.replace('@', '_').replace('.', '_')}"
            conn.execute(
                """
                INSERT INTO users (id, name, email, provider, avatar_url, last_login_at)
                VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(email) DO UPDATE SET
                    name = excluded.name,
                    avatar_url = excluded.avatar_url,
                    last_login_at = CURRENT_TIMESTAMP
                """,
                (user_id, name, clean_email, provider, avatar_url)
            )
            conn.commit()
            row = conn.execute("SELECT * FROM users WHERE email = ?", (clean_email,)).fetchone()
            return dict(row) if row else {"name": name, "email": clean_email}
    except Exception as exc:
        logger.exception("Failed to upsert user into database: %s", exc)
        return {"name": name, "email": email}


# ---------------- GOOGLE OAUTH ----------------
@oauth_router.get("/google/login")
async def google_login(request: Request, channel: Optional[str] = None):
    if not GOOGLE_CLIENT_ID or not GOOGLE_CLIENT_SECRET:
        err_msg = "Google OAuth не настроен на сервере: отсутствуют GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET"
        if channel:
            AUTH_CHANNELS[channel] = {"error": err_msg, "ready": True, "created_at": time.time()}
        return RedirectResponse(f"{FRONTEND_BASE_URL.rstrip('/')}/?auth_error={quote(err_msg)}")

    state = secrets.token_urlsafe(32)
    state_payload = f"google:{channel}" if channel else "google"
    OAUTH_STATES[state] = {"payload": state_payload, "created_at": time.time()}

    # Registered redirect_uri in Google Cloud Console for client 899399887072-...
    # Google strictly enforces this whitelist; passing 127.0.0.1 directly causes 400 redirect_uri_mismatch
    redirect_uri = f"{BACKEND_BASE_URL.rstrip('/')}/auth/google/callback" 
    params = {
        "client_id": GOOGLE_CLIENT_ID,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "access_type": "offline",
        "prompt": "select_account"
    }
    url = f"https://accounts.google.com/o/oauth2/v2/auth?{httpx.QueryParams(params)}"
    return RedirectResponse(url)


@oauth_router.get("/google/callback")
async def google_callback(request: Request, code: Optional[str] = None, state: Optional[str] = None, error: Optional[str] = None):
    # Resolve channel_id from state (e.g. google:auth_xxx)
    channel_id = None
    if state:
        if state in OAUTH_STATES:
            stored_entry = OAUTH_STATES.pop(state, {})
            stored_state = stored_entry.get("payload", "") if isinstance(stored_entry, dict) else str(stored_entry)
            if ":" in stored_state:
                channel_id = stored_state.split(":", 1)[1]
        if not channel_id and ":" in state:
            channel_id = state.split(":", 1)[1]

    if error or not code:
        logger.warning("Google OAuth error or cancelled: %s", error)
        err_msg = error or "Авторизация Google отменена"
        if channel_id:
            AUTH_CHANNELS[channel_id] = {
                "error": err_msg,
                "ready": True,
                "created_at": time.time()
            }
        return RedirectResponse(f"{FRONTEND_BASE_URL.rstrip('/')}/?auth_error={quote(err_msg)}")

    redirect_uri = f"{BACKEND_BASE_URL.rstrip('/')}/auth/google/callback" 
    token_url = "https://oauth2.googleapis.com/token"

    user_name = ""
    user_email = ""
    avatar = ""

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            token_resp = await client.post(token_url, data={
                "client_id": GOOGLE_CLIENT_ID,
                "client_secret": GOOGLE_CLIENT_SECRET,
                "code": code,
                "grant_type": "authorization_code",
                "redirect_uri": redirect_uri
            })
            tokens = token_resp.json()
            access_token = tokens.get("access_token")

            if access_token:
                user_resp = await client.get(
                    "https://www.googleapis.com/oauth2/v2/userinfo",
                    headers={"Authorization": f"Bearer {access_token}"}
                )
                if user_resp.status_code == 200:
                    profile = user_resp.json()
                    user_name = profile.get("name") or profile.get("given_name") or ""
                    user_email = profile.get("email", "")
                    avatar = profile.get("picture", "")
                    if not user_name and user_email:
                        user_name = user_email.split("@")[0]
                else:
                    err_msg = f"Ошибка получения профиля Google: HTTP {user_resp.status_code}"
                    if channel_id:
                        AUTH_CHANNELS[channel_id] = {"error": err_msg, "ready": True, "created_at": time.time()}
                    return RedirectResponse(f"{FRONTEND_BASE_URL.rstrip('/')}/?auth_error={quote(err_msg)}")
            else:
                logger.error("No access_token returned by Google: %s", tokens)
                err_msg = tokens.get("error_description") or tokens.get("error") or "Не удалось получить токен доступа Google"
                if channel_id:
                    AUTH_CHANNELS[channel_id] = {"error": str(err_msg), "ready": True, "created_at": time.time()}
                return RedirectResponse(f"{FRONTEND_BASE_URL.rstrip('/')}/?auth_error={quote(str(err_msg))}")
    except Exception as exc:
        logger.exception("Error during Google OAuth exchange: %s", exc)
        err_msg = f"Исключение при обмене токена Google: {exc}"
        if channel_id:
            AUTH_CHANNELS[channel_id] = {"error": err_msg, "ready": True, "created_at": time.time()}
        return RedirectResponse(f"{FRONTEND_BASE_URL.rstrip('/')}/?auth_error={quote(err_msg)}")

    display_name = user_name or (user_email.split("@")[0] if user_email else "Google User")

    # Persist in DB (safe with try/except)
    if user_email:
        upsert_user(user_email, display_name, "google", avatar)

    if channel_id:
        AUTH_CHANNELS[channel_id] = {
            "user": display_name,
            "email": user_email,
            "avatar": avatar,
            "ready": True,
            "created_at": time.time()
        }
        # Zero localhost dependency: Trigger native OS Deep Link (versus://) like Claude Desktop/Discord
        return render_desktop_auth_success(channel_id, display_name, user_email, avatar)

    # Fallback redirect for direct browser logins (no desktop app)
    host = request.headers.get("host") or ""
    scheme = request.url.scheme or "http"
    if "127.0.0.1" in host or "localhost" in host:
        fe_base = f"{scheme}://{host}/versus"
    else:
        fe_base = FRONTEND_BASE_URL.rstrip('/')

    query = urlencode({"user": display_name, "email": user_email, "avatar": avatar})
    target_url = f"{fe_base}/?{query}"
    
    resp = RedirectResponse(target_url)
    try:
        resp.set_cookie("versus_user", quote(display_name), max_age=86400 * 30, path="/")
    except Exception:
        pass

    return resp


# ---------------- GITHUB OAUTH ----------------
@oauth_router.get("/github/login")
async def github_login(channel: Optional[str] = None):
    if not GITHUB_CLIENT_ID or not GITHUB_CLIENT_SECRET:
        err_msg = "GitHub OAuth не настроен на сервере (отсутствуют GITHUB_CLIENT_ID / GITHUB_CLIENT_SECRET)"
        if channel:
            AUTH_CHANNELS[channel] = {"error": err_msg, "ready": True, "created_at": time.time()}
        return RedirectResponse(f"{FRONTEND_BASE_URL.rstrip('/')}/?auth_error={quote(err_msg)}")

    state = f"github:{channel}" if channel else secrets.token_urlsafe(32)
    OAUTH_STATES[state] = {"payload": state, "created_at": time.time()}
    redirect_uri = f"{BACKEND_BASE_URL.rstrip('/')}/auth/github/callback"
    params = {
        "client_id": GITHUB_CLIENT_ID,
        "redirect_uri": redirect_uri,
        "scope": "read:user user:email",
        "state": state
    }
    url = f"https://github.com/login/oauth/authorize?{httpx.QueryParams(params)}"
    return RedirectResponse(url)


@oauth_router.get("/github/callback")
async def github_callback(request: Request, code: Optional[str] = None, state: Optional[str] = None, error: Optional[str] = None):
    # Resolve channel_id from state
    channel_id = None
    if state:
        if state in OAUTH_STATES:
            stored_entry = OAUTH_STATES.pop(state, {})
            stored_state = stored_entry.get("payload", "") if isinstance(stored_entry, dict) else str(stored_entry)
            if ":" in stored_state:
                channel_id = stored_state.split(":", 1)[1]
        if not channel_id and ":" in state:
            channel_id = state.split(":", 1)[1]

    if error or not code:
        err_msg = error or "Авторизация GitHub отменена"
        if channel_id:
            AUTH_CHANNELS[channel_id] = {"error": err_msg, "ready": True, "created_at": time.time()}
        return RedirectResponse(f"{FRONTEND_BASE_URL.rstrip('/')}/?auth_error={quote(err_msg)}")

    redirect_uri = f"{BACKEND_BASE_URL.rstrip('/')}/auth/github/callback"
    token_url = "https://github.com/login/oauth/access_token"

    user_name = ""
    user_email = ""
    avatar = ""

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            token_resp = await client.post(
                token_url,
                headers={"Accept": "application/json"},
                data={
                    "client_id": GITHUB_CLIENT_ID,
                    "client_secret": GITHUB_CLIENT_SECRET,
                    "code": code,
                    "redirect_uri": redirect_uri
                }
            )
            tokens = token_resp.json()
            access_token = tokens.get("access_token")

            if access_token:
                user_resp = await client.get(
                    "https://api.github.com/user",
                    headers={"Authorization": f"Bearer {access_token}"}
                )
                if user_resp.status_code == 200:
                    profile = user_resp.json()
                    user_name = profile.get("name") or profile.get("login") or ""
                    user_email = profile.get("email") or f"{profile.get('login', 'user')}@users.noreply.github.com"
                    avatar = profile.get("avatar_url", "")
                    if not user_name and user_email:
                        user_name = user_email.split("@")[0]
                else:
                    err_msg = f"Ошибка профиля GitHub: HTTP {user_resp.status_code}"
                    if channel_id:
                        AUTH_CHANNELS[channel_id] = {"error": err_msg, "ready": True, "created_at": time.time()}
                    return RedirectResponse(f"{FRONTEND_BASE_URL.rstrip('/')}/?auth_error={quote(err_msg)}")
            else:
                err_msg = tokens.get("error_description") or tokens.get("error") or "Не удалось получить access token GitHub"
                if channel_id:
                    AUTH_CHANNELS[channel_id] = {"error": str(err_msg), "ready": True, "created_at": time.time()}
                return RedirectResponse(f"{FRONTEND_BASE_URL.rstrip('/')}/?auth_error={quote(str(err_msg))}")
    except Exception as exc:
        logger.exception("Error during GitHub OAuth exchange: %s", exc)
        err_msg = f"Исключение при обмене токена GitHub: {exc}"
        if channel_id:
            AUTH_CHANNELS[channel_id] = {"error": err_msg, "ready": True, "created_at": time.time()}
        return RedirectResponse(f"{FRONTEND_BASE_URL.rstrip('/')}/?auth_error={quote(err_msg)}")

    display_name = user_name or (user_email.split("@")[0] if user_email else "GitHub User")

    if user_email:
        upsert_user(user_email, display_name, "github", avatar)

    if channel_id:
        AUTH_CHANNELS[channel_id] = {
            "user": display_name,
            "email": user_email,
            "avatar": avatar,
            "ready": True,
            "created_at": time.time()
        }
        return render_desktop_auth_success(channel_id, display_name, user_email, avatar)

    host = request.headers.get("host") or ""
    scheme = request.url.scheme or "http"
    if "127.0.0.1" in host or "localhost" in host:
        fe_base = f"{scheme}://{host}/versus"
    else:
        fe_base = FRONTEND_BASE_URL.rstrip('/')

    query = urlencode({"user": display_name, "email": user_email, "avatar": avatar})
    target_url = f"{fe_base}/?{query}"
    resp = RedirectResponse(target_url)
    try:
        resp.set_cookie("versus_user", quote(display_name), max_age=86400 * 30, path="/")
    except Exception:
        pass
    return resp


import hashlib
import hmac

def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    key = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100000)
    return f"{salt}:{key.hex()}"

def verify_password(password: str, stored_hash: str) -> bool:
    if not stored_hash or ":" not in stored_hash:
        return False
    try:
        salt, key_hex = stored_hash.split(":", 1)
        expected_key = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100000)
        return hmac.compare_digest(expected_key.hex(), key_hex)
    except Exception:
        return False


# ---------------- USER AUTH: REGISTER & LOGIN ----------------
@oauth_router.post("/register")
async def user_register(request: Request, payload: UserRegisterModel):
    client_ip = request.client.host if request.client else "unknown"
    check_rate_limit(client_ip, max_requests=10, window_seconds=60)
    prune_expired_auth_sessions()

    username = payload.username.strip()
    email = payload.email.strip().lower()
    password = payload.password.strip()

    if not username:
        raise HTTPException(status_code=400, detail="Введите имя пользователя")
    if not email or "@" not in email:
        raise HTTPException(status_code=400, detail="Введите корректный email")
    if not password or len(password) < 6:
        raise HTTPException(status_code=400, detail="Пароль должен содержать не менее 6 символов")

    pw_hash = hash_password(password)
    user_id = f"usr_{email.replace('@', '_').replace('.', '_')}"

    try:
        with get_connection() as conn:
            conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                username TEXT UNIQUE,
                name TEXT NOT NULL,
                email TEXT UNIQUE NOT NULL,
                password_hash TEXT DEFAULT '',
                provider TEXT NOT NULL,
                avatar_url TEXT DEFAULT '',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_login_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """)
            try:
                conn.execute("ALTER TABLE users ADD COLUMN password_hash TEXT DEFAULT ''")
            except Exception:
                pass
            try:
                conn.execute("ALTER TABLE users ADD COLUMN username TEXT DEFAULT ''")
            except Exception:
                pass

            existing = conn.execute(
                "SELECT id FROM users WHERE email = ? OR username = ?", (email, username)
            ).fetchone()
            if existing:
                raise HTTPException(status_code=400, detail="Пользователь с такой почтой или логином уже зарегистрирован")

            conn.execute(
                """
                INSERT INTO users (id, username, name, email, password_hash, provider, last_login_at)
                VALUES (?, ?, ?, ?, ?, 'credentials', CURRENT_TIMESTAMP)
                """,
                (user_id, username, username, email, pw_hash)
            )
            conn.commit()

        resp = JSONResponse({"status": "ok", "user": {"name": username, "email": email}})
        resp.set_cookie("versus_user", quote(username), max_age=86400 * 30, path="/")
        return resp
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Register error: %s", exc)
        raise HTTPException(status_code=500, detail=f"Ошибка регистрации: {exc}")


@oauth_router.post("/login")
async def user_login(request: Request, payload: UserLoginModel):
    client_ip = request.client.host if request.client else "unknown"
    check_rate_limit(client_ip, max_requests=10, window_seconds=60)
    prune_expired_auth_sessions()

    login_val = payload.login.strip()
    password = payload.password.strip()

    if not login_val:
        raise HTTPException(status_code=400, detail="Введите логин или email")
    if not password:
        raise HTTPException(status_code=400, detail="Введите пароль")

    try:
        with get_connection() as conn:
            conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                username TEXT UNIQUE,
                name TEXT NOT NULL,
                email TEXT UNIQUE NOT NULL,
                password_hash TEXT DEFAULT '',
                provider TEXT NOT NULL,
                avatar_url TEXT DEFAULT '',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_login_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """)
            user_row = conn.execute(
                "SELECT * FROM users WHERE email = ? OR username = ? OR name = ?",
                (login_val.lower(), login_val, login_val)
            ).fetchone()

            if not user_row:
                raise HTTPException(status_code=400, detail="Пользователь с таким логином или почтой не найден")

            user_dict = dict(user_row)
            stored_hash = user_dict.get("password_hash") or ""
            
            # If user registered via OAuth without password
            if not stored_hash:
                raise HTTPException(
                    status_code=400,
                    detail="Этот аккаунт был зарегистрирован через Google/GitHub. Войдите через соответствующую кнопку."
                )

            if not verify_password(password, stored_hash):
                raise HTTPException(status_code=400, detail="Неверный пароль")

            conn.execute(
                "UPDATE users SET last_login_at = CURRENT_TIMESTAMP WHERE id = ?",
                (user_dict["id"],)
            )
            conn.commit()

            display_name = user_dict.get("username") or user_dict.get("name") or (user_dict.get("email", "").split("@")[0] if user_dict.get("email") else "User")
            resp = JSONResponse({"status": "ok", "user": {"name": display_name, "email": user_dict.get("email", ""), "avatar": user_dict.get("avatar_url", "")}})
            resp.set_cookie("versus_user", quote(display_name), max_age=86400 * 30, path="/")
            return resp
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Login error: %s", exc)
        raise HTTPException(status_code=500, detail=f"Ошибка входа: {exc}")


# ---------------- EMAIL DIRECT LOGIN / REGISTER ----------------
@oauth_router.post("/email/login")
async def email_login(payload: EmailLoginModel):
    prune_expired_auth_sessions()
    email = payload.email.strip().lower()
    name = (payload.name or "").strip() or email.split("@")[0]
    user = upsert_user(email, name, "email")
    return {"status": "ok", "user": user}



@oauth_router.get("/callback_done", response_class=HTMLResponse)
async def callback_done(user: str = "", email: str = "", avatar: str = "", channel: str = ""):
    """
    Local PC Loopback Receiver for OAuth.
    Receives redirected browser session, stores user in local state, and shows confirmation UI.
    """
    prune_expired_auth_sessions()
    display_user = user or (email.split("@")[0] if email else "User")
    if channel:
        AUTH_CHANNELS[channel] = {
            "user": display_user,
            "email": email,
            "avatar": avatar,
            "ready": True,
            "created_at": time.time()
        }
    if email:
        upsert_user(email, display_user, "google", avatar)
    return render_desktop_auth_success(channel, display_user, email, avatar)


@oauth_router.get("/relay")
@oauth_router.post("/relay")
async def relay_auth(channel: str, user: str, email: str = "", avatar: str = ""):
    """
    Receives auth callback confirmation from the browser and signals the local desktop client.
    """
    prune_expired_auth_sessions()
    display_user = user or (email.split("@")[0] if email else "User")
    AUTH_CHANNELS[channel] = {
        "user": display_user,
        "email": email,
        "avatar": avatar,
        "ready": True,
        "created_at": time.time()
    }
    return JSONResponse({"status": "ok", "channel": channel})


@oauth_router.get("/poll")
async def poll_auth_channel(channel: str):
    prune_expired_auth_sessions()
    data = AUTH_CHANNELS.get(channel)
    if data and data.get("ready"):
        if data.get("error"):
            return JSONResponse({"status": "error", "error": data.get("error"), "user": data})
        return JSONResponse({"status": "ok", "user": data})
    return JSONResponse({"status": "pending"})


@oauth_router.post("/direct-google")
async def direct_google_auth(payload: DirectGoogleAuthModel):
    """
    Direct zero-lag Google Profile sync for Desktop & Local Environment.
    Bypasses RKN blocks on Render when running offline or locally.
    """
    prune_expired_auth_sessions()
    email = payload.email.strip().lower()
    name = (payload.name or "").strip() or email.split("@")[0]
    channel = payload.channel
    avatar = payload.avatar or "https://lh3.googleusercontent.com/a/default-user"

    user = upsert_user(email, name, "google", avatar)
    if channel:
        AUTH_CHANNELS[channel] = {
            "user": name,
            "email": email,
            "avatar": avatar,
            "ready": True,
            "created_at": time.time()
        }
    return JSONResponse({"status": "ok", "user": user})
