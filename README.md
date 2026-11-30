# Antigravity Telegram AI Hub Bot

Бесплатный Telegram-бот с умным роутером **Antigravity**, который анализирует задачу и отправляет её в:
- **Zero-key бесплатные нейросети** (Pollinations AI: OpenAI, Qwen-Coder, DeepSeek — работают сразу без ключей)
- **Китайские нейросети и провайдеры** (`ZhipuAI GLM-4-Flash`, `Qwen DashScope`, `DeepSeek`, `Kimi / Moonshot`, `SiliconFlow`, `Xiaomi MiMo`, `Kolibri`, `Munito`)
- **Бесплатные API-тиры** (`Google Gemini API`, `OpenRouter :free`, `Groq`, `Cerebras`, `GitHub Models`, `HuggingFace`)
- **Браузер на ноутбуке** (Playwright + ваш Chrome-профиль: `ChatGPT`, `Claude`, `Kimi`, `Qwen`, `DeepSeek`, `GLM`)
- **Локальные CLI и десктоп-инструменты** (`opencode`, `gemini` CLI, `Ollama`)

## 1. Быстрый старт (локально на ноутбуке)
```powershell
cd c:\Users\bereb\Downloads\testproject\ai_hub_bot
copy .env.example .env
```
1. Пропишите `TELEGRAM_BOT_TOKEN` в `.env` (или получите/создайте бота через свою MTProto-сессию):
   ```powershell
   # Посмотреть своих ботов в @BotFather
   python scripts/setup_bot_mtproto.py --list
   # Или создать нового бота и автоматически сохранить токен в .env
   python scripts/setup_bot_mtproto.py --create --name "Antigravity AI Hub" --username "my_agy_hub_bot"
   ```
2. (Опционально) Один раз войдите в аккаунты ChatGPT/Claude/Kimi/Qwen/DeepSeek/GLM в Chrome-профиле бота:
   ```powershell
   python scripts/login_chrome.py
   ```
3. Запустите бота:
   ```powershell
   python -m app.server
   ```

## 2. Бесплатный хостинг 24/7 (Koyeb / Render / Bothost) + мост к ноутбуку
1. Задеплойте папку `ai_hub_bot` на **Koyeb** (`koyeb.yaml`) или **Render** (`render.yaml`) — оба имеют бесплатный тариф и healthcheck `/health`.
2. На сервере установите `BOT_ROLE=cloud`, `TELEGRAM_BOT_TOKEN`, `BRIDGE_SECRET` и нужные бесплатные API-ключи.
3. Когда ноутбук включён и вы хотите, чтобы облачный бот мог также открывать Chrome / `opencode` / `gemini` на ноутбуке:
   - В `.env` на ноутбуке укажите `CLOUD_BRIDGE_URL=https://your-app.koyeb.app` и тот же `BRIDGE_SECRET`.
   - Запустите:
     ```powershell
     python scripts/laptop_worker.py
     ```

## 3. Тесты
```powershell
pytest -v
```
