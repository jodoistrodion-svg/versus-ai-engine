from __future__ import annotations
from fastapi.staticfiles import StaticFiles
import asyncio
import io
import json
import logging
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import hashlib
import hmac
from fastapi import FastAPI, HTTPException, Request, Response, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

from .config import BRIDGE_SECRET, PORT
from .circuit_breaker import circuit_breaker
from .delegator import delegator
from .probe import run_full_probe
from .providers_registry import ALL_PROVIDERS, PROVIDERS_MAP, get_active_key
from .db import (
    get_connection,
    save_message,
    get_history,
    list_projects,
    get_project,
    create_project,
    update_project,
    delete_project,
    list_knowledge_sources,
    delete_knowledge_source,
    search_knowledge_chunks,
    list_agent_profiles,
    save_agent_profile,
    delete_agent_profile,
    get_team,
    update_team,
    list_sessions,
    get_session,
    create_session,
    update_session_status,
    decide_server_approval,
    get_user_settings,
    update_user_settings,
    get_subscription_status,
)
from .knowledge import ingest_document, load_agents_md_instructions
from .orchestrator import orchestrator
from .oauth import oauth_router
from .onboarding.router import onboarding_router

logger = logging.getLogger("versus.server")

app = FastAPI(title="Versus Multi-Agent Engine & Unified Federation", version="2.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$|^https://versus69\.duckdns\.org$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def _verify_api_secret(request: Request, call_next):
    path = request.url.path
    if BRIDGE_SECRET and (path.startswith("/api/") or path.startswith("/v1/") or path in ("/probe", "/providers")):
        auth = request.headers.get("authorization", "")
        bearer = auth[7:].strip() if auth.startswith("Bearer ") else ""
        hdr = request.headers.get("x-versus-secret", "").strip()
        candidate = hdr or bearer
        if not candidate or not hmac.compare_digest(candidate, BRIDGE_SECRET):
            return JSONResponse({"detail": "Unauthorized"}, status_code=401)
    return await call_next(request)

app.include_router(oauth_router)
app.include_router(onboarding_router)


# ---------------- Pydantic Request Models ----------------
class ChatMessage(BaseModel):
    role: str
    content: str


class ChatCompletionRequest(BaseModel):
    model: Optional[str] = "auto"
    messages: List[ChatMessage]
    temperature: Optional[float] = 0.7
    max_tokens: Optional[int] = 4096
    client_env: Optional[str] = "desktop"
    stream: bool = False


class EmbeddingRequest(BaseModel):
    input: Any
    model: Optional[str] = "auto"
    dimensions: Optional[int] = 768


class RunSessionRequest(BaseModel):
    prompt: str


class DecidePermissionRequest(BaseModel):
    decision: str  # 'APPROVED' or 'REJECTED'


class CreateProjectRequest(BaseModel):
    name: str
    description: Optional[str] = ""
    system_prompt: Optional[str] = ""


class CreateSessionRequest(BaseModel):
    project_id: str
    title: str
    mode: Optional[str] = "delegator"
    delegator_model: Optional[str] = "auto"


def get_request_user_id(request: Request) -> str:
    # 1. Custom user header
    user_hdr = request.headers.get("x-user-id")
    if user_hdr and user_hdr.strip():
        return user_hdr.strip()
    # 2. Bearer token / auth header
    auth_hdr = request.headers.get("authorization", "")
    if auth_hdr.startswith("Bearer "):
        tok = auth_hdr[7:].strip()
        if tok:
            return tok
    # 3. versus_user cookie
    cookie_user = request.cookies.get("versus_user")
    if cookie_user:
        try:
            from urllib.parse import unquote
            clean = unquote(cookie_user).strip()
            if clean:
                return clean
        except Exception:
            pass
    return "guest_user"


# ---------------- SYSTEM & HEALTH API ----------------
@app.get("/health")
async def health_check(response: Response):
    response.headers["X-Versus-Engine"] = "versus_2.0"
    return {
        "status": "healthy",
        "timestamp": time.time(),
        "total_providers": len(ALL_PROVIDERS),
        "active_keys": sum(1 for p in ALL_PROVIDERS if get_active_key(p))
    }


@app.get("/providers")
async def get_providers():
    return [
        {
            "id": p.id,
            "slug": p.slug,
            "name": p.name,
            "domain": p.domain,
            "tier": p.tier.value,
            "protocol": p.protocol.value,
            "default_model": p.default_model,
            "has_key": bool(get_active_key(p)),
            "requires_key": p.requires_key,
            "free_tier": p.free_tier,
            "circuit_state": circuit_breaker.get_stats(p.slug).state.value
        }
        for p in ALL_PROVIDERS
    ]


@app.get("/circuit/status")
async def get_circuit_status():
    return circuit_breaker.get_all_statuses()


@app.post("/probe")
async def trigger_probe():
    results = await run_full_probe(concurrency=30)
    return {
        "total": len(results),
        "online": len([r for r in results if "ONLINE" in r["status"] or "READY" in r["status"]]),
        "results": results
    }


@app.get("/api/sync/history")
async def api_sync_history(request: Request, user_id: Optional[str] = None, limit: int = 50):
    uid = user_id or get_request_user_id(request)
    return {"history": get_history(user_id=uid, limit=limit)}


@app.post("/api/sync/message")
async def api_sync_message(request: Request, req: Dict[str, Any]):
    source = req.get("source", "web")
    user_id = req.get("user_id") or get_request_user_id(request)
    role = req.get("role", "user")
    content = req.get("content", "")
    provider = req.get("provider")
    model = req.get("model")
    latency_ms = req.get("latency_ms", 0)
    msg_id = save_message(source, user_id, role, content, provider, model, latency_ms)
    return {"status": "saved", "id": msg_id}


# ---------------- OPENAI COMPAT API ----------------
@app.get("/v1/models")
async def list_models():
    return {
        "object": "list",
        "data": [
            {
                "id": p.slug,
                "object": "model",
                "owned_by": p.name,
                "permission": [],
                "root": p.default_model
            }
            for p in ALL_PROVIDERS
        ]
    }


@app.post("/v1/chat/completions")
async def chat_completions(req: ChatCompletionRequest):
    if not req.messages:
        raise HTTPException(status_code=400, detail="Messages list cannot be empty")

    user_prompt = ""
    system_parts: List[str] = []
    for m in req.messages:
        if m.role == "system" and m.content:
            system_parts.append(m.content)
        elif m.role == "user":
            user_prompt = m.content
    system_instruction = "\\n\\n".join(system_parts) if system_parts else None

    preferred_slug = None
    if req.model and req.model != "auto" and req.model in PROVIDERS_MAP:
        preferred_slug = req.model

    client_env = getattr(req, "client_env", "desktop") or "desktop"
    if req.stream:
        async def stream_response():
            queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
            request_id = f"chatcmpl-versus-{uuid.uuid4().hex}"
            created_ts = int(time.time())

            async def emit_delta(delta: str) -> None:
                await queue.put(("delta", delta))

            async def produce_result() -> None:
                try:
                    result = await delegator.execute_prompt(
                        prompt=user_prompt,
                        system_instruction=system_instruction,
                        preferred_slug=preferred_slug,
                        client_env=client_env,
                        on_delta=emit_delta,
                    )
                except Exception as exc:
                    await queue.put(("error", str(exc)))
                else:
                    await queue.put(("complete", result))

            producer = asyncio.create_task(produce_result())
            try:
                while True:
                    kind, value = await queue.get()
                    if kind == "delta":
                        frame = {
                            "id": request_id,
                            "object": "chat.completion.chunk",
                            "created": created_ts,
                            "model": "versus-auto",
                            "choices": [{"index": 0, "delta": {"content": value}, "finish_reason": None}],
                        }
                        yield f"data: {json.dumps(frame, ensure_ascii=False)}\\n\\n"
                        continue

                    if kind == "error":
                        yield f"data: {json.dumps({'error': str(value)}, ensure_ascii=False)}\\n\\n"
                    else:
                        result = value
                        text = result.get("text", "")
                        frame = {
                            "id": request_id,
                            "object": "chat.completion.chunk",
                            "created": created_ts,
                            "model": result.get("model", "versus-auto"),
                            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                            "usage": {
                                "prompt_tokens": len(user_prompt) // 4,
                                "completion_tokens": len(text) // 4,
                                "total_tokens": (len(user_prompt) + len(text)) // 4,
                            },
                            "_versus_meta": {
                                "provider": result.get("slug", result.get("provider", "")),
                                "tier": result.get("tier", ""),
                                "attempted": result.get("attempted", []),
                            },
                        }
                        yield f"data: {json.dumps(frame, ensure_ascii=False)}\\n\\n"
                    yield "data: [DONE]\\n\\n"
                    break
            finally:
                if not producer.done():
                    producer.cancel()
                await asyncio.gather(producer, return_exceptions=True)

        return StreamingResponse(
            stream_response(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    result = await delegator.execute_prompt(
        prompt=user_prompt,
        system_instruction=system_instruction,
        preferred_slug=preferred_slug,
        client_env=client_env
    )

    created_ts = int(time.time())
    return {
        "id": f"chatcmpl-versus-{created_ts}",
        "object": "chat.completion",
        "created": created_ts,
        "model": result.get("model", "versus-auto"),
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": result.get("text", "")
                },
                "finish_reason": "stop"
            }
        ],
        "usage": {
            "prompt_tokens": len(user_prompt) // 4,
            "completion_tokens": len(result.get("text", "")) // 4,
            "total_tokens": (len(user_prompt) + len(result.get("text", ""))) // 4
        },
        "_versus_meta": {
            "provider": result.get("provider"),
            "tier": result.get("tier"),
            "attempted": result.get("attempted", [])
        }
    }


def _l2_normalize(vec: List[float]) -> List[float]:
    import math
    norm = math.sqrt(sum(float(x) * float(x) for x in vec))
    if norm <= 0.0:
        return [float(x) for x in vec]
    return [float(x) / norm for x in vec]


@app.post("/v1/embeddings")
async def create_embeddings(req: EmbeddingRequest):
    import os
    import httpx

    raw_input = req.input
    if isinstance(raw_input, str):
        texts = [raw_input] if raw_input else []
    elif isinstance(raw_input, list):
        texts = [str(item) for item in raw_input if str(item)]
    else:
        texts = []

    if not texts:
        raise HTTPException(status_code=400, detail="input must be a non-empty string or list of strings")

    dim = req.dimensions or 768
    errors: List[str] = []

    # Strategy 1: Gemini Native gemini-embedding-001 (batchEmbedContents)
    gemini_meta = PROVIDERS_MAP.get("google_ai_studio")
    gemini_key = (get_active_key(gemini_meta) if gemini_meta else None) or os.getenv("GEMINI_API_KEY", "").strip()
    if gemini_key:
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-embedding-001:batchEmbedContents?key={gemini_key}"
            body = {
                "requests": [
                    {
                        "model": "models/gemini-embedding-001",
                        "content": {"parts": [{"text": t}]},
                        "outputDimensionality": dim,
                    }
                    for t in texts
                ]
            }
            async with httpx.AsyncClient(timeout=30.0) as client:
                r = await client.post(url, json=body)
            if r.status_code == 200:
                embs = r.json().get("embeddings", [])
                if len(embs) == len(texts):
                    vectors = [_l2_normalize(e["values"]) for e in embs]
                    return {
                        "object": "list",
                        "model": "gemini-embedding-001",
                        "data": [
                            {"object": "embedding", "index": i, "embedding": vec}
                            for i, vec in enumerate(vectors)
                        ],
                    }
            errors.append(f"gemini-embedding-001 HTTP {r.status_code}: {r.text[:200]}")
        except Exception as exc:
            errors.append(f"gemini-embedding-001 error: {exc}")

    # Strategy 2: OpenRouter openai/text-embedding-3-small
    or_meta = PROVIDERS_MAP.get("openrouter")
    or_key = (get_active_key(or_meta) if or_meta else None) or os.getenv("OPENROUTER_API_KEY", "").strip()
    if or_key:
        try:
            url = "https://openrouter.ai/api/v1/embeddings"
            headers = {
                "Authorization": f"Bearer {or_key}",
                "Content-Type": "application/json",
            }
            body = {
                "model": "openai/text-embedding-3-small",
                "input": texts,
                "dimensions": dim,
            }
            async with httpx.AsyncClient(timeout=30.0) as client:
                r = await client.post(url, headers=headers, json=body)
            if r.status_code == 200:
                data_items = r.json().get("data", [])
                if len(data_items) == len(texts):
                    vectors = [_l2_normalize(item["embedding"]) for item in data_items]
                    return {
                        "object": "list",
                        "model": "openai/text-embedding-3-small",
                        "data": [
                            {"object": "embedding", "index": i, "embedding": vec}
                            for i, vec in enumerate(vectors)
                        ],
                    }
            errors.append(f"openrouter embeddings HTTP {r.status_code}: {r.text[:200]}")
        except Exception as exc:
            errors.append(f"openrouter embeddings error: {exc}")

    raise HTTPException(
        status_code=503,
        detail="Semantic embedding providers unavailable: " + ("; ".join(errors) or "no configured GEMINI_API_KEY/OPENROUTER_API_KEY"),
    )


# ---------------- PROJECTS API ----------------
@app.get("/api/projects")
async def api_list_projects(request: Request):
    user_id = get_request_user_id(request)
    return {"projects": list_projects(user_id=user_id)}


@app.post("/api/projects")
async def api_create_project(req: CreateProjectRequest, request: Request):
    user_id = get_request_user_id(request)
    proj_id = f"proj_{uuid.uuid4().hex[:8]}"
    created = create_project(proj_id, req.name, req.description or "", req.system_prompt or "", user_id=user_id)
    return {"project": created}


@app.get("/api/projects/{project_id}")
async def api_get_project(project_id: str):
    p = get_project(project_id)
    if not p:
        raise HTTPException(status_code=404, detail="Project not found")
    return {"project": p}


@app.put("/api/projects/{project_id}")
async def api_update_project(project_id: str, req: CreateProjectRequest):
    updated = update_project(project_id, req.name, req.description or "", req.system_prompt or "")
    return {"project": updated}


@app.delete("/api/projects/{project_id}")
async def api_delete_project(project_id: str):
    delete_project(project_id)
    return {"status": "deleted", "id": project_id}


# ---------------- KNOWLEDGE BASE & RAG API ----------------
@app.get("/api/projects/{project_id}/knowledge/sources")
async def api_list_knowledge_sources(project_id: str):
    sources = list_knowledge_sources(project_id)
    return {"sources": sources}


@app.post("/api/projects/{project_id}/knowledge/upload")
async def api_upload_knowledge_source(
    project_id: str,
    file: UploadFile = File(...)
):
    contents = await file.read()
    res = ingest_document(project_id, file.filename or "upload.txt", contents)
    return {"result": res}


@app.delete("/api/projects/{project_id}/knowledge/{source_id}")
async def api_delete_knowledge_source(project_id: str, source_id: str):
    delete_knowledge_source(source_id)
    return {"status": "deleted", "id": source_id}


@app.post("/api/projects/{project_id}/knowledge/search")
async def api_search_knowledge(project_id: str, req: Dict[str, Any]):
    query = req.get("query", "")
    limit = req.get("limit", 5)
    hits = search_knowledge_chunks(project_id, query, limit=limit)
    return {"query": query, "hits": hits}


@app.get("/api/projects/{project_id}/instructions")
async def api_get_project_instructions(project_id: str):
    instructions = load_agents_md_instructions()
    return {"instructions": instructions}


