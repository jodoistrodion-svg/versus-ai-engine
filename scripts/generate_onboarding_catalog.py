import os
import sys

base_dir = r"C:\Users\bereb\Downloads\testproject\ai_hub_bot"
sys.path.insert(0, base_dir)

from versus_ai_engine.providers_registry import ALL_PROVIDERS, Tier, Protocol, get_active_key

# Categorization heuristics:
# Priority A: Free tier, immediate signup & API key generation without credit card / billing
# Priority B: Free tier, requires Email / Phone / SMS or OAuth confirmation
# Priority C: Organization verification, waitlist, or enterprise manual review
# Priority D: Strictly paid / credit card billing required (OpenAI, Anthropic, AWS, etc.)

PRIORITY_A_SLUGS = {
    "cerebras", "sambanova", "siliconflow", "zhipu_ai", "modelscope",
    "deepinfra", "opencode_console", "chutes_ai", "together_ai",
    "featherless", "arli_ai", "kluster_ai", "groqcloud", "pollinations_ai",
    "huggingface", "ai_horde", "zukijourney", "zerolimitai", "voidai",
    "electronhub", "shuttleai", "freerouter", "token_harbor", "munito_ai",
    "inception_ai", "kolibri_ai", "puter_js", "g4f_gpt4free", "websim_ai",
    "bolt_new", "itsfree_ai", "freellm_net", "duckduckgo_ai", "blackbox_ai",
    "phind", "jina_ai", "akash_chat", "gaianet", "morpheus_ai", "ollama_cloud"
}

PRIORITY_C_SLUGS = {
    "baseten", "modal", "infermatic_ai", "coarena", "unify_ai", "portkey",
    "martian", "modelrouter", "nebius_ai_studio", "scaleway_ai", "ovhcloud_ai",
    "replicate", "lamini", "aleph_alpha", "ai21_labs", "writer_com"
}

PRIORITY_D_SLUGS = {
    "openai", "anthropic", "perplexity", "cohere", "mistral_ai",
    "azure_openai", "aws_bedrock", "google_vertex", "anyscale",
    "deepseek_official", "voyage_ai", "upstage"
}

catalog_code = '''from __future__ import annotations
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional


class PriorityGroup(str, Enum):
    A = "A"  # Instant Free / No CC / Direct API Key
    B = "B"  # Free Tier / Requires Email, Phone or OAuth confirmation
    C = "C"  # Organization / Waitlist / Enterprise Approval
    D = "D"  # Paid Only / Strict Credit Card Billing Required


@dataclass
class OnboardingProviderMeta:
    id: int
    name: str
    slug: str
    website: str
    signup_url: str
    api_keys_url: str
    docs_url: str
    auth_type: str
    priority: PriorityGroup
    free_tier: bool
    free_credits_desc: str
    required_actions: List[str]
    default_model: str
    supported_models: List[str] = field(default_factory=list)


ONBOARDING_CATALOG: Dict[str, OnboardingProviderMeta] = {
'''

