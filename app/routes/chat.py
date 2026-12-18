import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from app.config import get_settings
from app.db import (
    add_message,
    db_session,
    get_session_messages,
    log_knowledge_gap,
)
from app.schemas import ChatRequest, ChatResponse, FeedbackRequest, SourceCitation
from app.services.embeddings import embedding_service
from app.services.llm import (
    is_greeting_only,
    rewrite_query,
    stream_answer,
    wants_human_support,
)
from app.services.rag import rag_service

logger = logging.getLogger("fooddesk.chat")
router = APIRouter(prefix="/chat", tags=["chat"])


@dataclass
class PreparedTurn:
    query: str
    session_id: str
    category: Optional[str]
    history: list[dict[str, Any]]
    is_first_turn: bool
    instant_answer: Optional[str] = None
    sources: Optional[list[dict[str, Any]]] = None
    suggestions: Optional[list[str]] = None
    confidence: float = 0.0
    escalated: bool = False
    cached: bool = False
    rewritten_query: Optional[str] = None
    context_text: str = ""
    retrieved_chunks: Optional[list[dict[str, Any]]] = None
    query_vec: Any = None


def _build_citations(chunks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: dict[tuple[int, str], dict[str, Any]] = {}
    for c in chunks:
        key = (int(c["source_id"]), str(c.get("section_path") or c["source_name"]))
        score = round(float(c.get("confidence", 0.0)), 2)
        if key not in seen or score > seen[key]["score"]:
            seen[key] = {
                "source_id": int(c["source_id"]),
                "source_name": str(c["source_name"]),
                "section_path": str(c.get("section_path") or c["source_name"]),
                "category": str(c.get("category") or "support"),
                "score": score,
            }
    return list(seen.values())[:5]


async def _prepare_turn(req: ChatRequest) -> PreparedTurn:
    settings = get_settings()
    query = req.query.strip()

    with db_session() as conn:
        history = get_session_messages(conn, req.session_id, limit=8)
    is_first_turn = len(history) == 0

    if is_greeting_only(query):
        return PreparedTurn(
            query=query,
            session_id=req.session_id,
            category=req.category,
            history=history,
            is_first_turn=is_first_turn,
            instant_answer=(
                f"Hello! Welcome to **{settings.brand_name} Support**. "
                "Tell me what you're trying to do or any issue you're seeing on your dashboard, "
                "and I'll walk you through every step to fix it."
            ),
            sources=[],
            suggestions=[
                "How do I generate a bill and download a PDF receipt?",
                "How do I fix a Table Not Found QR code error?",
                "How can I add menu items using the AI Menu Scanner?",
            ],
            confidence=1.0,
            escalated=False,
        )

    ask_human = wants_human_support(query)

    # Check semantic cache for first-turn queries
    if is_first_turn and not ask_human:
        q_vec = embedding_service.embed_query(query)
        cached_hit = rag_service.lookup_semantic_cache(q_vec, category=req.category)
        if cached_hit:
            return PreparedTurn(
                query=query,
                session_id=req.session_id,
                category=req.category,
                history=history,
                is_first_turn=is_first_turn,
                instant_answer=cached_hit["answer"],
                sources=cached_hit["sources"],
                suggestions=cached_hit["suggestions"],
                confidence=cached_hit["confidence"],
                escalated=False,
                cached=True,
            )

    search_query = await rewrite_query(query, history, settings)
    retrieval = rag_service.retrieve(
        query=search_query,
        top_k=req.top_k,
        category=req.category,
    )
    chunks = retrieval["chunks"]
    confidence = retrieval["confidence"]
    query_vec = retrieval["query_vec"]

    if not chunks:
        with db_session() as conn:
            log_knowledge_gap(conn, req.session_id, query, "no_match")
        return PreparedTurn(
            query=query,
            session_id=req.session_id,
            category=req.category,
            history=history,
            is_first_turn=is_first_turn,
            instant_answer=(
                f"I'm really sorry, but I don't have exact troubleshooting details for that specific issue in my {settings.brand_name} help guide yet.\n\n"
                f"So you don't get stuck, please click **{settings.support_contact_label}** below to reach our support team directly and get immediate help."
            ),
            sources=[],
            suggestions=[
                "How do I take an order as staff or via QR code?",
                "What should I do if I see Subscription Expired?",
                "How do I add a new table and QR code?",
            ],
            confidence=confidence,
            escalated=True,
            rewritten_query=search_query if search_query != query else None,
        )

    context_blocks = []
    for idx, c in enumerate(chunks, start=1):
        section = c.get("section_path") or c["source_name"]
        context_blocks.append(f"[{idx}] ({section})\n{c['content']}")
    context_text = "\n\n---\n\n".join(context_blocks)

    citations = _build_citations(chunks)
    suggestions = rag_service.suggest_followups(chunks, query)

    return PreparedTurn(
        query=query,
        session_id=req.session_id,
        category=req.category,
        history=history,
        is_first_turn=is_first_turn,
        sources=citations,
        suggestions=suggestions,
        confidence=confidence,
        escalated=ask_human or confidence < 0.40,
        rewritten_query=search_query if search_query != query else None,
        context_text=context_text,
        retrieved_chunks=chunks,
        query_vec=query_vec,
    )


def _persist_turn(prepared: PreparedTurn, answer: str, latency_ms: int) -> int:
    with db_session() as conn:
        add_message(conn, prepared.session_id, "user", prepared.query)
        msg_id = add_message(
            conn,
            prepared.session_id,
            "assistant",
            answer,
            sources=prepared.sources or [],
            confidence=prepared.confidence,
            escalated=prepared.escalated,
            latency_ms=latency_ms,
        )

    if (
        prepared.is_first_turn
        and not prepared.cached
        and not prepared.instant_answer
        and not prepared.escalated
        and prepared.confidence >= 0.45
        and prepared.query_vec is not None
    ):
        rag_service.store_semantic_cache(
            query=prepared.query,
            query_vec=prepared.query_vec,
            answer=answer,
            sources=prepared.sources or [],
            suggestions=prepared.suggestions or [],
            confidence=prepared.confidence,
            category=prepared.category,
        )
    return msg_id


@router.post("", response_model=ChatResponse)
async def chat(req: ChatRequest) -> ChatResponse:
    started = time.perf_counter()
    prepared = await _prepare_turn(req)
    gen_meta: dict[str, Any] = {
        "provider_used": "cache" if prepared.cached else "fastpath",
        "fallback_used": False,
    }

    if prepared.instant_answer is not None:
        answer = prepared.instant_answer
    else:
        chunks_list: list[str] = []
        async for token in stream_answer(
            query=prepared.query,
            context_text=prepared.context_text,
            history=prepared.history,
            retrieved_chunks=prepared.retrieved_chunks or [],
            result_meta=gen_meta,
        ):
            chunks_list.append(token)
        answer = "".join(chunks_list).strip()

    latency_ms = int((time.perf_counter() - started) * 1000)
    msg_id = _persist_turn(prepared, answer, latency_ms)

    return ChatResponse(
        message_id=msg_id,
        session_id=prepared.session_id,
        answer=answer,
        sources=[SourceCitation(**s) for s in (prepared.sources or [])],
        suggestions=prepared.suggestions or [],
        confidence=prepared.confidence,
        escalated=prepared.escalated,
        cached=prepared.cached,
        provider_used=gen_meta.get("provider_used", ""),
        fallback_used=bool(gen_meta.get("fallback_used", False)),
        rewritten_query=prepared.rewritten_query,
        latency_ms=latency_ms,
    )


@router.post("/stream")
async def chat_stream(req: ChatRequest):
    started = time.perf_counter()
    prepared = await _prepare_turn(req)

    def _sse(event: str, data: dict[str, Any]) -> str:
        return f"event: {event}\ndata: {json.dumps(data)}\n\n"

    async def event_generator():
        yield _sse(
            "meta",
            {
                "session_id": prepared.session_id,
                "sources": prepared.sources or [],
                "confidence": prepared.confidence,
                "escalated": prepared.escalated,
                "cached": prepared.cached,
                "rewritten_query": prepared.rewritten_query,
            },
        )

        collected: list[str] = []
        gen_meta: dict[str, Any] = {
            "provider_used": "cache" if prepared.cached else "fastpath",
            "fallback_used": False,
        }
        try:
            if prepared.instant_answer is not None:
                answer = prepared.instant_answer
                yield _sse("token", {"token": answer})
            else:
                async for token in stream_answer(
                    query=prepared.query,
                    context_text=prepared.context_text,
                    history=prepared.history,
                    retrieved_chunks=prepared.retrieved_chunks or [],
                    result_meta=gen_meta,
                ):
                    collected.append(token)
                    yield _sse("token", {"token": token})
                answer = "".join(collected).strip()

            latency_ms = int((time.perf_counter() - started) * 1000)
            msg_id = _persist_turn(prepared, answer, latency_ms)
            yield _sse(
                "done",
                {
                    "message_id": msg_id,
                    "session_id": prepared.session_id,
                    "answer": answer,
                    "sources": prepared.sources or [],
                    "suggestions": prepared.suggestions or [],
                    "confidence": prepared.confidence,
                    "escalated": prepared.escalated,
                    "cached": prepared.cached,
                    "provider_used": gen_meta.get("provider_used", ""),
                    "fallback_used": bool(gen_meta.get("fallback_used", False)),
                    "latency_ms": latency_ms,
                },
            )
        except Exception as exc:
            logger.exception("Error streaming chat answer")
            yield _sse("error", {"detail": str(exc)})

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/feedback")
async def submit_feedback(req: FeedbackRequest) -> dict[str, Any]:
    with db_session() as conn:
        row = conn.execute(
            "SELECT id, session_id FROM messages WHERE id = ? AND role = 'assistant'",
            (req.message_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Assistant message not found.")

        conn.execute(
            "UPDATE messages SET feedback = ? WHERE id = ?",
            (req.feedback, req.message_id),
        )

        if req.feedback == -1:
            prev_user = conn.execute(
                """
                SELECT content FROM messages
                WHERE session_id = ? AND id < ? AND role = 'user'
                ORDER BY id DESC LIMIT 1
                """,
                (row["session_id"], req.message_id),
            ).fetchone()
            if prev_user:
                log_knowledge_gap(
                    conn, row["session_id"], prev_user["content"], "negative_feedback"
                )

    return {"message_id": req.message_id, "feedback": req.feedback, "saved": True}
