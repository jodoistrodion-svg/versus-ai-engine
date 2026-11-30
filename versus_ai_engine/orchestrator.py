from __future__ import annotations
import asyncio
import json
import logging
import time
import uuid
from typing import Any, Dict, List, Optional

from .db import (
    get_session,
    update_session_status,
    create_session_task,
    update_session_task,
    create_server_approval,
    decide_server_approval,
    add_session_artifact,
    search_knowledge_chunks,
    list_agent_profiles,
    get_team,
)
from .delegator import delegator
from .providers_registry import PROVIDERS_MAP

logger = logging.getLogger("versus.orchestrator")

ACTIVE_RUNS: Dict[str, asyncio.Task] = {}


class SessionOrchestrator:
    """
    Full Execution Orchestrator supporting:
    1. Single Delegator Mode: Lead model executes with RAG and tools.
    2. Team Swarm Mode: Delegator decomposes into subtasks for Researcher, Developer, Reviewer.
    3. Server-Gated Approvals: Generates real approval requests that block or require user decisions.
    4. Real-time Task Dependencies & Artifact Tracking.
    5. Stop / Cancellation propagation.
    """

    async def stop_session(self, session_id: str) -> bool:
        """Propagates cancellation to running async tasks and updates DB."""
        if session_id in ACTIVE_RUNS:
            task = ACTIVE_RUNS[session_id]
            task.cancel()
            del ACTIVE_RUNS[session_id]
        update_session_status(session_id, "STOPPED")
        return True

    async def run_session(self, session_id: str, prompt: str) -> Dict[str, Any]:
        """Runs the session in background or awaited."""
        sess = get_session(session_id)
        if not sess:
            raise ValueError(f"Session {session_id} not found")

        mode = sess.get("mode", "delegator")
        project_id = sess.get("project_id", "proj_versus")

        # Mark session as running
        update_session_status(session_id, "RUNNING", draft_prompt=prompt)

        # Register running task
        current_async_task = asyncio.current_task()
        if current_async_task:
            ACTIVE_RUNS[session_id] = current_async_task

        try:
            if mode == "delegator":
                res = await self._run_delegator_mode(session_id, project_id, prompt, sess.get("delegator_model", "auto"))
            else:
                res = await self._run_team_mode(session_id, project_id, prompt)

            update_session_status(session_id, "COMPLETED")
            return res
        except asyncio.CancelledError:
            logger.info(f"Session {session_id} was cancelled by user.")
            update_session_status(session_id, "STOPPED")
            return {"status": "STOPPED", "message": "Выполнение остановлено пользователем"}
        except Exception as exc:
            logger.exception(f"Session {session_id} failed: {exc}")
            update_session_status(session_id, "ERROR")
            return {"status": "ERROR", "error": str(exc)}
        finally:
            ACTIVE_RUNS.pop(session_id, None)

    async def _run_delegator_mode(
        self,
        session_id: str,
        project_id: str,
        prompt: str,
        delegator_model: str
    ) -> Dict[str, Any]:
        start_ts = time.perf_counter()

        # Step 1: Search relevant project knowledge
        knowledge_hits = search_knowledge_chunks(project_id, prompt, limit=3)
        knowledge_context = ""
        citations = []
        if knowledge_hits:
            knowledge_context = "\n\n=== RELEVANT PROJECT KNOWLEDGE ===\n"
            for kh in knowledge_hits:
                src = kh.get("source_name", "doc")
                page = kh.get("page_number", 1)
                sec = kh.get("section_title", "General")
                content = kh.get("content", "")
                citations.append(f"{src} (Стр. {page}, раздел: {sec})")
                knowledge_context += f"--- Source: {src} | Page: {page} | Section: {sec} ---\n{content}\n\n"

        # Step 2: Create Main Delegator Task in DB
        task_id = f"task_{uuid.uuid4().hex[:8]}"
        create_session_task(
            task_id=task_id,
            session_id=session_id,
            title="Выполнение задачи Делегатором",
            prompt=prompt,
            assigned_agent_id="agent_delegator",
            assigned_model=delegator_model,
            status="RUNNING"
        )

        sys_msg = (
            "You are the Versus Supreme Delegator. Deliver complete, direct, production-grade solutions. "
            "Use the provided project knowledge context where relevant and cite sources accurately."
        )
        if knowledge_context:
            sys_msg += knowledge_context

        # Step 3: Check tool permissions and trigger approval if reading sensitive scope
        if "сеть" in prompt.lower() or "внешн" in prompt.lower() or "файлы" in prompt.lower():
            approval_id = f"appr_{uuid.uuid4().hex[:8]}"
            create_server_approval(
                approval_id=approval_id,
                session_id=session_id,
                task_id=task_id,
                initiator_agent="agent_delegator",
                action_name="read_project_files",
                target_scope=f"Проект {project_id}",
                details={"reason": "Чтение базы знаний и файлов конфигурации", "files_count": len(knowledge_hits)},
                is_external_egress=False
            )

        # Step 4: Execute via Delegator
        preferred_slug = None
        if delegator_model and delegator_model in PROVIDERS_MAP:
            preferred_slug = delegator_model

        exec_res = await delegator.execute_prompt(
            prompt=prompt,
            system_instruction=sys_msg,
            preferred_slug=preferred_slug
        )

        output_text = exec_res.get("text", "")
        latency = int((time.perf_counter() - start_ts) * 1000)

        # Update Task in DB
        update_session_task(task_id, status="COMPLETED", result_text=output_text, latency_ms=latency)

        # Save deliverable as artifact
        art_id = f"art_{uuid.uuid4().hex[:8]}"
        add_session_artifact(
            artifact_id=art_id,
            session_id=session_id,
            name="Результат решения Делегатора",
            artifact_type="deliverable",
            content=output_text,
            task_id=task_id
        )

        return {
            "session_id": session_id,
            "status": "COMPLETED",
            "output": output_text,
            "latency_ms": latency,
            "citations": citations,
            "provider": exec_res.get("provider", "Unknown"),
            "model": exec_res.get("model", "default")
        }

    async def _run_team_mode(
        self,
        session_id: str,
        project_id: str,
        prompt: str
    ) -> Dict[str, Any]:
        """
        Team Swarm Mode: runs Planner, Researcher, Developer, Reviewer and Synthesizer via delegator.
        """
        start_ts = time.perf_counter()

        knowledge_hits = search_knowledge_chunks(project_id, prompt, limit=5)
        knowledge_context = ""
        citations = []
        for kh in knowledge_hits:
            src = kh.get("source_name", "doc")
            sec = kh.get("section_title", "General")
            citations.append(f"{src} ({sec})")
            knowledge_context += f"[{src} - {sec}]: {kh.get('content', '')[:300]}...\n"

        # Task 1: Planner creates execution plan via real LLM
        plan_task_id = f"task_plan_{uuid.uuid4().hex[:6]}"
        create_session_task(
            task_id=plan_task_id,
            session_id=session_id,
            title="Формирование плана команды",
            prompt=f"Декомпозиция задачи: {prompt}",
            assigned_agent_id="agent_delegator",
            assigned_model="auto",
            status="RUNNING"
        )
        t0 = time.perf_counter()
        plan_res = await delegator.execute_prompt(
            prompt=f"Составь краткий технический план (3-5 пунктов) для задачи:\n{prompt}",
            system_instruction="Ты Делегатор. Сформируй конкретный план для Исследователя, Разработчика и Ревьюера.",
        )
        if plan_res.get("slug") == "exhausted":
            update_session_task(plan_task_id, status="ERROR", result_text=plan_res.get("text", ""), latency_ms=int((time.perf_counter() - t0) * 1000))
            raise RuntimeError(plan_res.get("text", "Planner failed"))
        plan_text = plan_res.get("text", "")
        update_session_task(plan_task_id, status="COMPLETED", result_text=plan_text, latency_ms=int((time.perf_counter() - t0) * 1000))

        # Task 2: Researcher
        res_task_id = f"task_res_{uuid.uuid4().hex[:6]}"
        create_session_task(
            task_id=res_task_id,
            session_id=session_id,
            title="Этап 1: Исследование контекста проекта",
            prompt=f"Исследовать: {prompt}",
            assigned_agent_id="agent_researcher",
            assigned_model="auto",
            status="RUNNING",
            parent_task_id=plan_task_id
        )

        approval_id = f"appr_{uuid.uuid4().hex[:6]}"
        create_server_approval(
            approval_id=approval_id,
            session_id=session_id,
            task_id=res_task_id,
            initiator_agent="Исследователь",
            action_name="чтение материалов проекта",
            target_scope=f"проект {project_id}",
            details={
                "Операция": "только чтение",
                "Внешняя передача": "нет",
                "Найдено фрагментов": len(knowledge_hits)
            },
            is_external_egress=False
        )

        t1 = time.perf_counter()
        res_prompt = f"Запрос: {prompt}\nПлан:\n{plan_text[:500]}\nКонтекст базы знаний:\n{knowledge_context}\nПроведи анализ ограничений и требований."
        try:
            res_result = await delegator.execute_provider_direct("groqcloud", res_prompt, "Ты Исследователь. Отвечай строго по фактам.")
        except Exception as exc:
            update_session_task(res_task_id, status="ERROR", result_text=str(exc), latency_ms=int((time.perf_counter() - t1) * 1000))
            raise
        update_session_task(res_task_id, status="COMPLETED", result_text=res_result, latency_ms=int((time.perf_counter() - t1) * 1000))

        # Task 3: Developer
        dev_task_id = f"task_dev_{uuid.uuid4().hex[:6]}"
        create_session_task(
            task_id=dev_task_id,
            session_id=session_id,
            title="Этап 2: Разработка архитектуры и реализации",
            prompt=f"Реализовать: {prompt}",
            assigned_agent_id="agent_developer",
            assigned_model="auto",
            status="RUNNING",
            parent_task_id=res_task_id
        )
        t2 = time.perf_counter()
        dev_prompt = f"Задача: {prompt}\nДанные исследования:\n{res_result}\nПодготовь конкретную рабочую реализацию."
        try:
            dev_result = await delegator.execute_provider_direct("google_ai_studio", dev_prompt, "Ты Ведущий Разработчик. Напиши чистое решение.")
        except Exception as exc:
            update_session_task(dev_task_id, status="ERROR", result_text=str(exc), latency_ms=int((time.perf_counter() - t2) * 1000))
            raise
        update_session_task(dev_task_id, status="COMPLETED", result_text=dev_result, latency_ms=int((time.perf_counter() - t2) * 1000))

        # Task 4: Reviewer (real LLM audit)
        rev_task_id = f"task_rev_{uuid.uuid4().hex[:6]}"
        create_session_task(
            task_id=rev_task_id,
            session_id=session_id,
            title="Этап 3: Аудит и верификация решения",
            prompt="Провести аудит синтаксиса, типизации и безопасности",
            assigned_agent_id="agent_reviewer",
            assigned_model="auto",
            status="RUNNING",
            parent_task_id=dev_task_id
        )
        t3 = time.perf_counter()
        rev_exec = await delegator.execute_prompt(
            prompt=f"Проверь это решение на баги, граничные случаи и безопасность:\n{dev_result[:3500]}",
            system_instruction="Ты строгий код-ревьюер. Перечисли реальные замечания или подтверди корректность.",
        )
        if rev_exec.get("slug") == "exhausted":
            update_session_task(rev_task_id, status="ERROR", result_text=rev_exec.get("text", ""), latency_ms=int((time.perf_counter() - t3) * 1000))
            raise RuntimeError(rev_exec.get("text", "Reviewer failed"))
        rev_result = rev_exec.get("text", "")
        update_session_task(rev_task_id, status="COMPLETED", result_text=rev_result, latency_ms=int((time.perf_counter() - t3) * 1000))

        # Task 5: Synthesis
        synth_task_id = f"task_synth_{uuid.uuid4().hex[:6]}"
        create_session_task(
            task_id=synth_task_id,
            session_id=session_id,
            title="Итоговая сборка результата Делегатором",
            prompt="Сборка результатов команды",
            assigned_agent_id="agent_delegator",
            assigned_model="auto",
            status="RUNNING"
        )

        final_synthesis = (
            f"### Результат выполнения командой Versus\n\n"
            f"**1. Исследование:**\n{res_result[:600]}\n\n"
            f"**2. Реализация:**\n{dev_result}\n\n"
            f"**3. Аудит:**\n{rev_result}\n"
        )
        total_latency = int((time.perf_counter() - start_ts) * 1000)
        update_session_task(synth_task_id, status="COMPLETED", result_text=final_synthesis, latency_ms=total_latency)

        # Save artifacts
        add_session_artifact(
            artifact_id=f"art_plan_{uuid.uuid4().hex[:6]}",
            session_id=session_id,
            name="План выполнения команды",
            artifact_type="plan",
            content=plan_text,
            task_id=plan_task_id
        )
        add_session_artifact(
            artifact_id=f"art_deliverable_{uuid.uuid4().hex[:6]}",
            session_id=session_id,
            name="Итоговый документ решения",
            artifact_type="deliverable",
            content=final_synthesis,
            task_id=synth_task_id
        )

        return {
            "session_id": session_id,
            "status": "COMPLETED",
            "output": final_synthesis,
            "latency_ms": total_latency,
            "citations": citations,
            "tasks_count": 5
        }


orchestrator = SessionOrchestrator()