for p in ALL_PROVIDERS:
    # Determine priority
    slug = p.slug
    domain = p.domain
    if slug in PRIORITY_A_SLUGS:
        prio = "PriorityGroup.A"
        req_actions = '["OPEN_SIGNUP", "SUBMIT_REGISTRATION", "CREATE_API_KEY", "VERIFY_ENDPOINT"]'
        credits_desc = "Бесплатные токены / лимиты по RPM без ввода карты"
    elif slug in PRIORITY_C_SLUGS:
        prio = "PriorityGroup.C"
        req_actions = '["OPEN_SIGNUP", "VERIFY_ORGANIZATION", "REQUEST_APPROVAL", "CREATE_API_KEY"]'
        credits_desc = "Требуется верификация организации или одобрение аккаунта"
    elif slug in PRIORITY_D_SLUGS or (not p.free_tier and p.requires_key):
        prio = "PriorityGroup.D"
        req_actions = '["BILLING_CONFIRMATION_REQUIRED", "ADD_PAYMENT_METHOD", "CREATE_API_KEY"]'
        credits_desc = "Платный провайдер или требует привязки карты перед выдачей ключа"
    else:
        prio = "PriorityGroup.B"
        req_actions = '["OPEN_SIGNUP", "CONFIRM_EMAIL_OR_OAUTH", "CREATE_API_KEY", "VERIFY_ENDPOINT"]'
        credits_desc = "Бесплатный тариф с подтверждением email или OAuth"

    # Official URL mapping
    signup = f"https://{domain}/signup" if not domain.startswith("http") else f"{domain}/signup"
    keys_url = f"https://{domain}/settings/api-keys" if not domain.startswith("http") else f"{domain}/api-keys"
    docs_url = f"https://docs.{domain}" if not domain.startswith("http") else f"{domain}/docs"

    if "google" in domain:
        signup = "https://aistudio.google.com/"
        keys_url = "https://aistudio.google.com/app/apikey"
        docs_url = "https://ai.google.dev/docs"
    elif "nvidia" in domain:
        signup = "https://build.nvidia.com/"
        keys_url = "https://build.nvidia.com/explore/discover"
        docs_url = "https://docs.nvidia.com/nim"
    elif "openrouter" in domain:
        signup = "https://openrouter.ai/auth"
        keys_url = "https://openrouter.ai/keys"
        docs_url = "https://openrouter.ai/docs"
    elif "cerebras" in domain:
        signup = "https://cloud.cerebras.ai/"
        keys_url = "https://cloud.cerebras.ai/platform/"
        docs_url = "https://inference-docs.cerebras.ai/"
    elif "groq" in domain:
        signup = "https://console.groq.com/login"
        keys_url = "https://console.groq.com/keys"
        docs_url = "https://console.groq.com/docs"
    elif "sambanova" in domain:
        signup = "https://cloud.sambanova.ai/"
        keys_url = "https://cloud.sambanova.ai/apis"
        docs_url = "https://docs.sambanova.ai/"
    elif "github" in domain:
        signup = "https://github.com/settings/tokens"
        keys_url = "https://github.com/settings/tokens"
        docs_url = "https://docs.github.com/en/github-models"
    elif "huggingface" in domain:
        signup = "https://huggingface.co/join"
        keys_url = "https://huggingface.co/settings/tokens"
        docs_url = "https://huggingface.co/docs/api-inference"
    elif "siliconflow" in domain:
        signup = "https://cloud.siliconflow.cn/account/login"
        keys_url = "https://cloud.siliconflow.cn/account/ak"
        docs_url = "https://docs.siliconflow.cn/"
    elif "zhipu" in domain or "bigmodel" in domain:
        signup = "https://open.bigmodel.cn/login"
        keys_url = "https://open.bigmodel.cn/usercenter/apikeys"
        docs_url = "https://open.bigmodel.cn/dev/api"

    models_list = f'["{p.default_model}"]' if p.default_model else '[]'

    catalog_code += f'''    "{p.slug}": OnboardingProviderMeta(
        id={p.id},
        name="{p.name}",
        slug="{p.slug}",
        website="https://{domain}",
        signup_url="{signup}",
        api_keys_url="{keys_url}",
        docs_url="{docs_url}",
        auth_type="{p.protocol.value}",
        priority={prio},
        free_tier={p.free_tier},
        free_credits_desc="{credits_desc}",
        required_actions={req_actions},
        default_model="{p.default_model or ''}",
        supported_models={models_list}
    ),
'''

catalog_code += '''}


def get_onboarding_meta(slug: str) -> Optional[OnboardingProviderMeta]:
    return ONBOARDING_CATALOG.get(slug.strip().lower())


def list_by_priority(group: PriorityGroup) -> List[OnboardingProviderMeta]:
    return [p for p in ONBOARDING_CATALOG.values() if p.priority == group]
'''

target_path = os.path.join(base_dir, "versus_ai_engine", "onboarding", "catalog.py")
with open(target_path, "w", encoding="utf-8") as f:
    f.write(catalog_code)

print(f"Catalog generated successfully at {target_path} with {len(ALL_PROVIDERS)} entries.")
