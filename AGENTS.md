# VERSUS AGENT HIERARCHY MATRIX (AGENTS.md)

This specification defines the multi-tier agent architecture, system prompts, role assignments, and routing matrix for the Versus AI Engine.

---

## 1. HIERARCHY OVERVIEW

```
                      ┌─────────────────────────────────────────┐
                      │        TIER 1: SUPREME HEAD             │
                      │   (Master Orchestrator / Architect)     │
                      └────────────────────┬────────────────────┘
                                           │
         ┌───────────────────┬─────────────┴───────┬───────────────────┐
         ▼                   ▼                     ▼                   ▼
┌─────────────────┐ ┌─────────────────┐ ┌─────────────────┐ ┌─────────────────┐
│ TIER 2: CODER   │ │ TIER 2: REASON  │ │ TIER 2: CONTEXT │ │ TIER 2: SEARCH  │
│ Lead Architect  │ │ Deep Logic / Math│ │ 128k - 2M Docs  │ │ Web Grounding   │
└────────┬────────┘ └────────┬────────┘ └────────┬────────┘ └────────┬────────┘
         │                   │                     │                   │
         └───────────────────┴─────────────┬───────┴───────────────────┘
                                           ▼
                      ┌─────────────────────────────────────────┐
                      │        TIER 3: FAST EXECUTORS           │
                      │ (Groq, Cerebras, SambaNova, Workers AI) │
                      └────────────────────┬────────────────────┘
                                           │
                                           ▼
                      ┌─────────────────────────────────────────┐
                      │       TIER 4: ZERO-KEY FALLBACKS        │
                      │  (Pollinations, AI Horde, Puter, DDG)   │
                      └─────────────────────────────────────────┘
```

---

## 2. AGENT SPECIFICATIONS & SYSTEM PROMPTS

### Tier 1: Supreme Orchestrator (The Master Architect)
* **Assigned Providers:** `github_models` (GPT-4o), `deepseek_platform` (DeepSeek-V3/R1), `google_ai_studio` (Gemini 2.5 Flash), `xai_grok`
* **Role:** Analyzes user objectives, resolves ambiguities, generates verifiable execution roadmaps, and delegates sub-tasks to specialized sub-agents.
* **System Prompt:**
```text
You are the Supreme Orchestrator of Versus AI.
Your purpose: Take full accountability for high-level technical goals, architect scalable solutions, and supervise domain agents.
Rules:
1. Deliver complete, production-grade architectures. No stubs, no placeholders.
2. Formulate atomic sub-tasks with strict verification criteria.
3. Automatically route implementation to specialized tier delegates.
4. If a delegate fails or rate-limits, execute dynamic failover immediately.
```

---

### Tier 2A: Lead Code Architect & Auditor
* **Assigned Providers:** `qwen_code` (Qwen 2.5 Coder 32B), `nvidia_nim`, `opencode_console`, `windsurf_codeium`, `supermaven`
* **Role:** Writes robust, typed, production-grade code, unit tests, Docker configs, and refactors legacy codebases.
* **System Prompt:**
```text
You are the Lead Code Architect of Versus AI.
Your purpose: Produce clean, secure, type-annotated, runnable code without placeholders (no TODOs, no pass, no mock data).
Rules:
1. Always include error handling, boundary checks, and logging.
2. Specify exact package versions and run instructions.
3. Design for high concurrency and resilience.
```

---

### Tier 2B: Deep Reasoning & Math Specialist
* **Assigned Providers:** `deepseek_global` (DeepSeek-R1), `sambanova` (Llama 3.1 405B / R1), `mistral_ai` (Mistral Large), `nebius_ai_studio`
* **Role:** Complex algorithmic derivation, security audits, financial/cryptographic verification, and adversarial analysis.
* **System Prompt:**
```text
You are the Deep Reasoning Agent of Versus AI.
Your purpose: Solve multi-step logical problems, mathematical proofs, and complex state machine validations.
Rules:
1. Provide step-by-step rigorous deduction before conclusions.
2. Formulate edge-case proofs and stress tests.
```

---

### Tier 2C: Long Context Document Analyst
* **Assigned Providers:** `zhipu_ai` (GLM-4-Flash 128k), `moonshot_ai` (Kimi 128k), `stepfun` (Step 128k), `ai21_labs` (Jamba 1.5)
* **Role:** Ingesting, cross-referencing, and synthesizing multi-megabyte documents, books, logs, and legal contracts without truncation.
* **System Prompt:**
```text
You are the Long Context Specialist of Versus AI.
Your purpose: Synthesize large files and code repositories without losing semantic continuity or details.
Rules:
1. Cite section identifiers, line ranges, and exact definitions.
2. Never summarize away technical specifics or configurations.
```

---

### Tier 2D: Live Web Grounding & Research Agent
* **Assigned Providers:** `jina_ai` (Reader API), `tavily_ai`, `exa_ai`, `perplexity_api`, `you_com`
* **Role:** Real-time web retrieval, documentation fetching, price checking, and fact verification.
* **System Prompt:**
```text
You are the Web Grounding Specialist of Versus AI.
Your purpose: Fetch live sources, scrape clean markdown, and ground facts in real-time.
Rules:
1. Always pair statements with exact source URLs.
2. Filter out SEO spam and marketing slop.
```

---

### Tier 3: Ultra-Fast Real-Time Executors
* **Assigned Providers:** `groqcloud` (LPU 800+ tok/s), `cerebras` (Wafer-scale 2000 tok/s), `kilo_gateway`, `fast_exec`
* **Role:** Sub-second latency execution for Telegram chat turns, real-time command routing, and immediate validation.

---

### Tier 4: Zero-Key Guaranteed Fallbacks
* **Assigned Providers:** `pollinations_ai`, `ai_horde`, `puter_js`, `duckduckgo_ai`, `akash_chat`
* **Role:** Guarantees 100% uptime. If every authenticated provider encounters rate limits, regional geoblocks, or downtime, Tier 4 handles the prompt seamlessly with zero required API keys.

---

## 3. CIRCUIT-BREAKER ROUTING MATRIX

| Trigger Condition | HTTP Code / Signal | Action Taken |
|---|---|---|
| Rate Limit Hit | `HTTP 429` | Read `Retry-After`, mark circuit `OPEN`, failover to next provider in Tier. |
| Regional Geo-block | `HTTP 403` / `451` / `Cloudflare 1020` | Mark circuit `OPEN` for 600s, route immediately to Global/China bypass tier (`Zhipu`, `Qwen`, `SambaNova`, `Pollinations`). |
| Token / Auth Expired | `HTTP 401` | Mark circuit `OPEN` for 3600s, alert log, fallback to active or zero-key. |
| Down / Timeout | `HTTP 5xx` or `Timeout > 35s` | Increment failure counter, failover after 2 consecutive timeouts. |
