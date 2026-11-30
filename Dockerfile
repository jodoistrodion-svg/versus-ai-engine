FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    sqlite3 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY anonbot_pkg ./anonbot_pkg
COPY smmbot_pkg ./smmbot_pkg
COPY stickerbot_pkg ./stickerbot_pkg
COPY versus_ai_engine ./versus_ai_engine
COPY data ./data
COPY bot.db ./bot.db
COPY scripts ./scripts

ENV BOT_ROLE=cloud
ENV BROWSER_ENABLED=false
ENV LOCAL_CLI_ENABLED=false
ENV PORT=8000

EXPOSE 8000

CMD ["sh", "-c", "uvicorn app.server:app --host 0.0.0.0 --port ${PORT:-8000}"]
