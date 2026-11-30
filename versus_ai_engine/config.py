import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BASE_DIR.parent

LOCAL_ENV = BASE_DIR / ".env"
ROOT_ENV = PROJECT_ROOT / ".env"

if LOCAL_ENV.exists():
    load_dotenv(LOCAL_ENV)
if ROOT_ENV.exists():
    load_dotenv(ROOT_ENV, override=False)

# Telegram Settings
TELEGRAM_BOT_TOKEN = os.getenv("VERSUS_BOT_TOKEN", "").strip()
TG_API_ID = int(os.getenv("TG_API_ID", "0")) if os.getenv("TG_API_ID", "0").isdigit() else 0
TG_API_HASH = os.getenv("TG_API_HASH", "")
TG_SESSION_PATH = os.getenv("TG_SESSION_PATH", str(PROJECT_ROOT / "data" / "user_session.session"))
ALLOWED_USER_IDS: set[int] = {
    int(x.strip())
    for x in os.getenv("ALLOWED_USER_IDS", "").split(",")
    if x.strip().isdigit()
}

# Server Settings
HOST = os.getenv("HOST", "0.0.0.0")
PORT = int(os.getenv("VERSUS_PORT", os.getenv("PORT", "8000")))
DEBUG = os.getenv("DEBUG", "false").lower() == "true"
VERSUS_PUBLIC_URL = os.getenv("VERSUS_PUBLIC_URL", "https://versus69.duckdns.org/hub").rstrip("/")
BRIDGE_SECRET = os.getenv("BRIDGE_SECRET", "").strip()

# Provider Keys & Endpoints (environment / encrypted Vault only)
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
CEREBRAS_API_KEY = os.getenv("CEREBRAS_API_KEY", "")
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "")
TAYNIK_API_KEY = os.getenv("TAYNIK_API_KEY", "")
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "")
ZHIPU_API_KEY = os.getenv("ZHIPU_API_KEY", "")
QWEN_API_KEY = os.getenv("QWEN_API_KEY", "")
SILICONFLOW_API_KEY = os.getenv("SILICONFLOW_API_KEY", "")
KOLIBRI_API_KEY = os.getenv("KOLIBRI_API_KEY", "")
KOLIBRI_BASE_URL = os.getenv("KOLIBRI_BASE_URL", "")
MUNITO_API_KEY = os.getenv("MUNITO_API_KEY", "")
MUNITO_BASE_URL = os.getenv("MUNITO_BASE_URL", "https://api.munito.ai/v1")
INCEPTION_API_KEY = os.getenv("INCEPTION_API_KEY", "")
INCEPTION_BASE_URL = os.getenv("INCEPTION_BASE_URL", "")
TOKENHARBOR_API_KEY = os.getenv("TOKENHARBOR_API_KEY", "")
TOKENHARBOR_BASE_URL = os.getenv("TOKENHARBOR_BASE_URL", "")
HF_API_KEY = os.getenv("HF_API_KEY", "")
MISTRAL_API_KEY = os.getenv("MISTRAL_API_KEY", "")
COHERE_API_KEY = os.getenv("COHERE_API_KEY", "")
TOGETHER_API_KEY = os.getenv("TOGETHER_API_KEY", "")
FIREWORKS_API_KEY = os.getenv("FIREWORKS_API_KEY", "")
SAMBANOVA_API_KEY = os.getenv("SAMBANOVA_API_KEY", "")

# Circuit Breaker defaults
CIRCUIT_FAILURE_THRESHOLD = int(os.getenv("CIRCUIT_FAILURE_THRESHOLD", "3"))
CIRCUIT_RECOVERY_TIME = int(os.getenv("CIRCUIT_RECOVERY_TIME", "60"))
REQUEST_TIMEOUT_SECONDS = float(os.getenv("REQUEST_TIMEOUT_SECONDS", "35.0"))
