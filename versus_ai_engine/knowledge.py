from __future__ import annotations
import io
import os
import re
import uuid
import logging
from pathlib import Path
from typing import List, Dict, Any, Optional

from .db import (
    add_knowledge_source,
    update_knowledge_source,
    delete_knowledge_source,
    insert_knowledge_chunks,
    search_knowledge_chunks,
    list_knowledge_sources,
)

logger = logging.getLogger("versus.knowledge")


def extract_text_from_bytes(file_name: str, content_bytes: bytes) -> str:
    """Extract clean text from PDF, TXT, MD, JSON, CSV."""
    ext = Path(file_name).suffix.lower()

    if ext == ".pdf":
        text_parts = []
        # Try PyMuPDF (fitz) first
        try:
            import fitz  # type: ignore
            doc = fitz.open(stream=content_bytes, filetype="pdf")
            try:
                for page_num in range(len(doc)):
                    page = doc[page_num]
                    text = page.get_text()
                    if text.strip():
                        text_parts.append(f"--- [Page {page_num + 1}] ---\n{text.strip()}")
            finally:
                doc.close()
            if text_parts:
                return "\n\n".join(text_parts)
        except Exception as e:
            logger.warning(f"fitz PDF extract failed for {file_name}: {e}")

        # Fallback to pypdf
        try:
            import pypdf
            reader = pypdf.PdfReader(io.BytesIO(content_bytes))
            for page_num, page in enumerate(reader.pages):
                text = page.extract_text()
                if text and text.strip():
                    text_parts.append(f"--- [Page {page_num + 1}] ---\n{text.strip()}")
            if text_parts:
                return "\n\n".join(text_parts)
        except Exception as e:
            logger.warning(f"pypdf extract failed for {file_name}: {e}")

    # Fallback to UTF-8 / text decoding
    try:
        return content_bytes.decode("utf-8")
    except UnicodeDecodeError:
        try:
            return content_bytes.decode("cp1251")
        except UnicodeDecodeError:
            return content_bytes.decode("latin-1", errors="replace")


def chunk_text(
    text: str,
    project_id: str,
    source_id: str,
    chunk_size: int = 500,
    chunk_overlap: int = 80
) -> List[Dict[str, Any]]:
    """Chunks text into structured slices with page and section tracking."""
    chunks = []
    lines = text.split("\n")
    
    current_page = 1
    current_section = "Введение"
    current_buffer = []
    current_len = 0
    chunk_idx = 0

    for line in lines:
        stripped = line.strip()
        # Page marker
        page_match = re.match(r"^---\s*\[Page\s+(\d+)\]\s*---", stripped, re.IGNORECASE)
        if page_match:
            current_page = int(page_match.group(1))
            continue

        # Section marker (markdown heading or capital line)
        if stripped.startswith("#"):
            current_section = stripped.lstrip("#").strip()
        elif len(stripped) > 3 and len(stripped) < 60 and stripped.isupper():
            current_section = stripped

        line_len = len(line)
        if current_len + line_len > chunk_size and current_buffer:
            chunk_content = "\n".join(current_buffer).strip()
            if chunk_content:
                chunks.append({
                    "id": f"chk_{source_id}_{chunk_idx}",
                    "source_id": source_id,
                    "project_id": project_id,
                    "chunk_index": chunk_idx,
                    "content": chunk_content,
                    "page_number": current_page,
                    "section_title": current_section
                })
                chunk_idx += 1

            # Retain overlap lines
            overlap_buf = []
            overlap_len = 0
            for l in reversed(current_buffer):
                if overlap_len + len(l) <= chunk_overlap:
                    overlap_buf.insert(0, l)
                    overlap_len += len(l)
                else:
                    break
            current_buffer = overlap_buf
            current_len = overlap_len

        current_buffer.append(line)
        current_len += line_len

    # Final residual chunk
    if current_buffer:
        chunk_content = "\n".join(current_buffer).strip()
        if chunk_content:
            chunks.append({
                "id": f"chk_{source_id}_{chunk_idx}",
                "source_id": source_id,
                "project_id": project_id,
                "chunk_index": chunk_idx,
                "content": chunk_content,
                "page_number": current_page,
                "section_title": current_section
            })

    return chunks


def ingest_document(
    project_id: str,
    file_name: str,
    file_bytes: bytes,
    source_id: Optional[str] = None
) -> Dict[str, Any]:
    """Complete document ingestion pipeline: upload -> extract -> chunk -> index."""
    s_id = source_id or f"src_{uuid.uuid4().hex[:10]}"
    ext = Path(file_name).suffix.lstrip(".").upper() or "TXT"
    size = len(file_bytes)

    # 1. Register Source in PENDING status
    src = add_knowledge_source(
        source_id=s_id,
        project_id=project_id,
        name=file_name,
        file_type=ext,
        size_bytes=size,
        status="PROCESSING"
    )

    try:
        # 2. Extract Text
        raw_text = extract_text_from_bytes(file_name, file_bytes)
        if not raw_text.strip():
            update_knowledge_source(s_id, status="ERROR", chunks_count=0, error_message="Файл пуст или текст не распознан.")
            return {"status": "ERROR", "id": s_id, "error": "Пустой файл"}

        # 3. Chunk Text
        chunks = chunk_text(raw_text, project_id, s_id)
        if not chunks:
            update_knowledge_source(s_id, status="ERROR", chunks_count=0, error_message="Не удалось сформировать фрагменты.")
            return {"status": "ERROR", "id": s_id, "error": "Нет фрагментов"}

        # 4. Insert Chunks & Index
        insert_knowledge_chunks(chunks, source_name=file_name)
        update_knowledge_source(s_id, status="INDEXED", chunks_count=len(chunks), error_message=None)

        return {
            "status": "INDEXED",
            "id": s_id,
            "name": file_name,
            "chunks_count": len(chunks),
            "size_bytes": size
        }
    except Exception as exc:
        logger.exception(f"Ingestion failed for {file_name}: {exc}")
        update_knowledge_source(s_id, status="ERROR", chunks_count=0, error_message=str(exc))
        return {"status": "ERROR", "id": s_id, "error": str(exc)}


def load_agents_md_instructions() -> str:
    """Reads project AGENTS.md instructions from disk."""
    agents_path = Path(__file__).parent / "AGENTS.md"
    if agents_path.exists():
        try:
            return agents_path.read_text(encoding="utf-8")
        except Exception:
            pass
    return "You are a professional technical agent of the Versus Federation."