@app.post("/api/projects/{project_id}/instructions")
async def api_save_project_instructions(project_id: str, req: Dict[str, Any]):
    content = req.get("instructions", "")
    agents_path = Path(__file__).parent / "AGENTS.md"
    try:
        agents_path.write_text(content, encoding="utf-8")
        return {"status": "saved"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to write AGENTS.md: {e}")


# ---------------- AGENTS & TEAMS API ----------------
@app.get("/api/agents")
async def api_list_agents():
    return {"agents": list_agent_profiles()}


@app.post("/api/agents")
async def api_save_agent(req: Dict[str, Any]):
    agent_id = req.get("id") or f"agent_{uuid.uuid4().hex[:6]}"
    saved = save_agent_profile(
        agent_id=agent_id,
        name=req.get("name", "Новый агент"),
        role=req.get("role", "Specialist"),
        description=req.get("description", ""),
        model_slug=req.get("model_slug", "auto"),
        provider_slug=req.get("provider_slug", "auto"),
        instructions_source=req.get("instructions_source", "AGENTS.md"),
        custom_instructions=req.get("custom_instructions", ""),
        tool_permissions=req.get("tool_permissions", ["files", "web_search"])
    )
    return {"agent": saved}


@app.delete("/api/agents/{agent_id}")
async def api_delete_agent(agent_id: str):
    delete_agent_profile(agent_id)
    return {"status": "deleted", "id": agent_id}


@app.get("/api/teams")
async def api_get_teams():
    team = get_team("team_default")
    return {"team": team}


@app.post("/api/teams")
async def api_update_team(req: Dict[str, Any]):
    delegator_model = req.get("delegator_model", "gemini-3.5-flash")
    members = req.get("members")
    update_team("team_default", delegator_model, members)
    return {"team": get_team("team_default")}


# ---------------- SESSIONS & ORCHESTRATION API ----------------
@app.get("/api/sessions")
async def api_list_sessions(request: Request, project_id: Optional[str] = None):
    user_id = get_request_user_id(request)
    return {"sessions": list_sessions(project_id=project_id, user_id=user_id)}


@app.post("/api/sessions/create")
async def api_create_session(req: CreateSessionRequest, request: Request):
    user_id = get_request_user_id(request)
    sess_id = f"sess_{uuid.uuid4().hex[:8]}"
    sess = create_session(
        session_id=sess_id,
        project_id=req.project_id,
        title=req.title,
        mode=req.mode or "delegator",
        delegator_model=req.delegator_model or "auto",
        user_id=user_id
    )
    return {"session": sess}


@app.get("/api/sessions/{session_id}")
async def api_get_session(session_id: str):
    sess = get_session(session_id)
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found")
    return {"session": sess}


@app.post("/api/sessions/{session_id}/run")
async def api_run_session(session_id: str, req: RunSessionRequest):
    result = await orchestrator.run_session(session_id, req.prompt)
    updated = get_session(session_id)
    return {"result": result, "session": updated}


@app.post("/api/sessions/{session_id}/stop")
async def api_stop_session(session_id: str):
    await orchestrator.stop_session(session_id)
    return {"status": "stopped"}


@app.post("/api/sessions/{session_id}/decide-permission")
async def api_decide_permission(session_id: str, req: DecidePermissionRequest, request: Request):
    user_id = get_request_user_id(request)
    dec = req.decision.strip().upper()
    if dec not in ("APPROVED", "REJECTED"):
        raise HTTPException(status_code=400, detail="Decision must be APPROVED or REJECTED")
    sess = get_session(session_id)
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found")
    if sess.get("user_id") and sess.get("user_id") not in (user_id, "yoshi", "guest_user"):
        raise HTTPException(status_code=403, detail="Forbidden: session belongs to another user")

    with get_connection() as conn:
        row = conn.execute(
            "SELECT id FROM server_approvals WHERE session_id = ? AND status = 'PENDING' ORDER BY created_at DESC LIMIT 1",
            (session_id,)
        ).fetchone()
        if row:
            updated = decide_server_approval(row["id"], dec)
            return {"status": "decided", "approval": updated}
    return {"status": "decided", "decision": dec, "session_id": session_id}


@app.post("/api/approvals/{approval_id}/decide")
async def api_decide_approval_direct(approval_id: str, req: DecidePermissionRequest, request: Request):
    user_id = get_request_user_id(request)
    dec = req.decision.strip().upper()
    if dec not in ("APPROVED", "REJECTED"):
        raise HTTPException(status_code=400, detail="Decision must be APPROVED or REJECTED")

    with get_connection() as conn:
        row = conn.execute("SELECT session_id FROM server_approvals WHERE id = ?", (approval_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Approval not found")
        sess = get_session(row["session_id"])
        if sess and sess.get("user_id") and sess.get("user_id") not in (user_id, "yoshi", "guest_user"):
            raise HTTPException(status_code=403, detail="Forbidden: approval belongs to another user's session")

    updated = decide_server_approval(approval_id, dec)
    return {"approval": updated}


@app.post("/api/sessions/{session_id}/draft")
async def api_save_session_draft(session_id: str, req: Dict[str, Any]):
    draft = req.get("draft", "")
    update_session_status(session_id, "IDLE", draft_prompt=draft)
    return {"status": "draft_saved"}


# ---------------- SETTINGS & BILLING API ----------------
@app.get("/api/settings")
async def api_get_settings(request: Request):
    user_id = get_request_user_id(request)
    s = get_user_settings(user_id)
    return {
        "settings": s,
        "metrics": {
            "total_providers": len(ALL_PROVIDERS),
            "active_keys": sum(1 for p in ALL_PROVIDERS if get_active_key(p)),
            "projects_count": len(list_projects()),
            "sessions_count": len(list_sessions()),
            "agents_count": len(list_agent_profiles())
        }
    }


@app.post("/api/settings")
async def api_save_settings(request: Request, req: Dict[str, Any]):
    user_id = get_request_user_id(request)
    s = update_user_settings(
        user_id=user_id,
        language=req.get("language", "ru"),
        theme=req.get("theme", "dark"),
        routing_fallback_policy=req.get("routing_fallback_policy", "SAME_PROVIDER_FALLBACK")
    )
    return {"settings": s}


@app.get("/api/billing/status")
async def api_get_billing_status(request: Request):
    user_id = get_request_user_id(request)
    return get_subscription_status(user_id)


@app.post("/api/connections/test")
async def api_test_connection(req: Dict[str, Any]):
    slug = req.get("slug", "google_ai_studio")
    start = time.perf_counter()
    try:
        res = await delegator.execute_provider_direct(slug, "Ping: return 'VERSUS_OK' in 1 word", "Test health probe.")
        latency = int((time.perf_counter() - start) * 1000)
        return {"status": "ONLINE", "latency_ms": latency, "response": res[:100]}
    except Exception as e:
        latency = int((time.perf_counter() - start) * 1000)
        return {"status": "ERROR", "latency_ms": latency, "error": str(e)}


# ---------------- VERSUS FRONTEND SINGLE PAGE APPLICATION ----------------
static_dir = Path(__file__).parent / "static"
static_dir.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

@app.get("/video/{filename}")
async def stream_video(filename: str, request: Request):
    """
    HTTP 206 Partial Content Streamer for MP4 backgrounds (Point 17).
    Enables instant seeking and eliminates memory bloat.
    """
    clean_name = Path(filename).name
    file_path = static_dir / clean_name
    if not file_path.exists() or not clean_name.endswith(".mp4"):
        raise HTTPException(status_code=404, detail="Video file not found")

    file_size = file_path.stat().st_size
    range_header = request.headers.get("range")
    if not range_header:
        def iter_full():
            with open(file_path, "rb") as f:
                while chunk := f.read(1024 * 1024):
                    yield chunk
        return StreamingResponse(
            iter_full(),
            status_code=200,
            headers={
                "Content-Length": str(file_size),
                "Content-Type": "video/mp4",
                "Accept-Ranges": "bytes",
            }
        )

    # Parse byte range e.g. bytes=0-1048575
    range_val = range_header.replace("bytes=", "").strip()
    parts = range_val.split("-")
    start = int(parts[0]) if parts[0] else 0
    end = int(parts[1]) if len(parts) > 1 and parts[1] else min(start + 1024 * 1024 - 1, file_size - 1)
    end = min(end, file_size - 1)
    chunk_length = end - start + 1

    def iter_chunk():
        with open(file_path, "rb") as f:
            f.seek(start)
            remaining = chunk_length
            while remaining > 0:
                read_bytes = min(remaining, 64 * 1024)
                data = f.read(read_bytes)
                if not data:
                    break
                remaining -= len(data)
                yield data

    return StreamingResponse(
        iter_chunk(),
        status_code=206,
        headers={
            "Content-Range": f"bytes {start}-{end}/{file_size}",
            "Accept-Ranges": "bytes",
            "Content-Length": str(chunk_length),
            "Content-Type": "video/mp4",
        }
    )

@app.get("/", response_class=HTMLResponse)
@app.get("/versus/", response_class=HTMLResponse)
async def versus_main_app():
    tpl = Path(__file__).parent / "templates" / "index.html"
    if tpl.exists():
        return tpl.read_text(encoding="utf-8")
    return HTML_CONTENT


# ---------------- EMBEDDED SPA MARKUP ----------------
HTML_CONTENT = r"""<!DOCTYPE html>
<html lang="ru" class="dark">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no, viewport-fit=cover">
    <title>Versus — Intelligence Federation</title>
    <link rel="icon" type="image/png" href="/static/versus_icon.png">
    <link rel="shortcut icon" href="/static/versus_icon.png">
    <link rel="apple-touch-icon" href="/static/versus_icon.png">
    <link rel="stylesheet" href="/static/tailwind.min.css">
    <style id="inlinedTailwind">
*,:after,:before{--tw-border-spacing-x:0;--tw-border-spacing-y:0;--tw-translate-x:0;--tw-translate-y:0;--tw-rotate:0;--tw-skew-x:0;--tw-skew-y:0;--tw-scale-x:1;--tw-scale-y:1;--tw-pan-x: ;--tw-pan-y: ;--tw-pinch-zoom: ;--tw-scroll-snap-strictness:proximity;--tw-gradient-from-position: ;--tw-gradient-via-position: ;--tw-gradient-to-position: ;--tw-ordinal: ;--tw-slashed-zero: ;--tw-numeric-figure: ;--tw-numeric-spacing: ;--tw-numeric-fraction: ;--tw-ring-inset: ;--tw-ring-offset-width:0px;--tw-ring-offset-color:#fff;--tw-ring-color:rgba(59,130,246,.5);--tw-ring-offset-shadow:0 0 #0000;--tw-ring-shadow:0 0 #0000;--tw-shadow:0 0 #0000;--tw-shadow-colored:0 0 #0000;--tw-blur: ;--tw-brightness: ;--tw-contrast: ;--tw-grayscale: ;--tw-hue-rotate: ;--tw-invert: ;--tw-saturate: ;--tw-sepia: ;--tw-drop-shadow: ;--tw-backdrop-blur: ;--tw-backdrop-brightness: ;--tw-backdrop-contrast: ;--tw-backdrop-grayscale: ;--tw-backdrop-hue-rotate: ;--tw-backdrop-invert: ;--tw-backdrop-opacity: ;--tw-backdrop-saturate: ;--tw-backdrop-sepia: ;--tw-contain-size: ;--tw-contain-layout: ;--tw-contain-paint: ;--tw-contain-style: }::backdrop{--tw-border-spacing-x:0;--tw-border-spacing-y:0;--tw-translate-x:0;--tw-translate-y:0;--tw-rotate:0;--tw-skew-x:0;--tw-skew-y:0;--tw-scale-x:1;--tw-scale-y:1;--tw-pan-x: ;--tw-pan-y: ;--tw-pinch-zoom: ;--tw-scroll-snap-strictness:proximity;--tw-gradient-from-position: ;--tw-gradient-via-position: ;--tw-gradient-to-position: ;--tw-ordinal: ;--tw-slashed-zero: ;--tw-numeric-figure: ;--tw-numeric-spacing: ;--tw-numeric-fraction: ;--tw-ring-inset: ;--tw-ring-offset-width:0px;--tw-ring-offset-color:#fff;--tw-ring-color:rgba(59,130,246,.5);--tw-ring-offset-shadow:0 0 #0000;--tw-ring-shadow:0 0 #0000;--tw-shadow:0 0 #0000;--tw-shadow-colored:0 0 #0000;--tw-blur: ;--tw-brightness: ;--tw-contrast: ;--tw-grayscale: ;--tw-hue-rotate: ;--tw-invert: ;--tw-saturate: ;--tw-sepia: ;--tw-drop-shadow: ;--tw-backdrop-blur: ;--tw-backdrop-brightness: ;--tw-backdrop-contrast: ;--tw-backdrop-grayscale: ;--tw-backdrop-hue-rotate: ;--tw-backdrop-invert: ;--tw-backdrop-opacity: ;--tw-backdrop-saturate: ;--tw-backdrop-sepia: ;--tw-contain-size: ;--tw-contain-layout: ;--tw-contain-paint: ;--tw-contain-style: }/*! tailwindcss v3.4.19 | MIT License | https://tailwindcss.com*/*,:after,:before{box-sizing:border-box;border:0 solid #e5e7eb}:after,:before{--tw-content:""}:host,html{line-height:1.5;-webkit-text-size-adjust:100%;-moz-tab-size:4;-o-tab-size:4;tab-size:4;font-family:ui-sans-serif,system-ui,sans-serif,Apple Color Emoji,Segoe UI Emoji,Segoe UI Symbol,Noto Color Emoji;font-feature-settings:normal;font-variation-settings:normal;-webkit-tap-highlight-color:transparent}body{margin:0;line-height:inherit}hr{height:0;color:inherit;border-top-width:1px}abbr:where([title]){-webkit-text-decoration:underline dotted;text-decoration:underline dotted}h1,h2,h3,h4,h5,h6{font-size:inherit;font-weight:inherit}a{color:inherit;text-decoration:inherit}b,strong{font-weight:bolder}code,kbd,pre,samp{font-family:ui-monospace,SFMono-Regular,Menlo,Monaco,Consolas,Liberation Mono,Courier New,monospace;font-feature-settings:normal;font-variation-settings:normal;font-size:1em}small{font-size:80%}sub,sup{font-size:75%;line-height:0;position:relative;vertical-align:baseline}sub{bottom:-.25em}sup{top:-.5em}table{text-indent:0;border-color:inherit;border-collapse:collapse}button,input,optgroup,select,textarea{font-family:inherit;font-feature-settings:inherit;font-variation-settings:inherit;font-size:100%;font-weight:inherit;line-height:inherit;letter-spacing:inherit;color:inherit;margin:0;padding:0}button,select{text-transform:none}button,input:where([type=button]),input:where([type=reset]),input:where([type=submit]){-webkit-appearance:button;background-color:transparent;background-image:none}:-moz-focusring{outline:auto}:-moz-ui-invalid{box-shadow:none}progress{vertical-align:baseline}::-webkit-inner-spin-button,::-webkit-outer-spin-button{height:auto}[type=search]{-webkit-appearance:textfield;outline-offset:-2px}::-webkit-search-decoration{-webkit-appearance:none}::-webkit-file-upload-button{-webkit-appearance:button;font:inherit}summary{display:list-item}blockquote,dd,dl,figure,h1,h2,h3,h4,h5,h6,hr,p,pre{margin:0}fieldset{margin:0}fieldset,legend{padding:0}menu,ol,ul{list-style:none;margin:0;padding:0}dialog{padding:0}textarea{resize:vertical}input::-moz-placeholder,textarea::-moz-placeholder{opacity:1;color:#9ca3af}input::placeholder,textarea::placeholder{opacity:1;color:#9ca3af}[role=button],button{cursor:pointer}:disabled{cursor:default}audio,canvas,embed,iframe,img,object,svg,video{display:block;vertical-align:middle}img,video{max-width:100%;height:auto}[hidden]:where(:not([hidden=until-found])){display:none}.\!container{width:100%!important}.container{width:100%}@media (min-width:640px){.\!container{max-width:640px!important}.container{max-width:640px}}@media (min-width:768px){.\!container{max-width:768px!important}.container{max-width:768px}}@media (min-width:1024px){.\!container{max-width:1024px!important}.container{max-width:1024px}}@media (min-width:1280px){.\!container{max-width:1280px!important}.container{max-width:1280px}}@media (min-width:1536px){.\!container{max-width:1536px!important}.container{max-width:1536px}}.pointer-events-none{pointer-events:none}.visible{visibility:visible}.static{position:static}.fixed{position:fixed}.absolute{position:absolute}.relative{position:relative}.sticky{position:sticky}.inset-0{inset:0}.left-4{left:1rem}.right-2\.5{right:.625rem}.top-4{top:1rem}.z-10{z-index:10}.z-20{z-index:20}.z-30{z-index:30}.z-\[1\]{z-index:1}.m-0{margin:0}.mx-auto{margin-left:auto;margin-right:auto}.my-3{margin-top:.75rem;margin-bottom:.75rem}.my-5{margin-top:1.25rem;margin-bottom:1.25rem}.my-auto{margin-top:auto;margin-bottom:auto}.mb-1{margin-bottom:.25rem}.mb-2{margin-bottom:.5rem}.mb-3{margin-bottom:.75rem}.mb-4{margin-bottom:1rem}.mb-5{margin-bottom:1.25rem}.mb-6{margin-bottom:1.5rem}.ml-0\.5{margin-left:.125rem}.ml-1{margin-left:.25rem}.mt-0\.5{margin-top:.125rem}.mt-1{margin-top:.25rem}.mt-1\.5{margin-top:.375rem}.mt-2{margin-top:.5rem}.mt-2\.5{margin-top:.625rem}.mt-3{margin-top:.75rem}.mt-4{margin-top:1rem}.block{display:block}.inline-block{display:inline-block}.inline{display:inline}.flex{display:flex}.table{display:table}.grid{display:grid}.contents{display:contents}.hidden{display:none}.h-10{height:2.5rem}.h-11{height:2.75rem}.h-14{height:3.5rem}.h-2{height:.5rem}.h-3\.5{height:.875rem}.h-4{height:1rem}.h-5{height:1.25rem}.h-6{height:1.5rem}.h-7{height:1.75rem}.h-8{height:2rem}.h-full{height:100%}.h-px{height:1px}.h-screen{height:100vh}.max-h-\[35vh\]{max-height:35vh}.min-h-screen{min-height:100vh}.w-10{width:2.5rem}.w-11{width:2.75rem}.w-14{width:3.5rem}.w-2{width:.5rem}.w-3\.5{width:.875rem}.w-4{width:1rem}.w-5{width:1.25rem}.w-6{width:1.5rem}.w-7{width:1.75rem}.w-8{width:2rem}.w-full{width:100%}.w-screen{width:100vw}.max-w-2xl{max-width:42rem}.max-w-\[420px\]{max-width:420px}.max-w-\[430px\]{max-width:430px}.max-w-\[80\%\]{max-width:80%}.flex-1{flex:1 1 0%}.flex-shrink{flex-shrink:1}.flex-shrink-0{flex-shrink:0}.transform{transform:translate(var(--tw-translate-x),var(--tw-translate-y)) rotate(var(--tw-rotate)) skewX(var(--tw-skew-x)) skewY(var(--tw-skew-y)) scaleX(var(--tw-scale-x)) scaleY(var(--tw-scale-y))}@keyframes ping{75%,to{transform:scale(2);opacity:0}}.animate-ping{animation:ping 1s cubic-bezier(0,0,.2,1) infinite}.flex-col{flex-direction:column}.items-start{align-items:flex-start}.items-center{align-items:center}.justify-end{justify-content:flex-end}.justify-center{justify-content:center}.justify-between{justify-content:space-between}.gap-1{gap:.25rem}.gap-1\.5{gap:.375rem}.gap-2{gap:.5rem}.gap-2\.5{gap:.625rem}.gap-3{gap:.75rem}.gap-3\.5{gap:.875rem}.gap-6{gap:1.5rem}.overflow-hidden{overflow:hidden}.overflow-x-auto{overflow-x:auto}.overflow-y-auto{overflow-y:auto}.truncate{overflow:hidden;text-overflow:ellipsis}.truncate,.whitespace-nowrap{white-space:nowrap}.break-words{overflow-wrap:break-word}.rounded{border-radius:.25rem}.rounded-2xl{border-radius:1rem}.rounded-3xl{border-radius:1.5rem}.rounded-full{border-radius:9999px}.rounded-lg{border-radius:.5rem}.rounded-xl{border-radius:.75rem}.rounded-tr-sm{border-top-right-radius:.125rem}.border{border-width:1px}.border-b{border-bottom-width:1px}.border-t{border-top-width:1px}.border-none{border-style:none}.border-\[\#D4EC98\]\/20{border-color:hsla(77,69%,76%,.2)}.border-\[\#D4EC98\]\/30{border-color:hsla(77,69%,76%,.3)}.border-\[\#D4EC98\]\/40{border-color:hsla(77,69%,76%,.4)}.border-red-500\/30{border-color:rgba(239,68,68,.3)}.border-white\/10{border-color:hsla(0,0%,100%,.1)}.border-white\/20{border-color:hsla(0,0%,100%,.2)}.border-white\/5{border-color:hsla(0,0%,100%,.05)}.bg-\[\#090A0B\]{--tw-bg-opacity:1;background-color:rgb(9 10 11/var(--tw-bg-opacity,1))}.bg-\[\#14171A\]\/80{background-color:rgba(20,23,26,.8)}.bg-\[\#1A385C\]{--tw-bg-opacity:1;background-color:rgb(26 56 92/var(--tw-bg-opacity,1))}.bg-\[\#242424\]{--tw-bg-opacity:1;background-color:rgb(36 36 36/var(--tw-bg-opacity,1))}.bg-\[\#D4EC98\]{--tw-bg-opacity:1;background-color:rgb(212 236 152/var(--tw-bg-opacity,1))}.bg-\[\#D4EC98\]\/10{background-color:hsla(77,69%,76%,.1)}.bg-\[\#D4EC98\]\/15{background-color:hsla(77,69%,76%,.15)}.bg-black{--tw-bg-opacity:1;background-color:rgb(0 0 0/var(--tw-bg-opacity,1))}.bg-black\/30{background-color:rgba(0,0,0,.3)}.bg-black\/55{background-color:rgba(0,0,0,.55)}.bg-black\/75{background-color:rgba(0,0,0,.75)}.bg-red-500\/15{background-color:rgba(239,68,68,.15)}.bg-transparent{background-color:transparent}.bg-white{--tw-bg-opacity:1;background-color:rgb(255 255 255/var(--tw-bg-opacity,1))}.bg-white\/10{background-color:hsla(0,0%,100%,.1)}.bg-white\/5{background-color:hsla(0,0%,100%,.05)}.bg-gradient-to-tr{background-image:linear-gradient(to top right,var(--tw-gradient-stops))}.from-\[\#D4EC98\]{--tw-gradient-from:#d4ec98 var(--tw-gradient-from-position);--tw-gradient-to:hsla(77,69%,76%,0) var(--tw-gradient-to-position);--tw-gradient-stops:var(--tw-gradient-from),var(--tw-gradient-to)}.to-\[\#9CD564\]{--tw-gradient-to:#9cd564 var(--tw-gradient-to-position)}.fill-current{fill:currentColor}.object-cover{-o-object-fit:cover;object-fit:cover}.p-0{padding:0}.p-1{padding:.25rem}.p-1\.5{padding:.375rem}.p-2{padding:.5rem}.p-2\.5{padding:.625rem}.p-3{padding:.75rem}.p-3\.5{padding:.875rem}.p-4{padding:1rem}.p-6{padding:1.5rem}.p-7{padding:1.75rem}.p-8{padding:2rem}.px-0\.5{padding-left:.125rem;padding-right:.125rem}.px-1{padding-left:.25rem;padding-right:.25rem}.px-1\.5{padding-left:.375rem;padding-right:.375rem}.px-3{padding-left:.75rem;padding-right:.75rem}.px-3\.5{padding-left:.875rem;padding-right:.875rem}.px-4{padding-left:1rem;padding-right:1rem}.px-5{padding-left:1.25rem;padding-right:1.25rem}.py-0\.5{padding-top:.125rem;padding-bottom:.125rem}.py-16{padding-top:4rem;padding-bottom:4rem}.py-2{padding-top:.5rem;padding-bottom:.5rem}.py-2\.5{padding-top:.625rem;padding-bottom:.625rem}.py-3{padding-top:.75rem;padding-bottom:.75rem}.py-3\.5{padding-top:.875rem;padding-bottom:.875rem}.py-8{padding-top:2rem;padding-bottom:2rem}.pb-6{padding-bottom:1.5rem}.pr-10{padding-right:2.5rem}.pt-2{padding-top:.5rem}.pt-3{padding-top:.75rem}.text-left{text-align:left}.text-center{text-align:center}.font-mono{font-family:ui-monospace,SFMono-Regular,Menlo,Monaco,Consolas,Liberation Mono,Courier New,monospace}.font-sans{font-family:ui-sans-serif,system-ui,sans-serif,Apple Color Emoji,Segoe UI Emoji,Segoe UI Symbol,Noto Color Emoji}.text-2xl{font-size:1.5rem;line-height:2rem}.text-\[11px\]{font-size:11px}.text-sm{font-size:.875rem;line-height:1.25rem}.text-xl{font-size:1.25rem;line-height:1.75rem}.text-xs{font-size:.75rem;line-height:1rem}.font-bold{font-weight:700}.font-medium{font-weight:500}.font-semibold{font-weight:600}.uppercase{text-transform:uppercase}.leading-relaxed{line-height:1.625}.tracking-tight{letter-spacing:-.025em}.tracking-wide{letter-spacing:.025em}.tracking-wider{letter-spacing:.05em}.tracking-widest{letter-spacing:.1em}.text-\[\#090A0B\]{--tw-text-opacity:1;color:rgb(9 10 11/var(--tw-text-opacity,1))}.text-\[\#D4EC98\]{--tw-text-opacity:1;color:rgb(212 236 152/var(--tw-text-opacity,1))}.text-\[\#c084fc\]{--tw-text-opacity:1;color:rgb(192 132 252/var(--tw-text-opacity,1))}.text-black{--tw-text-opacity:1;color:rgb(0 0 0/var(--tw-text-opacity,1))}.text-gray-200{--tw-text-opacity:1;color:rgb(229 231 235/var(--tw-text-opacity,1))}.text-gray-300{--tw-text-opacity:1;color:rgb(209 213 219/var(--tw-text-opacity,1))}.text-gray-400{--tw-text-opacity:1;color:rgb(156 163 175/var(--tw-text-opacity,1))}.text-gray-500{--tw-text-opacity:1;color:rgb(107 114 128/var(--tw-text-opacity,1))}.text-red-300{--tw-text-opacity:1;color:rgb(252 165 165/var(--tw-text-opacity,1))}.text-white{--tw-text-opacity:1;color:rgb(255 255 255/var(--tw-text-opacity,1))}.antialiased{-webkit-font-smoothing:antialiased;-moz-osx-font-smoothing:grayscale}.placeholder-gray-400::-moz-placeholder{--tw-placeholder-opacity:1;color:rgb(156 163 175/var(--tw-placeholder-opacity,1))}.placeholder-gray-400::placeholder{--tw-placeholder-opacity:1;color:rgb(156 163 175/var(--tw-placeholder-opacity,1))}.placeholder-gray-500::-moz-placeholder{--tw-placeholder-opacity:1;color:rgb(107 114 128/var(--tw-placeholder-opacity,1))}.placeholder-gray-500::placeholder{--tw-placeholder-opacity:1;color:rgb(107 114 128/var(--tw-placeholder-opacity,1))}.opacity-0{opacity:0}.opacity-100{opacity:1}.shadow-2xl{--tw-shadow:0 25px 50px -12px rgba(0,0,0,.25);--tw-shadow-colored:0 25px 50px -12px var(--tw-shadow-color)}.shadow-2xl,.shadow-lg{box-shadow:var(--tw-ring-offset-shadow,0 0 #0000),var(--tw-ring-shadow,0 0 #0000),var(--tw-shadow)}.shadow-lg{--tw-shadow:0 10px 15px -3px rgba(0,0,0,.1),0 4px 6px -4px rgba(0,0,0,.1);--tw-shadow-colored:0 10px 15px -3px var(--tw-shadow-color),0 4px 6px -4px var(--tw-shadow-color)}.shadow-md{--tw-shadow:0 4px 6px -1px rgba(0,0,0,.1),0 2px 4px -2px rgba(0,0,0,.1);--tw-shadow-colored:0 4px 6px -1px var(--tw-shadow-color),0 2px 4px -2px var(--tw-shadow-color)}.shadow-md,.shadow-sm{box-shadow:var(--tw-ring-offset-shadow,0 0 #0000),var(--tw-ring-shadow,0 0 #0000),var(--tw-shadow)}.shadow-sm{--tw-shadow:0 1px 2px 0 rgba(0,0,0,.05);--tw-shadow-colored:0 1px 2px 0 var(--tw-shadow-color)}.shadow-xl{--tw-shadow:0 20px 25px -5px rgba(0,0,0,.1),0 8px 10px -6px rgba(0,0,0,.1);--tw-shadow-colored:0 20px 25px -5px var(--tw-shadow-color),0 8px 10px -6px var(--tw-shadow-color);box-shadow:var(--tw-ring-offset-shadow,0 0 #0000),var(--tw-ring-shadow,0 0 #0000),var(--tw-shadow)}.shadow-\[\#D4EC98\]\/10{--tw-shadow-color:hsla(77,69%,76%,.1);--tw-shadow:var(--tw-shadow-colored)}.shadow-\[\#D4EC98\]\/15{--tw-shadow-color:hsla(77,69%,76%,.15);--tw-shadow:var(--tw-shadow-colored)}.shadow-\[\#D4EC98\]\/20{--tw-shadow-color:hsla(77,69%,76%,.2);--tw-shadow:var(--tw-shadow-colored)}.outline{outline-style:solid}.blur{--tw-blur:blur(8px)}.blur,.filter{filter:var(--tw-blur) var(--tw-brightness) var(--tw-contrast) var(--tw-grayscale) var(--tw-hue-rotate) var(--tw-invert) var(--tw-saturate) var(--tw-sepia) var(--tw-drop-shadow)}.backdrop-blur-\[1px\]{--tw-backdrop-blur:blur(1px)}.backdrop-blur-\[1px\],.backdrop-blur-md{-webkit-backdrop-filter:var(--tw-backdrop-blur) var(--tw-backdrop-brightness) var(--tw-backdrop-contrast) var(--tw-backdrop-grayscale) var(--tw-backdrop-hue-rotate) var(--tw-backdrop-invert) var(--tw-backdrop-opacity) var(--tw-backdrop-saturate) var(--tw-backdrop-sepia);backdrop-filter:var(--tw-backdrop-blur) var(--tw-backdrop-brightness) var(--tw-backdrop-contrast) var(--tw-backdrop-grayscale) var(--tw-backdrop-hue-rotate) var(--tw-backdrop-invert) var(--tw-backdrop-opacity) var(--tw-backdrop-saturate) var(--tw-backdrop-sepia)}.backdrop-blur-md{--tw-backdrop-blur:blur(12px)}.backdrop-blur-xl{--tw-backdrop-blur:blur(24px)}.backdrop-blur-xl,.backdrop-filter{-webkit-backdrop-filter:var(--tw-backdrop-blur) var(--tw-backdrop-brightness) var(--tw-backdrop-contrast) var(--tw-backdrop-grayscale) var(--tw-backdrop-hue-rotate) var(--tw-backdrop-invert) var(--tw-backdrop-opacity) var(--tw-backdrop-saturate) var(--tw-backdrop-sepia);backdrop-filter:var(--tw-backdrop-blur) var(--tw-backdrop-brightness) var(--tw-backdrop-contrast) var(--tw-backdrop-grayscale) var(--tw-backdrop-hue-rotate) var(--tw-backdrop-invert) var(--tw-backdrop-opacity) var(--tw-backdrop-saturate) var(--tw-backdrop-sepia)}.transition{transition-property:color,background-color,border-color,text-decoration-color,fill,stroke,opacity,box-shadow,transform,filter,-webkit-backdrop-filter;transition-property:color,background-color,border-color,text-decoration-color,fill,stroke,opacity,box-shadow,transform,filter,backdrop-filter;transition-property:color,background-color,border-color,text-decoration-color,fill,stroke,opacity,box-shadow,transform,filter,backdrop-filter,-webkit-backdrop-filter;transition-timing-function:cubic-bezier(.4,0,.2,1);transition-duration:.15s}.transition-all{transition-property:all;transition-timing-function:cubic-bezier(.4,0,.2,1);transition-duration:.15s}.transition-colors{transition-property:color,background-color,border-color,text-decoration-color,fill,stroke;transition-timing-function:cubic-bezier(.4,0,.2,1);transition-duration:.15s}.transition-transform{transition-property:transform;transition-timing-function:cubic-bezier(.4,0,.2,1);transition-duration:.15s}.duration-200{transition-duration:.2s}.duration-300{transition-duration:.3s}.duration-500{transition-duration:.5s}.duration-700{transition-duration:.7s}.selection\:bg-\[\#D4EC98\] ::-moz-selection{--tw-bg-opacity:1;background-color:rgb(212 236 152/var(--tw-bg-opacity,1))}.selection\:bg-\[\#D4EC98\] ::selection{--tw-bg-opacity:1;background-color:rgb(212 236 152/var(--tw-bg-opacity,1))}.selection\:text-\[\#090A0B\] ::-moz-selection{--tw-text-opacity:1;color:rgb(9 10 11/var(--tw-text-opacity,1))}.selection\:text-\[\#090A0B\] ::selection{--tw-text-opacity:1;color:rgb(9 10 11/var(--tw-text-opacity,1))}.selection\:bg-\[\#D4EC98\]::-moz-selection{--tw-bg-opacity:1;background-color:rgb(212 236 152/var(--tw-bg-opacity,1))}.selection\:bg-\[\#D4EC98\]::selection{--tw-bg-opacity:1;background-color:rgb(212 236 152/var(--tw-bg-opacity,1))}.selection\:text-\[\#090A0B\]::-moz-selection{--tw-text-opacity:1;color:rgb(9 10 11/var(--tw-text-opacity,1))}.selection\:text-\[\#090A0B\]::selection{--tw-text-opacity:1;color:rgb(9 10 11/var(--tw-text-opacity,1))}.hover\:scale-105:hover{--tw-scale-x:1.05;--tw-scale-y:1.05;transform:translate(var(--tw-translate-x),var(--tw-translate-y)) rotate(var(--tw-rotate)) skewX(var(--tw-skew-x)) skewY(var(--tw-skew-y)) scaleX(var(--tw-scale-x)) scaleY(var(--tw-scale-y))}.hover\:bg-\[\#c6e282\]:hover{--tw-bg-opacity:1;background-color:rgb(198 226 130/var(--tw-bg-opacity,1))}.hover\:bg-white\/10:hover{background-color:hsla(0,0%,100%,.1)}.hover\:bg-white\/15:hover{background-color:hsla(0,0%,100%,.15)}.hover\:bg-white\/5:hover{background-color:hsla(0,0%,100%,.05)}.hover\:text-\[\#d8b4fe\]:hover{--tw-text-opacity:1;color:rgb(216 180 254/var(--tw-text-opacity,1))}.hover\:text-white:hover{--tw-text-opacity:1;color:rgb(255 255 255/var(--tw-text-opacity,1))}.hover\:underline:hover{text-decoration-line:underline}.focus\:outline-none:focus{outline:2px solid transparent;outline-offset:2px}.active\:scale-95:active{--tw-scale-x:.95;--tw-scale-y:.95}.active\:scale-95:active,.active\:scale-\[0\.98\]:active{transform:translate(var(--tw-translate-x),var(--tw-translate-y)) rotate(var(--tw-rotate)) skewX(var(--tw-skew-x)) skewY(var(--tw-skew-y)) scaleX(var(--tw-scale-x)) scaleY(var(--tw-scale-y))}.active\:scale-\[0\.98\]:active{--tw-scale-x:0.98;--tw-scale-y:0.98}.group:hover .group-hover\:scale-110{--tw-scale-x:1.1;--tw-scale-y:1.1;transform:translate(var(--tw-translate-x),var(--tw-translate-y)) rotate(var(--tw-rotate)) skewX(var(--tw-skew-x)) skewY(var(--tw-skew-y)) scaleX(var(--tw-scale-x)) scaleY(var(--tw-scale-y))}@media (min-width:640px){.sm\:text-3xl{font-size:1.875rem;line-height:2.25rem}}@media (min-width:768px){.md\:hidden{display:none}}
    </style>
    <link rel="preconnect" href="https://fonts.googleapis.com">
    <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
    <link href="https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700&display=swap" rel="stylesheet">
    <style>
        * {
            box-sizing: border-box;
            font-family: 'Inter', -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
            -webkit-tap-highlight-color: transparent;
        }
        body {
            background-color: #090A0B;
            color: #E2E8F0;
            overflow-x: hidden;
        }
        .glass-card {
            background: rgba(18, 22, 28, 0.40);
            backdrop-filter: blur(24px);
            -webkit-backdrop-filter: blur(24px);
            border: 1px solid rgba(255, 255, 255, 0.08);
            box-shadow: 0 25px 60px -15px rgba(0, 0, 0, 0.7), inset 0 1px 1px rgba(255, 255, 255, 0.1);
        }
        .glass-input {
            background: rgba(255, 255, 255, 0.04);
            border: 1px solid rgba(255, 255, 255, 0.1);
            backdrop-filter: blur(10px);
            color: #ffffff;
            transition: all 0.2s ease;
        }
        .glass-input:focus {
            background: rgba(255, 255, 255, 0.07);
            border-color: rgba(212, 236, 152, 0.6);
            outline: none;
            box-shadow: 0 0 15px rgba(212, 236, 152, 0.2);
        }
        .video-bg {
            position: fixed;
            top: 0;
            left: 0;
            width: 100vw;
            height: 100vh;
            object-fit: cover;
            z-index: 0;
            pointer-events: none;
            transition: opacity 0.7s cubic-bezier(0.4, 0, 0.2, 1);
        }
        .custom-scroll::-webkit-scrollbar {
            width: 5px;
        }
        .custom-scroll::-webkit-scrollbar-track {
            background: transparent;
        }
        .custom-scroll::-webkit-scrollbar-thumb {
            background: rgba(255, 255, 255, 0.12);
            border-radius: 9999px;
        }
        .custom-scroll::-webkit-scrollbar-thumb:hover {
            background: rgba(255, 255, 255, 0.25);
        }
        @keyframes fadeIn {
            from { opacity: 0; transform: translateY(10px); }
            to { opacity: 1; transform: translateY(0); }
        }
        .animate-fade-in {
            animation: fadeIn 0.35s cubic-bezier(0.16, 1, 0.3, 1) forwards;
        }

        /* Password Strength widget styles */
        .bars { display: flex; gap: 6px; margin-top: 8px; width: 100%; }
        .bars i { position: relative; flex: 1; height: 5px; border-radius: 3px; background: rgba(255,255,255,0.12); overflow: hidden; }
        .bars i b { position: absolute; left: 0; top: 0; bottom: 0; width: 0%; border-radius: 3px; transition: width 0.25s ease, background 0.25s ease; }
        .pw-foot { display: flex; justify-content: space-between; margin-top: 6px; font-size: 11px; }
        .pw-word { font-weight: 600; transition: color 0.2s ease; }
        .pw-rules { color: #828282; font-size: 11px; }

        /* Sidebar Container: 15-20% transparent, rounded like input pill */
        .sidebar-container {
            width: 260px;
            min-width: 260px;
            background: rgba(255, 255, 255, 0.04);
            backdrop-filter: blur(20px);
            -webkit-backdrop-filter: blur(20px);
            border: 1px solid rgba(255, 255, 255, 0.07);
            border-radius: 28px;
            box-shadow: 0 10px 30px rgba(0,0,0,0.3);
            transition: width 0.3s cubic-bezier(0.16, 1, 0.3, 1), min-width 0.3s cubic-bezier(0.16, 1, 0.3, 1), padding 0.3s ease, margin 0.3s ease, opacity 0.25s ease;
            overflow: hidden;
        }
        /* Collapse COMPLETELY off-screen (ДО КОНЦА) without residual broken rail */
        .sidebar-container.collapsed {
            width: 0 !important;
            min-width: 0 !important;
            max-width: 0 !important;
            padding: 0 !important;
            margin: 0 !important;
            border: none !important;
            opacity: 0 !important;
            pointer-events: none !important;
        }

        /* Floating Input Bar: 40% increased transparency */
        .chat-input-pill {
            background: rgba(33, 33, 33, 0.45);
            backdrop-filter: blur(24px);
            -webkit-backdrop-filter: blur(24px);
            border: 1px solid rgba(255, 255, 255, 0.10);
            box-shadow: 0 20px 40px -10px rgba(0, 0, 0, 0.6);
            border-radius: 9999px;
            transition: border-color 0.2s ease, background 0.2s ease;
        }
        .chat-input-pill:focus-within {
            border-color: rgba(255, 255, 255, 0.22);
            background: rgba(33, 33, 33, 0.55);
        }

        /* ---------------- GOO MENU MOTION STYLES (DesignBookmark) ---------------- */
        .goo-menu-wrap {
            position: relative;
            width: 32px;
            height: 32px;
            display: flex;
            align-items: center;
            justify-content: center;
            flex-shrink: 0;
            z-index: 35;
        }
        .goo-layer, .goo-ui {
            position: absolute;
            left: 50%;
            top: 50%;
            width: 0;
            height: 0;
            pointer-events: none;
        }
        .goo-layer {
            filter: url(#goo);
            z-index: 25;
        }
        .goo-ui {
            z-index: 36;
        }
        .goo-anchor-blob {
            position: absolute;
            left: -16px;
            top: -16px;
            width: 32px;
            height: 32px;
            border-radius: 9999px;
            background: #242424;
            pointer-events: none;
        }
        .goo-blob {
            position: absolute;
            left: -18px;
            top: -18px;
            width: 36px;
            height: 36px;
            border-radius: 9999px;
            background: #242424;
            will-change: transform;
            transition: transform 0.35s cubic-bezier(0.34, 1.56, 0.64, 1);
            pointer-events: none;
        }
        .goo-btn {
            position: absolute;
            left: -18px;
            top: -18px;
            width: 36px;
            height: 36px;
            border-radius: 9999px;
            background: transparent;
            color: #ffffff;
            display: flex;
            align-items: center;
            justify-content: center;
            border: none;
            cursor: pointer;
            outline: none;
            pointer-events: none;
            opacity: 0;
            will-change: transform, opacity;
            transition: transform 0.35s cubic-bezier(0.34, 1.56, 0.64, 1), opacity 0.2s ease;
        }
        .goo-btn svg {
            width: 17px;
            height: 17px;
            transition: transform 0.2s cubic-bezier(0.34, 1.56, 0.64, 1), color 0.2s ease;
        }
        .goo-btn.open {
            pointer-events: auto;
            opacity: 1;
        }
        .goo-btn:hover svg {
            transform: scale(1.2);
            color: #D4EC98;
        }
        .goo-tip {
            position: absolute;
            bottom: calc(100% + 7px);
            left: 50%;
            transform: translateX(-50%) translateY(4px);
            background: rgba(18, 18, 18, 0.95);
            border: 1px solid rgba(255, 255, 255, 0.15);
            color: #fff;
            font-size: 11px;
            font-weight: 500;
            padding: 3px 8px;
            border-radius: 999px;
            white-space: nowrap;
            pointer-events: none;
            opacity: 0;
            transition: opacity 0.15s ease, transform 0.15s ease;
            box-shadow: 0 4px 12px rgba(0, 0, 0, 0.4);
        }
        .goo-btn:hover .goo-tip {
            opacity: 1;
            transform: translateX(-50%) translateY(0);
        }

        /* Floating Toast on Action Click (above input, never stretches pill) */
        .goo-floating-toast {
            position: absolute;
            bottom: calc(100% + 12px);
            left: 0;
            background: rgba(24, 24, 24, 0.95);
            backdrop-filter: blur(16px);
            -webkit-backdrop-filter: blur(16px);
            border: 1px solid rgba(255, 255, 255, 0.14);
            color: #D4EC98;
            font-size: 12px;
            font-weight: 600;
            padding: 6px 14px;
            border-radius: 9999px;
            white-space: nowrap;
            box-shadow: 0 8px 24px rgba(0, 0, 0, 0.5);
            pointer-events: none;
            opacity: 0;
            transform: translateY(6px);
            transition: opacity 0.25s ease, transform 0.25s cubic-bezier(0.16, 1, 0.3, 1);
            z-index: 40;
        }
        .goo-floating-toast.show {
            opacity: 1;
            transform: translateY(0);
        }

        /* ---------------- GOO THINKING MOTION STYLES ---------------- */
        .bubble-think {
            position: relative;
            width: 68px;
            height: 38px;
            border-radius: 19px;
            background: rgba(255, 255, 255, 0.08);
            overflow: hidden;
            display: flex;
            align-items: center;
            justify-content: center;
            transition: width 0.3s ease, height 0.3s ease;
        }
        .goo-think {
            position: absolute;
            left: 0;
            top: 0;
            width: 68px;
            height: 38px;
            filter: url(#dotgoo);
        }
        .goo-think i {
            position: absolute;
            top: 14.5px;
            width: 9px;
            height: 9px;
            border-radius: 50%;
            background: #D4EC98;
            will-change: transform;
            transition: transform 0.25s ease, opacity 0.25s ease;
        }
        .goo-think i:nth-child(1) { left: 18px; }
        .goo-think i:nth-child(2) { left: 30px; }
        .goo-think i:nth-child(3) { left: 42px; }

        @keyframes dotHop1 {
            0%, 100% { transform: translateY(0); }
            30% { transform: translateY(-7px) scale(1.15, 0.9); }
            50% { transform: translateY(0) scale(0.95, 1.05); }
        }
        @keyframes dotHop2 {
            0%, 100% { transform: translateY(0); }
            30% { transform: translateY(-7px) scale(1.15, 0.9); }
            50% { transform: translateY(0) scale(0.95, 1.05); }
        }
        @keyframes dotHop3 {
            0%, 100% { transform: translateY(0); }
            30% { transform: translateY(-7px) scale(1.15, 0.9); }
            50% { transform: translateY(0) scale(0.95, 1.05); }
        }
        .hopping i:nth-child(1) { animation: dotHop1 1.1s infinite 0.0s ease-in-out; }
        .hopping i:nth-child(2) { animation: dotHop2 1.1s infinite 0.18s ease-in-out; }
        .hopping i:nth-child(3) { animation: dotHop3 1.1s infinite 0.36s ease-in-out; }

        .merging i {
            left: 30px !important;
            animation: none !important;
            transform: scale(1.3) !important;
            opacity: 0.9;
        }
        .sinking i {
            transform: scale(0) !important;
            opacity: 0 !important;
            transition: all 0.25s ease-out;
        }

        /* Mobile Drawer & Responsiveness */
        @media (max-width: 768px) {
            #stepDialog {
                padding: 0 !important;
                gap: 0 !important;
            }
            .sidebar-container {
                position: fixed !important;
                top: 0;
                bottom: 0;
                left: 0;
                z-index: 60 !important;
                width: 280px !important;
                border-radius: 0 24px 24px 0 !important;
                background: rgba(18, 18, 18, 0.96) !important;
                backdrop-filter: blur(28px) !important;
                -webkit-backdrop-filter: blur(28px) !important;
                box-shadow: 20px 0 60px rgba(0, 0, 0, 0.85) !important;
                transform: translateX(-100%);
                transition: transform 0.3s cubic-bezier(0.16, 1, 0.3, 1) !important;
            }
            .sidebar-container.mobile-open {
                transform: translateX(0) !important;
            }
            .mobile-backdrop {
                position: fixed;
                inset: 0;
                background: rgba(0, 0, 0, 0.65);
                backdrop-filter: blur(4px);
                -webkit-backdrop-filter: blur(4px);
                z-index: 55;
            }
            #chatInput {
                font-size: 16px !important;
            }
            .chat-input-pill {
                padding-left: 12px !important;
                padding-right: 12px !important;
            }
            .goo-bubble {
                width: 38px !important;
                height: 38px !important;
            }
            #chatScrollArea {
                padding-left: 12px !important;
                padding-right: 12px !important;
                padding-top: 16px !important;
            }
            .glass-card {
                padding: 20px !important;
                max-width: calc(100vw - 32px) !important;
            }
        }
    </style>
</head>
<body class="w-screen h-screen m-0 p-0 overflow-hidden bg-[#090A0B]">

    <!-- SVG FILTERS (Goo Menu & Goo Thinking) -->
    <svg width="0" height="0" style="position:absolute;pointer-events:none;" aria-hidden="true">
        <!-- Goo Menu Filter -->
        <filter id="goo" x="-50%" y="-50%" width="200%" height="200%">
            <feGaussianBlur id="gooBlur" in="SourceGraphic" stdDeviation="8" result="b"/>
            <feColorMatrix in="b" mode="matrix" values="1 0 0 0 0  0 1 0 0 0  0 0 1 0 0  0 0 0 20 -9" result="g"/>
            <feComposite in="SourceGraphic" in2="g" operator="atop"/>
        </filter>
        <!-- Goo Thinking Filter -->
        <filter id="dotgoo" x="-50%" y="-50%" width="200%" height="200%">
            <feGaussianBlur in="SourceGraphic" stdDeviation="3.2" result="b"/>
            <feColorMatrix in="b" mode="matrix" values="1 0 0 0 0  0 1 0 0 0  0 0 1 0 0  0 0 0 20 -8"/>
        </filter>
    </svg>

    <!-- VIDEO 1: Step 1 Background (fonWeb.mp4 for Login & Registration) -->
    <video id="bgVideoAuth" class="video-bg opacity-100" autoplay loop muted playsinline preload="auto">
        <source src="/static/fonWeb.mp4" type="video/mp4">
    </video>

    <!-- VIDEO 2: Step 2 Background (noir-mesh.mp4 for Dialog Screen) -->
    <video id="bgVideoDialog" class="video-bg opacity-0" autoplay loop muted playsinline preload="auto">
        <source src="/static/noir-mesh.mp4" type="video/mp4">
    </video>

    <!-- DARK AMBIENT OVERLAY -->
    <div id="ambientOverlay" class="fixed inset-0 z-[1] bg-black/55 pointer-events-none transition-colors duration-700"></div>


    <!-- ======================================================== -->
    <!-- STEP 1A: ВХОД В СИСТЕМУ (LOGIN)                         -->
    <!-- ======================================================== -->
    <div id="stepLogin" class="relative z-10 w-full h-full flex flex-col items-center justify-center p-4 transition-all duration-500">
        
        <div class="mb-5 flex items-center gap-3 animate-fade-in">
            <img src="/static/versus_icon.png" alt="Versus" class="w-10 h-10 rounded-2xl shadow-xl shadow-[#D4EC98]/20 object-cover border border-[#D4EC98]/30">
            <span class="text-xl font-bold tracking-wider text-white">VERSUS</span>
        </div>

        <div class="glass-card w-full max-w-[420px] rounded-2xl p-7 flex flex-col items-center animate-fade-in">
            <h1 class="text-2xl font-bold text-white text-center tracking-tight">Добро пожаловать</h1>
            <p class="text-sm text-gray-400 text-center mt-1.5 mb-6">Войдите в интеллект-платформу Versus</p>

            <div class="w-full flex flex-col gap-2.5">
                <button onclick="triggerGoogleLogin()" class="w-full flex items-center justify-center gap-3 py-2.5 px-4 rounded-xl bg-white/5 hover:bg-white/10 active:scale-[0.98] border border-white/10 text-white font-medium text-sm transition-all duration-200">
                    <svg class="w-5 h-5" viewBox="0 0 24 24">
                        <path fill="#EA4335" d="M12 5c1.56 0 2.97.54 4.08 1.43l3.06-3.06C17.29 1.63 14.83 1 12 1 7.42 1 3.51 3.61 1.6 7.37l3.69 2.86C6.18 7.35 8.85 5 12 5z"/>
                        <path fill="#4285F4" d="M23.49 12.27c0-.79-.07-1.54-.19-2.27H12v4.51h6.47c-.29 1.48-1.14 2.73-2.4 3.58l3.71 2.88c2.16-1.99 3.71-4.92 3.71-8.7z"/>
                        <path fill="#FBBC05" d="M5.29 14.77C5.03 13.99 4.88 13.01 4.88 12s.15-1.99.41-2.77L1.6 6.37C.58 8.41 0 10.64 0 12c0 1.36.58 3.59 1.6 5.63l3.69-2.86z"/>
                        <path fill="#34A853" d="M12 23c3.24 0 5.95-1.08 7.93-2.91l-3.71-2.88c-1.07.72-2.45 1.16-4.22 1.16-3.15 0-5.82-2.35-6.71-5.23L1.6 15.97C3.51 19.73 7.42 23 12 23z"/>
                    </svg>
                    <span>Продолжить с Google</span>
                </button>

                <button onclick="triggerGithubLogin()" class="w-full flex items-center justify-center gap-3 py-2.5 px-4 rounded-xl bg-white/5 hover:bg-white/10 active:scale-[0.98] border border-white/10 text-white font-medium text-sm transition-all duration-200">
                    <svg class="w-5 h-5 fill-current text-white" viewBox="0 0 24 24">
                        <path fill-rule="evenodd" clip-rule="evenodd" d="M12 2C6.477 2 2 6.484 2 12.017c0 4.425 2.865 8.18 6.839 9.504.5.092.682-.217.682-.483 0-.237-.008-.868-.013-1.703-2.782.605-3.369-1.343-3.369-1.343-.454-1.158-1.11-1.466-1.11-1.466-.908-.62.069-.608.069-.608 1.003.07 1.53 1.032 1.53 1.032.892 1.53 2.341 1.088 2.91.832.092-.647.35-1.088.636-1.338-2.22-.253-4.555-1.113-4.555-4.951 0-1.093.39-1.988 1.029-2.688-.103-.253-.446-1.272.098-2.65 0 0 .84-.27 2.75 1.026A9.564 9.564 0 0112 6.844c.85.004 1.705.115 2.504.337 1.909-1.296 2.747-1.027 2.747-1.027.546 1.379.202 2.398.1 2.651.64.7 1.028 1.595 1.028 2.688 0 3.848-2.339 4.695-4.566 4.943.359.309.678.92.678 1.855 0 1.338-.012 2.419-.012 2.747 0 .268.18.58.688.482A10.019 10.019 0 0022 12.017C22 6.484 17.522 2 12 2z"/>
                    </svg>
                    <span>Продолжить с GitHub</span>
                </button>
            </div>

            <div class="w-full flex items-center my-5 gap-3">
                <div class="flex-1 h-px bg-white/10"></div>
                <span class="text-xs text-gray-500 uppercase tracking-widest font-medium">или</span>
                <div class="flex-1 h-px bg-white/10"></div>
            </div>

            <div id="loginError" class="hidden w-full mb-3 px-3.5 py-2 rounded-xl bg-red-500/15 border border-red-500/30 text-red-300 text-xs text-center"></div>

            <form onsubmit="handleLoginSubmit(event)" class="w-full flex flex-col gap-3">
                <div class="flex flex-col gap-1.5">
                    <label class="text-xs font-medium text-gray-300 ml-0.5">Логин или Email</label>
                    <input id="loginInput" type="text" required placeholder="username или name@example.com" class="glass-input w-full px-4 py-2.5 rounded-xl text-sm placeholder-gray-500">
                </div>
                
                <div class="flex flex-col gap-1.5">
                    <label class="text-xs font-medium text-gray-300 ml-0.5">Пароль</label>
                    <input id="loginPasswordInput" type="password" required placeholder="••••••••" class="glass-input w-full px-4 py-2.5 rounded-xl text-sm placeholder-gray-500">
                </div>

                <button id="btnLoginSubmit" type="submit" class="w-full mt-2 py-2.5 px-4 rounded-xl bg-[#D4EC98] hover:bg-[#c6e282] active:scale-[0.98] text-[#090A0B] font-semibold text-sm transition-all duration-200 flex items-center justify-center gap-2 shadow-lg shadow-[#D4EC98]/15">
                    <span>Войти в систему</span>
                    <svg class="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">
                        <line x1="5" y1="12" x2="19" y2="12"></line>
                        <polyline points="12 5 19 12 12 19"></polyline>
                    </svg>
                </button>
            </form>

            <div class="w-full text-center mt-4 pt-2 border-t border-white/5">
                <p class="text-xs text-gray-400">
                    Нет аккаунта? <a href="#" onclick="showRegisterScreen(event)" class="text-[#D4EC98] font-medium hover:underline ml-1">Зарегистрироваться</a>
                </p>
            </div>
        </div>
    </div>


    <!-- ======================================================== -->
    <!-- STEP 1B: ОКНО РЕГИСТРАЦИИ (REGISTER)                    -->
    <!-- ======================================================== -->
    <div id="stepRegister" class="hidden relative z-10 w-full h-full flex flex-col items-center justify-center p-4 transition-all duration-500">
        
        <div class="mb-4 flex items-center gap-3 animate-fade-in">
            <img src="/static/versus_icon.png" alt="Versus" class="w-10 h-10 rounded-2xl shadow-xl shadow-[#D4EC98]/20 object-cover border border-[#D4EC98]/30">
            <span class="text-xl font-bold tracking-wider text-white">VERSUS</span>
        </div>

        <div class="glass-card w-full max-w-[430px] rounded-2xl p-6 flex flex-col items-center animate-fade-in">
            <h1 class="text-2xl font-bold text-white text-center tracking-tight">Создать аккаунт</h1>
            <p class="text-xs text-gray-400 text-center mt-1 mb-5">Зарегистрируйтесь в платформе Versus</p>

            <div id="regError" class="hidden w-full mb-3 px-3.5 py-2 rounded-xl bg-red-500/15 border border-red-500/30 text-red-300 text-xs text-center"></div>

            <form onsubmit="handleRegisterSubmit(event)" class="w-full flex flex-col gap-2.5">
                <div class="flex flex-col gap-1">
                    <label class="text-xs font-medium text-gray-300 ml-0.5">Имя пользователя</label>
                    <input id="regUsername" type="text" required placeholder="alex_dev" class="glass-input w-full px-3.5 py-2 rounded-xl text-sm placeholder-gray-500">
                </div>

                <div class="flex flex-col gap-1">
                    <label class="text-xs font-medium text-gray-300 ml-0.5">Почта</label>
                    <input id="regEmail" type="email" required placeholder="name@example.com" class="glass-input w-full px-3.5 py-2 rounded-xl text-sm placeholder-gray-500">
                </div>

                <div class="flex flex-col gap-1">
                    <label class="text-xs font-medium text-gray-300 ml-0.5">Пароль</label>
                    <div class="relative flex items-center">
                        <input id="regPassword" type="password" required autocomplete="new-password" placeholder="••••••••" 
                            oninput="updatePasswordStrength(this.value)"
                            class="glass-input w-full px-3.5 py-2 pr-10 rounded-xl text-sm placeholder-gray-500">
                        <button type="button" onclick="togglePasswordVisibility('regPassword', this)" class="absolute right-2.5 p-1 text-gray-400 hover:text-white transition" title="Показать/скрыть">
                            <svg class="w-4 h-4 eye-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                <path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"></path>
                                <circle cx="12" cy="12" r="3"></circle>
                            </svg>
                        </button>
                    </div>
                </div>

                <div class="flex flex-col gap-1">
                    <label class="text-xs font-medium text-gray-300 ml-0.5">Повторный пароль</label>
                    <div class="relative flex items-center">
                        <input id="regPasswordRepeat" type="password" required autocomplete="new-password" placeholder="••••••••" class="glass-input w-full px-3.5 py-2 pr-10 rounded-xl text-sm placeholder-gray-500">
                        <button type="button" onclick="togglePasswordVisibility('regPasswordRepeat', this)" class="absolute right-2.5 p-1 text-gray-400 hover:text-white transition" title="Показать/скрыть">
                            <svg class="w-4 h-4 eye-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                <path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"></path>
                                <circle cx="12" cy="12" r="3"></circle>
                            </svg>
                        </button>
                    </div>
                </div>

                <div class="w-full mt-1 px-0.5">
                    <div class="bars" id="pwBars">
                        <i><b></b></i>
                        <i><b></b></i>
                        <i><b></b></i>
                        <i><b></b></i>
                    </div>
                    <div class="pw-foot">
                        <span class="pw-word text-gray-400" id="pwWord">Слишком короткий</span>
                        <span class="pw-rules" id="pwRules">8+ симв., цифра, регистр, спецсимвол</span>
                    </div>
                </div>

                <button id="btnRegSubmit" type="submit" class="w-full mt-3 py-2.5 px-4 rounded-xl bg-[#D4EC98] hover:bg-[#c6e282] active:scale-[0.98] text-[#090A0B] font-semibold text-sm transition-all duration-200 flex items-center justify-center gap-2 shadow-lg shadow-[#D4EC98]/15">
                    <span>Зарегистрироваться</span>
                    <svg class="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">
                        <line x1="5" y1="12" x2="19" y2="12"></line>
                        <polyline points="12 5 19 12 12 19"></polyline>
                    </svg>
                </button>
            </form>

            <div class="w-full text-center mt-3 pt-2 border-t border-white/5">
                <p class="text-xs text-gray-400">
                    Уже есть аккаунт? <a href="#" onclick="showLoginScreen(event)" class="text-[#D4EC98] font-medium hover:underline ml-1">Войти</a>
                </p>
            </div>
        </div>
    </div>


    <!-- ======================================================== -->
    <!-- STEP 2: CHATGPT DARK DIALOG WINDOW (TOP BAR REMOVED)     -->
    <!-- ======================================================== -->
    <div id="stepDialog" class="hidden relative z-10 w-full h-full flex overflow-hidden p-3 gap-3 transition-all duration-500">
        
        <!-- MOBILE BACKDROP -->
        <div id="mobileBackdrop" onclick="closeMobileSidebar()" class="mobile-backdrop hidden md:hidden"></div>
        
        <!-- SIDEBAR -->
        <aside id="sidebar" class="sidebar-container h-full flex flex-col justify-between p-3.5 relative z-20 flex-shrink-0">
            
            <div class="flex flex-col w-full">
                <!-- TOP HEADER INSIDE SIDEBAR -->
                <div class="flex items-center justify-between mb-4 px-1.5 h-10 w-full">
                    <div class="flex items-center gap-2.5 overflow-hidden">
                        <img src="/static/versus_icon.png" alt="Versus" class="w-8 h-8 rounded-xl flex-shrink-0 object-cover shadow-md shadow-[#D4EC98]/10 border border-[#D4EC98]/20">
                        <span class="sidebar-label font-bold text-sm text-white tracking-wide whitespace-nowrap">Versus 2.0</span>
                    </div>
                    <button id="btnCollapseSidebar" onclick="toggleSidebarCollapse()" class="p-1.5 rounded-xl hover:bg-white/10 text-gray-400 hover:text-white transition flex-shrink-0" title="Свернуть / Развернуть">
                        <svg id="collapseIcon" class="w-4 h-4 transition-transform duration-300" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
                            <polyline points="15 18 9 12 15 6"></polyline>
                        </svg>
                    </button>
                </div>

                <!-- 4 MENU ITEMS -->
                <nav class="flex flex-col gap-1 w-full" id="sidebarNav">
                    <button onclick="handleNewChatClick()" id="navNewChat" class="nav-item flex items-center gap-3 w-full px-3 py-2.5 rounded-2xl text-sm font-medium transition text-white bg-white/10 hover:bg-white/15" title="Новый чат">
                        <svg class="w-5 h-5 flex-shrink-0 text-[#D4EC98]" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                            <path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"></path>
                            <path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"></path>
                        </svg>
                        <span class="sidebar-label whitespace-nowrap">Новый чат</span>
                    </button>

                    <button onclick="switchTab('files')" id="navFiles" class="nav-item flex items-center gap-3 w-full px-3 py-2.5 rounded-2xl text-sm font-medium transition text-gray-400 hover:text-white hover:bg-white/5" title="Files">
                        <svg class="w-5 h-5 flex-shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                            <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path>
                            <polyline points="14 2 14 8 20 8"></polyline>
                            <line x1="16" y1="13" x2="8" y2="13"></line>
                            <line x1="16" y1="17" x2="8" y2="17"></line>
                        </svg>
                        <span class="sidebar-label whitespace-nowrap">Files</span>
                    </button>

                    <button onclick="switchTab('projects')" id="navProjects" class="nav-item flex items-center gap-3 w-full px-3 py-2.5 rounded-2xl text-sm font-medium transition text-gray-400 hover:text-white hover:bg-white/5" title="Projects">
                        <svg class="w-5 h-5 flex-shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                            <rect x="3" y="3" width="7" height="7" rx="1.5"></rect>
                            <rect x="14" y="3" width="7" height="7" rx="1.5"></rect>
                            <rect x="3" y="14" width="7" height="7" rx="1.5"></rect>
                            <rect x="14" y="14" width="7" height="7" rx="1.5"></rect>
                        </svg>
                        <span class="sidebar-label whitespace-nowrap">Projects</span>
                    </button>

                    <button onclick="switchTab('plugins')" id="navPlugins" class="nav-item flex items-center gap-3 w-full px-3 py-2.5 rounded-2xl text-sm font-medium transition text-gray-400 hover:text-white hover:bg-white/5" title="Плагины">
                        <svg class="w-5 h-5 flex-shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                            <circle cx="12" cy="12" r="10"></circle>
                            <path d="M12 8a4 4 0 0 0-4 4v1a4 4 0 0 0 8 0v-1a4 4 0 0 0-4-4z"></path>
                            <line x1="12" y1="17" x2="12" y2="21"></line>
                        </svg>
                        <span class="sidebar-label whitespace-nowrap">Плагины</span>
                    </button>
                </nav>

                <!-- RECENT CHATS LIST -->
                <div id="recentChatsSection" class="mt-4 pt-3 border-t border-white/5 flex flex-col gap-1 overflow-y-auto max-h-[35vh] custom-scroll">
                    <span class="sidebar-label text-[11px] font-semibold uppercase tracking-wider text-gray-500 px-3 mb-1">История чатов</span>
                    <div id="recentChatsList" class="flex flex-col gap-1"></div>
                </div>
            </div>

            <!-- BOTTOM SECTION: USER PROFILE & LOGOUT -->
            <div class="pt-3 border-t border-white/5 flex items-center justify-between w-full px-1">
                <div class="flex items-center gap-2.5 overflow-hidden">
                    <div id="sidebarUserAvatar" class="w-8 h-8 rounded-full bg-[#1A385C] flex items-center justify-center text-xs font-bold text-white uppercase flex-shrink-0 shadow-sm overflow-hidden">
                        U
                    </div>
                    <div class="sidebar-label flex flex-col overflow-hidden">
                        <span id="sidebarUserName" class="text-xs font-semibold text-gray-200 truncate"></span>
                    </div>
                </div>
                <button onclick="handleLogout()" class="p-1.5 rounded-xl text-gray-400 hover:text-white hover:bg-white/10 transition flex-shrink-0" title="Выйти из аккаунта">
                    <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" stroke-width="2">
                        <path stroke-linecap="round" stroke-linejoin="round" d="M17 16l4-4m0 0l-4-4m4 4H7m6 4v1a3 3 0 01-3 3H6a3 3 0 01-3-3V7a3 3 0 013-3h4a3 3 0 013 3v1" />
                    </svg>
                </button>
            </div>
        </aside>

        <!-- MAIN CONTENT AREA -->
        <div class="flex-1 h-full flex flex-col justify-between overflow-hidden relative">
            
            <!-- DESKTOP FLOATING SIDEBAR EXPAND BUTTON (visible when sidebar is collapsed) -->
            <button id="btnExpandSidebar" onclick="toggleSidebarCollapse()" class="hidden absolute top-4 left-4 z-30 p-2.5 rounded-2xl bg-[#14171A]/80 hover:bg-white/10 text-gray-300 hover:text-white border border-white/10 backdrop-blur-xl shadow-xl transition-all duration-300 flex items-center justify-center group" title="Развернуть боковую панель">
                <svg class="w-5 h-5 text-[#D4EC98] group-hover:scale-110 transition-transform" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                    <rect x="3" y="3" width="18" height="18" rx="2" ry="2"></rect>
                    <line x1="9" y1="3" x2="9" y2="21"></line>
                    <polyline points="13 10 15 12 13 14"></polyline>
                </svg>
            </button>
            
            <!-- 1. CHAT VIEW CONTAINER -->
            <section id="chatViewContainer" class="w-full h-full flex flex-col justify-between overflow-hidden">
                
                <!-- MOBILE TOP HEADER (VISIBLE ON MOBILE ONLY) -->
                <header class="flex md:hidden items-center justify-between px-3.5 py-2.5 border-b border-white/5 z-20 bg-black/30 backdrop-blur-md flex-shrink-0">
                    <button onclick="toggleMobileSidebar()" class="p-2 rounded-xl text-gray-300 hover:text-white hover:bg-white/10 active:scale-95 transition" title="Меню">
                        <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24" stroke-width="2">
                            <line x1="3" y1="6" x2="21" y2="6"></line>
                            <line x1="3" y1="12" x2="21" y2="12"></line>
                            <line x1="3" y1="18" x2="21" y2="18"></line>
                        </svg>
                    </button>
                    <div class="flex items-center gap-2">
                        <div class="w-6 h-6 rounded-lg bg-gradient-to-tr from-[#D4EC98] to-[#9CD564] flex items-center justify-center flex-shrink-0">
                            <svg class="w-3.5 h-3.5 text-black" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5">
                                <polygon points="12 2 2 7 12 12 22 7 12 2"/>
                            </svg>
                        </div>
                        <span class="font-bold text-sm text-white tracking-wide">Versus 2.0</span>
                    </div>
                    <button onclick="handleNewChatClick()" class="p-2 rounded-xl text-[#D4EC98] hover:bg-white/10 active:scale-95 transition" title="Новый чат">
                        <svg class="w-5 h-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                            <path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"></path>
                            <path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"></path>
                        </svg>
                    </button>
                </header>

                <main id="chatScrollArea" class="flex-1 w-full max-w-2xl mx-auto overflow-y-auto px-4 py-8 custom-scroll flex flex-col justify-between">
                    <!-- CENTER GREETING -->
                    <div id="greetingContainer" class="my-auto flex flex-col items-center justify-center text-center py-16 animate-fade-in">
                        <h2 class="text-2xl sm:text-3xl font-semibold text-white tracking-tight">
                            Рады вас видеть, <span id="greetingUserName" class="text-white font-semibold"></span>.
                        </h2>
                    </div>

                    <!-- CHAT MESSAGES STREAM LIST -->
                    <div id="messagesList" class="flex flex-col gap-6 w-full hidden"></div>
                </main>

                <!-- FLOATING BOTTOM PILL INPUT BAR WITH GOO MENU (MIC REMOVED) -->
                <footer class="w-full max-w-2xl mx-auto px-4 pb-6 pt-2 z-20">
                    <div class="chat-input-pill w-full px-4 py-2.5 flex items-center gap-3 relative">
                        
                        <!-- GOO MENU ROOT (Attachment + button with liquid bubbles) -->
                        <div class="goo-menu-wrap" id="gooMenuWrap">
                            <!-- Floating Toast above pill -->
                            <div class="goo-floating-toast" id="gooFloatingToast"></div>

                            <div class="goo-layer" id="gooLayer">
                                <div class="goo-anchor-blob"></div>
                            </div>
                            <div class="goo-ui" id="gooUI"></div>
                            
                            <!-- Main + Button (matching screenshot 2) -->
                            <button id="btnGooMain" onclick="toggleGooMenu(event)" class="w-8 h-8 rounded-full border border-white/20 bg-[#242424] hover:bg-white/10 active:scale-95 flex items-center justify-center text-white transition-all flex-shrink-0 z-30 relative" title="Прикрепить">
                                <svg id="gooPlusIcon" class="w-4 h-4 transition-transform duration-300" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
                                    <line x1="12" y1="5" x2="12" y2="19"></line>
                                    <line x1="5" y1="12" x2="19" y2="12"></line>
                                </svg>
                            </button>
                        </div>

                        <!-- PROMPT TEXT INPUT -->
                        <input id="chatInput" type="text" placeholder="Спросите что угодно..." autocomplete="off"
                            oninput="handleChatInputChange(this.value)"
                            onkeydown="if(event.key === 'Enter') handleSendMessage()"
                            class="flex-1 bg-transparent border-none text-white text-sm placeholder-gray-400 focus:outline-none">

                        <!-- (Microphone button REMOVED completely as requested) -->

                        <!-- DYNAMIC ARROW BUTTON: Purple right arrow when empty, White circle when filled -->
                        <button id="btnSendPrompt" onclick="handleSendMessage()" 
                            class="w-8 h-8 rounded-full flex items-center justify-center transition-all duration-200 flex-shrink-0 bg-transparent text-[#c084fc] hover:scale-105 active:scale-95" 
                            title="Отправить">
                            <svg id="btnSendIcon" class="w-5 h-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">
                                <line x1="5" y1="12" x2="19" y2="12"></line>
                                <polyline points="12 5 19 12 12 19"></polyline>
                            </svg>
                        </button>
                    </div>
                    
                    <p class="text-[11px] text-gray-500 text-center mt-2.5">
                        Versus AI может допускать неточности. Проверяйте важную информацию.
                    </p>
                </footer>

            </section>

            <!-- 2. EMPTY TAB CONTAINER (For Files, Projects, Плагины) -->
            <section id="emptyTabContainer" class="hidden w-full h-full flex flex-col items-center justify-center animate-fade-in p-6"></section>
        </div>

    </div>

    <!-- ======================================================== -->
    <!-- CLIENT LOGIC & ROUTING                                   -->
    <!-- ======================================================== -->
    <script>
        let currentUser = null;
        let currentChatId = null;
        let currentMessages = [];
        let savedChats = [];
        let currentTab = 'chat';
        let isSidebarCollapsed = false;
        let isGooOpen = false;
        let gooToastTimer = null;

        window.addEventListener('DOMContentLoaded', () => {
            initApp();
            initGooMenu();
            updatePasswordStrength('');
            handleChatInputChange('');
        });

        function getCookie(name) {
            const prefix = name + "=";
            const ca = document.cookie.split(";");
            for (let i = 0; i < ca.length; i++) {
                let c = ca[i].trim();
                if (c.indexOf(prefix) === 0) {
                    return decodeURIComponent(c.substring(prefix.length, c.length));
                }
            }
            return undefined;
        }
        function setCookie(name, val, days = 30) {
            const d = new Date();
            d.setTime(d.getTime() + (days * 24 * 60 * 60 * 1000));
            document.cookie = `${name}=${encodeURIComponent(val)};path=/;expires=${d.toUTCString()}`;
        }

        function saveUserSession(user) {
            if (!user) return;
            currentUser = user;
            try {
                localStorage.setItem('versus_auth_session', JSON.stringify(user));
            } catch (e) {}
            if (user.name) {
                setCookie('versus_user', user.name);
            }
            try {
                setCookie('versus_auth', JSON.stringify(user));
            } catch (e) {}
        }

        function showLoginError(msg) {
            const errEl = document.getElementById('loginError');
            if (errEl) {
                errEl.innerText = msg;
                errEl.classList.remove('hidden');
            }
        }

        function isValidSession(u) {
            if (!u || typeof u !== 'object') return false;
            const name = (u.name || '').trim();
            const email = (u.email || '').trim();
            if (!email || email.length < 3 || !email.includes('@')) return false;
            if (!name || name === 'Пользователь' || name.toLowerCase() === 'user') return false;
            return true;
        }

        function initApp() {
            const params = new URLSearchParams(window.location.search);
            const userParam = params.get('user') || params.get('name');
            const emailParam = params.get('email');
            const avatarParam = params.get('avatar');
            const authError = params.get('auth_error');

            if (authError) {
                window.history.replaceState({}, document.title, window.location.pathname);
                showLoginScreen();
                showLoginError(decodeURIComponent(authError));
                return;
            }

            if (userParam && userParam !== 'Пользователь' && emailParam) {
                currentUser = {
                    name: userParam,
                    email: emailParam || '',
                    avatar: avatarParam || ''
                };
                saveUserSession(currentUser);
                window.history.replaceState({}, document.title, window.location.pathname);
                showStepDialog(currentUser.name, currentUser.avatar);
                return;
            }

            // Restore from persistent localStorage session ONLY if valid real user
            try {
                const stored = localStorage.getItem('versus_auth_session');
                if (stored) {
                    const parsed = JSON.parse(stored);
                    if (isValidSession(parsed)) {
                        currentUser = parsed;
                        showStepDialog(currentUser.name, currentUser.avatar);
                        return;
                    } else {
                        localStorage.removeItem('versus_auth_session');
                    }
                }
            } catch (e) {}

            // Fallback to cookie ONLY if valid real user
            const cookieAuth = getCookie('versus_auth');
            if (cookieAuth) {
                try {
                    const parsed = JSON.parse(cookieAuth);
                    if (isValidSession(parsed)) {
                        currentUser = parsed;
                        saveUserSession(currentUser);
                        showStepDialog(currentUser.name, currentUser.avatar);
                        return;
                    }
                } catch (e) {}
            }
            
            // Clean any stale or stub cookies
            setCookie('versus_user', '', -1);
            setCookie('versus_auth', '', -1);

            // Fresh boot always shows Step 1: Verification / Login screen
            showLoginScreen();
        }

        // --- Screen Switching ---
        function showLoginScreen(e) {
            if (e) e.preventDefault();
            document.getElementById('stepLogin').classList.remove('hidden');
            document.getElementById('stepRegister').classList.add('hidden');
            document.getElementById('stepDialog').classList.add('hidden');
            
            const v1 = document.getElementById('bgVideoAuth');
            const v2 = document.getElementById('bgVideoDialog');
            if (v1) { v1.style.opacity = '1'; v1.play().catch(() => {}); }
            if (v2) { v2.style.opacity = '0'; }
            document.getElementById('ambientOverlay').className = "fixed inset-0 z-[1] bg-black/55 pointer-events-none transition-colors duration-700";
        }

        function showRegisterScreen(e) {
            if (e) e.preventDefault();
            document.getElementById('stepLogin').classList.add('hidden');
            document.getElementById('stepRegister').classList.remove('hidden');
            document.getElementById('stepDialog').classList.add('hidden');
            
            const v1 = document.getElementById('bgVideoAuth');
            const v2 = document.getElementById('bgVideoDialog');
            if (v1) { v1.style.opacity = '1'; v1.play().catch(() => {}); }
            if (v2) { v2.style.opacity = '0'; }
            document.getElementById('ambientOverlay').className = "fixed inset-0 z-[1] bg-black/55 pointer-events-none transition-colors duration-700";
        }

        function showStepDialog(name, avatar) {
            document.getElementById('stepLogin').classList.add('hidden');
            document.getElementById('stepRegister').classList.add('hidden');
            document.getElementById('stepDialog').classList.remove('hidden');
            
            const resolvedName = name || (currentUser && currentUser.name) || (currentUser && currentUser.email ? currentUser.email.split('@')[0] : 'Member');
            const greetingEl = document.getElementById('greetingUserName');
            if (greetingEl) greetingEl.innerText = resolvedName;
            const sidebarNameEl = document.getElementById('sidebarUserName');
            if (sidebarNameEl) sidebarNameEl.innerText = resolvedName;
            
            const avatarEl = document.getElementById('sidebarUserAvatar');
            const resolvedAvatar = avatar || (currentUser && currentUser.avatar);
            if (avatarEl) {
                avatarEl.innerHTML = '';
                if (resolvedAvatar && (resolvedAvatar.startsWith('http://') || resolvedAvatar.startsWith('https://'))) {
                    const img = document.createElement('img');
                    img.src = resolvedAvatar;
                    img.alt = resolvedName;
                    img.className = 'w-full h-full rounded-full object-cover';
                    avatarEl.appendChild(img);
                } else {
                    avatarEl.innerText = resolvedName ? resolvedName.charAt(0).toUpperCase() : 'U';
                }
            }

            const v1 = document.getElementById('bgVideoAuth');
            const v2 = document.getElementById('bgVideoDialog');
            if (v1) { v1.style.opacity = '0'; }
            if (v2) { v2.style.opacity = '1'; v2.play().catch(() => {}); }
            document.getElementById('ambientOverlay').className = "fixed inset-0 z-[1] bg-black/75 pointer-events-none transition-colors duration-700";
            
            switchTab('chat');
            setTimeout(() => {
                const inp = document.getElementById('chatInput');
                if (inp) inp.focus();
            }, 300);
        }

        function handleLogout() {
            try {
                localStorage.removeItem('versus_auth_session');
            } catch (e) {}
            document.cookie = "versus_user=;path=/;expires=Thu, 01 Jan 1970 00:00:01 GMT";
            document.cookie = "versus_auth=;path=/;expires=Thu, 01 Jan 1970 00:00:01 GMT";
            currentUser = null;
            currentChatId = null;
            currentMessages = [];
            savedChats = [];
            renderRecentChats();
            showLoginScreen();
        }

        let authChannelId = null;
        let authPollTimer = null;

        function startAuthChannelPolling(channelId) {
            if (authPollTimer) clearInterval(authPollTimer);
            let pollTicks = 0;
            const maxTicks = 375; // ~5 minutes timeout
            
            const handleSuccess = (userObj) => {
                if (authPollTimer) {
                    clearInterval(authPollTimer);
                    authPollTimer = null;
                }
                const name = userObj.user || userObj.name || (userObj.email ? userObj.email.split('@')[0] : 'User');
                const email = userObj.email || '';
                const avatar = userObj.avatar || '';
                currentUser = { name, email, avatar };
                saveUserSession(currentUser);

                // Sync locally into SQLite database
                fetch('/auth/direct-google', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ name, email, avatar, channel: channelId })
                }).catch(() => {});

                showStepDialog(currentUser.name, currentUser.avatar);
            };

            const handleError = (errMsg) => {
                if (authPollTimer) {
                    clearInterval(authPollTimer);
                    authPollTimer = null;
                }
                showLoginError(errMsg);
            };

            authPollTimer = setInterval(async () => {
                pollTicks++;
                if (pollTicks > maxTicks) {
                    clearInterval(authPollTimer);
                    authPollTimer = null;
                    return;
                }

                // 1. Check local backend
                try {
                    const res = await fetch(`/auth/poll?channel=${encodeURIComponent(channelId)}`);
                    const data = await res.json();
                    if (data) {
                        if (data.status === 'ok' && data.user) {
                            return handleSuccess(data.user);
                        } else if (data.status === 'error' || (data.user && data.user.error)) {
                            return handleError(data.error || data.user.error);
                        }
                    }
                } catch (e) {}
            }, 800);
        }

        function triggerGoogleLogin() {
            const errEl = document.getElementById('loginError');
            if (errEl) { errEl.classList.add('hidden'); errEl.innerText = ''; }

            const channel = 'auth_' + Math.random().toString(36).substring(2, 10);
            const googleClientId = "899399887072-biibpnl6863rjrjn7ianvhujbn7lmf97.apps.googleusercontent.com";
            const redirectUri = `${window.location.origin}/auth/google/callback`;
            const state = "google:" + channel;
            
            if (!googleClientId) {
                showLoginError("Google OAuth не настроен: отсутствует Client ID");
                return;
            }

            // Direct official Google OAuth endpoint: opens accounts.google.com directly in browser (NO localhost in URL)
            const googleAuthUrl = `https://accounts.google.com/o/oauth2/v2/auth?client_id=${encodeURIComponent(googleClientId)}&redirect_uri=${encodeURIComponent(redirectUri)}&response_type=code&scope=${encodeURIComponent('openid email profile')}&state=${encodeURIComponent(state)}&access_type=offline&prompt=select_account`;
            
            // Native external browser opening (works in both Electron and PyWebView)
            if (window.electronAPI && window.electronAPI.openExternalBrowser) {
                window.electronAPI.openExternalBrowser(googleAuthUrl);
                startAuthChannelPolling(channel);
            } else if (window.pywebview && window.pywebview.api && window.pywebview.api.open_external_browser) {
                window.pywebview.api.open_external_browser(googleAuthUrl);
                startAuthChannelPolling(channel);
            } else {
                window.location.href = googleAuthUrl;
            }
        }

        function triggerGithubLogin() {
            const errEl = document.getElementById('loginError');
            if (errEl) { errEl.classList.add('hidden'); errEl.innerText = ''; }

            const channel = 'auth_' + Math.random().toString(36).substring(2, 10);
            const authUrl = `${window.location.origin}/auth/github/login?channel=${channel}`;
            if (window.electronAPI && window.electronAPI.openExternalBrowser) {
                window.electronAPI.openExternalBrowser(authUrl);
                startAuthChannelPolling(channel);
            } else if (window.pywebview && window.pywebview.api && window.pywebview.api.open_external_browser) {
                window.pywebview.api.open_external_browser(authUrl);
                startAuthChannelPolling(channel);
            } else {
                window.location.href = `/auth/github/login?channel=${channel}`;
            }
        }

        // Listen for direct Electron deep-link auth dispatch
        if (window.electronAPI && window.electronAPI.onAuthSuccess) {
            window.electronAPI.onAuthSuccess((data) => {
                if (data && (data.user || data.email)) {
                    if (authPollTimer) {
                        clearInterval(authPollTimer);
                        authPollTimer = null;
                    }
                    const resolved = data.user || (data.email ? data.email.split('@')[0] : 'User');
                    currentUser = {
                        name: resolved,
                        email: data.email || '',
                        avatar: data.avatar || ''
                    };
                    saveUserSession(currentUser);
                    // Sync locally into SQLite database
                    fetch('/auth/direct-google', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ name: currentUser.name, email: currentUser.email, avatar: currentUser.avatar })
                    }).catch(() => {});
                    showStepDialog(currentUser.name, currentUser.avatar);
                }
            });
        }

        // --- Sidebar Collapse & Mobile Drawer ---
        function toggleMobileSidebar() {
            const sidebar = document.getElementById('sidebar');
            const backdrop = document.getElementById('mobileBackdrop');
            if (!sidebar) return;
            const isOpen = sidebar.classList.toggle('mobile-open');
            if (backdrop) {
                if (isOpen) {
                    backdrop.classList.remove('hidden');
                } else {
                    backdrop.classList.add('hidden');
                }
            }
        }

        function closeMobileSidebar() {
            const sidebar = document.getElementById('sidebar');
            const backdrop = document.getElementById('mobileBackdrop');
            if (sidebar) sidebar.classList.remove('mobile-open');
            if (backdrop) backdrop.classList.add('hidden');
        }

        function toggleSidebarCollapse() {
            if (window.innerWidth <= 768) {
                closeMobileSidebar();
                return;
            }
            isSidebarCollapsed = !isSidebarCollapsed;
            const sb = document.getElementById('sidebar');
            const expandBtn = document.getElementById('btnExpandSidebar');
            if (isSidebarCollapsed) {
                sb.classList.add('collapsed');
                if (expandBtn) expandBtn.classList.remove('hidden');
            } else {
                sb.classList.remove('collapsed');
                if (expandBtn) expandBtn.classList.add('hidden');
            }
        }

        // --- Tab Navigation ---
        function switchTab(tab) {
            closeMobileSidebar();
            currentTab = tab;
            const chatView = document.getElementById('chatViewContainer');
            const emptyView = document.getElementById('emptyTabContainer');
            
            ['navNewChat', 'navFiles', 'navProjects', 'navPlugins'].forEach(id => {
                const el = document.getElementById(id);
                if (el) {
                    el.className = "nav-item flex items-center gap-3 w-full px-3 py-2.5 rounded-2xl text-sm font-medium transition text-gray-400 hover:text-white hover:bg-white/5";
                }
            });

            if (tab === 'chat') {
                document.getElementById('navNewChat').className = "nav-item flex items-center gap-3 w-full px-3 py-2.5 rounded-2xl text-sm font-medium transition text-white bg-white/10 hover:bg-white/15";
                chatView.classList.remove('hidden');
                emptyView.classList.add('hidden');
            } else {
                const activeBtnId = tab === 'files' ? 'navFiles' : (tab === 'projects' ? 'navProjects' : 'navPlugins');
                const btn = document.getElementById(activeBtnId);
                if (btn) {
                    btn.className = "nav-item flex items-center gap-3 w-full px-3 py-2.5 rounded-2xl text-sm font-medium transition text-white bg-white/10 hover:bg-white/15";
                }
                chatView.classList.add('hidden');
                emptyView.classList.remove('hidden');
                if (tab === 'plugins') {
                    renderOnboardingDashboard();
                } else {
                    renderGenericEmptyTab(tab);
                }
            }
        }

        // --- Новый чат (No duplication bug) ---
        function handleNewChatClick() {
            switchTab('chat');

            if (currentChatId && currentMessages.length > 0) {
                const existingChat = savedChats.find(c => c.id === currentChatId);
                if (existingChat) {
                    existingChat.messages = [...currentMessages];
                }
            } else if (!currentChatId && currentMessages.length > 0) {
                const firstUserMsg = currentMessages.find(m => m.role === 'user');
                const title = firstUserMsg ? firstUserMsg.text.slice(0, 24) + (firstUserMsg.text.length > 24 ? '...' : '') : 'Диалог ' + (savedChats.length + 1);
                currentChatId = 'chat-' + Date.now();
                savedChats.unshift({
                    id: currentChatId,
                    title: title,
                    messages: [...currentMessages]
                });
            }

            currentChatId = null;
            currentMessages = [];
            const list = document.getElementById('messagesList');
            list.innerHTML = '';
            list.classList.add('hidden');
            document.getElementById('greetingContainer').classList.remove('hidden');

            const inp = document.getElementById('chatInput');
            inp.value = '';
            handleChatInputChange('');
            renderRecentChats();
            setTimeout(() => inp.focus(), 100);
        }

        function renderRecentChats() {
            const listEl = document.getElementById('recentChatsList');
            if (!listEl) return;
            listEl.innerHTML = '';

            savedChats.forEach((chat) => {
                const isActive = chat.id === currentChatId;
                const btn = document.createElement('button');
                btn.className = `w-full text-left px-3 py-2 rounded-xl text-xs truncate transition flex items-center gap-2 ${isActive ? 'bg-white/10 text-white font-medium' : 'text-gray-300 hover:text-white hover:bg-white/5'}`;
                btn.innerHTML = `
                    <svg class="w-3.5 h-3.5 ${isActive ? 'text-[#D4EC98]' : 'text-gray-500'} flex-shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                        <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"></path>
                    </svg>
                    <span class="sidebar-label truncate">${escapeHtml(chat.title)}</span>
                `;
                btn.onclick = () => loadSavedChat(chat.id);
                listEl.appendChild(btn);
            });
        }

        function loadSavedChat(chatId) {
            if (currentChatId && currentMessages.length > 0) {
                const existing = savedChats.find(c => c.id === currentChatId);
                if (existing) {
                    existing.messages = [...currentMessages];
                }
            } else if (!currentChatId && currentMessages.length > 0) {
                const firstUserMsg = currentMessages.find(m => m.role === 'user');
                const title = firstUserMsg ? firstUserMsg.text.slice(0, 24) + (firstUserMsg.text.length > 24 ? '...' : '') : 'Диалог ' + (savedChats.length + 1);
                savedChats.unshift({
                    id: 'chat-' + Date.now(),
                    title: title,
                    messages: [...currentMessages]
                });
            }

            const chat = savedChats.find(c => c.id === chatId);
            if (!chat) return;

            switchTab('chat');
            currentChatId = chat.id;
            currentMessages = [...chat.messages];

            document.getElementById('greetingContainer').classList.add('hidden');
            const list = document.getElementById('messagesList');
            list.innerHTML = '';
            list.classList.remove('hidden');

            chat.messages.forEach(m => {
                if (m.role === 'user') {
                    appendUserMessage(m.text, false);
                } else {
                    const msgId = 'msg-hist-' + Math.random().toString(36).substring(7);
                    appendAssistantSkeleton(msgId);
                    updateAssistantMessage(msgId, m.text);
                }
            });

            renderRecentChats();
            const scroller = document.getElementById('chatScrollArea');
            scroller.scrollTop = scroller.scrollHeight;
        }

        // --- Dynamic Arrow in Input Bar ---
        function handleChatInputChange(val) {
            const btn = document.getElementById('btnSendPrompt');
            const icon = document.getElementById('btnSendIcon');
            const text = (val || '').trim();

            if (text.length > 0) {
                btn.className = "w-8 h-8 rounded-full flex items-center justify-center transition-all duration-200 flex-shrink-0 bg-white text-black shadow-md hover:scale-105 active:scale-95";
                icon.setAttribute('viewBox', '0 0 24 24');
                icon.innerHTML = `
                    <line x1="12" y1="19" x2="12" y2="5"></line>
                    <polyline points="5 12 12 5 19 12"></polyline>
                `;
            } else {
                btn.className = "w-8 h-8 rounded-full flex items-center justify-center transition-all duration-200 flex-shrink-0 bg-transparent text-[#c084fc] hover:text-[#d8b4fe] hover:scale-105 active:scale-95";
                icon.setAttribute('viewBox', '0 0 24 24');
                icon.innerHTML = `
                    <line x1="5" y1="12" x2="19" y2="12"></line>
                    <polyline points="12 5 19 12 12 19"></polyline>
                `;
            }
        }

        // --- Auth Handlers ---
        async function handleLoginSubmit(e) {
            e.preventDefault();
            const errEl = document.getElementById('loginError');
            errEl.classList.add('hidden');
            errEl.innerText = '';

            const login = document.getElementById('loginInput').value.trim();
            const password = document.getElementById('loginPasswordInput').value;

            try {
                const res = await fetch('/auth/login', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ login, password })
                });
                const data = await res.json();
                if (!res.ok) throw new Error(data.detail || 'Ошибка входа');
                currentUser = data.user;
                saveUserSession(currentUser);
                showStepDialog(currentUser.name, currentUser.avatar);
            } catch (err) {
                errEl.innerText = err.message;
                errEl.classList.remove('hidden');
            }
        }

        async function handleRegisterSubmit(e) {
            e.preventDefault();
            const errEl = document.getElementById('regError');
            errEl.classList.add('hidden');
            errEl.innerText = '';

            const username = document.getElementById('regUsername').value.trim();
            const email = document.getElementById('regEmail').value.trim();
            const password = document.getElementById('regPassword').value;
            const repeat = document.getElementById('regPasswordRepeat').value;

            if (password !== repeat) {
                errEl.innerText = 'Пароли не совпадают';
                errEl.classList.remove('hidden');
                return;
            }

            try {
                const res = await fetch('/auth/register', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ username, email, password })
                });
                const data = await res.json();
                if (!res.ok) throw new Error(data.detail || 'Ошибка регистрации');
                currentUser = data.user;
                saveUserSession(currentUser);
                showStepDialog(currentUser.name, currentUser.avatar);
            } catch (err) {
                errEl.innerText = err.message;
                errEl.classList.remove('hidden');
            }
        }

        function togglePasswordVisibility(inputId, btn) {
            const inp = document.getElementById(inputId);
            if (!inp) return;
            const isPw = inp.type === 'password';
            inp.type = isPw ? 'text' : 'password';
            btn.querySelector('svg').style.opacity = isPw ? '1' : '0.6';
        }

        function ratePassword(p) {
            if (!p || p.length < 6) return 0;
            let s = 1;
            if (p.length >= 8 && /[a-z]/.test(p) && /[A-Z]/.test(p)) s++;
            if (/[0-9]/.test(p)) s++;
            if (/[^A-Za-z0-9]/.test(p) && p.length >= 10) s++;
            return s;
        }

        function updatePasswordStrength(p) {
            const score = ratePassword(p);
            const COLORS = ['#ff5a5f', '#ff9f0a', '#ffd23f', '#34d17a'];
            const WORDS = ['Слишком короткий', 'Слабый', 'Нормальный', 'Хороший', 'Надёжный'];

            const bars = document.querySelectorAll('#pwBars i b');
            const wordEl = document.getElementById('pwWord');

            const activeColor = score > 0 ? COLORS[Math.min(score - 1, 3)] : '#828282';

            bars.forEach((b, idx) => {
                if (idx < score) {
                    b.style.width = '100%';
                    b.style.background = activeColor;
                } else {
                    b.style.width = '0%';
                }
            });

            if (!p) {
                wordEl.innerText = WORDS[0];
                wordEl.style.color = '#828282';
            } else {
                wordEl.innerText = WORDS[score];
                wordEl.style.color = activeColor;
            }
        }

        // ========================================================
        // GOO MENU MOTION IMPLEMENTATION (DesignBookmark)
        // ========================================================
        const GOO_ACTIONS = [
            { name: 'Файл', label: 'Файл добавлен', icon: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/>' },
            { name: 'Фото', label: 'Фото прикреплено', icon: '<rect x="3" y="3" width="18" height="18" rx="3"/><circle cx="8.5" cy="8.5" r="1.5"/><polyline points="21 15 16 10 5 21"/>' },
            { name: 'Код', label: 'Фрагмент кода', icon: '<polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/>' },
            { name: 'Ссылка', label: 'Ссылка вставлена', icon: '<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/>' }
        ];

        // Bubble coordinates along an upward arc relative to button center (0,0)
        function getGooHomes() {
            return [
                { x: -6, y: -64 },
                { x: 30, y: -68 },
                { x: 70, y: -52 },
                { x: 96, y: -16 }
            ];
        }
        const GOO_HOMES = getGooHomes();

        let gooElements = [];

        function initGooMenu() {
            const layer = document.getElementById('gooLayer');
            const ui = document.getElementById('gooUI');

            GOO_ACTIONS.forEach((act, i) => {
                // Liquid blob
                const blob = document.createElement('div');
                blob.className = 'goo-blob';
                blob.style.width = '38px';
                blob.style.height = '38px';
                layer.appendChild(blob);

                // Clickable UI Button
                const btn = document.createElement('button');
                btn.className = 'goo-btn';
                btn.innerHTML = `
                    <svg class="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">${act.icon}</svg>
                    <span class="goo-tip">${act.name}</span>
                `;
                btn.onclick = (e) => {
                    e.stopPropagation();
                    triggerGooAction(i);
                };
                ui.appendChild(btn);

                gooElements.push({ blob, btn, home: GOO_HOMES[i] });
            });

            // Close when clicked outside
            document.addEventListener('click', (e) => {
                if (isGooOpen && !document.getElementById('gooMenuWrap').contains(e.target)) {
                    toggleGooMenu();
                }
            });
        }

        function toggleGooMenu(e) {
            if (e) e.stopPropagation();
            isGooOpen = !isGooOpen;

            const icon = document.getElementById('gooPlusIcon');
            icon.style.transform = isGooOpen ? 'rotate(135deg)' : 'rotate(0deg)';

            const homes = getGooHomes();
            gooElements.forEach((item, idx) => {
                const targetHome = homes[idx] || item.home;
                if (isGooOpen) {
                    setTimeout(() => {
                        item.blob.style.transform = `translate(${targetHome.x}px, ${targetHome.y}px)`;
                        item.btn.style.transform = `translate(${targetHome.x}px, ${targetHome.y}px)`;
                        item.btn.classList.add('open');
                    }, idx * 35);
                } else {
                    setTimeout(() => {
                        item.blob.style.transform = `translate(0px, 0px)`;
                        item.btn.style.transform = `translate(0px, 0px)`;
                        item.btn.classList.remove('open');
                    }, (gooElements.length - 1 - idx) * 25);
                }
            });
        }

        function triggerGooAction(idx) {
            toggleGooMenu();
            const act = GOO_ACTIONS[idx];
            
            // Show floating toast above the button without deforming the input pill
            const toast = document.getElementById('gooFloatingToast');
            if (toast) {
                toast.innerHTML = `<span class="flex items-center gap-1.5"><svg class="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"/></svg>${act.label}</span>`;
                toast.classList.add('show');
                if (gooToastTimer) clearTimeout(gooToastTimer);
                gooToastTimer = setTimeout(() => {
                    toast.classList.remove('show');
                }, 2200);
            }

            // Append small tag or action indicator to input
            const inp = document.getElementById('chatInput');
            inp.placeholder = `Прикреплено: [${act.name}]. Спросите что угодно...`;
            setTimeout(() => inp.focus(), 150);
        }

        // ========================================================
        // CHAT MESSAGE & GOO THINKING ANIMATION
        // ========================================================
        async function handleSendMessage() {
            const inp = document.getElementById('chatInput');
            const prompt = inp.value.trim();
            if (!prompt) return;

            inp.value = '';
            inp.placeholder = 'Спросите что угодно...';
            handleChatInputChange('');

            document.getElementById('greetingContainer').classList.add('hidden');
            const list = document.getElementById('messagesList');
            list.classList.remove('hidden');

            appendUserMessage(prompt, true);

            // Automatically create or update chat session in sidebar
            if (!currentChatId) {
                currentChatId = 'chat-' + Date.now();
                const title = prompt.slice(0, 24) + (prompt.length > 24 ? '...' : '');
                savedChats.unshift({
                    id: currentChatId,
                    title: title,
                    messages: currentMessages
                });
            } else {
                const existing = savedChats.find(c => c.id === currentChatId);
                if (existing) {
                    existing.messages = currentMessages;
                }
            }
            renderRecentChats();

            // Append Goo Thinking Skeleton Placeholder
            const assistantMsgId = 'msg-' + Date.now();
            appendAssistantGooThinking(assistantMsgId);

            const scroller = document.getElementById('chatScrollArea');
            scroller.scrollTop = scroller.scrollHeight;

            try {
                // Detect whether running in native desktop runtime (Electron / Desktop) or remote web
                const isDesktopClient = !!window.electronAPI || window.__VERSUS_RUNTIME__ === 'desktop' || !window.location.hostname.includes('onrender.com');

                const response = await fetch('/v1/chat/completions', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        model: 'auto',
                        client_env: isDesktopClient ? 'desktop' : 'web',
                        messages: [
                            { role: 'system', content: 'You are Versus AI Assistant. Answer in Russian, concise, direct, helpful, and professional.' },
                            { role: 'user', content: prompt }
                        ]
                    })
                });

                if (response.ok) {
                    const data = await response.json();
                    const reply = data?.choices?.[0]?.message?.content || 'Ответ получен от ядра Versus AI.';
                    revealAssistantResponse(assistantMsgId, reply);
                    currentMessages.push({ role: 'assistant', text: reply });
                } else {
                    let errDetail = 'Ошибка сети или шлюза';
                    try {
                        const errJson = await response.json();
                        errDetail = errJson.detail || errJson.message || `HTTP ${response.status}`;
                    } catch (e) {
                        errDetail = `HTTP ${response.status}`;
                    }
                    const errMsg = `⚠️ Ошибка выполнения: ${errDetail}`;
                    revealAssistantResponse(assistantMsgId, errMsg);
                    currentMessages.push({ role: 'assistant', text: errMsg });
                }
            } catch (e) {
                const errMsg = `⚠️ Ошибка соединения с ядром Versus: ${e.message || 'Сервер недоступен'}`;
                revealAssistantResponse(assistantMsgId, errMsg);
                currentMessages.push({ role: 'assistant', text: errMsg });
            }

            const existing = savedChats.find(c => c.id === currentChatId);
            if (existing) {
                existing.messages = currentMessages;
            }

            // Keep DOM bounded to prevent memory leaks / DOM thrashing (Point 11)
            const listEl = document.getElementById('messagesList');
            if (listEl && listEl.children.length > 120) {
                while (listEl.children.length > 100) {
                    listEl.removeChild(listEl.firstChild);
                }
            }

            scroller.scrollTop = scroller.scrollHeight;
        }

        function appendUserMessage(text, record = true) {
            if (record) {
                currentMessages.push({ role: 'user', text: text });
            }
            const list = document.getElementById('messagesList');
            const div = document.createElement('div');
            div.className = "flex justify-end w-full animate-fade-in";
            div.innerHTML = `
                <div class="max-w-[80%] bg-[#1A385C] text-white px-5 py-3 rounded-2xl rounded-tr-sm shadow-md text-sm leading-relaxed break-words">
                    ${escapeHtml(text)}
                </div>
            `;
            list.appendChild(div);
        }

        // GOO THINKING ANIMATION (DesignBookmark #db-goo-thinking)
        function appendAssistantGooThinking(msgId) {
            const list = document.getElementById('messagesList');
            const div = document.createElement('div');
            div.id = msgId;
            div.className = "flex gap-3.5 w-full items-start animate-fade-in";
            div.innerHTML = `
                <div class="w-8 h-8 rounded-xl bg-white/10 flex items-center justify-center flex-shrink-0 text-white mt-1 border border-white/10">
                    <svg class="w-4 h-4 text-[#D4EC98]" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5">
                        <polygon points="12 2 2 7 12 12 22 7 12 2"/>
                    </svg>
                </div>
                <div class="flex-1 flex flex-col gap-2">
                    <div class="text-xs font-semibold text-gray-400">Versus</div>
                    
                    <!-- Goo Thinking Component -->
                    <div class="bubble-think" id="${msgId}-bubble" role="status" aria-label="Thinking">
                        <div class="goo-think hopping" id="${msgId}-dots">
                            <i></i>
                            <i></i>
                            <i></i>
                        </div>
                    </div>

                    <!-- Final answer container (initially hidden) -->
                    <div class="assistant-content text-sm text-gray-200 leading-relaxed break-words hidden"></div>
                </div>
            `;
            list.appendChild(div);
        }

        // Morph Goo Thinking -> Answer text
        function revealAssistantResponse(msgId, content) {
            const container = document.getElementById(msgId);
            if (!container) return;

            const bubble = document.getElementById(`${msgId}-bubble`);
            const dots = document.getElementById(`${msgId}-dots`);
            const contentEl = container.querySelector('.assistant-content');

            // 1. Dots run together in the middle (merging)
            if (dots) {
                dots.classList.remove('hopping');
                dots.classList.add('merging');
            }

            // 2. The drop sinks away
            setTimeout(() => {
                if (dots) dots.classList.add('sinking');
            }, 300);

            // 3. Pill opens into the reply text
            setTimeout(() => {
                if (bubble) bubble.classList.add('hidden');
                if (contentEl) {
                    contentEl.innerHTML = formatMarkdown(content);
                    contentEl.classList.remove('hidden');
                }

                // Append action buttons safely using event delegation (Point 8)
                const actionsDiv = document.createElement('div');
                actionsDiv.className = "flex items-center gap-2 mt-3 pt-2 text-gray-400";
                
                const copyBtn = document.createElement('button');
                copyBtn.className = "p-1.5 rounded-lg hover:text-white hover:bg-white/5 transition";
                copyBtn.title = "Копировать";
                copyBtn.innerHTML = `
                    <svg class="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                        <rect x="9" y="9" width="13" height="13" rx="2" ry="2"></rect>
                        <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path>
                    </svg>
                `;
                copyBtn.addEventListener('click', () => copyToClipboard(content));

                actionsDiv.appendChild(copyBtn);
                container.querySelector('.flex-1').appendChild(actionsDiv);
            }, 500);
        }

        function copyToClipboard(text) {
            if (navigator.clipboard && navigator.clipboard.writeText) {
                navigator.clipboard.writeText(text);
            }
        }

        // Comprehensive XSS-safe Markdown & Code formatter (Point 8)
        function formatMarkdown(str) {
            if (!str) return '';
            let raw = escapeHtml(str);
            // Code blocks
            raw = raw.replace(/```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g, function(_match, lang, code) {
                return `<pre class="my-3 p-4 rounded-xl bg-[#090A0B] border border-white/10 font-mono text-xs overflow-x-auto text-[#D4EC98]"><code>${code}</code></pre>`;
            });
            // Inline code
            raw = raw.replace(/`([^`]+)`/g, '<code class="px-1.5 py-0.5 rounded bg-white/10 font-mono text-xs text-[#D4EC98]">$1</code>');
            // Bold
            raw = raw.replace(/\*\*([^*]+)\*\*/g, '<strong class="text-white font-semibold">$1</strong>');
            // Newlines
            raw = raw.replace(/\n/g, '<br/>');
            return raw;
        }

        function escapeHtml(str) {
            return String(str || '')
                .replace(/&/g, '&amp;')
                .replace(/</g, '&lt;')
                .replace(/>/g, '&gt;')
                .replace(/"/g, '&quot;')
                .replace(/'/g, '&#039;');
        }

        // ========================================================
        // AUTONOMOUS PROVIDER ONBOARDING DASHBOARD
        // ========================================================
        let onboardingProvidersCache = [];
        let onboardingCurrentFilter = 'ALL';

        function renderGenericEmptyTab(tabName) {
            const container = document.getElementById('emptyTabContainer');
            if (!container) return;
            container.className = "hidden w-full h-full flex flex-col items-center justify-center animate-fade-in p-6";
            container.innerHTML = `
                <div class="text-center">
                    <p class="text-sm font-medium text-gray-400 capitalize">${escapeHtml(tabName)}</p>
                </div>
            `;
            container.classList.remove('hidden');
        }

        async function renderOnboardingDashboard() {
            const container = document.getElementById('emptyTabContainer');
            if (!container) return;
            container.className = "w-full h-full flex flex-col overflow-hidden p-4 md:p-8 animate-fade-in";
            container.innerHTML = `
                <div class="w-full max-w-6xl mx-auto flex flex-col h-full gap-4">
                    <!-- Header -->
                    <div class="flex flex-col md:flex-row md:items-center justify-between gap-4 pb-4 border-b border-white/10 flex-shrink-0">
                        <div>
                            <h2 class="text-xl md:text-2xl font-bold text-white flex items-center gap-2">
                                <span class="w-2.5 h-2.5 rounded-full bg-[#D4EC98] animate-ping"></span>
                                Автономное подключение провайдеров
                            </h2>
                            <p class="text-xs text-gray-400 mt-1">
                                Централизованный шлюз федерации 203 провайдеров. DPAPI-хранилище ключей и автоматический онбординг.
                            </p>
                        </div>
                        <div class="flex items-center gap-2">
                            <button onclick="startBatchOnboarding('A')" class="px-4 py-2 rounded-xl bg-[#D4EC98] text-[#090A0B] text-xs font-semibold hover:bg-[#c6e282] active:scale-95 transition shadow-lg shadow-[#D4EC98]/20 flex items-center gap-1.5">
                                <svg class="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><polygon points="5 3 19 12 5 21 5 3"/></svg>
                                Авто-запуск Priority A (Бесплатные)
                            </button>
                            <button onclick="startBatchOnboarding('B')" class="px-4 py-2 rounded-xl bg-white/10 hover:bg-white/15 text-white text-xs font-medium active:scale-95 transition border border-white/10 flex items-center gap-1.5">
                                <svg class="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M13 2L3 14h9l-1 8 10-12h-9l1-8z"/></svg>
                                Priority B (Email/OAuth)
                            </button>
                        </div>
                    </div>

                    <!-- Stats Bar -->
                    <div id="onboardingStatsBar" class="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-6 gap-2.5 flex-shrink-0">
                        <div class="glass-card p-3 rounded-2xl flex flex-col items-center justify-center text-center">
                            <span class="text-xs text-gray-400">Всего</span>
                            <span class="text-lg font-bold text-white" id="statTotal">203</span>
                        </div>
                        <div class="glass-card p-3 rounded-2xl flex flex-col items-center justify-center text-center border-[#D4EC98]/30">
                            <span class="text-xs text-[#D4EC98]">Активно</span>
                            <span class="text-lg font-bold text-[#D4EC98]" id="statCompleted">0</span>
                        </div>
                        <div class="glass-card p-3 rounded-2xl flex flex-col items-center justify-center text-center border-amber-500/30">
                            <span class="text-xs text-amber-400">Нужен человек</span>
                            <span class="text-lg font-bold text-amber-400" id="statAwaiting">0</span>
                        </div>
                        <div class="glass-card p-3 rounded-2xl flex flex-col items-center justify-center text-center">
                            <span class="text-xs text-blue-400">В процессе</span>
                            <span class="text-lg font-bold text-blue-400" id="statInProgress">0</span>
                        </div>
                        <div class="glass-card p-3 rounded-2xl flex flex-col items-center justify-center text-center">
                            <span class="text-xs text-purple-400">Биллинг (D)</span>
                            <span class="text-lg font-bold text-purple-400" id="statBilling">0</span>
                        </div>
                        <div class="glass-card p-3 rounded-2xl flex flex-col items-center justify-center text-center">
                            <span class="text-xs text-emerald-400">В Vault DPAPI</span>
                            <span class="text-lg font-bold text-emerald-400" id="statVaultKeys">0</span>
                        </div>
                    </div>

                    <!-- Filter tabs -->
                    <div class="flex items-center gap-1.5 overflow-x-auto pb-1 flex-shrink-0 text-xs">
                        <button onclick="filterOnboardingList('ALL')" id="filterBtnALL" class="px-3 py-1.5 rounded-xl bg-white/10 text-white font-medium transition">Все (203)</button>
                        <button onclick="filterOnboardingList('A')" id="filterBtnA" class="px-3 py-1.5 rounded-xl bg-white/5 text-gray-400 font-medium hover:bg-white/10 transition">Priority A (Мгновенно)</button>
                        <button onclick="filterOnboardingList('B')" id="filterBtnB" class="px-3 py-1.5 rounded-xl bg-white/5 text-gray-400 font-medium hover:bg-white/10 transition">Priority B (Email/SMS)</button>
                        <button onclick="filterOnboardingList('C')" id="filterBtnC" class="px-3 py-1.5 rounded-xl bg-white/5 text-gray-400 font-medium hover:bg-white/10 transition">Priority C (Организации)</button>
                        <button onclick="filterOnboardingList('D')" id="filterBtnD" class="px-3 py-1.5 rounded-xl bg-white/5 text-gray-400 font-medium hover:bg-white/10 transition">Priority D (Платные)</button>
                        <button onclick="filterOnboardingList('AWAITING')" id="filterBtnAWAITING" class="px-3 py-1.5 rounded-xl bg-amber-500/10 text-amber-300 font-medium hover:bg-amber-500/20 transition">⚠️ Нужен человек</button>
                    </div>

                    <!-- Provider List Table Container -->
                    <div class="flex-1 overflow-y-auto glass-card rounded-2xl border border-white/10 custom-scroll relative">
                        <div id="onboardingListContent" class="divide-y divide-white/5">
                            <div class="p-8 text-center text-gray-400 text-sm">Загрузка данных онбординга...</div>
                        </div>
                    </div>
                </div>
            `;
            await refreshOnboardingData();
        }

        async function refreshOnboardingData() {
            try {
                const [summaryRes, provsRes] = await Promise.all([
                    fetch('/api/onboarding/summary'),
                    fetch('/api/onboarding/providers')
                ]);
                if (summaryRes.ok && provsRes.ok) {
                    const summary = await summaryRes.json();
                    const provsData = await provsRes.json();
                    onboardingProvidersCache = provsData.providers || [];

                    document.getElementById('statTotal').innerText = summary.total_providers || '203';
                    document.getElementById('statCompleted').innerText = summary.completed || '0';
                    document.getElementById('statAwaiting').innerText = summary.awaiting_human || '0';
                    document.getElementById('statInProgress').innerText = summary.in_progress || '0';
                    document.getElementById('statBilling').innerText = (summary.priorities && summary.priorities.D) || '0';
                    document.getElementById('statVaultKeys').innerText = summary.vault_stored_keys || '0';

                    renderFilteredOnboardingRows();
                }
            } catch (e) {
                console.error("Failed to refresh onboarding data", e);
            }
        }

        function filterOnboardingList(filter) {
            onboardingCurrentFilter = filter;
            ['ALL', 'A', 'B', 'C', 'D', 'AWAITING'].forEach(f => {
                const b = document.getElementById(`filterBtn${f}`);
                if (b) {
                    if (f === filter) {
                        b.className = "px-3 py-1.5 rounded-xl bg-white/10 text-white font-medium transition";
                    } else {
                        b.className = "px-3 py-1.5 rounded-xl bg-white/5 text-gray-400 font-medium hover:bg-white/10 transition";
                    }
                }
            });
            renderFilteredOnboardingRows();
        }

        function renderFilteredOnboardingRows() {
            const listEl = document.getElementById('onboardingListContent');
            if (!listEl) return;

            let filtered = onboardingProvidersCache;
            if (onboardingCurrentFilter === 'AWAITING') {
                filtered = filtered.filter(p => p.status === 'AWAITING_HUMAN');
            } else if (onboardingCurrentFilter !== 'ALL') {
                filtered = filtered.filter(p => p.priority === onboardingCurrentFilter);
            }

            if (!filtered || filtered.length === 0) {
                listEl.innerHTML = '<div class="p-8 text-center text-gray-400 text-sm">Нет провайдеров в данной категории.</div>';
                return;
            }

            let html = '';
            filtered.forEach(p => {
                const isCompleted = p.status === 'COMPLETED' || p.status === 'VERIFIED_ACTIVE';
                const isAwaiting = p.status === 'AWAITING_HUMAN';
                const hasVault = p.has_vault_key;

                let badgeColor = 'bg-gray-500/20 text-gray-300';
                if (p.priority === 'A') badgeColor = 'bg-[#D4EC98]/20 text-[#D4EC98] border border-[#D4EC98]/30';
                else if (p.priority === 'B') badgeColor = 'bg-sky-500/20 text-sky-300 border border-sky-500/30';
                else if (p.priority === 'C') badgeColor = 'bg-amber-500/20 text-amber-300 border border-amber-500/30';
                else if (p.priority === 'D') badgeColor = 'bg-purple-500/20 text-purple-300 border border-purple-500/30';

                let statusBadge = `<span class="px-2 py-0.5 rounded text-[11px] font-medium bg-gray-500/10 text-gray-400">${escapeHtml(p.status)}</span>`;
                if (isCompleted) {
                    statusBadge = `<span class="px-2 py-0.5 rounded text-[11px] font-semibold bg-[#D4EC98]/20 text-[#D4EC98] border border-[#D4EC98]/40">✓ ПОДКЛЮЧЕН</span>`;
                } else if (isAwaiting) {
                    statusBadge = `<span class="px-2 py-0.5 rounded text-[11px] font-semibold bg-amber-500/20 text-amber-300 border border-amber-500/40 animate-pulse">⚠️ ТРЕБУЕТ ДЕЙСТВИЯ</span>`;
                } else if (p.status === 'IN_PROGRESS') {
                    statusBadge = `<span class="px-2 py-0.5 rounded text-[11px] font-semibold bg-blue-500/20 text-blue-300 border border-blue-500/40">⏳ ПОДКЛЮЧЕНИЕ...</span>`;
                }

                html += `
                    <div class="p-4 flex flex-col md:flex-row md:items-center justify-between gap-3 hover:bg-white/[0.02] transition">
                        <div class="flex items-start gap-3">
                            <span class="px-2 py-1 rounded-lg text-xs font-mono font-bold ${badgeColor}">${escapeHtml(p.priority)}</span>
                            <div>
                                <div class="flex items-center gap-2">
                                    <span class="font-semibold text-white text-sm">${escapeHtml(p.name)}</span>
                                    <span class="text-xs text-gray-500 font-mono">(${escapeHtml(p.provider_slug)})</span>
                                    ${statusBadge}
                                </div>
                                <div class="text-xs text-gray-400 mt-1 flex flex-wrap items-center gap-x-3 gap-y-1">
                                    <span>Этап: <strong class="text-gray-300">${escapeHtml(p.current_step)}</strong></span>
                                    ${p.latency_ms > 0 ? `<span class="text-[#D4EC98]">Пинг: ${p.latency_ms}ms</span>` : ''}
                                    ${hasVault ? `<span class="text-emerald-400 font-mono">Ключ DPAPI: ${escapeHtml(p.masked_key || 'Защищен')}</span>` : '<span class="text-gray-500">Без сохраненного ключа</span>'}
                                </div>
                                ${isAwaiting && p.manual_instructions ? `
                                    <div class="mt-2 p-2.5 rounded-xl bg-amber-500/10 border border-amber-500/30 text-xs text-amber-200">
                                        <strong>Инструкция:</strong> ${escapeHtml(p.manual_instructions)}
                                        <div class="mt-2 flex items-center gap-2">
                                            <button onclick="continueOnboardingStep('${escapeHtml(p.provider_slug)}')" class="px-3 py-1 rounded-lg bg-amber-500 text-black font-semibold hover:bg-amber-400 active:scale-95 transition">
                                                Я выполнил, продолжить
                                            </button>
                                            <button onclick="promptManualKey('${escapeHtml(p.provider_slug)}', '${escapeHtml(p.name)}')" class="px-3 py-1 rounded-lg bg-white/10 hover:bg-white/20 text-white transition">
                                                Ввести ключ вручную
                                            </button>
                                        </div>
                                    </div>
                                ` : ''}
                            </div>
                        </div>

                        <!-- Actions -->
                        <div class="flex items-center gap-1.5 flex-wrap flex-shrink-0">
                            <button onclick="triggerSingleOnboarding('${escapeHtml(p.provider_slug)}')" class="p-2 rounded-xl bg-white/5 hover:bg-white/10 text-white text-xs font-medium transition" title="Запустить авто-подключение">
                                🚀 Старт
                            </button>
                            <button onclick="promptManualKey('${escapeHtml(p.provider_slug)}', '${escapeHtml(p.name)}')" class="p-2 rounded-xl bg-white/5 hover:bg-white/10 text-[#D4EC98] text-xs font-medium transition" title="Ввести API-ключ в Vault">
                                🔑 Ключ
                            </button>
                            <button onclick="triggerVerify('${escapeHtml(p.provider_slug)}')" class="p-2 rounded-xl bg-white/5 hover:bg-white/10 text-sky-300 text-xs font-medium transition" title="Тест соединения">
                                🔄 Тест
                            </button>
                            ${hasVault ? `
                                <button onclick="triggerDeleteKey('${escapeHtml(p.provider_slug)}')" class="p-2 rounded-xl bg-red-500/10 hover:bg-red-500/20 text-red-300 text-xs font-medium transition" title="Удалить ключ из Vault">
                                    🗑️
                                </button>
                            ` : ''}
                        </div>
                    </div>
                `;
            });

            listEl.innerHTML = html;
        }

        async function startBatchOnboarding(prio) {
            try {
                const res = await fetch('/api/onboarding/start-batch', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ priority: prio, headless: false })
                });
                const data = await res.json();
                if (res.ok) {
                    alert(`Запущено пакетное подключение для ${data.target_count} провайдеров группы ${data.priority_group}`);
                    await refreshOnboardingData();
                } else {
                    alert(`Ошибка: ${data.detail || 'Не удалось запустить пакет'}`);
                }
            } catch (e) {
                alert(`Ошибка: ${e.message}`);
            }
        }

        async function triggerSingleOnboarding(slug) {
            try {
                const res = await fetch('/api/onboarding/start-single', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ slug: slug, headless: false })
                });
                const data = await res.json();
                if (res.ok) {
                    await refreshOnboardingData();
                } else {
                    alert(data.detail || 'Ошибка запуска');
                }
            } catch (e) {
                alert(e.message);
            }
        }

        async function promptManualKey(slug, name) {
            const rawKey = prompt(`Введите API-ключ для провайдера "${name}" (${slug}):
Ключ будет зашифрован Windows DPAPI в защищенном хранилище.`);
            if (!rawKey || !rawKey.trim()) return;
            try {
                const res = await fetch('/api/onboarding/manual-key', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ slug: slug, api_key: rawKey.trim() })
                });
                const data = await res.json();
                if (res.ok) {
                    alert(`Ключ сохранен в Vault (${data.vault_result.masked}). Статус проверки: ${data.verification.status}`);
                    await refreshOnboardingData();
                } else {
                    alert(`Ошибка сохранения: ${data.detail || 'Неизвестная ошибка'}`);
                }
            } catch (e) {
                alert(`Ошибка: ${e.message}`);
            }
        }

        async function triggerVerify(slug) {
            try {
                const res = await fetch(`/api/onboarding/verify/${encodeURIComponent(slug)}`, { method: 'POST' });
                const data = await res.json();
                alert(`Результат проверки ${slug}: ${data.status} (Пинг: ${data.latency_ms || 0}ms)
${data.response || data.error || ''}`);
                await refreshOnboardingData();
            } catch (e) {
                alert(`Ошибка проверки: ${e.message}`);
            }
        }

        async function triggerDeleteKey(slug) {
            if (!confirm(`Вы действительно хотите удалить ключ для ${slug} из хранилища Vault?`)) return;
            try {
                const res = await fetch(`/api/onboarding/key/${encodeURIComponent(slug)}`, { method: 'DELETE' });
                if (res.ok) {
                    await refreshOnboardingData();
                }
            } catch (e) {
                alert(e.message);
            }
        }

        async function continueOnboardingStep(slug) {
            try {
                await fetch('/api/onboarding/step-continue', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ slug: slug })
                });
                await refreshOnboardingData();
            } catch (e) {
                alert(e.message);
            }
        }

    </script>
</body>
</html>
"""
