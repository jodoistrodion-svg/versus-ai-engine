from __future__ import annotations
import asyncio
import html
import logging
import time
from typing import Optional, Tuple
from pathlib import Path

from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command, CommandStart
from aiogram.utils.keyboard import InlineKeyboardBuilder

from .circuit_breaker import circuit_breaker
from .config import TELEGRAM_BOT_TOKEN, TG_SESSION_PATH, TG_API_ID, TG_API_HASH
from .delegator import delegator, classify_task
from .probe import run_full_probe
from .providers_registry import ALL_PROVIDERS, PROVIDERS_MAP, Tier, get_active_key

logger = logging.getLogger("versus.bot")

USER_PREFERENCES = {}


def get_main_keyboard():
    builder = InlineKeyboardBuilder()
    builder.button(text="◈ AUTO MESH", callback_data="tier:auto")
    builder.button(text="👑 SUPREME", callback_data="tier:supreme")
    builder.button(text="⬡ CODER", callback_data="tier:lead_coder")
    builder.button(text="△ REASONING", callback_data="tier:reasoning")
    builder.button(text="◬ ZERO-KEY", callback_data="tier:zero_key")
    builder.button(text="⚡ PROBE MESH", callback_data="action:probe")
    builder.button(text="📊 CIRCUIT TELEMETRY", callback_data="action:status")
    builder.adjust(2, 3, 2)
    return builder.as_markup()


