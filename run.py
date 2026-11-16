import asyncio
import logging
import sys
import uvicorn

from versus_ai_engine.bot import create_bot_app
from versus_ai_engine.config import HOST, PORT, TELEGRAM_BOT_TOKEN
from versus_ai_engine.server import app

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)]
)
logger = logging.getLogger("versus.main")


async def main():
    logger.info("Initializing Versus Multi-Agent Engine...")

    config = uvicorn.Config(app=app, host=HOST, port=PORT, log_level="info")
    server = uvicorn.Server(config)

    tasks = [asyncio.create_task(server.serve())]

    bot_app = create_bot_app()
    if bot_app:
        bot, dp = bot_app
        logger.info("Starting Telegram Bot auto-reconnecting polling loop...")

        async def poll_with_reconnect():
            while True:
                try:
                    await dp.start_polling(bot, handle_signals=False)
                except Exception as e:
                    logger.warning(f"Telegram polling transient network drop: {e}. Auto-reconnecting in 3s...")
                    await asyncio.sleep(3)

        tasks.append(asyncio.create_task(poll_with_reconnect()))
    else:
        logger.info("Telegram Bot token not provided or empty; running Web/REST API only.")

    logger.info(f"Versus Engine running at http://{HOST}:{PORT}")
    try:
        await asyncio.gather(*tasks)
    except (asyncio.CancelledError, KeyboardInterrupt):
        logger.info("Shutting down Versus Engine...")


if __name__ == "__main__":
    asyncio.run(main())
