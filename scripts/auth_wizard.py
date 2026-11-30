"""
Interactive Multi-Profile Chrome Auth Wizard (Local Web UI + CDP Collector).

Walks through every Chrome profile in CHROME_ACCOUNTS_POOL (or a selected subset),
launches real Google Chrome with dedicated --user-data-dir and --remote-debugging-port
without automation flags (safe for Google OAuth / Cloudflare), opens selected AI tabs,
and on "Проверить и сохранить" inspects live tabs & decrypted cookies over CDP,
saves portable auth_state.json + sessions_manifest.json, and cleanly manages transitions.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import threading
from typing import Any, Optional
import webbrowser

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
import httpx
import uvicorn

from app.providers.web_conductor import (
    CDP_PROFILES_ROOT,
    CHROME_ACCOUNTS_POOL,
    CHROME_EXE,
    SESSIONS_MANIFEST_PATH,
    _get_cdp_user_data_dir,
    load_sessions_manifest,
    resolve_chrome_account,
    save_sessions_manifest,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("auth_wizard")

# Service definitions: launch URL, cookie domain matchers, DOM input / login / CF hints
SERVICES_CATALOG: list[dict[str, Any]] = [
    {
        "id": "chatgpt",
        "name": "ChatGPT",
        "url": "https://chatgpt.com/",
        "domains": ("chatgpt.com", "openai.com"),
        "auth_cookie_hints": ("__Secure-next-auth.session-token", "__Secure-next-auth.session-token.0", "oai-did"),
        "input_selectors": ("#prompt-textarea", "textarea[name='prompt-textarea']", "div[contenteditable='true']"),
        "login_hints": ("log in", "sign up", "войти", "зарегистрироваться"),
        "default_enabled": True,
    },
    {
        "id": "claude",
        "name": "Claude",
        "url": "https://claude.ai/new",
        "domains": ("claude.ai",),
        "auth_cookie_hints": ("sessionKey", "lastActiveOrg"),
        "input_selectors": ("div[contenteditable='true'].ProseMirror", "div[contenteditable='true']"),
        "login_hints": ("continue with google", "use another email", "sign in", "войти"),
        "default_enabled": True,
    },
    {
        "id": "deepseek",
        "name": "DeepSeek",
        "url": "https://chat.deepseek.com/",
        "domains": ("deepseek.com",),
        "auth_cookie_hints": ("ds_session_id", "userToken", ".deepseek.com"),
        "input_selectors": ("textarea#chat-input", "textarea"),
        "login_hints": ("log in", "sign in", "войти по номеру", "phone number"),
        "default_enabled": True,
    },
    {
        "id": "kimi",
        "name": "Kimi",
        "url": "https://www.kimi.ai/",
        "domains": ("kimi.ai", "kimi.com", "moonshot.cn"),
        "auth_cookie_hints": ("kimi-auth", "refresh_token", "access_token"),
        "input_selectors": ("div[contenteditable='true']", "textarea"),
        "login_hints": ("微信扫码登录", "手机号码登录", "log in", "sign in"),
        "default_enabled": True,
    },
    {
        "id": "qwen",
        "name": "Qwen",
        "url": "https://chat.qwen.ai/",
        "domains": ("qwen.ai", "qianwen.com"),
        "auth_cookie_hints": ("token", "ssxmod_itna", "cna"),
        "input_selectors": ("textarea", "div[contenteditable='true']"),
        "login_hints": ("sign in", "log in", "войти"),
        "default_enabled": True,
    },
    {
        "id": "glm",
        "name": "Z.ai / GLM",
        "url": "https://chat.z.ai/",
        "domains": ("z.ai", "chatglm.cn"),
        "auth_cookie_hints": ("token", "chatglm_token", "acw_tc"),
        "input_selectors": ("textarea", "div[contenteditable='true']"),
        "login_hints": ("sign in", "log in", "войти"),
        "default_enabled": True,
    },
    {
        "id": "gemini",
        "name": "Gemini",
        "url": "https://gemini.google.com/app",
        "domains": ("gemini.google.com", "google.com"),
        "auth_cookie_hints": ("__Secure-1PSID", "__Secure-3PSID", "SAPISID"),
        "input_selectors": ("rich-textarea div[contenteditable='true']", "div[contenteditable='true']"),
        "login_hints": ("sign in", "войти"),
        "default_enabled": True,
    },
]

CF_CHALLENGE_HINTS = (
    "just a moment",
    "один момент",
    "выполнение проверки безопасности",
    "verify you are human",
    "checking your browser",
)

_ACTIVE_PROCS: dict[str, subprocess.Popen] = {}


def _is_port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.12) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        return sock.connect_ex((host, port)) == 0
    finally:
        sock.close()


async def _probe_ports_concurrent(ports: list[int]) -> dict[int, bool]:
    """Probe multiple loopback CDP ports concurrently (~100ms total instead of 6s sequential)."""
    results = await asyncio.gather(
        *(asyncio.to_thread(_is_port_open, p, "127.0.0.1", 0.08) for p in ports)
    )
    return dict(zip(ports, results))


def _find_free_port(preferred: int = 8765) -> int:
    for p in [preferred, *range(8766, 8799)]:
        if not _is_port_open(p):
            return p
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])
    sock.close()
    return port


async def _cdp_http_targets(port: int) -> list[dict[str, Any]]:
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            resp = await client.get(f"http://127.0.0.1:{port}/json/list")
            if resp.status_code == 200:
                data = resp.json()
                return data if isinstance(data, list) else []
    except Exception:
        pass
    return []


def _cdp_page_targets_from(targets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [t for t in targets if t.get("type") == "page"]


def _find_profile_chrome_pids(cdp_dir: str) -> set[int]:
    """Return PIDs of chrome.exe instances running specifically for this --user-data-dir."""
    if sys.platform != "win32" or not cdp_dir:
        return set()
    norm_dir = os.path.normpath(cdp_dir).lower()
    pids: set[int] = set()
    try:
        ps_cmd = (
            "Get-CimInstance Win32_Process -Filter \"name='chrome.exe'\" | "
            "Select-Object ProcessId, CommandLine | ConvertTo-Json -Compress"
        )
        raw = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            text=True,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).strip()
        if not raw:
            return set()
        rows = json.loads(raw)
        if isinstance(rows, dict):
            rows = [rows]
        for row in rows:
            cmd = str(row.get("CommandLine") or "").lower()
            if norm_dir in cmd:
                pid = row.get("ProcessId")
                if isinstance(pid, int):
                    pids.add(pid)
    except Exception:
        pass
    return pids


def _cleanup_stale_profile_locks(cdp_dir: str) -> None:
    """Kill zombie chrome.exe holders for cdp_dir only and remove Chromium Singleton lockfiles."""
    pids = _find_profile_chrome_pids(cdp_dir)
    for pid in pids:
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/F"],
                capture_output=True,
                timeout=3,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception:
            pass
    for lock_name in ("SingletonLock", "SingletonCookie", "SingletonSocket", "lockfile"):
        try:
            os.remove(os.path.join(cdp_dir, lock_name))
        except OSError:
            pass


def _focus_hwnds_for_pids(pids: set[int]) -> int:
    """Bring visible top-level windows belonging to `pids` to the foreground on Windows."""
    if sys.platform != "win32" or not pids:
        return 0
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    focused = 0
    hwnds: list[int] = []

    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        proc_id = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(proc_id))
        if proc_id.value in pids:
            hwnds.append(hwnd)
        return True

    user32.EnumWindows(EnumWindowsProc(_cb), 0)
    HWND_TOPMOST = -1
    HWND_NOTOPMOST = -2
    SWP_NOMOVE = 0x0002
    SWP_NOSIZE = 0x0001
    SWP_SHOWWINDOW = 0x0040
    SW_RESTORE = 9

    for hwnd in hwnds:
        try:
            user32.ShowWindow(hwnd, SW_RESTORE)
            user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW)
            user32.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW)
            user32.SetForegroundWindow(hwnd)
            focused += 1
        except Exception:
            pass
    return focused


async def _bring_window_to_front(port: int, cdp_dir: str) -> dict[str, Any]:
    """Activate Chrome window both over CDP and via Win32 HWND focus."""
    cdp_focused = False
    try:
        from playwright.async_api import async_playwright

        async with async_playwright() as p:
            browser = await p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=3000)
            try:
                cdp = await browser.new_browser_cdp_session()
                targets = (await cdp.send("Target.getTargets")).get("targetInfos", [])
                pages = [t for t in targets if t.get("type") == "page"]
                if pages:
                    tid = pages[0]["targetId"]
                    try:
                        wb = await cdp.send("Browser.getWindowForTarget", {"targetId": tid})
                        wid = wb.get("windowId")
                        if wid is not None:
                            await cdp.send(
                                "Browser.setWindowBounds",
                                {"windowId": wid, "bounds": {"windowState": "normal"}},
                            )
                    except Exception:
                        pass
                    await cdp.send("Target.activateTarget", {"targetId": tid})
                    cdp_focused = True
            finally:
                await browser.close()
    except Exception:
        pass

    pids = await asyncio.to_thread(_find_profile_chrome_pids, cdp_dir)
    hwnd_count = await asyncio.to_thread(_focus_hwnds_for_pids, pids)
    return {"cdp_focused": cdp_focused, "hwnd_count": hwnd_count}


async def launch_wizard_browser(
    profile_id: str,
    urls: list[str],
    custom_port: Optional[int] = None,
) -> dict[str, Any]:
    """Launch real Chrome (or reuse verified CDP window), wait for live page targets, and focus window."""
    acc = resolve_chrome_account(profile_id)
    port = int(custom_port or acc["port"])
    if not os.path.exists(CHROME_EXE):
        raise RuntimeError(f"Google Chrome не найден по пути: {CHROME_EXE}")

    cdp_dir = _get_cdp_user_data_dir(acc)
    existing_pages = _cdp_page_targets_from(await _cdp_http_targets(port))

    if existing_pages:
        if urls:
            try:
                from playwright.async_api import async_playwright

                async with async_playwright() as p:
                    browser = await p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=4000)
                    try:
                        if browser.contexts:
                            ctx = browser.contexts[0]
                            open_urls = [pg.url or "" for pg in ctx.pages if not pg.is_closed()]
                            for target_url in urls:
                                host = target_url.split("/")[2].lower().replace("www.", "")
                                if not any(host in u.lower() for u in open_urls):
                                    pg = await ctx.new_page()
                                    try:
                                        await pg.goto(target_url, wait_until="domcontentloaded", timeout=6000)
                                    except Exception:
                                        pass
                    finally:
                        await browser.close()
            except Exception:
                pass

        focus_info = await _bring_window_to_front(port, cdp_dir)
        final_pages = _cdp_page_targets_from(await _cdp_http_targets(port))
        return {
            "profile_id": acc["id"],
            "name": acc["name"],
            "port": port,
            "user_data_dir": cdp_dir,
            "already_running": True,
            "pages": len(final_pages),
            "focused": focus_info["hwnd_count"] > 0 or focus_info["cdp_focused"],
            "opened_urls": urls,
        }

    # Port has no working CDP pages (either closed, or zombie lock holding profile dir)
    await asyncio.to_thread(_cleanup_stale_profile_locks, cdp_dir)
    await asyncio.sleep(0.25)

    args = [
        CHROME_EXE,
        f"--user-data-dir={cdp_dir}",
        f"--remote-debugging-port={port}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-blink-features=AutomationControlled",
        "--new-window",
    ]
    if urls:
        args.extend(urls)

    # Do NOT pass CREATE_NO_WINDOW to GUI browser processes on Windows
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    _ACTIVE_PROCS[acc["id"]] = proc

    deadline = time.monotonic() + 10.0
    pages_now: list[dict[str, Any]] = []
    while time.monotonic() < deadline:
        rc = proc.poll()
        pages_now = _cdp_page_targets_from(await _cdp_http_targets(port))
        if pages_now:
            break
        if rc is not None:
            # Chrome exited immediately (either crashed/locked OR delegated to an already running instance!)
            await asyncio.sleep(0.4)
            pages_now = _cdp_page_targets_from(await _cdp_http_targets(port))
            if pages_now:
                break
            err_msg = ""
            try:
                err_msg = (proc.stderr.read() or b"").decode("utf-8", "replace").strip()[:400] if proc.stderr else ""
            except Exception:
                pass
            raise RuntimeError(
                f"Chrome для '{acc['name']}' завершился сразу (код {rc}) без открытия CDP-окна. {err_msg}".strip()
            )
        await asyncio.sleep(0.25)

    if not pages_now:
        raise RuntimeError(
            f"Chrome для '{acc['name']}' не поднял CDP на порту {port} за 10с. Проверьте, не заблокирована ли папка {cdp_dir}."
        )

    focus_info = await _bring_window_to_front(port, cdp_dir)
    return {
        "profile_id": acc["id"],
        "name": acc["name"],
        "port": port,
        "pid": proc.pid,
        "user_data_dir": cdp_dir,
        "already_running": False,
        "pages": len(pages_now),
        "focused": focus_info["hwnd_count"] > 0 or focus_info["cdp_focused"],
        "opened_urls": urls,
    }


async def focus_wizard_browser(profile_id: str, custom_port: Optional[int] = None) -> dict[str, Any]:
    """Bring an already open profile browser window to the foreground."""
    acc = resolve_chrome_account(profile_id)
    port = int(custom_port or acc["port"])
    cdp_dir = _get_cdp_user_data_dir(acc)
    pages_now = _cdp_page_targets_from(await _cdp_http_targets(port))
    if not pages_now:
        raise RuntimeError(
            f"На порту {port} нет открытого окна Chrome для '{acc['name']}'. Нажмите «1. Открыть браузер с вкладками»."
        )
    focus_info = await _bring_window_to_front(port, cdp_dir)
    return {
        "profile_id": acc["id"],
        "port": port,
        "pages": len(pages_now),
        **focus_info,
    }


async def inspect_and_save_profile(
    profile_id: str,
    custom_port: Optional[int] = None,
    service_ids: Optional[list[str]] = None,
    open_missing: bool = False,
) -> dict[str, Any]:
    """
    Connect to live Chrome via CDP, inspect all open tabs + decrypted cookies,
    save auth_state.json in the profile directory, and update sessions_manifest.json.
    Does NOT close the user's browser window.
    """
    from playwright.async_api import async_playwright

    acc = resolve_chrome_account(profile_id)
    port = int(custom_port or acc["port"])
    if not _is_port_open(port):
        raise RuntimeError(
            f"CDP порт {port} профиля '{acc['name']}' не отвечает. Сначала нажмите «Открыть браузер» (или убедитесь, что Chrome открыт на порту {port})."
        )

    cdp_dir = Path(_get_cdp_user_data_dir(acc))
    auth_state_path = cdp_dir / "auth_state.json"
    selected_svcs = [
        s for s in SERVICES_CATALOG if not service_ids or s["id"] in service_ids
    ]

    results: dict[str, dict[str, Any]] = {}
    ready_services: list[str] = []
    total_cookies = 0

    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=6000)
        try:
            contexts = browser.contexts
            if not contexts:
                raise RuntimeError("В запущенном Chrome нет активного контекста браузера.")
            ctx = contexts[0]

            all_cookies = await ctx.cookies()
            total_cookies = len(all_cookies)

            # Save full portable Playwright storage_state snapshot (decrypted cookies + origins)
            await ctx.storage_state(path=str(auth_state_path))

            pages = [pg for pg in ctx.pages if not pg.is_closed()]

            for svc in selected_svcs:
                sid = svc["id"]
                domains = svc["domains"]
                svc_cookies = [
                    c for c in all_cookies
                    if any(dom in (c.get("domain") or "").lower() for dom in domains)
                ]
                has_auth_hint = any(
                    any(hint.lower() in (c.get("name") or "").lower() for hint in svc["auth_cookie_hints"])
                    for c in svc_cookies
                )

                matching_page = None
                for pg in pages:
                    pg_url = (pg.url or "").lower()
                    if any(dom in pg_url for dom in domains):
                        matching_page = pg
                        break

                if matching_page is None and open_missing:
                    try:
                        matching_page = await ctx.new_page()
                        await matching_page.goto(svc["url"], wait_until="domcontentloaded", timeout=8000)
                    except Exception:
                        pass

                tab_url = ""
                tab_title = ""
                has_input = False
                is_cf = False
                is_login_wall = False

                if matching_page is not None:
                    try:
                        tab_url = matching_page.url or ""
                        tab_title = (await matching_page.title() or "").strip()
                        title_low = tab_title.lower()
                        body_low = (await matching_page.inner_text("body") or "")[:1500].lower()
                        if any(h in title_low or h in body_low for h in CF_CHALLENGE_HINTS):
                            is_cf = True
                        else:
                            for sel in svc["input_selectors"]:
                                try:
                                    if await matching_page.locator(sel).first.is_visible(timeout=500):
                                        has_input = True
                                        break
                                except Exception:
                                    continue
                            if not has_input and any(h in body_low for h in svc["login_hints"]):
                                is_login_wall = True
                    except Exception:
                        pass

                if is_cf:
                    status = "cloudflare"
                    detail = "Проверка Cloudflare — пройдите капчу во вкладке"
                elif has_input and (svc_cookies or sid != "gemini"):
                    status = "ready"
                    detail = f"Вход подтверждён ({len(svc_cookies)} кук, чат готов)"
                elif has_auth_hint and len(svc_cookies) >= 2 and not is_login_wall:
                    status = "ready"
                    detail = f"Найдены auth-куки ({len(svc_cookies)} шт.)"
                elif is_login_wall:
                    status = "login_required"
                    detail = f"Требуется вход ({len(svc_cookies)} кук)"
                elif matching_page is not None:
                    status = "open_check"
                    detail = f"Вкладка открыта, кук: {len(svc_cookies)} (проверьте вход вручную)"
                elif svc_cookies:
                    status = "cookies_only"
                    detail = f"Вкладка закрыта, найдено {len(svc_cookies)} кук"
                else:
                    status = "not_checked"
                    detail = "Вкладка и куки не найдены"

                if status == "ready":
                    ready_services.append(sid)

                results[sid] = {
                    "service": svc["name"],
                    "status": status,
                    "detail": detail,
                    "cookie_count": len(svc_cookies),
                    "tab_url": tab_url,
                    "tab_title": tab_title,
                    "has_input": has_input,
                }
        finally:
            # Disconnect Playwright cleanly WITHOUT closing the user's open Chrome browser
            await browser.close()

    cookies_sqlite = cdp_dir / "Default" / "Network" / "Cookies"
    sqlite_bytes = cookies_sqlite.stat().st_size if cookies_sqlite.is_file() else 0

    manifest = load_sessions_manifest()
    profiles_map = manifest.setdefault("profiles", {})
    manifest_entry = {
        "profile_id": acc["id"],
        "name": acc["name"],
        "email": acc.get("email", ""),
        "port": port,
        "user_data_dir": str(cdp_dir),
        "auth_state_path": str(auth_state_path),
        "total_cookies": total_cookies,
        "sqlite_bytes": sqlite_bytes,
        "ready_services": ready_services,
        "services": results,
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }
    profiles_map[acc["id"]] = manifest_entry
    save_sessions_manifest(manifest)

    return manifest_entry


async def close_wizard_browser(profile_id: str, custom_port: Optional[int] = None) -> dict[str, Any]:
    """Flush Cookies SQLite cleanly by sending Browser.close over CDP instead of force-killing."""
    from playwright.async_api import async_playwright

    acc = resolve_chrome_account(profile_id)
    port = int(custom_port or acc["port"])
    closed_gracefully = False

    if _is_port_open(port):
        try:
            async with async_playwright() as p:
                browser = await p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=3000)
                cdp_session = await browser.new_browser_cdp_session()
                try:
                    await cdp_session.send("Browser.close")
                    closed_gracefully = True
                except Exception:
                    pass
                try:
                    await browser.close()
                except Exception:
                    pass
        except Exception:
            pass

    proc = _ACTIVE_PROCS.pop(acc["id"], None)
    if proc is not None and proc.poll() is None and not closed_gracefully:
        proc.terminate()

    return {"profile_id": acc["id"], "port": port, "closed_gracefully": closed_gracefully}


WIZARD_HTML = r"""<!DOCTYPE html>
<html lang="ru">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Antigravity Chrome Auth Wizard</title>
  <style>
    :root {
      --bg: #0c0f14;
      --panel: #141923;
      --panel-2: #1a2130;
      --border: #263145;
      --text: #e6ecf5;
      --muted: #8b9bb4;
      --accent: #3b82f6;
      --accent-hover: #2563eb;
      --ok: #22c55e;
      --warn: #f59e0b;
      --err: #ef4444;
      --mono: "Cascadia Code", "JetBrains Mono", Consolas, monospace;
    }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      background: var(--bg);
      color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      font-size: 14px;
      line-height: 1.45;
      min-height: 100vh;
    }
    .layout {
      display: grid;
      grid-template-columns: 300px 1fr;
      min-height: 100vh;
    }
    @media (max-width: 820px) {
      .layout { grid-template-columns: 1fr; }
    }
    .sidebar {
      background: var(--panel);
      border-right: 1px solid var(--border);
      padding: 16px;
      display: flex;
      flex-direction: column;
      gap: 10px;
      max-height: 100vh;
      overflow-y: auto;
    }
    .brand {
      font-size: 15px;
      font-weight: 700;
      letter-spacing: 0.2px;
      padding-bottom: 10px;
      border-bottom: 1px solid var(--border);
    }
    .brand small { display: block; color: var(--muted); font-weight: 400; font-size: 12px; margin-top: 2px; }
    .prof-list { display: flex; flex-direction: column; gap: 6px; }
    .prof-item {
      background: var(--panel-2);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 9px 11px;
      cursor: pointer;
      text-align: left;
      color: var(--text);
      transition: border-color 0.15s, background 0.15s;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
    }
    .prof-item:hover { border-color: #415578; }
    .prof-item.active { border-color: var(--accent); background: rgba(59, 130, 246, 0.14); }
    .prof-title { font-weight: 600; font-size: 13px; }
    .prof-sub { font-size: 11px; color: var(--muted); font-family: var(--mono); }
    .pill {
      font-size: 11px;
      font-family: var(--mono);
      padding: 2px 7px;
      border-radius: 999px;
      border: 1px solid var(--border);
      color: var(--muted);
      white-space: nowrap;
    }
    .pill.ok { color: var(--ok); border-color: rgba(34, 197, 94, 0.4); background: rgba(34, 197, 94, 0.1); }
    .pill.live { color: #60a5fa; border-color: rgba(96, 165, 250, 0.45); background: rgba(59, 130, 246, 0.12); }
    .pill.warn { color: var(--warn); border-color: rgba(245, 158, 11, 0.45); background: rgba(245, 158, 11, 0.1); }
    .main {
      padding: 20px 24px;
      display: flex;
      flex-direction: column;
      gap: 16px;
      max-width: 980px;
    }
    .card {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 16px 18px;
    }
    .card-header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 10px;
      margin-bottom: 12px;
    }
    .step-badge {
      font-family: var(--mono);
      font-size: 12px;
      color: #93c5fd;
      background: rgba(59, 130, 246, 0.14);
      padding: 3px 8px;
      border-radius: 6px;
    }
    h1 { font-size: 18px; font-weight: 700; }
    .meta-row { font-size: 12px; color: var(--muted); font-family: var(--mono); margin-top: 3px; }
    .svc-grid {
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
      gap: 8px;
      margin: 10px 0 14px;
    }
    .svc-check {
      display: flex;
      align-items: center;
      gap: 8px;
      background: var(--panel-2);
      border: 1px solid var(--border);
      padding: 8px 10px;
      border-radius: 7px;
      cursor: pointer;
      user-select: none;
    }
    .svc-check input { accent-color: var(--accent); width: 15px; height: 15px; }
    .actions {
      display: flex;
      flex-wrap: wrap;
      gap: 9px;
      align-items: center;
    }
    .btn {
      border: 1px solid var(--border);
      background: var(--panel-2);
      color: var(--text);
      padding: 9px 14px;
      border-radius: 7px;
      font-size: 13px;
      font-weight: 600;
      cursor: pointer;
      transition: background 0.15s, border-color 0.15s;
    }
    .btn:hover:not(:disabled) { border-color: #4f6488; background: #212a3d; }
    .btn:disabled { opacity: 0.5; cursor: wait; }
    .btn-primary { background: var(--accent); border-color: var(--accent); color: #fff; }
    .btn-primary:hover:not(:disabled) { background: var(--accent-hover); }
    .btn-ok { background: #15803d; border-color: #16a34a; color: #fff; }
    .btn-ok:hover:not(:disabled) { background: #166534; }
    .opts-row {
      display: flex;
      flex-wrap: wrap;
      gap: 14px;
      align-items: center;
      margin-top: 12px;
      padding-top: 10px;
      border-top: 1px solid var(--border);
      font-size: 12px;
      color: var(--muted);
    }
    .opts-row label { display: flex; align-items: center; gap: 6px; cursor: pointer; }
    .port-input {
      width: 90px;
      background: var(--bg);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 4px 8px;
      font-family: var(--mono);
      font-size: 12px;
    }
    table { width: 100%; border-collapse: collapse; margin-top: 8px; font-size: 13px; }
    th, td {
      padding: 8px 10px;
      border-bottom: 1px solid var(--border);
      text-align: left;
    }
    th { color: var(--muted); font-size: 11px; text-transform: uppercase; letter-spacing: 0.5px; }
    .status-dot {
      display: inline-block;
      width: 8px;
      height: 8px;
      border-radius: 50%;
      margin-right: 6px;
    }
    .st-ready { background: var(--ok); }
    .st-cf, .st-login { background: var(--warn); }
    .st-none { background: #4b5563; }
    .log-box {
      font-family: var(--mono);
      font-size: 12px;
      background: #090b0f;
      border: 1px solid var(--border);
      border-radius: 7px;
      padding: 10px 12px;
      color: #cbd5e1;
      max-height: 150px;
      overflow-y: auto;
      white-space: pre-wrap;
    }
    .progress-bar {
      height: 6px;
      background: var(--panel-2);
      border-radius: 999px;
      overflow: hidden;
      margin-top: 8px;
    }
    .progress-fill { height: 100%; background: var(--ok); transition: width 0.25s; }
  </style>
</head>
<body>
<div class="layout">
  <aside class="sidebar">
    <div class="brand">
      Chrome Multi-Account Wizard
      <small id="summaryStats">Загрузка профилей...</small>
      <div class="progress-bar"><div class="progress-fill" id="progressFill" style="width:0%"></div></div>
    </div>
    <div class="prof-list" id="profileList"></div>
  </aside>

  <main class="main">
    <section class="card">
      <div class="card-header">
        <div>
          <span class="step-badge" id="stepCounter">Профиль 1 / 16</span>
          <h1 id="currentName">—</h1>
          <div class="meta-row" id="currentMeta">—</div>
        </div>
        <div id="liveBadge"></div>
      </div>

      <div>
        <div style="font-size:12px; color:var(--muted); margin-bottom:6px;">
          Отметьте вкладки ИИ, которые нужно открыть для входа в этом профиле:
        </div>
        <div class="svc-grid" id="servicesGrid"></div>
      </div>

      <div class="actions">
        <button class="btn" id="btnPrev" onclick="goPrev()">← Назад</button>
        <button class="btn btn-primary" id="btnOpen" onclick="openSelectedBrowser()">1. Открыть браузер с вкладками</button>
        <button class="btn btn-ok" id="btnCheck" onclick="checkAndSave()">2. Проверить и сохранить куки</button>
        <button class="btn" id="btnNext" onclick="saveAndNext()">Сохранить и следующий →</button>
        <button class="btn" id="btnFocus" onclick="focusCurrentBrowser()">Поднять окно</button>
        <button class="btn" id="btnClose" onclick="closeCurrentBrowser()">Безопасно закрыть окно</button>
      </div>

      <div class="opts-row">
        <label><input type="checkbox" id="optAutoClose" checked /> Закрывать окно текущего профиля перед открытием следующего</label>
        <label><input type="checkbox" id="optSkipDone" /> Пропускать уже готовые</label>
        <label>CDP порт (свой Chrome / override): <input type="number" class="port-input" id="customPortInput" placeholder="авто" /></label>
      </div>
    </section>

    <section class="card">
      <div class="card-header">
        <strong style="font-size:14px;">Состояние вкладок и сохранённых кук</strong>
        <span class="meta-row" id="savedFilesMeta">auth_state.json ещё не сохранён</span>
      </div>
      <table>
        <thead>
          <tr><th>Сервис</th><th>Статус</th><th>Кук</th><th>Детали / открытый URL</th></tr>
        </thead>
        <tbody id="resultsBody">
          <tr><td colspan="4" style="color:var(--muted);">Откройте браузер, войдите в нужные аккаунты и нажмите «Проверить и сохранить куки».</td></tr>
        </tbody>
      </table>
    </section>

    <section class="card">
      <div style="font-size:12px; color:var(--muted); margin-bottom:6px;">Журнал мастера</div>
      <div class="log-box" id="logBox">Готов к работе. Выберите профиль и нажмите «1. Открыть браузер с вкладками».</div>
    </section>
  </main>
</div>

<script>
const state = {
  profiles: [],
  services: [],
  activeIdx: 0,
};

function appendLog(msg) {
  const box = document.getElementById("logBox");
  const ts = new Date().toLocaleTimeString();
  box.textContent += `\n[${ts}] ${msg}`;
  box.scrollTop = box.scrollHeight;
}

function selectedServiceIds() {
  return [...document.querySelectorAll("#servicesGrid input[type=checkbox]:checked")].map(el => el.value);
}

function customPortOrNull() {
  const raw = document.getElementById("customPortInput").value.trim();
  const num = parseInt(raw, 10);
  return Number.isFinite(num) && num > 1000 ? num : null;
}

function esc(s) {
  return String(s || "").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
}

async function refreshState(preserveSelection = true) {
  const prevId = preserveSelection && state.profiles[state.activeIdx] ? state.profiles[state.activeIdx].id : null;
  const res = await fetch("/api/wizard/state");
  const data = await res.json();
  state.profiles = data.profiles || [];
  state.services = data.services || [];

  if (prevId) {
    const idx = state.profiles.findIndex(p => p.id === prevId);
    if (idx >= 0) state.activeIdx = idx;
  }

  renderServicesGrid();
  renderProfileList();
  renderCurrentProfile();
}

function renderServicesGrid() {
  const grid = document.getElementById("servicesGrid");
  if (grid.children.length > 0) return;
  for (const s of state.services) {
    const lbl = document.createElement("label");
    lbl.className = "svc-check";
    lbl.innerHTML = `<input type="checkbox" value="${esc(s.id)}" ${s.default_enabled ? "checked" : ""}/> <span>${esc(s.name)}</span>`;
    grid.appendChild(lbl);
  }
}

function renderProfileList() {
  const list = document.getElementById("profileList");
  list.innerHTML = "";
  let doneCount = 0;

  state.profiles.forEach((p, idx) => {
    const readyCount = (p.ready_services || []).length;
    if (readyCount > 0) doneCount += 1;

    const btn = document.createElement("button");
    btn.className = "prof-item" + (idx === state.activeIdx ? " active" : "");
    btn.onclick = () => {
      state.activeIdx = idx;
      document.getElementById("customPortInput").value = "";
      renderProfileList();
      renderCurrentProfile();
    };

    let pillCls = "pill";
    let pillText = `${readyCount} серв.`;
    if (p.cdp_open) {
      pillCls = "pill live";
      pillText = `LIVE :${p.port}`;
    } else if (readyCount > 0) {
      pillCls = "pill ok";
      pillText = `OK (${readyCount})`;
    }

    btn.innerHTML = `
      <div>
        <div class="prof-title">${esc(p.name)}</div>
        <div class="prof-sub">${esc(p.email || p.id)}</div>
      </div>
      <span class="${pillCls}">${esc(pillText)}</span>
    `;
    list.appendChild(btn);
  });

  const total = state.profiles.length || 1;
  document.getElementById("summaryStats").textContent = `Проверено профилей: ${doneCount} / ${total}`;
  document.getElementById("progressFill").style.width = `${Math.round((doneCount / total) * 100)}%`;
}

function renderCurrentProfile() {
  const p = state.profiles[state.activeIdx];
  if (!p) return;

  document.getElementById("stepCounter").textContent = `Профиль ${state.activeIdx + 1} / ${state.profiles.length}`;
  document.getElementById("currentName").textContent = p.name;
  document.getElementById("currentMeta").textContent =
    `id: ${p.id} · email: ${p.email || "—"} · порт CDP: ${p.port} · папка: ${p.user_data_dir}`;
  document.getElementById("liveBadge").innerHTML = p.cdp_open
    ? `<span class="pill live">Chrome запущен (:${p.port})</span>`
    : `<span class="pill">Окно не запущено</span>`;

  const savedMeta = p.checked_at
    ? `Сохранено: ${new Date(p.checked_at).toLocaleString()} · всего кук: ${p.total_cookies || 0} · Cookies SQLite: ${Math.round((p.sqlite_bytes || 0) / 1024)} KB`
    : (p.has_cookies ? `На диске уже есть Cookies SQLite (~${Math.round((p.sqlite_bytes || 0)/1024)} KB)` : "Сессии ещё не проверялись");
  document.getElementById("savedFilesMeta").textContent = savedMeta;

  const tbody = document.getElementById("resultsBody");
  const svcMap = p.services || {};
  if (Object.keys(svcMap).length === 0) {
    tbody.innerHTML = `<tr><td colspan="4" style="color:var(--muted);">Нажмите «1. Открыть браузер с вкладками», войдите в аккаунты и нажмите «2. Проверить и сохранить куки».</td></tr>`;
    return;
  }
  tbody.innerHTML = "";
  for (const s of state.services) {
    const info = svcMap[s.id];
    if (!info) continue;
    const dotCls = info.status === "ready" ? "st-ready"
      : (info.status === "cloudflare" || info.status === "login_required" || info.status === "open_check") ? "st-login" : "st-none";
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td><strong>${esc(info.service)}</strong></td>
      <td><span class="status-dot ${dotCls}"></span>${esc(info.status)}</td>
      <td style="font-family:var(--mono);">${info.cookie_count ?? 0}</td>
      <td>${esc(info.detail)}${info.tab_url ? `<br><span class="prof-sub">${esc(info.tab_url)}</span>` : ""}</td>
    `;
    tbody.appendChild(tr);
  }
}

async function openSelectedBrowser() {
  const p = state.profiles[state.activeIdx];
  if (!p) return;
  const svcs = selectedServiceIds();
  if (!svcs.length) {
    appendLog("Выберите хотя бы один сервис.");
    return;
  }
  const btn = document.getElementById("btnOpen");
  btn.disabled = true;
  appendLog(`Открываю Chrome для '${p.name}' (${svcs.length} вкладок)...`);
  try {
    const res = await fetch("/api/wizard/open", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({ profile_id: p.id, service_ids: svcs, custom_port: customPortOrNull() }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Ошибка запуска");
    appendLog(`Chrome подтверждён (порт ${data.port}, вкладок: ${data.pages ?? svcs.length}, окно поднято: ${data.focused ? "да" : "проверьте панель задач"}). Войдите в аккаунты и нажмите «Проверить и сохранить куки».`);
    await refreshState();
  } catch (e) {
    appendLog(`Ошибка: ${e.message}`);
  } finally {
    btn.disabled = false;
  }
}

async function focusCurrentBrowser() {
  const p = state.profiles[state.activeIdx];
  if (!p) return;
  try {
    const res = await fetch("/api/wizard/focus", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({ profile_id: p.id, custom_port: customPortOrNull() }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Не удалось поднять окно");
    appendLog(`Окно '${p.name}' активировано (порт ${data.port}, вкладок: ${data.pages}).`);
  } catch (e) {
    appendLog(`Ошибка фокуса: ${e.message}`);
  }
}

async function checkAndSave() {
  const p = state.profiles[state.activeIdx];
  if (!p) return false;
  const btn = document.getElementById("btnCheck");
  btn.disabled = true;
  appendLog(`Проверяю открытые вкладки и сохраняю куки для '${p.name}'...`);
  try {
    const res = await fetch("/api/wizard/check", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        profile_id: p.id,
        service_ids: selectedServiceIds(),
        custom_port: customPortOrNull(),
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Ошибка проверки");
    appendLog(`Сохранено '${p.name}': готовых сервисов ${(data.ready_services || []).length}, всего кук ${data.total_cookies}.`);
    await refreshState();
    return true;
  } catch (e) {
    appendLog(`Ошибка проверки: ${e.message}`);
    return false;
  } finally {
    btn.disabled = false;
  }
}

async function closeCurrentBrowser() {
  const p = state.profiles[state.activeIdx];
  if (!p) return;
  await fetch("/api/wizard/close", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({ profile_id: p.id, custom_port: customPortOrNull() }),
  });
  appendLog(`Окно Chrome '${p.name}' закрыто с сохранением базы Cookies.`);
  await refreshState();
}

function goPrev() {
  if (state.activeIdx > 0) {
    state.activeIdx -= 1;
    document.getElementById("customPortInput").value = "";
    renderProfileList();
    renderCurrentProfile();
    appendLog(`Возврат к профилю: '${state.profiles[state.activeIdx].name}'.`);
  }
}

async function saveAndNext() {
  const p = state.profiles[state.activeIdx];
  if (!p) return;
  if (p.cdp_open || customPortOrNull() !== null) {
    const ok = await checkAndSave();
    if (ok && document.getElementById("optAutoClose").checked) {
      await closeCurrentBrowser();
    }
  }
  const skipDone = document.getElementById("optSkipDone").checked;
  let nextIdx = state.activeIdx + 1;
  while (nextIdx < state.profiles.length && skipDone && (state.profiles[nextIdx].ready_services || []).length > 0) {
    nextIdx += 1;
  }
  if (nextIdx >= state.profiles.length) {
    appendLog("Все профили пройдены! Манифест и куки готовы к работе в боте.");
    return;
  }
  state.activeIdx = nextIdx;
  renderProfileList();
  renderCurrentProfile();
  appendLog(`Переход к следующему профилю: '${state.profiles[nextIdx].name}'. Нажмите «1. Открыть браузер».`);
}

refreshState(false);
setInterval(() => refreshState(true), 5000);
</script>
</body>
</html>
"""


def create_wizard_app() -> FastAPI:
    app = FastAPI(title="Antigravity Chrome Auth Wizard")

    @app.get("/", response_class=HTMLResponse)
    async def index() -> str:
        return WIZARD_HTML

    @app.get("/api/wizard/state")
    async def wizard_state() -> dict[str, Any]:
        manifest_profiles = load_sessions_manifest().get("profiles", {})
        ports = [int(acc["port"]) for acc in CHROME_ACCOUNTS_POOL]
        port_status = await _probe_ports_concurrent(ports)
        profiles_out: list[dict[str, Any]] = []
        for acc in CHROME_ACCOUNTS_POOL:
            cdp_dir = Path(acc["direct_dir"]) if acc.get("direct_dir") else (CDP_PROFILES_ROOT / acc["id"])
            cookies_path = cdp_dir / "Default" / "Network" / "Cookies"
            sqlite_bytes = cookies_path.stat().st_size if cookies_path.is_file() else 0
            mentry = manifest_profiles.get(acc["id"], {})
            port_num = int(acc["port"])
            profiles_out.append(
                {
                    "id": acc["id"],
                    "name": acc["name"],
                    "email": acc.get("email", ""),
                    "dir": acc["dir"],
                    "port": port_num,
                    "user_data_dir": str(cdp_dir),
                    "cdp_open": port_status.get(port_num, False),
                    "has_cookies": sqlite_bytes > 24576,
                    "sqlite_bytes": mentry.get("sqlite_bytes", sqlite_bytes),
                    "total_cookies": mentry.get("total_cookies", 0),
                    "ready_services": mentry.get("ready_services", []),
                    "services": mentry.get("services", {}),
                    "checked_at": mentry.get("checked_at"),
                }
            )
        return {
            "profiles": profiles_out,
            "services": [
                {"id": s["id"], "name": s["name"], "url": s["url"], "default_enabled": s["default_enabled"]}
                for s in SERVICES_CATALOG
            ],
            "manifest_path": str(SESSIONS_MANIFEST_PATH),
        }

    @app.post("/api/wizard/open")
    async def wizard_open(payload: dict[str, Any]) -> dict[str, Any]:
        profile_id = str(payload.get("profile_id") or "")
        service_ids = payload.get("service_ids") or []
        custom_port = payload.get("custom_port")
        urls = [s["url"] for s in SERVICES_CATALOG if not service_ids or s["id"] in service_ids]
        try:
            return await launch_wizard_browser(profile_id, urls=urls, custom_port=custom_port)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/wizard/focus")
    async def wizard_focus(payload: dict[str, Any]) -> dict[str, Any]:
        profile_id = str(payload.get("profile_id") or "")
        custom_port = payload.get("custom_port")
        try:
            return await focus_wizard_browser(profile_id, custom_port=custom_port)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/wizard/check")
    async def wizard_check(payload: dict[str, Any]) -> dict[str, Any]:
        profile_id = str(payload.get("profile_id") or "")
        service_ids = payload.get("service_ids") or None
        custom_port = payload.get("custom_port")
        try:
            return await inspect_and_save_profile(
                profile_id,
                custom_port=custom_port,
                service_ids=service_ids,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/wizard/close")
    async def wizard_close(payload: dict[str, Any]) -> dict[str, Any]:
        profile_id = str(payload.get("profile_id") or "")
        custom_port = payload.get("custom_port")
        return await close_wizard_browser(profile_id, custom_port=custom_port)

    return app


def open_wizard_ui_window(url: str) -> None:
    """Open wizard UI in a visible Chrome --app window (no address bar), falling back to default browser."""
    if os.path.exists(CHROME_EXE):
        app_profile = CDP_PROFILES_ROOT / "_wizard_ui_window"
        app_profile.mkdir(parents=True, exist_ok=True)
        try:
            # Never set CREATE_NO_WINDOW on Chrome GUI window launch
            subprocess.Popen(
                [
                    CHROME_EXE,
                    f"--user-data-dir={app_profile}",
                    f"--app={url}",
                    "--window-size=1120,780",
                    "--new-window",
                    "--no-first-run",
                    "--no-default-browser-check",
                ],
            )
            return
        except Exception as exc:
            logger.warning("Failed launching Chrome app window: %s", exc)
    webbrowser.open(url)


def main() -> None:
    parser = argparse.ArgumentParser(description="Interactive Multi-Profile Chrome Auth Wizard")
    parser.add_argument("--port", type=int, default=0, help="Local UI port (auto if 0)")
    parser.add_argument("--no-browser", action="store_true", help="Start server without opening UI window")
    args = parser.parse_args()

    port = args.port or _find_free_port(8765)
    url = f"http://127.0.0.1:{port}/"
    logger.info("Starting Chrome Auth Wizard UI at %s", url)
    if not args.no_browser:
        threading.Timer(0.8, open_wizard_ui_window, args=[url]).start()

    uvicorn.run(create_wizard_app(), host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
