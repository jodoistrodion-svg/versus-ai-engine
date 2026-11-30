from __future__ import annotations
import asyncio
import html
import logging
import time
from typing import Dict, Optional, Tuple
from pathlib import Path

from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command, CommandStart
from aiogram.utils.keyboard import InlineKeyboardBuilder

import re
from .circuit_breaker import circuit_breaker
from .config import ALLOWED_USER_IDS, TELEGRAM_BOT_TOKEN, VERSUS_PUBLIC_URL
from .delegator import delegator
from .providers_registry import ALL_PROVIDERS, PROVIDERS_MAP, get_active_key
from .db import save_message

logger = logging.getLogger("versus.bot")

MAX_TRACKED_USERS = 2000
USER_PREFERENCES: Dict[int, Optional[str]] = {}
USER_LAST_PROMPT: Dict[int, str] = {}
STATS = {
    "processed_count": 0,
    "error_count": 0,
    "start_time": time.time()
}

_TAG_RE = re.compile(r"<[^>]+>")


def _is_authorized(user_id: Optional[int]) -> bool:
    if not user_id or not ALLOWED_USER_IDS:
        return False
    return user_id in ALLOWED_USER_IDS


def _configured_providers():
    return [p for p in ALL_PROVIDERS if p.requires_key and get_active_key(p)]


def _set_last_prompt(user_id: int, prompt: str):
    if len(USER_LAST_PROMPT) >= MAX_TRACKED_USERS and user_id not in USER_LAST_PROMPT:
        oldest = next(iter(USER_LAST_PROMPT))
        USER_LAST_PROMPT.pop(oldest, None)
    USER_LAST_PROMPT[user_id] = prompt


def get_start_keyboard():
    builder = InlineKeyboardBuilder()
    builder.button(text="Веб-панель Versus", url=VERSUS_PUBLIC_URL)
    builder.button(text="Провайдеры", callback_data="action:providers")
    builder.button(text="Статус узлов", callback_data="action:status")
    builder.button(text="История", callback_data="action:local_stack")
    builder.button(text="Режим: Auto", callback_data="action:toggle_mode")
    builder.adjust(1, 2, 2)
    return builder.as_markup()


def get_response_keyboard(provider_slug: str):
    builder = InlineKeyboardBuilder()
    builder.button(text="Повторить", callback_data=f"retry:{provider_slug}")
    builder.button(text="Через Delegator", callback_data="retry:auto")
    builder.adjust(2)
    return builder.as_markup()


def _build_welcome_text() -> str:
    configured = _configured_providers()
    healthy = sum(1 for p in configured if circuit_breaker.can_execute(p.slug))
    return (
        "<b>Versus AI Mesh</b>\n\n"
        "<blockquote>"
        "Режим: Auto (Smart Failover)\n"
        f"Активных ключей: {healthy} из {len(configured)} настроенных (каталог: {len(ALL_PROVIDERS)})\n"
        "Отправьте запрос текстом или выберите действие в меню."
        "</blockquote>"
    )


