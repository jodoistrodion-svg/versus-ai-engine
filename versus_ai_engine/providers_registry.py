from __future__ import annotations
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional
import os
from . import config  # Ensures .env is loaded


class Tier(str, Enum):
    SUPREME = "supreme"          # Leader / Orchestrator / Supreme Architect
    LEAD_CODER = "lead_coder"    # Code Specialist & Logic Auditor
    REASONING = "reasoning"      # Complex Problem Solving & Math
    FAST_EXEC = "fast_exec"      # Ultra-fast real-time inference
    ZERO_KEY = "zero_key"        # Always free, no token needed
    SEARCH_WEB = "search_web"    # Web retrieval & factual grounding
    LONG_CONTEXT = "long_context"# 128k - 2M tokens context
    ROUTERS = "routers"          # Meta-aggregators & smart proxy layers
    INFRA_HOST = "infra_host"    # Decentralized GPU / Compute networks


class Protocol(str, Enum):
    OPENAI_COMPAT = "openai_compat"
    GEMINI_NATIVE = "gemini_native"
    ANTHROPIC_COMPAT = "anthropic_compat"
    CUSTOM_REST = "custom_rest"
    SCRAPER_FREE = "scraper_free"


@dataclass
class ProviderMeta:
    id: int
    slug: str
    name: str
    domain: str
    base_url: str
    protocol: Protocol
    tier: Tier
    default_model: str
    env_key: Optional[str] = None
    free_tier: bool = False
    requires_key: bool = True
    regional_bypass: bool = False  # True if globally accessible without geo-block
    description: str = ""
    models: List[str] = field(default_factory=list)


