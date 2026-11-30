from __future__ import annotations
import asyncio
import logging
import time
from typing import Any, Dict, List, Optional

from .delegator import delegator
from .providers_registry import ALL_PROVIDERS, PROVIDERS_MAP, ProviderMeta, Tier

logger = logging.getLogger("versus.swarm_tree")


class FreeSwarmTreeOrchestrator:
    """
    Multi-Agent Swarm Tree using active providers from the registry.
    """

    async def execute_tree(self, user_prompt: str) -> Dict[str, Any]:
        start_ts = time.perf_counter()

        orchestrator_sys = (
            "Split the user's request into 3 parallel subtasks:\n"
            "===ARCH===\n<architectural specification>\n"
            "===CODE===\n<implementation requirements>\n"
            "===QA===\n<edge cases and verification checklist>"
        )

        try:
            decomp_res = await delegator.execute_prompt(
                prompt=user_prompt,
                system_instruction=orchestrator_sys,
                preferred_slug="google_ai_studio"
            )
            raw_decomp = decomp_res.get("text", "")
        except Exception:
            raw_decomp = f"===ARCH===\n{user_prompt}\n===CODE===\n{user_prompt}\n===QA===\nGeneral check"

        arch_task = user_prompt
        code_task = user_prompt
        qa_task = user_prompt

        if "===ARCH===" in raw_decomp and "===CODE===" in raw_decomp:
            parts = raw_decomp.split("===CODE===")
            arch_task = parts[0].replace("===ARCH===", "").strip()
            rest = parts[1]
            if "===QA===" in rest:
                c_part, q_part = rest.split("===QA===")
                code_task = c_part.strip()
                qa_task = q_part.strip()
            else:
                code_task = rest.strip()

        async def run_worker(prompt: str, slug: str, role: str) -> Dict[str, str]:
            try:
                res = await delegator.execute_provider_direct(slug, prompt, role)
                return {"role": role, "provider": slug, "text": res}
            except Exception as exc:
                try:
                    fallback_res = await delegator.execute_prompt(prompt, role)
                    return {
                        "role": role,
                        "provider": fallback_res.get("slug", "auto"),
                        "text": fallback_res.get("text", ""),
                    }
                except Exception:
                    return {"role": role, "provider": "failed", "text": f"Worker error: {exc}"}

        worker_tasks = [
            run_worker(arch_task, "groqcloud", "Architecture & System Design Specialist"),
            run_worker(code_task, "inception_ai", "Lead Implementation & Systems Engineer"),
            run_worker(qa_task, "openrouter", "Security, QA & Verification Auditor"),
        ]

        worker_results = await asyncio.gather(*worker_tasks, return_exceptions=True)

        synthesis_prompt = f"User Request: {user_prompt}\n\nWorker Findings:\n"
        for w in worker_results:
            if isinstance(w, dict):
                synthesis_prompt += f"\n--- [{w.get('role')} via {w.get('provider')}]:\n{w.get('text', '')[:1200]}\n"

        synthesis_sys = (
            "Synthesize the worker findings into one cohesive, production-ready solution. "
            "No meta-commentary or placeholders."
        )

        final_res = await delegator.execute_prompt(
            prompt=synthesis_prompt,
            system_instruction=synthesis_sys,
            preferred_slug="google_ai_studio"
        )

        elapsed = round(time.perf_counter() - start_ts, 2)
        return {
            "mode": "free_swarm_tree",
            "orchestrator": final_res.get("provider", "Auto"),
            "workers": [w.get("provider", "auto") for w in worker_results if isinstance(w, dict)],
            "elapsed_sec": elapsed,
            "result": final_res.get("text", "")
        }

swarm_tree = FreeSwarmTreeOrchestrator()