def _build_status_text() -> str:
    statuses = circuit_breaker.get_all_statuses()
    configured = _configured_providers()
    open_circuits = sum(1 for s in statuses.values() if s["state"] == "open")
    uptime_min = int((time.time() - STATS["start_time"]) // 60)
    return (
        "📊 <b>Статус Versus AI Mesh</b>\n"
        f"• Реестр провайдеров: <b>{len(ALL_PROVIDERS)}</b>\n"
        f"• С настроенным ключом: <b>{len(configured)}</b>\n"
        f"• Открытых circuit breaker: <b>{open_circuits}</b>\n"
        f"• Обработано запросов: <b>{STATS['processed_count']}</b>\n"
        f"• Ошибок: <b>{STATS['error_count']}</b>\n"
        f"• Аптайм: <b>{uptime_min} мин</b>"
    )


async def _send_html_chunked(
    message: types.Message,
    header_html: str,
    body_text: str,
    reply_markup=None,
):
    escaped_body = html.escape(body_text)
    full_html = header_html + escaped_body
    if len(full_html) <= 4096:
        try:
            await message.answer(full_html, parse_mode="HTML", reply_markup=reply_markup)
            return
        except Exception:
            pass

    max_chunk = max(500, 4000 - len(header_html))
    chunks = [body_text[i:i + max_chunk] for i in range(0, len(body_text), max_chunk)] or [""]
    for i, chunk in enumerate(chunks):
        prefix = header_html if i == 0 else ""
        markup = reply_markup if i == len(chunks) - 1 else None
        html_part = prefix + html.escape(chunk)
        try:
            await message.answer(html_part, parse_mode="HTML", reply_markup=markup)
        except Exception:
            plain = _TAG_RE.sub("", prefix) + chunk
            await message.answer(plain[:4096], reply_markup=markup)


def create_bot_app() -> Optional[Tuple[Bot, Dispatcher]]:
    if not TELEGRAM_BOT_TOKEN:
        logger.warning("VERSUS_BOT_TOKEN is not configured. Telegram bot disabled.")
        return None

    bot = Bot(token=TELEGRAM_BOT_TOKEN)
    dp = Dispatcher()

    @dp.message(CommandStart())
    async def cmd_start(message: types.Message):
        uid = message.from_user.id if message.from_user else None
        if not _is_authorized(uid):
            await message.answer("⛔ Доступ ограничен.")
            return
        await message.answer(_build_welcome_text(), parse_mode="HTML", reply_markup=get_start_keyboard())

    @dp.message(Command("status"))
    async def cmd_status(message: types.Message):
        uid = message.from_user.id if message.from_user else None
        if not _is_authorized(uid):
            await message.answer("⛔ Доступ ограничен.")
            return
        builder = InlineKeyboardBuilder()
        builder.button(text="← Назад", callback_data="action:back_to_start")
        await message.answer(_build_status_text(), parse_mode="HTML", reply_markup=builder.as_markup())

    @dp.callback_query(F.data == "action:status")
    async def cb_status(callback: types.CallbackQuery):
        if not _is_authorized(callback.from_user.id):
            await callback.answer("Доступ запрещён.", show_alert=True)
            return
        await callback.answer()
        builder = InlineKeyboardBuilder()
        builder.button(text="← Назад", callback_data="action:back_to_start")
        await callback.message.edit_text(_build_status_text(), parse_mode="HTML", reply_markup=builder.as_markup())

    @dp.callback_query(F.data == "action:back_to_start")
    async def cb_back(callback: types.CallbackQuery):
        if not _is_authorized(callback.from_user.id):
            await callback.answer("Доступ запрещён.", show_alert=True)
            return
        await callback.answer()
        await callback.message.edit_text(_build_welcome_text(), parse_mode="HTML", reply_markup=get_start_keyboard())

    @dp.callback_query(F.data == "action:providers")
    async def cb_providers(callback: types.CallbackQuery):
        if not _is_authorized(callback.from_user.id):
            await callback.answer("Доступ запрещён.", show_alert=True)
            return
        await callback.answer()
        configured = _configured_providers()
        lines = []
        for p in configured[:12]:
            st = circuit_breaker.get_stats(p.slug).state.value
            lines.append(f"• <b>{html.escape(p.name)}</b> (<code>{html.escape(p.default_model)}</code>) — {st}")
        if not lines:
            lines.append("• Нет активных API-ключей, используется fallback Pollinations AI")
        text = (
            f"🌐 <b>Активные провайдеры ({len(configured)} из {len(ALL_PROVIDERS)}):</b>\n\n"
            + "\n".join(lines)
        )
        builder = InlineKeyboardBuilder()
        builder.button(text="← Назад", callback_data="action:back_to_start")
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=builder.as_markup())

    @dp.callback_query(F.data == "action:local_stack")
    async def cb_local_stack(callback: types.CallbackQuery):
        if not _is_authorized(callback.from_user.id):
            await callback.answer("Доступ запрещён.", show_alert=True)
            return
        await callback.answer()
        text = (
            "💻 <b>Конфигурация Versus:</b>\n\n"
            f"• Web UI: <code>{html.escape(VERSUS_PUBLIC_URL)}</code>\n"
            f"• Провайдеров в каталоге: <b>{len(ALL_PROVIDERS)}</b>\n"
            f"• Настроено ключей: <b>{len(_configured_providers())}</b>\n"
            "• Режим работы: <b>Cloud Polling</b>"
        )
        builder = InlineKeyboardBuilder()
        builder.button(text="← Назад", callback_data="action:back_to_start")
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=builder.as_markup())

    @dp.callback_query(F.data == "action:toggle_mode")
    async def cb_toggle_mode(callback: types.CallbackQuery):
        user_id = callback.from_user.id
        if not _is_authorized(user_id):
            await callback.answer("Доступ запрещён.", show_alert=True)
            return
        USER_PREFERENCES.pop(user_id, None)
        await callback.answer("Режим сброшен на Auto Delegator")
        await callback.message.answer("⚙️ Режим зафиксирован: <b>Auto (Smart Failover)</b>", parse_mode="HTML")

    @dp.callback_query(F.data.startswith("retry:"))
    async def cb_retry(callback: types.CallbackQuery):
        user_id = callback.from_user.id
        if not _is_authorized(user_id):
            await callback.answer("Доступ запрещён.", show_alert=True)
            return
        target = callback.data.split(":", 1)[1]
        if target != "auto" and target not in PROVIDERS_MAP:
            await callback.answer("Неизвестный провайдер.", show_alert=True)
            return
        last_prompt = USER_LAST_PROMPT.get(user_id)
        if not last_prompt:
            await callback.answer("Нет предыдущего запроса для повтора.", show_alert=True)
            return

        await callback.answer("Повторяю запрос...")
        pref_slug = None if target == "auto" else target
        await process_query(callback.message, last_prompt, user_id, preferred_slug=pref_slug)

    async def process_query(message: types.Message, text: str, user_id: int, preferred_slug: Optional[str] = None):
        _set_last_prompt(user_id, text)
        save_message(source="telegram", user_id=str(user_id), role="user", content=text)
        start_time = time.perf_counter()

        await message.bot.send_chat_action(chat_id=message.chat.id, action="typing")

        system_instruction = (
            "You are Versus, an expert technical assistant. "
            "Deliver direct, accurate, working answers without filler."
        )

        try:
            res = await delegator.execute_prompt(
                prompt=text,
                system_instruction=system_instruction,
                preferred_slug=preferred_slug,
                client_env="cloud",
            )
            STATS["processed_count"] += 1
        except Exception as exc:
            STATS["error_count"] += 1
            await message.answer(f"⚠️ Ошибка выполнения: {html.escape(str(exc))}", parse_mode="HTML")
            return

        elapsed_ms = int((time.perf_counter() - start_time) * 1000)
        provider_name = res.get("provider", "Unknown")
        model_name = res.get("model", "default")
        slug = res.get("slug", "auto")
        raw_text = res.get("text", "")

        save_message(
            source="telegram",
            user_id=str(user_id),
            role="assistant",
            content=raw_text,
            provider=provider_name,
            model=model_name,
            latency_ms=elapsed_ms
        )

        header = (
            f"<b>{html.escape(provider_name)}</b> · "
            f"<code>{html.escape(model_name)}</code> · "
            f"<code>{elapsed_ms} ms</code>\n\n"
        )
        await _send_html_chunked(message, header, raw_text, reply_markup=get_response_keyboard(slug))

    @dp.message()
    async def handle_message(message: types.Message):
        uid = message.from_user.id if message.from_user else None
        if not _is_authorized(uid):
            await message.answer("⛔ Доступ ограничен.")
            return
        if not message.text:
            return
        pref_slug = USER_PREFERENCES.get(uid)
        await process_query(message, message.text, uid, preferred_slug=pref_slug)

    return bot, dp
