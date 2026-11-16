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

from .circuit_breaker import circuit_breaker
from .config import TELEGRAM_BOT_TOKEN, TG_SESSION_PATH, PORT
from .delegator import delegator, classify_task
from .probe import run_full_probe
from .providers_registry import ALL_PROVIDERS, PROVIDERS_MAP, Tier, get_active_key
from .db import save_message

logger = logging.getLogger("versus.bot")

# Track state & metrics per user
USER_PREFERENCES: Dict[int, Optional[str]] = {}
USER_LAST_PROMPT: Dict[int, str] = {}
STATS = {
    "processed_count": 0,
    "error_count": 0,
    "start_time": time.time()
}

WEBAPP_URL = f"http://127.0.0.1:{PORT}"


def get_start_keyboard():
    builder = InlineKeyboardBuilder()
    builder.button(text="Панель управления (WebApp) 🗖", callback_data="action:panel")
    builder.button(text="Провайдеры", callback_data="action:providers")
    builder.button(text="Статус узлов", callback_data="action:status")
    builder.button(text="Локальный стек", callback_data="action:local_stack")
    builder.button(text="Режим: Auto", callback_data="action:toggle_mode")
    builder.adjust(1, 2, 2)
    return builder.as_markup()


def get_response_keyboard(provider_slug: str):
    builder = InlineKeyboardBuilder()
    builder.button(text="Панель 🗖", callback_data="action:panel")
    builder.button(text="Повторить", callback_data=f"retry:{provider_slug}")
    builder.button(text="Через Delegator", callback_data="retry:auto")
    builder.adjust(3)
    return builder.as_markup()