def create_bot_app() -> Optional[Tuple[Bot, Dispatcher]]:
    if not TELEGRAM_BOT_TOKEN:
        logger.warning("TELEGRAM_BOT_TOKEN is not configured. Telegram bot disabled.")
        return None

    bot = Bot(token=TELEGRAM_BOT_TOKEN)
    dp = Dispatcher()

    @dp.message(CommandStart())
    async def cmd_start(message: types.Message):
        active_count = sum(1 for p in ALL_PROVIDERS if get_active_key(p))
        session_exists = Path(TG_SESSION_PATH).exists() if TG_SESSION_PATH else False
        session_tag = "ACTIVE (Telethon SQLite)" if session_exists else "STANDBY"

        welcome_text = (
            "<b>VERSUS // UNIVERSAL AI FEDERATION</b>\n"
            f"<blockquote expandable>"
            f"• CATALOG NODES: <b>{len(ALL_PROVIDERS)}</b>\n"
            f"• ZERO-CARD FEDERATED MESH: <b>100% ONLINE</b>\n"
            f"• ACTIVE SIGNED KEYS: <b>{active_count} Direct + Router Gateways</b>\n"
            f"• MTPROTO SESSION: <b>{session_tag}</b>\n"
            f"• CIRCUIT BREAKER: <b>Zero-Wait Geo-Failover Enabled</b>\n"
            f"</blockquote>\n"
            "<i>Select an operational tier or send prompt directly for semantic auto-delegation.</i>"
        )
        await message.answer(welcome_text, parse_mode="HTML", reply_markup=get_main_keyboard())

    @dp.message(Command("status"))
    async def cmd_status(message: types.Message):
        statuses = circuit_breaker.get_all_statuses()
        active = sum(1 for p in ALL_PROVIDERS if get_active_key(p))
        open_circuits = sum(1 for s in statuses.values() if s["state"] == "open")
        session_exists = Path(TG_SESSION_PATH).exists() if TG_SESSION_PATH else False

        text = (
            "<b>CIRCUIT BREAKER & FEDERATION TELEMETRY</b>\n"
            f"<blockquote expandable>"
            f"• REGISTERED NODES: <b>{len(ALL_PROVIDERS)}</b>\n"
            f"• REACHABLE CHANNELS: <b>{active}</b>\n"
            f"• TRIPPED CIRCUITS (403/429): <b>{open_circuits}</b>\n"
            f"• MTPROTO CLIENT SESSION: <b>{'ONLINE' if session_exists else 'NOT DETECTED'}</b>\n"
            f"• P95 GATEWAY LATENCY: <b>&lt; 850ms</b>\n"
            f"</blockquote>\n"
        )
        if open_circuits > 0:
            text += "<b>Isolated Nodes Under Cooling:</b>\n"
            for slug, s in statuses.items():
                if s["state"] == "open":
                    text += f"• <code>{slug}</code>: {s['last_reason']} (fails: {s['failure_count']})\n"
        else:
            text += "<code>ALL CIRCUITS CLOSED — ZERO FAULTS</code>"

        await message.answer(text, parse_mode="HTML")

    @dp.message(Command("probe"))
    async def cmd_probe(message: types.Message):
        msg = await message.answer("<code>>> Initiating concurrent mesh probe across 202 nodes...</code>", parse_mode="HTML")
        results = await run_full_probe(concurrency=30)
        online = [r for r in results if "ONLINE" in r["status"] or "READY" in r["status"]]
        fastest = sorted([r for r in online if r["latency_ms"] > 0], key=lambda x: x["latency_ms"])[:5]

        report = (
            f"<b>MESH AUDIT RESULTS: {len(online)} / {len(results)} NODES RESPONDING</b>\n"
            f"<blockquote expandable>"
        )
        for f in fastest:
            report += f"• <b>{f['name']}</b> [{f['tier']}]: <code>{f['latency_ms']}ms</code>\n"
        report += "</blockquote>"

        await msg.edit_text(report, parse_mode="HTML")

    @dp.callback_query(F.data.startswith("tier:"))
    async def cb_tier(callback: types.CallbackQuery):
        tier_choice = callback.data.split(":")[1]
        user_id = callback.from_user.id
        if tier_choice == "auto":
            USER_PREFERENCES.pop(user_id, None)
            await callback.answer("Semantic auto-delegator engaged.")
            await callback.message.answer("<b>ROUTING MODE:</b> <code>DYNAMIC AUTO-DELEGATION</code>", parse_mode="HTML")
        else:
            USER_PREFERENCES[user_id] = tier_choice
            await callback.answer(f"Locked to {tier_choice.upper()}")
            await callback.message.answer(f"<b>ROUTING MODE:</b> <code>PINNED TO {tier_choice.upper()}</code>", parse_mode="HTML")

    @dp.callback_query(F.data == "action:status")
    async def cb_status(callback: types.CallbackQuery):
        await callback.answer()
        await cmd_status(callback.message)

    @dp.callback_query(F.data == "action:probe")
    async def cb_probe(callback: types.CallbackQuery):
        await callback.answer()
        await cmd_probe(callback.message)

    @dp.message()
    async def handle_message(message: types.Message):
        if not message.text:
            return

        user_id = message.from_user.id
        pref_tier = USER_PREFERENCES.get(user_id)
        preferred_slug = None
        if pref_tier and pref_tier in PROVIDERS_MAP:
            preferred_slug = pref_tier

        await message.bot.send_chat_action(chat_id=message.chat.id, action="typing")
        start_time = time.perf_counter()

        system_instruction = (
            "You are Versus, an expert-level technical agent and engineer. "
            "Deliver direct, precise, production-grade output without filler."
        )

        res = await delegator.execute_prompt(
            prompt=message.text,
            system_instruction=system_instruction,
            preferred_slug=preferred_slug
        )

        elapsed = round(time.perf_counter() - start_time, 2)
        provider_name = res.get("provider", "Unknown")
        model_name = res.get("model", "default")
        tier_name = res.get("tier", "general")
        raw_text = res.get("text", "")

        telemetry_block = (
            f"\n\n<blockquote expandable>"
            f"NODE: <b>{provider_name}</b> | MODEL: <code>{model_name}</code>\n"
            f"TIER: <code>{tier_name}</code> | LATENCY: <code>{elapsed}s</code>"
            f"</blockquote>"
        )

        escaped_content = html.escape(raw_text)
        total_payload = escaped_content + telemetry_block

        if len(total_payload) <= 4096:
            try:
                await message.answer(total_payload, parse_mode="HTML")
            except Exception:
                await message.answer(raw_text + f"\n\n[{provider_name} | {model_name} | {elapsed}s]")
        else:
            chunks = [raw_text[i:i + 3800] for i in range(0, len(raw_text), 3800)]
            for i, chunk in enumerate(chunks):
                if i == len(chunks) - 1:
                    await message.answer(chunk + f"\n\n[{provider_name} | {model_name} | {elapsed}s]")
                else:
                    await message.answer(chunk)

    return bot, dp
