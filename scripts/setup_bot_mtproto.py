"""
Use your existing Telethon MTProto session to list existing bots or create a new bot
via @BotFather and automatically save TELEGRAM_BOT_TOKEN into .env.

Usage:
  python scripts/setup_bot_mtproto.py --list
  python scripts/setup_bot_mtproto.py --create --name "Antigravity AI Hub" --username "my_agy_hub_bot"
"""
from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
from pathlib import Path
from dotenv import load_dotenv
from telethon import TelegramClient

TOKEN_RE = re.compile(r"\b(\d{8,12}:[A-Za-z0-9_-]{30,50})\b")


def update_env_token(env_path: Path, token: str) -> None:
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    updated = False
    new_lines = []
    for line in lines:
        if line.startswith("TELEGRAM_BOT_TOKEN="):
            new_lines.append(f"TELEGRAM_BOT_TOKEN={token}")
            updated = True
        else:
            new_lines.append(line)
    if not updated:
        new_lines.append(f"TELEGRAM_BOT_TOKEN={token}")
    env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")


async def run_botfather(args: argparse.Namespace) -> int:
    load_dotenv()
    api_id = int(args.api_id or os.environ.get("TG_API_ID", "0"))
    api_hash = (args.api_hash or os.environ.get("TG_API_HASH", "")).strip()
    session_path = args.session or os.environ.get("TG_SESSION_PATH", "../smmbot/user_session")

    if not api_id or not api_hash:
        print("Error: TG_API_ID and TG_API_HASH must be set in .env or passed via flags.")
        return 1

    client = TelegramClient(session_path, api_id, api_hash)
    await client.connect()
    if not await client.is_user_authorized():
        print(f"Error: MTProto session '{session_path}' is not authorized.")
        await client.disconnect()
        return 1

    me = await client.get_me()
    print(f"Connected as: {me.first_name} (@{me.username}, id={me.id})")

    botfather = await client.get_entity("BotFather")

    if args.list:
        await client.send_message(botfather, "/mybots")
        await asyncio.sleep(2.5)
        msgs = await client.get_messages(botfather, limit=3)
        for m in msgs:
            if m.text:
                print("--- @BotFather ---")
                print(m.text)
                if m.reply_markup and hasattr(m.reply_markup, "rows"):
                    btns = [b.text for row in m.reply_markup.rows for b in row.buttons]
                    print("Buttons:", btns)
        await client.disconnect()
        return 0

    if args.create:
        if not args.name or not args.username:
            print("Error: --name and --username are required with --create")
            await client.disconnect()
            return 1
        await client.send_message(botfather, "/newbot")
        await asyncio.sleep(2.0)
        await client.send_message(botfather, args.name)
        await asyncio.sleep(2.0)
        await client.send_message(botfather, args.username)
        await asyncio.sleep(3.0)

        msgs = await client.get_messages(botfather, limit=2)
        for m in msgs:
            if m.text:
                print("--- @BotFather ---")
                print(m.text)
                match = TOKEN_RE.search(m.text)
                if match:
                    token = match.group(1)
                    env_file = Path(__file__).resolve().parent.parent / ".env"
                    update_env_token(env_file, token)
                    print(f"\nSaved TELEGRAM_BOT_TOKEN to {env_file}")
                    await client.disconnect()
                    return 0
        print("Could not extract token automatically. Check @BotFather output above.")
        await client.disconnect()
        return 2

    await client.disconnect()
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="MTProto @BotFather helper")
    parser.add_argument("--list", action="store_true", help="List bots in @BotFather")
    parser.add_argument("--create", action="store_true", help="Create a new bot via @BotFather")
    parser.add_argument("--name", default="", help="Display name for new bot")
    parser.add_argument("--username", default="", help="Username ending in _bot")
    parser.add_argument("--api-id", type=int, default=0)
    parser.add_argument("--api-hash", default="")
    parser.add_argument("--session", default="")
    args = parser.parse_args()
    if not args.list and not args.create:
        parser.print_help()
        sys.exit(1)
    sys.exit(asyncio.run(run_botfather(args)))


if __name__ == "__main__":
    main()