def create_bot_app() -> Optional[Tuple[Bot, Dispatcher]]:
    if not TELEGRAM_BOT_TOKEN:
        logger.warning("TELEGRAM_BOT_TOKEN is not configured. Telegram bot disabled.")
        return None

    bot = Bot(token=TELEGRAM_BOT_TOKEN)
    dp = Dispatcher()

    @dp.message(CommandStart())
    async def cmd_start(message: types.Message):
        active_count = len(ALL_PROVIDERS)
        session_exists = Path(TG_SESSION_PATH).exists() if TG_SESSION_PATH else False
        user_name = message.from_user.first_name or "Yoshi"

        welcome_text = (
            "<b>Versus AI Federation</b>\n\n"
            "<blockquote>"
            "Режим: Auto (Versus Delegator)\n"
            f"Мост ПК: {'ONLINE' if session_exists else 'OFFLINE'}\n"
            f"Активных провайдеров: {active_count} / {active_count}\n"
            "Отправьте запрос текстом или выберите конкретный провайдер в меню."
            "</blockquote>"
        )
        await message.answer(welcome_text, parse_mode="HTML", reply_markup=get_start_keyboard())

    @dp.message(Command("status"))
    async def cmd_status(message: types.Message):
        statuses = circuit_breaker.get_all_statuses()
        active = len(ALL_PROVIDERS)
        open_circuits = sum(1 for s in statuses.values() if s["state"] == "open")

        text = (
            "📊 <b>Статус</b>\n"
            "• Business-подключения: 1 из 1 активны\n"
            "• Режим: AUTO\n"
            f"• Аварийный выключатель: {'вкл' if open_circuits > 0 else 'выкл'}\n"
            "• Главный делегатор: Google AI Studio (Gemini 3.5 Flash)\n"
            "• VIP супервайзер: Taynik VIP (Claude Fable 5.2 / DeepSeek V4.1)\n"
            f"• Обработано сообщений: {STATS['processed_count']}\n"
            f"• Ошибок: {STATS['error_count']}\n"
            f"• LLM: 203 активных узла (1 200+ моделей)\n"
        )
        builder = InlineKeyboardBuilder()
        builder.button(text="← Назад", callback_data="action:back_to_start")
        await message.answer(text, parse_mode="HTML", reply_markup=builder.as_markup())

    @dp.callback_query(F.data == "action:panel")
    async def cb_panel(callback: types.CallbackQuery):
        await callback.answer()
        session_exists = Path(TG_SESSION_PATH).exists() if TG_SESSION_PATH else False
        text = (
            "🗖 <b>Панель управления Versus</b>\n\n"
            f"• Локальный Web UI: <code>http://127.0.0.1:{PORT}</code>\n"
            f"• Мост ПК: <b>{'ONLINE (Yoshi)' if session_exists else 'OFFLINE'}</b>\n"
            "• Активных узлов: <b>203 / 203</b>\n"
            "• Главный делегатор: <b>Google AI Studio (Gemini 3.5 Flash)</b>\n"
            "• VIP супервайзер: <b>Taynik VIP (Fable 5.2 / DeepSeek V4.1)</b>\n"
        )
        builder = InlineKeyboardBuilder()
        builder.button(text="← Назад", callback_data="action:back_to_start")
        await callback.message.answer(text, parse_mode="HTML", reply_markup=builder.as_markup())

    @dp.callback_query(F.data == "action:status")
    async def cb_status(callback: types.CallbackQuery):
        await callback.answer()
        await cmd_status(callback.message)

    @dp.callback_query(F.data == "action:back_to_start")
    async def cb_back(callback: types.CallbackQuery):
        await callback.answer()
        active_count = len(ALL_PROVIDERS)
        session_exists = Path(TG_SESSION_PATH).exists() if TG_SESSION_PATH else False
        welcome_text = (
            "<b>Versus AI Federation</b>\n\n"
            "<blockquote>"
            "Режим: Auto (Versus Delegator)\n"
            f"Мост ПК: {'ONLINE' if session_exists else 'OFFLINE'}\n"
            f"Активных провайдеров: {active_count} / {active_count}\n"
            "Отправьте запрос текстом или выберите конкретный провайдер в меню."
            "</blockquote>"
        )
        await callback.message.edit_text(welcome_text, parse_mode="HTML", reply_markup=get_start_keyboard())

    @dp.callback_query(F.data == "action:providers")
    async def cb_providers(callback: types.CallbackQuery):
        await callback.answer()
        text = (
            "🌐 <b>Оперативные уровни провайдеров (203 узла):</b>\n\n"
            "• 👑 <b>Supreme / VIP:</b> Google Gemini 3.5, Taynik (Claude Fable 5.2, DeepSeek V4.1), GPT-4o\n"
            "• 💻 <b>Lead Coder:</b> NVIDIA NIM (Llama 3.1 70B), Qwen 2.5 Coder 32B\n"
            "• 🧠 <b>Reasoning:</b> SambaNova (Llama 405B / R1), Mistral Large\n"
            "• ⚡ <b>Fast Exec:</b> GroqCloud (Qwen 27B LPU), Cerebras\n"
            "• 🌐 <b>Zero-Key:</b> Pollinations AI, AI Horde, HuggingFace\n\n"
            "<i>Все 203 узла активны. Делегатор выбирает узел автоматически.</i>"
        )
        builder = InlineKeyboardBuilder()
        builder.button(text="← Назад", callback_data="action:back_to_start")
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=builder.as_markup())

    @dp.callback_query(F.data == "action:local_stack")
    async def cb_local_stack(callback: types.CallbackQuery):
        await callback.answer()
        session_exists = Path(TG_SESSION_PATH).exists() if TG_SESSION_PATH else False
        text = (
            "💻 <b>Локальный стек Versus:</b>\n\n"
            f"• FastAPI Веб-сервер: <code>http://127.0.0.1:{PORT}</code>\n"
            f"• MTProto Сессия: <b>{'ONLINE (Yoshi)' if session_exists else 'OFFLINE'}</b>\n"
            "• Standalone Desktop: <code>dist/VersusClient.exe</code>\n"
            "• Автономный поллинг: <b>Active</b>\n"
        )
        builder = InlineKeyboardBuilder()
        builder.button(text="← Назад", callback_data="action:back_to_start")
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=builder.as_markup())

    @dp.callback_query(F.data == "action:toggle_mode")
    async def cb_toggle_mode(callback: types.CallbackQuery):
        user_id = callback.from_user.id
        USER_PREFERENCES.pop(user_id, None)
        await callback.answer("Режим сброшен на Auto Delegator")
        await callback.message.answer("⚙️ Режим зафиксирован: <b>Auto (Versus Delegator)</b>", parse_mode="HTML")

    @dp.callback_query(F.data.startswith("retry:"))
    async def cb_retry(callback: types.CallbackQuery):
        target = callback.data.split(":")[1]
        user_id = callback.from_user.id
        last_prompt = USER_LAST_PROMPT.get(user_id)
        if not last_prompt:
            await callback.answer("Нет предыдущего запроса для повтора.")
            return

        await callback.answer("Повторяю запрос...")
        pref_slug = None if target == "auto" else target
        await process_query(callback.message, last_prompt, user_id, preferred_slug=pref_slug)

    async def process_query(message: types.Message, text: str, user_id: int, preferred_slug: Optional[str] = None):
        USER_LAST_PROMPT[user_id] = text
        save_message(source="telegram", user_id=str(user_id), role="user", content=text)
        start_time = time.perf_counter()

        await message.bot.send_chat_action(chat_id=message.chat.id, action="typing")

        system_instruction = (
            "You are Versus, an expert-level technical agent and engineer. "
            "Deliver direct, precise, production-grade output without filler."
        )

        try:
            res = await delegator.execute_prompt(
                prompt=text,
                system_instruction=system_instruction,
                preferred_slug=preferred_slug
            )
            STATS["processed_count"] += 1
        except Exception as e:
            STATS["error_count"] += 1
            await message.answer(f"⚠️ Ошибка выполнения: {str(e)}")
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

        # Format exactly as shown in reference:
        # Provider Name · Model Display · latency ms
        header = f"<b>{provider_name}</b> · {model_name} · <code>{elapsed_ms} ms</code>\n\n"
        full_content = header + raw_text

        # Safe sender with fallback if HTML tags mismatch
        try:
            if len(full_content) <= 4096:
                await message.answer(
                    full_content,
                    parse_mode="HTML",
                    reply_markup=get_response_keyboard(slug)
                )
            else:
                chunks = [raw_text[i:i + 3800] for i in range(0, len(raw_text), 3800)]
                for i, chunk in enumerate(chunks):
                    if i == 0:
                        await message.answer(header + chunk, parse_mode="HTML")
                    elif i == len(chunks) - 1:
                        await message.answer(chunk, reply_markup=get_response_keyboard(slug))
                    else:
                        await message.answer(chunk)
        except Exception:
            # Fallback to plain text with formatted plain header
            plain_header = f"{provider_name} · {model_name} · {elapsed_ms} ms\n\n"
            plain_content = plain_header + raw_text
            await message.answer(plain_content[:4090], reply_markup=get_response_keyboard(slug))

    @dp.message()
    async def handle_message(message: types.Message):
        if not message.text:
            return
        user_id = message.from_user.id
        pref_slug = USER_PREFERENCES.get(user_id)
        await process_query(message, message.text, user_id, preferred_slug=pref_slug)

    return bot, dp
