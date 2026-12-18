from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.config import get_settings
from app.db import db_session, get_session_messages
from app.schemas import GapResolveRequest, SessionRenameRequest
from app.services.embeddings import embedding_service
from app.services.llm import get_llm_status
from app.services.local_llm import local_llm_service
from app.services.rag import rag_service

router = APIRouter(tags=["system"])


@router.get("/health")
async def health() -> dict[str, Any]:
    settings = get_settings()
    llm_status = get_llm_status(settings)
    with db_session() as conn:
        source_count = conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0]
        chunk_count = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        session_count = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
        cache_count = conn.execute("SELECT COUNT(*) FROM semantic_cache").fetchone()[0]

    return {
        "status": "ok",
        "brand": settings.brand_name,
        "models_ready": embedding_service.is_ready,
        "embed_model": settings.embed_model,
        "rerank_model": settings.rerank_model,
        "llm": {
            "configured": llm_status.configured,
            "provider": llm_status.provider,
            "model": llm_status.model,
            "primary_provider": llm_status.primary_provider,
            "local_fallback_ready": llm_status.local_fallback_ready,
            "local_model_loaded": local_llm_service.is_loaded(),
            "local_model": llm_status.local_model,
            "note": llm_status.reason,
        },
        "support_contact_url": settings.support_contact_url,
        "support_contact_label": settings.support_contact_label,
        "stats": {
            "sources": source_count,
            "chunks": chunk_count,
            "sessions": session_count,
            "cached_entries": cache_count,
        },
    }


@router.get("/sources")
async def list_sources() -> dict[str, Any]:
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT id, name, source_type, category, chunk_count, char_count, created_at, updated_at
            FROM sources
            ORDER BY updated_at DESC, id DESC
            """
        ).fetchall()
    return {"sources": [dict(r) for r in rows], "count": len(rows)}


@router.get("/sources/{source_id}/chunks")
async def get_source_chunks(source_id: int) -> dict[str, Any]:
    with db_session() as conn:
        src = conn.execute("SELECT id, name FROM sources WHERE id = ?", (source_id,)).fetchone()
        if not src:
            raise HTTPException(status_code=404, detail="Source not found.")
        rows = conn.execute(
            """
            SELECT id, chunk_index, section_path, content
            FROM chunks
            WHERE source_id = ?
            ORDER BY chunk_index ASC
            """,
            (source_id,),
        ).fetchall()
    return {"source": dict(src), "chunks": [dict(r) for r in rows]}


@router.delete("/sources/{source_id}")
async def remove_source(source_id: int) -> dict[str, Any]:
    deleted = rag_service.delete_source(source_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Source not found.")
    return {"deleted": True, **deleted}


@router.get("/sessions")
async def list_sessions() -> dict[str, Any]:
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT s.session_id, s.title, s.created_at, s.updated_at, COUNT(m.id) AS message_count
            FROM sessions s
            LEFT JOIN messages m ON m.session_id = s.session_id
            GROUP BY s.session_id
            ORDER BY s.updated_at DESC
            LIMIT 100
            """
        ).fetchall()
    return {"sessions": [dict(r) for r in rows]}


@router.get("/sessions/{session_id}")
async def get_session(session_id: str) -> dict[str, Any]:
    with db_session() as conn:
        messages = get_session_messages(conn, session_id, limit=50)
    return {"session_id": session_id, "messages": messages}


@router.patch("/sessions/{session_id}")
async def rename_session(session_id: str, req: SessionRenameRequest) -> dict[str, Any]:
    with db_session() as conn:
        cur = conn.execute(
            "UPDATE sessions SET title = ? WHERE session_id = ?",
            (req.title.strip(), session_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Session not found.")
    return {"session_id": session_id, "title": req.title.strip()}


@router.delete("/sessions/{session_id}")
async def delete_session(session_id: str) -> dict[str, Any]:
    with db_session() as conn:
        conn.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))
    return {"message": f'Session "{session_id}" cleared.'}


@router.get("/analytics")
async def analytics() -> dict[str, Any]:
    with db_session() as conn:
        totals = conn.execute(
            """
            SELECT
                COUNT(CASE WHEN role = 'assistant' THEN 1 END) AS total_answers,
                COUNT(CASE WHEN role = 'assistant' AND escalated = 1 THEN 1 END) AS total_escalations,
                COUNT(CASE WHEN role = 'assistant' AND feedback = 1 THEN 1 END) AS positive_feedback,
                COUNT(CASE WHEN role = 'assistant' AND feedback = -1 THEN 1 END) AS negative_feedback,
                ROUND(AVG(CASE WHEN role = 'assistant' AND latency_ms IS NOT NULL THEN latency_ms END), 1) AS avg_latency_ms
            FROM messages
            """
        ).fetchone()
        cache_hits = conn.execute(
            "SELECT COALESCE(SUM(hits), 0) FROM semantic_cache"
        ).fetchone()[0]
        gaps = conn.execute(
            """
            SELECT id, session_id, query, reason, resolved, created_at
            FROM knowledge_gaps
            ORDER BY resolved ASC, id DESC
            LIMIT 50
            """
        ).fetchall()

    return {
        "summary": {
            "total_answers": totals["total_answers"] or 0,
            "total_escalations": totals["total_escalations"] or 0,
            "positive_feedback": totals["positive_feedback"] or 0,
            "negative_feedback": totals["negative_feedback"] or 0,
            "avg_latency_ms": totals["avg_latency_ms"] or 0.0,
            "cache_hits": cache_hits or 0,
        },
        "knowledge_gaps": [dict(g) for g in gaps],
    }


@router.patch("/analytics/gaps/{gap_id}")
async def update_gap(gap_id: int, req: GapResolveRequest) -> dict[str, Any]:
    with db_session() as conn:
        cur = conn.execute(
            "UPDATE knowledge_gaps SET resolved = ? WHERE id = ?",
            (1 if req.resolved else 0, gap_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Knowledge gap not found.")
    return {"id": gap_id, "resolved": req.resolved}


@router.delete("/clear")
async def clear_all(reseed: bool = Query(default=False)) -> dict[str, Any]:
    rag_service.clear_knowledge()
    with db_session() as conn:
        conn.execute("DELETE FROM sessions")
        conn.execute("DELETE FROM knowledge_gaps")

    reseeded = False
    if reseed:
        default_file = Path(get_settings().default_knowledge_file)
        if default_file.exists():
            rag_service.ingest_document(
                source_name=default_file.name,
                text=default_file.read_text(encoding="utf-8"),
                source_type="file",
                category="support",
            )
            reseeded = True

    return {"message": "Knowledge base, cache, and sessions cleared.", "reseeded": reseeded}