# Complete registry of 200 providers
ALL_PROVIDERS: List[ProviderMeta] = [
    ProviderMeta(0, "taynik_store", "Taynik Store VIP", "taynik.store", "https://taynik.store/api/ai/v1", Protocol.OPENAI_COMPAT, Tier.SUPREME, "deepseek-chat", "TAYNIK_API_KEY", True, True, True, "Taynik DeepSeek Gateway"),
    ProviderMeta(1, "google_ai_studio", "Google AI Studio", "google.com", "https://generativelanguage.googleapis.com/v1beta", Protocol.GEMINI_NATIVE, Tier.SUPREME, "gemini-2.5-flash", "GEMINI_API_KEY", True, True, False, "Official Google Gemini API"),
    ProviderMeta(2, "nvidia_nim", "NVIDIA NIM", "nvidia.com", "https://integrate.api.nvidia.com/v1", Protocol.OPENAI_COMPAT, Tier.LEAD_CODER, "meta/llama-3.1-70b-instruct", "NVIDIA_API_KEY", True, True, True, "NVIDIA Build hosted enterprise models"),
    ProviderMeta(3, "openrouter", "OpenRouter", "openrouter.ai", "https://openrouter.ai/api/v1", Protocol.OPENAI_COMPAT, Tier.ROUTERS, "meta-llama/llama-3.3-70b-instruct:free", "OPENROUTER_API_KEY", True, True, True, "Unified aggregator with free and paid tiers"),
    ProviderMeta(4, "kilo_gateway", "Kilo Gateway", "kilo.ai", "https://api.kilo.ai/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "kilo-fast-1", "KILO_API_KEY", False, True, True, "Kilo Code gateway"),
    ProviderMeta(5, "opencode_console", "OpenCode Console", "opencode.ai", "https://api.opencode.ai/v1", Protocol.OPENAI_COMPAT, Tier.LEAD_CODER, "opencode-coder-33b", "OPENCODE_API_KEY", True, True, True, "Code generation backend"),
    ProviderMeta(6, "chutes_ai", "Chutes AI", "chutes.ai", "https://api.chutes.ai/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "deepseek-ai/DeepSeek-V3", "CHUTES_API_KEY", True, True, True, "Serverless decentralized inference"),
    ProviderMeta(7, "llm7_io", "LLM7.io", "llm7.io", "https://api.llm7.io/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "gpt-4o-mini", "LLM7_API_KEY", True, True, True, "High availability router"),
    ProviderMeta(8, "pollinations_ai", "Pollinations AI", "pollinations.ai", "https://text.pollinations.ai", Protocol.CUSTOM_REST, Tier.ZERO_KEY, "openai", None, True, False, True, "100% Free zero-auth AI gateway"),
    ProviderMeta(9, "cerebras", "Cerebras Inference", "cerebras.ai", "https://api.cerebras.ai/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "llama-3.3-70b", "CEREBRAS_API_KEY", True, True, True, "Wafer-scale inference"),
    ProviderMeta(10, "groqcloud", "GroqCloud", "groq.com", "https://api.groq.com/openai/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "llama-3.3-70b-versatile", "GROQ_API_KEY", True, True, True, "LPU ultra-low latency inference"),
    ProviderMeta(11, "sambanova", "SambaNova Cloud", "sambanova.ai", "https://api.sambanova.ai/v1", Protocol.OPENAI_COMPAT, Tier.REASONING, "Meta-Llama-3.1-405B-Instruct", "SAMBANOVA_API_KEY", True, True, True, "Fast Llama 405B and DeepSeek R1"),
    ProviderMeta(12, "github_models", "GitHub Models", "github.com", "https://models.inference.ai.azure.com", Protocol.OPENAI_COMPAT, Tier.SUPREME, "gpt-4o", "GITHUB_TOKEN", True, True, True, "Free Azure-backed models for GitHub users"),
    ProviderMeta(13, "mistral_ai", "Mistral AI", "mistral.ai", "https://api.mistral.ai/v1", Protocol.OPENAI_COMPAT, Tier.REASONING, "mistral-large-latest", "MISTRAL_API_KEY", True, True, True, "La Plateforme Mistral & Codestral"),
    ProviderMeta(14, "zhipu_ai", "Zhipu AI (BigModel)", "bigmodel.cn", "https://open.bigmodel.cn/api/paas/v4", Protocol.OPENAI_COMPAT, Tier.LONG_CONTEXT, "glm-4-flash", "ZHIPU_API_KEY", True, True, True, "Free 128k context GLM-4-Flash, no geo-block"),
    ProviderMeta(15, "modelscope", "ModelScope Alibaba", "modelscope.cn", "https://api-inference.modelscope.cn/v1", Protocol.OPENAI_COMPAT, Tier.LEAD_CODER, "Qwen/Qwen2.5-Coder-32B-Instruct", "MODELSCOPE_API_KEY", True, True, True, "Alibaba open community platform"),
    ProviderMeta(16, "cloudflare_workers_ai", "Cloudflare Workers AI", "cloudflare.com", "https://api.cloudflare.com/client/v4/accounts/{account}/ai/run", Protocol.CUSTOM_REST, Tier.FAST_EXEC, "@cf/meta/llama-3.1-8b-instruct", "CF_API_TOKEN", True, True, True, "Global edge inference"),
    ProviderMeta(17, "huggingface", "Hugging Face Inference", "huggingface.co", "https://api-inference.huggingface.co/models", Protocol.CUSTOM_REST, Tier.ZERO_KEY, "meta-llama/Llama-3.2-3B-Instruct", "HF_API_KEY", True, False, True, "Community inference API"),
    ProviderMeta(18, "cohere", "Cohere", "cohere.com", "https://api.cohere.com/v2", Protocol.CUSTOM_REST, Tier.LONG_CONTEXT, "command-r-plus", "COHERE_API_KEY", True, True, True, "Enterprise Command-R+ with citation"),
    ProviderMeta(19, "together_ai", "Together AI", "together.xyz", "https://api.together.xyz/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "meta-llama/Meta-Llama-3.1-70B-Instruct-Turbo", "TOGETHER_API_KEY", True, True, True, "Fast open source model hosting"),
    ProviderMeta(20, "fireworks_ai", "Fireworks AI", "fireworks.ai", "https://api.fireworks.ai/inference/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "accounts/fireworks/models/llama-v3p1-70b-instruct", "FIREWORKS_API_KEY", True, True, True, "Blazing speed function calling"),
    ProviderMeta(21, "deepinfra", "DeepInfra", "deepinfra.com", "https://api.deepinfra.com/v1/openai", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "meta-llama/Meta-Llama-3.1-70B-Instruct", "DEEPINFRA_API_KEY", True, True, True, "Pay-per-token low latency"),
    ProviderMeta(22, "siliconflow", "SiliconFlow", "siliconflow.cn", "https://api.siliconflow.cn/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "deepseek-ai/DeepSeek-V3", "SILICONFLOW_API_KEY", True, True, True, "Free DeepSeek & Qwen tiers, no geo-block"),
    ProviderMeta(23, "alibaba_model_studio", "Alibaba Cloud Model Studio", "alibabacloud.com", "https://dashscope.aliyuncs.com/compatible-mode/v1", Protocol.OPENAI_COMPAT, Tier.LONG_CONTEXT, "qwen-plus", "DASHSCOPE_API_KEY", True, True, True, "DashScope International Qwen models"),
    ProviderMeta(24, "vercel_ai_gateway", "Vercel AI Gateway", "vercel.com", "https://ai.vercel.app/api/v1", Protocol.OPENAI_COMPAT, Tier.ROUTERS, "openai/gpt-4o-mini", "VERCEL_API_KEY", False, True, True, "Edge router for Vercel apps"),
    ProviderMeta(25, "zveno_ai", "ZvenoAI", "zveno.ai", "https://api.zveno.ai/v1", Protocol.OPENAI_COMPAT, Tier.ROUTERS, "default-chat", "ZVENO_API_KEY", False, True, True, "Regional enterprise gateway"),
    ProviderMeta(26, "ai_horde", "AI Horde", "aihorde.net", "https://aihorde.net/api/v2", Protocol.CUSTOM_REST, Tier.ZERO_KEY, "aphrodite/koboldcpp", None, True, False, True, "Crowdsourced 100% free distributed cluster"),
    ProviderMeta(27, "glama_ai", "Glama AI", "glama.ai", "https://glama.ai/api/v1", Protocol.OPENAI_COMPAT, Tier.ROUTERS, "router-balanced", "GLAMA_API_KEY", False, True, True, "AI proxy and evaluator"),
    ProviderMeta(28, "requesty", "Requesty", "requesty.ai", "https://api.requesty.ai/v1", Protocol.OPENAI_COMPAT, Tier.ROUTERS, "requesty-default", "REQUESTY_API_KEY", False, True, True, "Smart model router"),
    ProviderMeta(29, "unify_ai", "Unify AI", "unify.ai", "https://api.unify.ai/v0", Protocol.OPENAI_COMPAT, Tier.ROUTERS, "llama-3.1-70b@groq", "UNIFY_API_KEY", True, True, True, "Dynamic speed/cost routing"),
    ProviderMeta(30, "portkey", "Portkey", "portkey.ai", "https://api.portkey.ai/v1", Protocol.OPENAI_COMPAT, Tier.ROUTERS, "proxy-default", "PORTKEY_API_KEY", True, True, True, "Enterprise AI gateway with failover"),
    ProviderMeta(31, "martian", "Martian", "withmartian.com", "https://api.withmartian.com/v1", Protocol.OPENAI_COMPAT, Tier.ROUTERS, "router-smart", "MARTIAN_API_KEY", False, True, True, "Model router using interpretability"),
    ProviderMeta(32, "modelrouter", "ModelRouter", "modelrouter.io", "https://api.modelrouter.io/v1", Protocol.OPENAI_COMPAT, Tier.ROUTERS, "smart-routing", "MODELROUTER_API_KEY", False, True, True, "Dynamic model dispatcher"),
    ProviderMeta(33, "featherless", "Featherless AI", "featherless.ai", "https://api.featherless.ai/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "mistralai/Mistral-7B-Instruct-v0.2", "FEATHERLESS_API_KEY", True, True, True, "Runs any HuggingFace model serverless"),
    ProviderMeta(34, "hyperbolic", "Hyperbolic", "hyperbolic.xyz", "https://api.hyperbolic.xyz/v1", Protocol.OPENAI_COMPAT, Tier.INFRA_HOST, "meta-llama/Meta-Llama-3.1-70B-Instruct", "HYPERBOLIC_API_KEY", True, True, True, "Decentralized GPU inference network"),
    ProviderMeta(35, "novita_ai", "Novita AI", "novita.ai", "https://api.novita.ai/v3/openai", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "meta-llama/llama-3.1-70b-instruct", "NOVITA_API_KEY", True, True, True, "Serverless LLM and Stable Diffusion"),
    ProviderMeta(36, "nebius_ai_studio", "Nebius AI Studio", "nebius.ai", "https://api.studio.nebius.ai/v1", Protocol.OPENAI_COMPAT, Tier.REASONING, "deepseek-ai/DeepSeek-R1", "NEBIUS_API_KEY", True, True, True, "High-end European AI infrastructure"),
    ProviderMeta(37, "scaleway_ai", "Scaleway Generative APIs", "scaleway.com", "https://api.scaleway.ai/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "llama-3.1-70b-instruct", "SCALEWAY_API_KEY", True, True, True, "European sovereign AI endpoints"),
    ProviderMeta(38, "ovhcloud_ai", "OVHcloud AI Endpoints", "ovh.net", "https://endpoints.ai.cloud.ovh.net/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "Mistral-7B-Instruct", "OVH_API_KEY", True, True, True, "European cloud inference"),
    ProviderMeta(39, "arli_ai", "Arli AI", "arliai.com", "https://api.arliai.com/v1", Protocol.OPENAI_COMPAT, Tier.ZERO_KEY, "Mistral-Nemo-12B-ArliAI-RPMax-v1.1", "ARLIAI_API_KEY", True, True, True, "Uncensored roleplay & chat API"),
    ProviderMeta(40, "infermatic_ai", "Infermatic AI", "infermatic.ai", "https://api.infermatic.ai/v1", Protocol.OPENAI_COMPAT, Tier.REASONING, "llama-3.1-70b-instruct", "INFERMATIC_API_KEY", False, True, True, "Open-weight LLM hosting for devs"),
    ProviderMeta(41, "zukijourney", "ZukiJourney", "zukijourney.com", "https://api.zukijourney.com/v1", Protocol.OPENAI_COMPAT, Tier.ZERO_KEY, "carter-mini", "ZUKI_API_KEY", True, False, True, "Developer friendly multi-model proxy"),
    ProviderMeta(42, "baseten", "Baseten", "baseten.co", "https://bridge.baseten.co/v1", Protocol.OPENAI_COMPAT, Tier.INFRA_HOST, "default-baseten-model", "BASETEN_API_KEY", False, True, True, "Production LLM deployment infrastructure"),
    ProviderMeta(43, "modal", "Modal", "modal.com", "https://api.modal.com/v1", Protocol.CUSTOM_REST, Tier.INFRA_HOST, "custom-modal-runner", "MODAL_TOKEN_ID", False, True, True, "Serverless Python container platform"),
    ProviderMeta(44, "inference_net", "Inference.net", "inference.net", "https://api.inference.net/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "llama-3-8b", "INFERENCE_NET_KEY", False, True, True, "Managed inference service"),
    ProviderMeta(45, "kluster_ai", "Kluster AI", "kluster.ai", "https://api.kluster.ai/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "klusterai/Meta-Llama-3.1-8B-Instruct", "KLUSTER_API_KEY", True, True, True, "Affordable fast open-source models"),
    ProviderMeta(46, "orcarouter", "OrcaRouter", "orcarouter.ai", "https://api.orcarouter.ai/v1", Protocol.OPENAI_COMPAT, Tier.ROUTERS, "default-route", "ORCAROUTER_KEY", False, True, True, "Intelligent model dispatcher"),
    ProviderMeta(47, "teamorouter", "TeamoRouter", "teamorouter.com", "https://api.teamorouter.com/v1", Protocol.OPENAI_COMPAT, Tier.ROUTERS, "auto", "TEAMOROUTER_KEY", False, True, True, "High resilience failover router"),
    ProviderMeta(48, "coarena", "CoArena", "coarena.ai", "https://api.coarena.ai/v1", Protocol.OPENAI_COMPAT, Tier.ROUTERS, "coarena-eval", "COARENA_KEY", False, True, True, "Benchmarking and execution proxy"),
    ProviderMeta(49, "nararouter", "NaraRouter (byNara AI)", "bynara.ai", "https://api.bynara.ai/v1", Protocol.OPENAI_COMPAT, Tier.ROUTERS, "nara-core", "NARAROUTER_KEY", False, True, True, "AI gateway with cost optimizer"),
    ProviderMeta(50, "zerolimitai", "ZeroLimitAI", "zerolimitai.com", "https://api.zerolimitai.com/v1", Protocol.OPENAI_COMPAT, Tier.ZERO_KEY, "free-llama", None, True, False, True, "Free community gateway"),
    ProviderMeta(51, "routerlab", "RouterLab", "routerlab.ch", "https://api.routerlab.ch/v1", Protocol.OPENAI_COMPAT, Tier.ROUTERS, "swiss-route", "ROUTERLAB_KEY", False, True, True, "Swiss hosted private router"),
    ProviderMeta(52, "speka", "Speka", "speka.me", "https://api.speka.me/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "speka-chat", "SPEKA_KEY", False, True, True, "Fast conversational backend"),
    ProviderMeta(53, "vyceai", "VyceAI", "vyceai.com", "https://api.vyceai.com/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "vyce-fast", "VYCE_KEY", False, True, True, "Multi-LLM developer interface"),
    ProviderMeta(54, "apinex", "APInex", "apinex.bond", "https://api.apinex.bond/v1", Protocol.OPENAI_COMPAT, Tier.ROUTERS, "apinex-std", "APINEX_KEY", False, True, True, "Bonded inference endpoints"),
    ProviderMeta(55, "experiential_labs", "Experiential Labs", "experientiallabs.ai", "https://api.experientiallabs.ai/v1", Protocol.OPENAI_COMPAT, Tier.REASONING, "exp-research-1", "EXPERIENTIAL_KEY", False, True, True, "Cognitive and reasoning models"),
    ProviderMeta(56, "dahl_inference", "Dahl Inference", "dahl.global", "https://api.dahl.global/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "dahl-llama", "DAHL_KEY", False, True, True, "Global inference infrastructure"),
    ProviderMeta(57, "voidai", "VoidAI", "voidai.app", "https://api.voidai.app/v1", Protocol.OPENAI_COMPAT, Tier.ZERO_KEY, "void-fast", None, True, False, True, "Community zero-barrier AI"),
    ProviderMeta(58, "electronhub", "ElectronHub", "electronhub.ai", "https://api.electronhub.ai/v1", Protocol.OPENAI_COMPAT, Tier.ZERO_KEY, "eh-default", "ELECTRONHUB_KEY", True, False, True, "Multi-provider free/freemium hub"),
    ProviderMeta(59, "nagaai", "NagaAI", "naga.ac", "https://api.naga.ac/v1", Protocol.OPENAI_COMPAT, Tier.ROUTERS, "naga-router", "NAGAAI_KEY", False, True, True, "Aggregated LLM API"),
    ProviderMeta(60, "shuttleai", "ShuttleAI", "shuttleai.com", "https://api.shuttleai.com/v1", Protocol.OPENAI_COMPAT, Tier.ZERO_KEY, "shuttle-2.5-mini", "SHUTTLEAI_KEY", True, False, True, "Freemium multi-modal API"),
    ProviderMeta(61, "vireonix", "Vireonix", "vireonix.ai", "https://api.vireonix.ai/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "vireonix-core", "VIREONIX_KEY", False, True, True, "High-efficiency endpoint"),
    ProviderMeta(62, "agentrouter", "AgentRouter", "agentrouter.org", "https://api.agentrouter.org/v1", Protocol.OPENAI_COMPAT, Tier.ROUTERS, "agent-balanced", "AGENTROUTER_KEY", False, True, True, "Router for autonomous agents"),
    ProviderMeta(63, "freerouter", "FreeRouter", "freerouter.ai", "https://api.freerouter.ai/v1", Protocol.OPENAI_COMPAT, Tier.ZERO_KEY, "free-tier", None, True, False, True, "Zero-cost aggregated proxy"),
    ProviderMeta(64, "unorouter", "Unorouter", "unorouter.ai", "https://api.unorouter.ai/v1", Protocol.OPENAI_COMPAT, Tier.ROUTERS, "uno-std", "UNOROUTER_KEY", False, True, True, "Single unified router gateway"),
    ProviderMeta(65, "token_harbor", "Token Harbor", "tokenharbor.ai", "https://tokenharbor.ai/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "default", "TOKENHARBOR_API_KEY", True, True, True, "Connected token harbor backend"),
    ProviderMeta(200, "munito_ai", "Munito AI", "munito.ai", "https://api.munito.ai/inference/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "zai-org/glm-4.5-flash", "MUNITO_API_KEY", True, True, True, "Munito Inference Cluster"),
    ProviderMeta(201, "inception_ai", "Inception Labs", "inceptionlabs.ai", "https://api.inceptionlabs.ai/v1", Protocol.OPENAI_COMPAT, Tier.REASONING, "mercury", "INCEPTION_API_KEY", True, True, True, "Inception AI Labs"),
    ProviderMeta(202, "kolibri_ai", "Kolibri AI", "munito.ai", "https://api.munito.ai/inference/v1", Protocol.OPENAI_COMPAT, Tier.REASONING, "aleph-alpha/kolibri-1", "KOLIBRI_API_KEY", True, True, True, "Kolibri AI Endpoint"),
    ProviderMeta(66, "iflow", "iFlow (CLI API)", "iflow.cn", "https://api.iflow.cn/v1", Protocol.OPENAI_COMPAT, Tier.LEAD_CODER, "iflow-coder", "IFLOW_API_KEY", True, True, True, "Chinese coding CLI backend"),
    ProviderMeta(67, "qwen_code", "Qwen Code Portal", "qwen.ai", "https://dashscope.aliyuncs.com/compatible-mode/v1", Protocol.OPENAI_COMPAT, Tier.LEAD_CODER, "qwen2.5-coder-32b-instruct", "QWEN_API_KEY", True, True, True, "Top-tier open coder by Alibaba"),
    ProviderMeta(68, "moonshot_ai", "Moonshot AI (Kimi)", "moonshot.cn", "https://api.moonshot.cn/v1", Protocol.OPENAI_COMPAT, Tier.LONG_CONTEXT, "moonshot-v1-128k", "MOONSHOT_API_KEY", True, True, True, "Long-context specialist 128k"),
    ProviderMeta(69, "stepfun", "StepFun Platform", "stepfun.com", "https://api.stepfun.com/v1", Protocol.OPENAI_COMPAT, Tier.LONG_CONTEXT, "step-1-128k", "STEPFUN_API_KEY", True, True, True, "Step series large context model"),
    ProviderMeta(70, "minimax", "MiniMax Open Platform", "minimaxi.com", "https://api.minimax.chat/v1", Protocol.OPENAI_COMPAT, Tier.REASONING, "abab6.5s-chat", "MINIMAX_API_KEY", True, True, True, "High quality Chinese reasoning"),
    ProviderMeta(71, "bytedance_volcengine", "ByteDance Volcengine (Ark)", "volcengine.com", "https://ark.cn-beijing.volces.com/api/v3", Protocol.OPENAI_COMPAT, Tier.SUPREME, "doubao-pro-128k", "VOLCENGINE_API_KEY", True, True, True, "Doubao models by ByteDance"),
    ProviderMeta(72, "baidu_qianfan", "Baidu Qianfan (Ernie)", "baidu.com", "https://aip.baidubce.com/rpc/2.0/ai_custom/v1/wenxinworkshop/chat", Protocol.CUSTOM_REST, Tier.REASONING, "ernie-4.0-turbo-8k", "BAIDU_API_KEY", True, True, True, "Baidu Ernie flagship model"),
    ProviderMeta(73, "tencent_hunyuan", "Tencent Hunyuan", "tencent.com", "https://hunyuan.tencentcloudapi.com", Protocol.CUSTOM_REST, Tier.LONG_CONTEXT, "hunyuan-pro", "TENCENT_SECRET_ID", True, True, True, "Tencent Cloud foundational model"),
    ProviderMeta(74, "lingyiwanwu", "01.AI (Yi Platform)", "lingyiwanwu.com", "https://api.01.ai/v1", Protocol.OPENAI_COMPAT, Tier.LONG_CONTEXT, "yi-large", "YI_API_KEY", True, True, True, "Yi series high quality models"),
    ProviderMeta(75, "baichuan_ai", "Baichuan AI", "baichuan-ai.com", "https://api.baichuan-ai.com/v1", Protocol.OPENAI_COMPAT, Tier.REASONING, "Baichuan4", "BAICHUAN_API_KEY", True, True, True, "Medical and knowledge reasoning"),
    ProviderMeta(76, "sensetime", "SenseTime SenseNova", "sensenova.cn", "https://api.sensenova.cn/compatible-mode/v1", Protocol.OPENAI_COMPAT, Tier.REASONING, "SenseChat-5", "SENSE_API_KEY", True, True, True, "SenseTime 5.0 reasoning engine"),
    ProviderMeta(77, "iflytek_spark", "iFlytek Spark (Xunfei)", "xfyun.cn", "https://spark-api-open.xf-yun.com/v1", Protocol.OPENAI_COMPAT, Tier.REASONING, "generalv3.5", "SPARK_API_KEY", True, True, True, "Xunfei Spark cognitive engine"),
    ProviderMeta(78, "internlm", "InternLM (InternStudio)", "intern-ai.org.cn", "https://internlm-chat.intern-ai.org.cn/puyu/api/v1", Protocol.OPENAI_COMPAT, Tier.LEAD_CODER, "internlm2_5-20b-chat", "INTERNLM_KEY", True, True, True, "Shanghai AI Lab open foundational model"),
    ProviderMeta(79, "lambda_cloud", "Lambda Cloud Inference", "lambdalabs.com", "https://api.lambdalabs.com/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "hermes-3-llama-3.1-405b", "LAMBDA_API_KEY", False, True, True, "High-end compute inference"),
    ProviderMeta(80, "lepton_ai", "Lepton AI", "lepton.ai", "https://api.lepton.ai/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "llama3-70b", "LEPTON_API_KEY", True, True, True, "Fast cloud micro-endpoints"),
    ProviderMeta(81, "anyscale", "Anyscale Endpoints", "anyscale.com", "https://api.endpoints.anyscale.com/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "meta-llama/Llama-2-70b-chat-hf", "ANYSCALE_API_KEY", False, True, True, "Ray-powered scalable inference"),
    ProviderMeta(82, "perplexity_api", "Perplexity API", "perplexity.ai", "https://api.perplexity.ai", Protocol.OPENAI_COMPAT, Tier.SEARCH_WEB, "sonar-pro", "PERPLEXITY_API_KEY", False, True, True, "Live web-grounded research search"),
    ProviderMeta(83, "xai_grok", "xAI API (Grok)", "x.ai", "https://api.x.ai/v1", Protocol.OPENAI_COMPAT, Tier.SUPREME, "grok-2-latest", "XAI_API_KEY", False, True, False, "Official Elon Musk xAI Grok platform"),
    ProviderMeta(84, "friendli_ai", "FriendliAI", "friendli.ai", "https://inference.friendli.ai/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "meta-llama-3.1-70b-instruct", "FRIENDLI_TOKEN", True, True, True, "Low latency specialized serving"),
    ProviderMeta(85, "predibase", "Predibase", "predibase.com", "https://serving.predibase.com/v1", Protocol.OPENAI_COMPAT, Tier.LEAD_CODER, "codellama-34b-instruct", "PREDIBASE_API_TOKEN", True, True, True, "Fine-tuned LoRA serving platform"),
    ProviderMeta(86, "replicate", "Replicate", "replicate.com", "https://api.replicate.com/v1", Protocol.CUSTOM_REST, Tier.FAST_EXEC, "meta/meta-llama-3-70b-instruct", "REPLICATE_API_TOKEN", False, True, True, "Run AI models with cloud API"),
    ProviderMeta(87, "fal_ai", "Fal.ai", "fal.ai", "https://queue.fal.run", Protocol.CUSTOM_REST, Tier.FAST_EXEC, "fal-ai/fast-sdxl", "FAL_KEY", False, True, True, "Ultra-fast media and multimodal inference"),
    ProviderMeta(88, "runpod_serverless", "RunPod Serverless", "runpod.io", "https://api.runpod.ai/v2", Protocol.CUSTOM_REST, Tier.INFRA_HOST, "runpod-endpoint", "RUNPOD_API_KEY", False, True, True, "Serverless GPU worker pods"),
    ProviderMeta(89, "deepseek_platform", "DeepSeek Open Platform", "deepseek.com", "https://api.deepseek.com", Protocol.OPENAI_COMPAT, Tier.SUPREME, "deepseek-chat", "DEEPSEEK_API_KEY", True, True, True, "Direct official DeepSeek V3 & R1"),
    ProviderMeta(90, "upstage_ai", "Upstage AI (Solar)", "upstage.ai", "https://api.upstage.ai/v1/solar", Protocol.OPENAI_COMPAT, Tier.REASONING, "solar-1-mini-chat", "UPSTAGE_API_KEY", True, True, True, "Specialized Solar reasoning models"),
    ProviderMeta(91, "reka_ai", "Reka AI", "reka.ai", "https://api.reka.ai/v1", Protocol.OPENAI_COMPAT, Tier.REASONING, "reka-core", "REKA_API_KEY", False, True, True, "Multimodal frontier model"),
    ProviderMeta(92, "ai21_labs", "AI21 Labs (Jamba)", "ai21.com", "https://api.ai21.com/studio/v1", Protocol.OPENAI_COMPAT, Tier.LONG_CONTEXT, "jamba-1.5-large", "AI21_API_KEY", True, True, True, "SSM-Transformer hybrid architecture"),
    ProviderMeta(93, "writer_ai", "Writer AI (Palmyra)", "writer.com", "https://api.writer.com/v1", Protocol.OPENAI_COMPAT, Tier.REASONING, "palmyra-x-004", "WRITER_API_KEY", False, True, True, "Enterprise Palmyra enterprise model"),
    ProviderMeta(94, "aleph_alpha", "Aleph Alpha", "aleph-alpha.com", "https://api.aleph-alpha.com", Protocol.CUSTOM_REST, Tier.REASONING, "luminous-supreme", "ALEPH_ALPHA_KEY", False, True, True, "Sovereign European enterprise AI"),
    ProviderMeta(95, "anannas_ai", "Anannas AI", "anannas.ai", "https://api.anannas.ai/v1", Protocol.OPENAI_COMPAT, Tier.ROUTERS, "anannas-default", "ANANNAS_KEY", False, True, True, "Multi-model proxy"),
    ProviderMeta(96, "routeway", "Routeway", "routeway.ai", "https://api.routeway.ai/v1", Protocol.OPENAI_COMPAT, Tier.ROUTERS, "smart-route", "ROUTEWAY_KEY", False, True, True, "Model routing gateway"),
    ProviderMeta(97, "not_diamond", "Not Diamond", "notdiamond.ai", "https://api.notdiamond.ai/v2", Protocol.CUSTOM_REST, Tier.ROUTERS, "best-model", "NOTDIAMOND_KEY", True, True, True, "Automated model recommender and router"),
    ProviderMeta(98, "aiml_api", "AIML API", "aimlapi.com", "https://api.aimlapi.com/v1", Protocol.OPENAI_COMPAT, Tier.ROUTERS, "gpt-4o", "AIML_API_KEY", True, True, True, "Access 200+ AI models through one API"),
    ProviderMeta(99, "eden_ai", "Eden AI", "edenai.co", "https://api.edenai.run/v2", Protocol.CUSTOM_REST, Tier.ROUTERS, "multi-provider-text", "EDENAI_API_KEY", True, True, True, "Aggregated multi-vendor AI API"),
    ProviderMeta(100, "puter_js", "Puter.js (Free LLM API)", "puter.com", "https://api.puter.com/drivers/call", Protocol.CUSTOM_REST, Tier.ZERO_KEY, "claude-3-5-sonnet", None, True, False, True, "Browser and Node zero-key cloud environment"),
    ProviderMeta(101, "g4f_gpt4free", "G4F / GPT4Free", "g4f.dev", "http://localhost:1337/v1", Protocol.OPENAI_COMPAT, Tier.ZERO_KEY, "gpt-4o", None, True, False, True, "Local reverse proxy for multiple providers"),
    ProviderMeta(102, "websim_ai", "WebSim AI", "websim.ai", "https://websim.ai/api/v1", Protocol.CUSTOM_REST, Tier.ZERO_KEY, "websim-core", None, True, False, True, "Interactive web-simulation agent"),
    ProviderMeta(103, "bolt_new", "Bolt.new", "bolt.new", "https://bolt.new/api/llm", Protocol.CUSTOM_REST, Tier.LEAD_CODER, "bolt-coder", None, True, False, True, "Fullstack browser web dev agent backend"),
    ProviderMeta(104, "kimi_global", "Kimi Global (Moonshot)", "moonshot.ai", "https://api.moonshot.ai/v1", Protocol.OPENAI_COMPAT, Tier.LONG_CONTEXT, "moonshot-v1-auto", "KIMI_GLOBAL_KEY", True, True, True, "Moonshot AI global endpoint"),
    ProviderMeta(105, "minimax_global", "MiniMax Global API", "minimax.io", "https://api.minimax.io/v1", Protocol.OPENAI_COMPAT, Tier.REASONING, "minimax-chat-01", "MINIMAX_GLOBAL_KEY", True, True, True, "MiniMax international portal"),
    ProviderMeta(106, "zai_global", "Z.ai Global API", "z.ai", "https://api.z.ai/v1", Protocol.OPENAI_COMPAT, Tier.LONG_CONTEXT, "glm-4-air", "ZAI_GLOBAL_KEY", True, True, True, "Zhipu AI global brand"),
    ProviderMeta(107, "deepseek_global", "DeepSeek Global API", "deepseek.com", "https://api.deepseek.com/beta", Protocol.OPENAI_COMPAT, Tier.SUPREME, "deepseek-reasoner", "DEEPSEEK_API_KEY", True, True, True, "DeepSeek R1 reasoning global API"),
    ProviderMeta(108, "qwen_global", "Qwen Global (DashScope)", "aliyuncs.com", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", Protocol.OPENAI_COMPAT, Tier.SUPREME, "qwen-max", "DASHSCOPE_INTL_KEY", True, True, True, "DashScope International flagship Qwen"),
    ProviderMeta(109, "itsfree_ai", "itsfree.ai", "itsfree.ai", "https://api.itsfree.ai/v1", Protocol.OPENAI_COMPAT, Tier.ZERO_KEY, "free-curated", None, True, False, True, "Curated free API catalog router"),
    ProviderMeta(110, "freellm_net", "FreeLLM.net", "freellm.net", "https://api.freellm.net/v1", Protocol.OPENAI_COMPAT, Tier.ZERO_KEY, "llama-3-free", None, True, False, True, "Public free inference router"),
    ProviderMeta(111, "coderchat_pro", "CoderChat.pro", "coderchat.pro", "https://api.coderchat.pro/v1", Protocol.OPENAI_COMPAT, Tier.LEAD_CODER, "coder-34b", "CODERCHAT_KEY", True, True, True, "Coding developer chat API"),
    ProviderMeta(112, "duckduckgo_ai", "DuckDuckGo AI Chat", "duckduckgo.com", "https://duckduckgo.com/duckchat/v1", Protocol.CUSTOM_REST, Tier.ZERO_KEY, "gpt-4o-mini", None, True, False, True, "Private free chat with Claude/GPT"),
    ProviderMeta(113, "blackbox_ai", "Blackbox AI", "blackbox.ai", "https://api.blackbox.ai/api/chat", Protocol.CUSTOM_REST, Tier.LEAD_CODER, "blackbox-code", "BLACKBOX_KEY", True, False, True, "Code search and assistant backend"),
    ProviderMeta(114, "phind", "Phind", "phind.com", "https://https.extension.phind.com/agent/", Protocol.CUSTOM_REST, Tier.LEAD_CODER, "Phind-70B", None, True, False, True, "Developer search engine LLM"),
    ProviderMeta(115, "you_com", "You.com API", "you.com", "https://api.ydc-index.io/search", Protocol.CUSTOM_REST, Tier.SEARCH_WEB, "you-chat", "YOU_API_KEY", True, True, True, "Search index & RAG web results"),
    ProviderMeta(116, "tavily_ai", "Tavily AI", "tavily.com", "https://api.tavily.com", Protocol.CUSTOM_REST, Tier.SEARCH_WEB, "tavily-search", "TAVILY_API_KEY", True, True, True, "Agentic search engine built for LLMs"),
    ProviderMeta(117, "exa_ai", "Exa AI", "exa.ai", "https://api.exa.ai", Protocol.CUSTOM_REST, Tier.SEARCH_WEB, "exa-search", "EXA_API_KEY", True, True, True, "Neural search engine for AI"),
    ProviderMeta(118, "jina_ai", "Jina AI", "jina.ai", "https://r.jina.ai", Protocol.CUSTOM_REST, Tier.SEARCH_WEB, "jina-reader", None, True, False, True, "Turn any URL into clean markdown for LLMs"),
    ProviderMeta(119, "voyage_ai", "Voyage AI", "voyageai.com", "https://api.voyageai.com/v1", Protocol.CUSTOM_REST, Tier.REASONING, "voyage-3", "VOYAGE_API_KEY", True, True, True, "State-of-the-art embedding models"),
    ProviderMeta(120, "nomic_ai", "Nomic AI", "nomic.ai", "https://api-inference.nomic.ai/v1", Protocol.CUSTOM_REST, Tier.REASONING, "nomic-embed-text-v1.5", "NOMIC_API_KEY", True, True, True, "Open multimodal embeddings"),
    ProviderMeta(121, "mixedbread_ai", "Mixedbread AI", "mixedbread.com", "https://api.mixedbread.ai/v1", Protocol.OPENAI_COMPAT, Tier.SEARCH_WEB, "mxbai-embed-large-v1", "MIXEDBREAD_KEY", True, True, True, "High precision embeddings & rerankers"),
    ProviderMeta(122, "helicone_ai", "Helicone AI Gateway", "helicone.ai", "https://oai.helicone.ai/v1", Protocol.OPENAI_COMPAT, Tier.ROUTERS, "proxy-passthrough", "HELICONE_API_KEY", True, True, True, "Observability and caching proxy"),
    ProviderMeta(123, "braintrust_proxy", "Braintrust AI Proxy", "braintrust.dev", "https://api.braintrust.dev/v1/proxy", Protocol.OPENAI_COMPAT, Tier.ROUTERS, "proxy-passthrough", "BRAINTRUST_API_KEY", True, True, True, "Secure LLM proxy with evals"),
    ProviderMeta(124, "cloudflare_ai_gateway", "Cloudflare AI Gateway", "cloudflare.com", "https://gateway.ai.cloudflare.com/v1/{account}/{gateway}/openai", Protocol.OPENAI_COMPAT, Tier.ROUTERS, "proxy-passthrough", "CF_API_TOKEN", True, True, True, "Caching, rate limiting, and analytics"),
    ProviderMeta(125, "kong_ai_gateway", "Kong AI Gateway", "konghq.com", "http://localhost:8001/ai", Protocol.OPENAI_COMPAT, Tier.ROUTERS, "kong-route", "KONG_API_KEY", False, True, True, "Enterprise API gateway for AI"),
    ProviderMeta(126, "truefoundry", "TrueFoundry", "truefoundry.com", "https://llm-gateway.truefoundry.com/api/inference/openai", Protocol.OPENAI_COMPAT, Tier.ROUTERS, "tf-route", "TRUEFOUNDRY_KEY", False, True, True, "Kubernetes AI deployment platform"),
    ProviderMeta(127, "vllm", "vLLM Local/Cloud", "vllm.ai", "http://localhost:8000/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "default-vllm-model", None, True, False, True, "High-throughput PagedAttention server"),
    ProviderMeta(128, "sglang", "SGLang", "github.com", "http://localhost:30000/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "default-sglang-model", None, True, False, True, "Structured generation runtime"),
    ProviderMeta(129, "hf_tgi", "Hugging Face TGI", "huggingface.co", "http://localhost:8080/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "tgi-model", None, True, False, True, "Text Generation Inference container"),
    ProviderMeta(130, "venice_ai", "Venice AI", "venice.ai", "https://api.venice.ai/api/v1", Protocol.OPENAI_COMPAT, Tier.ZERO_KEY, "llama-3.3-70b", "VENICE_API_KEY", True, True, True, "Uncensored private AI engine"),
    ProviderMeta(131, "nanogpt", "NanoGPT", "nano-gpt.com", "https://nano-gpt.com/api/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "gpt-4o-mini", "NANOGPT_KEY", False, True, True, "Micro-transaction crypto LLM access"),
    ProviderMeta(132, "ppq_ai", "PPQ.ai (PayPerQ)", "ppq.ai", "https://api.ppq.ai/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "ppq-route", "PPQ_KEY", False, True, True, "Pay-per-query LLM gateway"),
    ProviderMeta(133, "straico", "Straico", "straico.com", "https://api.straico.com/v0", Protocol.OPENAI_COMPAT, Tier.ROUTERS, "openai/gpt-4o", "STRAICO_API_KEY", True, True, True, "Multi-model prompt management"),
    ProviderMeta(134, "chathub_api", "ChatHub API", "chathub.gg", "https://api.chathub.gg/v1", Protocol.OPENAI_COMPAT, Tier.ROUTERS, "chathub-all", "CHATHUB_KEY", False, True, True, "Compare multi-bot responses"),
    ProviderMeta(135, "poe_creator", "Poe Creator API", "poe.com", "https://api.poe.com/bot", Protocol.CUSTOM_REST, Tier.REASONING, "Claude-3.5-Sonnet", "POE_API_KEY", False, True, True, "Quora Poe bot integration"),
    ProviderMeta(136, "civitai_orchestration", "Civitai Orchestration", "civitai.com", "https://orchestration.civitai.com/v1", Protocol.CUSTOM_REST, Tier.FAST_EXEC, "civitai-gen", "CIVITAI_KEY", False, True, True, "Image and text generation clusters"),
    ProviderMeta(137, "replit_ai", "Replit AI", "replit.com", "https://api.replit.com/ai/v1", Protocol.OPENAI_COMPAT, Tier.LEAD_CODER, "replit-code-v1", "REPLIT_KEY", False, True, True, "Code repair and scaffolding"),
    ProviderMeta(138, "gitpod_ona", "Gitpod / Ona AI", "gitpod.io", "https://api.gitpod.io/ai/v1", Protocol.OPENAI_COMPAT, Tier.LEAD_CODER, "ona-agent", "GITPOD_KEY", False, True, True, "Cloud workspace coding assistant"),
    ProviderMeta(139, "windsurf_codeium", "Windsurf (Codeium)", "windsurf.com", "https://api.codeium.com/v1", Protocol.CUSTOM_REST, Tier.LEAD_CODER, "codeium-chat", "CODEIUM_KEY", True, True, True, "Cascade agentic coding engine"),
    ProviderMeta(140, "continue_dev", "Continue.dev", "continue.dev", "http://localhost:65432", Protocol.OPENAI_COMPAT, Tier.LEAD_CODER, "continue-bridge", None, True, False, True, "Open-source autopilot extension"),
    ProviderMeta(141, "sourcegraph_cody", "Sourcegraph Cody", "sourcegraph.com", "https://sourcegraph.com/.api/graphql", Protocol.CUSTOM_REST, Tier.LEAD_CODER, "cody-pro", "SRC_ACCESS_TOKEN", False, True, True, "Repository-wide deep code search"),
    ProviderMeta(142, "tabnine", "Tabnine", "tabnine.com", "https://api.tabnine.com/v2", Protocol.CUSTOM_REST, Tier.LEAD_CODER, "tabnine-protected", "TABNINE_KEY", False, True, True, "Secure enterprise coding AI"),
    ProviderMeta(143, "supermaven", "Supermaven", "supermaven.com", "https://api.supermaven.com/v1", Protocol.CUSTOM_REST, Tier.LEAD_CODER, "supermaven-fast", "SUPERMAVEN_KEY", True, True, True, "300k token ultra-fast autocomplete"),
    ProviderMeta(144, "amazon_q_developer", "Amazon Q Developer", "amazon.com", "https://q.us-east-1.amazonaws.com", Protocol.CUSTOM_REST, Tier.LEAD_CODER, "amazon-q", "AWS_ACCESS_KEY_ID", True, True, True, "AWS native software assistant"),
    ProviderMeta(145, "google_gemini_code", "Google Gemini Code Assist", "codeassist.google", "https://cloudaicompanion.googleapis.com/v1", Protocol.CUSTOM_REST, Tier.LEAD_CODER, "gemini-code-assist", "GOOGLE_APPLICATION_CREDENTIALS", True, True, True, "Google Cloud enterprise code companion"),
    ProviderMeta(146, "ibm_watsonx", "IBM watsonx.ai (Lite)", "ibm.com", "https://us-south.ml.cloud.ibm.com/ml/v1/text/generation", Protocol.CUSTOM_REST, Tier.REASONING, "ibm/granite-13b-chat-v2", "WATSONX_APIKEY", True, True, True, "IBM Granite models free tier"),
    ProviderMeta(147, "oracle_genai", "Oracle Cloud GenAI", "oracle.com", "https://inference.generativeai.us-chicago-1.oci.oraclecloud.com/20231130", Protocol.CUSTOM_REST, Tier.REASONING, "cohere.command-r-plus", "OCI_KEY", False, True, True, "Oracle dedicated enterprise AI clusters"),
    ProviderMeta(148, "azure_ai_studio", "Azure AI Studio", "azure.com", "https://{endpoint}.openai.azure.com/openai/deployments", Protocol.OPENAI_COMPAT, Tier.SUPREME, "gpt-4o", "AZURE_OPENAI_KEY", False, True, True, "Enterprise Microsoft Azure deployments"),
    ProviderMeta(149, "digitalocean_genai", "DigitalOcean GenAI", "digitalocean.com", "https://api.digitalocean.com/v2/genai", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "llama-3-8b-instruct", "DO_API_TOKEN", False, True, True, "Managed serverless open source models"),
    ProviderMeta(150, "vultr_serverless", "Vultr Serverless Inference", "vultr.com", "https://api.vultrinference.com/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "llama2-13b-chat", "VULTR_API_KEY", True, True, True, "Global edge inference infrastructure"),
    ProviderMeta(151, "linode_akamai_ai", "Linode / Akamai Cloud AI", "linode.com", "https://api.linode.com/v4/ai", Protocol.CUSTOM_REST, Tier.INFRA_HOST, "akamai-node", "LINODE_TOKEN", False, True, True, "Akamai distributed cloud compute"),
    ProviderMeta(152, "gcore_edge_ai", "Gcore Inference at Edge", "gcore.com", "https://api.gcore.com/ai/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "llama-3-70b", "GCORE_API_KEY", True, True, True, "Sub-30ms global edge nodes"),
    ProviderMeta(153, "crusoe_cloud", "Crusoe Cloud", "crusoe.ai", "https://api.crusoecloud.com/v1", Protocol.OPENAI_COMPAT, Tier.INFRA_HOST, "crusoe-llama-70b", "CRUSOE_KEY", False, True, True, "Clean energy GPU compute"),
    ProviderMeta(154, "coreweave", "CoreWeave", "coreweave.com", "https://api.coreweave.com/v1", Protocol.OPENAI_COMPAT, Tier.INFRA_HOST, "coreweave-cluster", "COREWEAVE_KEY", False, True, True, "Frontier scale GPU cloud"),
    ProviderMeta(155, "tensordock", "TensorDock", "tensordock.com", "https://marketplace.tensordock.com/api/v0", Protocol.CUSTOM_REST, Tier.INFRA_HOST, "tensordock-host", "TENSORDOCK_KEY", False, True, True, "Decentralized GPU marketplace"),
    ProviderMeta(156, "vast_ai", "Vast.ai", "vast.ai", "https://console.vast.ai/api/v0", Protocol.CUSTOM_REST, Tier.INFRA_HOST, "vast-host", "VAST_API_KEY", False, True, True, "Global P2P GPU rental"),
    ProviderMeta(157, "salad_cloud", "SaladCloud", "salad.com", "https://api.salad.com/api/public", Protocol.CUSTOM_REST, Tier.INFRA_HOST, "salad-inference", "SALAD_API_KEY", False, True, True, "Consumer GPU compute cloud"),
    ProviderMeta(158, "akash_chat", "Akash Chat API", "akash.network", "https://chatapi.akash.network/api/v1", Protocol.OPENAI_COMPAT, Tier.ZERO_KEY, "Meta-Llama-3-1-405B-Instruct-FP8", None, True, False, True, "Decentralized cloud 100% free chat endpoint"),
    ProviderMeta(159, "io_net", "io.net (IO Intelligence)", "io.net", "https://api.io.net/v1", Protocol.OPENAI_COMPAT, Tier.INFRA_HOST, "llama-3.1-70b", "IONET_API_KEY", True, True, True, "World largest decentralized GPU cluster"),
    ProviderMeta(160, "render_network", "Render Network", "rendernetwork.com", "https://api.rendernetwork.com/v1", Protocol.CUSTOM_REST, Tier.INFRA_HOST, "render-octane", "RENDER_NET_KEY", False, True, True, "Decentralized GPU rendering and AI"),
    ProviderMeta(161, "gensyn", "Gensyn", "gensyn.ai", "https://api.gensyn.ai/v1", Protocol.CUSTOM_REST, Tier.INFRA_HOST, "gensyn-worker", "GENSYN_KEY", False, True, True, "Decentralized compute verification"),
    ProviderMeta(162, "ritual_infernet", "Ritual (Infernet)", "ritual.net", "https://api.ritual.net/v1", Protocol.CUSTOM_REST, Tier.INFRA_HOST, "infernet-node", "RITUAL_KEY", False, True, True, "Verifiable AI coprocessor network"),
    ProviderMeta(163, "allora_network", "Allora Network", "allora.network", "https://api.allora.network/v1", Protocol.CUSTOM_REST, Tier.REASONING, "allora-topic-1", "ALLORA_KEY", True, True, True, "Self-improving decentralized AI network"),
    ProviderMeta(164, "gaianet", "GaiaNet", "gaianet.ai", "https://llama.us.gaianet.network/v1", Protocol.OPENAI_COMPAT, Tier.ZERO_KEY, "llama", None, True, False, True, "Decentralized personal AI node network"),
    ProviderMeta(165, "olas_autonolas", "Olas / Autonolas", "olas.network", "https://api.olas.network/v1", Protocol.CUSTOM_REST, Tier.REASONING, "autonolas-mech", "OLAS_KEY", False, True, True, "Autonomous agent economy"),
    ProviderMeta(166, "morpheus_ai", "Morpheus AI", "mor.org", "https://api.mor.org/v1", Protocol.OPENAI_COMPAT, Tier.ZERO_KEY, "mor-smart-agent", None, True, False, True, "Peer-to-peer compute network for AI"),
    ProviderMeta(167, "nesa_ai", "Nesa AI", "nesa.ai", "https://api.nesa.ai/v1", Protocol.OPENAI_COMPAT, Tier.REASONING, "nesa-shield-1", "NESA_KEY", False, True, True, "Privacy-first Layer 1 inference"),
    ProviderMeta(168, "koyeb_serverless_gpus", "Koyeb Serverless GPUs", "koyeb.com", "https://api.koyeb.com/v1", Protocol.CUSTOM_REST, Tier.INFRA_HOST, "koyeb-gpu-worker", "KOYEB_TOKEN", True, True, True, "Global serverless cloud deployment"),
    ProviderMeta(169, "beam_cloud", "Beam Cloud", "beam.cloud", "https://api.beam.cloud/v1", Protocol.CUSTOM_REST, Tier.INFRA_HOST, "beam-runner", "BEAM_TOKEN", True, True, True, "Serverless compute on custom containers"),
    ProviderMeta(170, "cerebrium", "Cerebrium", "cerebrium.ai", "https://api.cortex.cerebrium.ai/v4", Protocol.CUSTOM_REST, Tier.FAST_EXEC, "cerebrium-endpoint", "CEREBRIUM_KEY", True, True, True, "Serverless deployment framework"),
    ProviderMeta(171, "banana_dev", "Banana.dev", "banana.dev", "https://api.banana.dev/v1", Protocol.CUSTOM_REST, Tier.FAST_EXEC, "banana-runner", "BANANA_API_KEY", False, True, True, "Serverless GPU inference backend"),
    ProviderMeta(172, "mystic_ai", "Mystic.ai", "mystic.ai", "https://api.mystic.ai/v4", Protocol.CUSTOM_REST, Tier.FAST_EXEC, "pipeline-cluster", "MYSTIC_TOKEN", True, True, True, "Pipeline serverless ML deployment"),
    ProviderMeta(173, "monsterapi", "MonsterAPI", "monsterapi.ai", "https://api.monsterapi.ai/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "meta-llama/Meta-Llama-3-70B-Instruct", "MONSTER_API_KEY", True, True, True, "Low-cost GPU optimization engine"),
    ProviderMeta(174, "clarifai", "Clarifai", "clarifai.com", "https://api.clarifai.com/v2", Protocol.CUSTOM_REST, Tier.REASONING, "general-image-recognition", "CLARIFAI_KEY", True, True, True, "Enterprise computer vision and LLM hub"),
    ProviderMeta(175, "nlp_cloud", "NLP Cloud", "nlpcloud.com", "https://api.nlpcloud.io/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "chatdolphin", "NLPCLOUD_KEY", True, True, True, "High performance NLP API endpoints"),
    ProviderMeta(176, "forefront_ai", "Forefront AI", "forefront.ai", "https://api.forefront.ai/v1", Protocol.OPENAI_COMPAT, Tier.REASONING, "forefront-chat", "FOREFRONT_KEY", True, True, True, "Fine-tuned models with enterprise safety"),
    ProviderMeta(177, "goose_ai", "GooseAI", "goose.ai", "https://api.goose.ai/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "gpt-neo-20b", "GOOSE_KEY", False, True, True, "Fully managed NLP API service"),
    ProviderMeta(178, "gonka_ai", "Gonka AI", "gonka.ai", "https://api.gonka.ai/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "gonka-fast", "GONKA_KEY", False, True, True, "Specialized low-latency inference"),
    ProviderMeta(179, "nous_research", "Nous Research Portal", "nousresearch.com", "https://api.nousresearch.com/v1", Protocol.OPENAI_COMPAT, Tier.REASONING, "Hermes-3-Llama-3.1-70B", "NOUS_API_KEY", True, True, True, "Hermes series reasoning models"),
    ProviderMeta(180, "ollama_cloud", "Ollama Cloud API", "ollama.com", "http://localhost:11434/api", Protocol.CUSTOM_REST, Tier.ZERO_KEY, "llama3.2:latest", None, True, False, True, "Local and self-hosted private models"),
    ProviderMeta(181, "targon_manifold", "Targon (Manifold Labs)", "targon.com", "https://api.targon.com/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "targon-llama", "TARGON_KEY", False, True, True, "Bittensor subnet 4 inference"),
    ProviderMeta(182, "nineteen_ai", "Nineteen AI (Rayon Labs)", "nineteen.ai", "https://api.nineteen.ai/v1", Protocol.OPENAI_COMPAT, Tier.REASONING, "rayon-chat", "NINETEEN_KEY", False, True, True, "Bittensor subnet 19 inference network"),
    ProviderMeta(183, "corcel_bittensor", "Corcel (Bittensor)", "corcel.io", "https://api.corcel.io/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "cortext-ultra", "CORCEL_API_KEY", True, True, True, "Decentralized subnet 1 aggregator"),
    ProviderMeta(184, "sybil_bittensor", "Sybil (Bittensor)", "sybil.com", "https://api.sybil.com/v1", Protocol.OPENAI_COMPAT, Tier.REASONING, "sybil-agent", "SYBIL_KEY", False, True, True, "Decentralized intelligence proxy"),
    ProviderMeta(185, "opengradient", "OpenGradient", "opengradient.ai", "https://api.opengradient.ai/v1", Protocol.CUSTOM_REST, Tier.REASONING, "og-model-1", "OPENGRADIENT_KEY", False, True, True, "Verifiable on-chain intelligence"),
    ProviderMeta(186, "lilypad_network", "Lilypad Network", "lilypad.tech", "https://api.lilypad.tech/v1", Protocol.CUSTOM_REST, Tier.INFRA_HOST, "lilypad-worker", "LILYPAD_KEY", False, True, True, "Serverless distributed AI network"),
    ProviderMeta(187, "atoma_network", "Atoma Network", "atoma.network", "https://api.atoma.network/v1", Protocol.OPENAI_COMPAT, Tier.FAST_EXEC, "atoma-llama", "ATOMA_KEY", True, True, True, "Permissionless inference network"),
    ProviderMeta(188, "zerogravity_0g", "0G Labs (ZeroGravity)", "0g.ai", "https://api.0g.ai/v1", Protocol.OPENAI_COMPAT, Tier.INFRA_HOST, "0g-compute", "ZEROG_KEY", False, True, True, "Data availability and decentralized AI"),
    ProviderMeta(189, "flock_io", "Flock.io", "flock.io", "https://api.flock.io/v1", Protocol.OPENAI_COMPAT, Tier.REASONING, "flock-agent", "FLOCK_KEY", False, True, True, "Co-creation platform for AI agents"),
    ProviderMeta(190, "sentient_xyz", "Sentient", "sentient.xyz", "https://api.sentient.xyz/v1", Protocol.CUSTOM_REST, Tier.REASONING, "sentient-core", "SENTIENT_KEY", False, True, True, "Open-source AGI development collective"),
    ProviderMeta(191, "aethir", "Aethir", "aethir.com", "https://api.aethir.com/v1", Protocol.CUSTOM_REST, Tier.INFRA_HOST, "aethir-node", "AETHIR_KEY", False, True, True, "Enterprise grade decentralized GPU cloud"),
    ProviderMeta(192, "parasail", "Parasail", "parasail.io", "https://api.parasail.io/v1", Protocol.CUSTOM_REST, Tier.INFRA_HOST, "parasail-node", "PARASAIL_KEY", False, True, True, "DePIN coordination layer"),
    ProviderMeta(193, "phala_network", "Phala Network", "phala.network", "https://api.phala.network/v1", Protocol.CUSTOM_REST, Tier.REASONING, "phala-agent-contract", "PHALA_KEY", True, True, True, "TEE verifiable AI agent contracts"),
    ProviderMeta(194, "marlin_oyster", "Marlin Oyster", "marlin.org", "https://api.marlin.org/v1", Protocol.CUSTOM_REST, Tier.INFRA_HOST, "oyster-enclave", "MARLIN_KEY", False, True, True, "Confidential computing with TEEs"),
    ProviderMeta(195, "redpill_ai", "RedPill AI", "redpill.ai", "https://api.redpill.ai/v1", Protocol.OPENAI_COMPAT, Tier.ROUTERS, "redpill-balanced", "REDPILL_KEY", False, True, True, "Dynamic model routing gateway"),
    ProviderMeta(196, "kagi_fastgpt", "Kagi FastGPT", "kagi.com", "https://kagi.com/api/v0/fastgpt", Protocol.CUSTOM_REST, Tier.SEARCH_WEB, "fastgpt", "KAGI_API_KEY", False, True, True, "Instant search engine answers"),
    ProviderMeta(197, "gmi_cloud", "GMI Cloud", "gmicloud.ai", "https://api.gmicloud.ai/v1", Protocol.OPENAI_COMPAT, Tier.INFRA_HOST, "gmi-h100-cluster", "GMI_KEY", False, True, True, "NVIDIA elite cloud partner GPU cloud"),
    ProviderMeta(198, "voltage_park", "Voltage Park", "voltagepark.com", "https://api.voltagepark.com/v1", Protocol.OPENAI_COMPAT, Tier.INFRA_HOST, "vp-cluster", "VOLTAGEPARK_KEY", False, True, True, "Large scale cluster inference"),
    ProviderMeta(199, "cudo_compute", "Cudo Compute", "cudocompute.com", "https://api.cudocompute.com/v1", Protocol.CUSTOM_REST, Tier.INFRA_HOST, "cudo-node", "CUDO_KEY", False, True, True, "Sustainable distributed GPU compute"),
]

# Lookup map by slug
PROVIDERS_MAP: Dict[str, ProviderMeta] = {p.slug: p for p in ALL_PROVIDERS}


def get_providers_by_tier(tier: Tier) -> List[ProviderMeta]:
    return [p for p in ALL_PROVIDERS if p.tier == tier]


def get_active_key(meta: ProviderMeta) -> Optional[str]:
    """Retrieve actual key configured in environment or secure DPAPI vault for this provider."""
    if not meta.requires_key:
        return "ZERO_KEY_FREE"
    if meta.env_key:
        val = os.getenv(meta.env_key)
        if val and val.strip():
            return val.strip()
    try:
        from .onboarding.vault import vault
        vault_val = vault.get_secret(meta.slug)
        if vault_val and vault_val.strip():
            return vault_val.strip()
    except Exception:
        pass
    return None
