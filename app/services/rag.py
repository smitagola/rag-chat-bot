import json
import math
import re
import threading
import time
from typing import Any, Optional

import numpy as np

from app.config import get_settings
from app.db import db_session
from app.services.chunker import chunk_text
from app.services.embeddings import embedding_service

_STOPWORDS = {
    "a", "an", "the", "is", "are", "was", "were", "be", "been", "being",
    "to", "of", "in", "on", "at", "for", "from", "by", "with", "about",
    "how", "what", "why", "when", "where", "who", "which", "can", "could",
    "do", "does", "did", "i", "we", "you", "my", "our", "your", "it", "this",
    "that", "and", "or", "not", "near", "me", "please", "help", "need",
}


def _build_fts_query(query: str) -> str:
    tokens = re.findall(r"[a-zA-Z0-9]{2,}", query.lower())
    keywords = [t for t in tokens if t not in _STOPWORDS]
    if not keywords:
        keywords = [t for t in tokens if t not in {"and", "or", "not", "near"}]
    if not keywords:
        return ""
    seen: list[str] = []
    for kw in keywords[:10]:
        if kw not in seen:
            seen.append(kw)
    return " OR ".join(f"{kw}*" for kw in seen)


def _rerank_to_confidence(score: float) -> float:
    return round(1.0 / (1.0 + math.exp(-(score + 2.0) / 2.5)), 2)


class RAGService:
    """Hybrid Dense + SQLite FTS5 BM25 + Cross-Encoder Rerank + Semantic Cache engine."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._chunk_ids: list[int] = []
        self._categories: list[str] = []
        self._matrix: Optional[np.ndarray] = None

    def reload_index(self) -> int:
        with self._lock:
            with db_session() as conn:
                rows = conn.execute(
                    "SELECT id, category, embedding FROM chunks ORDER BY id ASC"
                ).fetchall()
            if not rows:
                self._chunk_ids = []
                self._categories = []
                self._matrix = None
                return 0
            self._chunk_ids = [int(r["id"]) for r in rows]
            self._categories = [str(r["category"]) for r in rows]
            vecs = [np.frombuffer(r["embedding"], dtype=np.float32) for r in rows]
            self._matrix = np.vstack(vecs).astype(np.float32, copy=False)
            return len(self._chunk_ids)

    def _ensure_loaded(self) -> None:
        if self._matrix is None and not self._chunk_ids:
            self.reload_index()

    def ingest_document(
        self,
        source_name: str,
        text: str,
        source_type: str = "file",
        category: str = "support",
    ) -> dict[str, Any]:
        settings = get_settings()
        chunks = chunk_text(
            text=text,
            source_name=source_name,
            chunk_size=settings.chunk_size,
            chunk_overlap=settings.chunk_overlap,
        )
        if not chunks:
            raise ValueError("Document produced zero usable text chunks.")

        vectors = embedding_service.embed_passages([c.content for c in chunks])
        now = time.time()
        replaced = False

        with db_session() as conn:
            existing = conn.execute(
                "SELECT id FROM sources WHERE name = ?", (source_name,)
            ).fetchone()
            if existing:
                replaced = True
                conn.execute("DELETE FROM sources WHERE id = ?", (existing["id"],))

            cur = conn.execute(
                """
                INSERT INTO sources (name, source_type, category, chunk_count, char_count, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (source_name, source_type, category, len(chunks), len(text), now, now),
            )
            source_id = int(cur.lastrowid)

            conn.executemany(
                """
                INSERT INTO chunks (source_id, source_name, category, section_path, chunk_index, content, embedding, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        source_id,
                        source_name,
                        category,
                        c.section_path,
                        c.chunk_index,
                        c.content,
                        vectors[i].astype(np.float32).tobytes(),
                        now,
                    )
                    for i, c in enumerate(chunks)
                ],
            )
            conn.execute("DELETE FROM semantic_cache")

        self.reload_index()
        return {
            "source_id": source_id,
            "source_name": source_name,
            "source_type": source_type,
            "category": category,
            "chunks": len(chunks),
            "chars": len(text),
            "replaced": replaced,
        }

    def delete_source(self, source_id: int) -> Optional[dict[str, Any]]:
        with db_session() as conn:
            row = conn.execute(
                "SELECT id, name, chunk_count FROM sources WHERE id = ?", (source_id,)
            ).fetchone()
            if not row:
                return None
            conn.execute("DELETE FROM sources WHERE id = ?", (source_id,))
            conn.execute("DELETE FROM semantic_cache")
            info = {"source_id": row["id"], "name": row["name"], "chunks_deleted": row["chunk_count"]}
        self.reload_index()
        return info

    def clear_knowledge(self) -> None:
        with db_session() as conn:
            conn.execute("DELETE FROM sources")
            conn.execute("DELETE FROM semantic_cache")
        self.reload_index()

    def clear_cache(self) -> None:
        with db_session() as conn:
            conn.execute("DELETE FROM semantic_cache")

    def retrieve(
        self,
        query: str,
        top_k: Optional[int] = None,
        category: Optional[str] = None,
    ) -> dict[str, Any]:
        settings = get_settings()
        k = top_k or settings.default_top_k
        self._ensure_loaded()

        query_vec = embedding_service.embed_query(query)

        with self._lock:
            if self._matrix is None or len(self._chunk_ids) == 0:
                return {"chunks": [], "confidence": 0.0, "query_vec": query_vec}

            if category:
                mask = [i for i, cat in enumerate(self._categories) if cat == category]
                if not mask:
                    return {"chunks": [], "confidence": 0.0, "query_vec": query_vec}
                sub_mat = self._matrix[mask]
                sims = sub_mat @ query_vec
                dense_pairs = [
                    (self._chunk_ids[mask[idx]], float(sims[idx]))
                    for idx in np.argsort(-sims)[:20]
                ]
            else:
                sims = self._matrix @ query_vec
                dense_pairs = [
                    (self._chunk_ids[idx], float(sims[idx]))
                    for idx in np.argsort(-sims)[:20]
                ]

        dense_sim_map = {cid: score for cid, score in dense_pairs}

        # Lexical BM25 search via SQLite FTS5
        fts_query = _build_fts_query(query)
        bm25_ids: list[int] = []
        if fts_query:
            with db_session() as conn:
                if category:
                    rows = conn.execute(
                        """
                        SELECT c.id
                        FROM chunks_fts f
                        JOIN chunks c ON c.id = f.rowid
                        WHERE chunks_fts MATCH ? AND c.category = ?
                        ORDER BY bm25(chunks_fts)
                        LIMIT 20
                        """,
                        (fts_query, category),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        """
                        SELECT rowid AS id
                        FROM chunks_fts
                        WHERE chunks_fts MATCH ?
                        ORDER BY bm25(chunks_fts)
                        LIMIT 20
                        """,
                        (fts_query,),
                    ).fetchall()
                bm25_ids = [int(r["id"]) for r in rows]

        # Reciprocal Rank Fusion (RRF)
        rrf_scores: dict[int, float] = {}
        for rank, (cid, _) in enumerate(dense_pairs):
            rrf_scores[cid] = rrf_scores.get(cid, 0.0) + 1.0 / (60.0 + rank)
        for rank, cid in enumerate(bm25_ids):
            rrf_scores[cid] = rrf_scores.get(cid, 0.0) + 1.0 / (60.0 + rank)

        candidate_ids = [
            cid for cid, _ in sorted(rrf_scores.items(), key=lambda x: -x[1])[:14]
        ]
        if not candidate_ids:
            return {"chunks": [], "confidence": 0.0, "query_vec": query_vec}

        with db_session() as conn:
            placeholders = ",".join("?" for _ in candidate_ids)
            rows = conn.execute(
                f"""
                SELECT id, source_id, source_name, category, section_path, chunk_index, content
                FROM chunks
                WHERE id IN ({placeholders})
                """,
                candidate_ids,
            ).fetchall()

        row_map = {int(r["id"]): dict(r) for r in rows}
        ordered_candidates = [row_map[cid] for cid in candidate_ids if cid in row_map]
        if not ordered_candidates:
            return {"chunks": [], "confidence": 0.0, "query_vec": query_vec}

        rerank_scores = embedding_service.rerank(
            query, [c["content"] for c in ordered_candidates]
        )

        scored: list[dict[str, Any]] = []
        for cand, r_score in zip(ordered_candidates, rerank_scores):
            d_sim = dense_sim_map.get(cand["id"], 0.0)
            cand["rerank_score"] = r_score
            cand["dense_score"] = d_sim
            cand["confidence"] = _rerank_to_confidence(r_score)
            scored.append(cand)

        scored.sort(key=lambda c: (-c["rerank_score"], -c["dense_score"]))

        # Relevance gate: accept if cross-encoder clears calibrated threshold OR dense cosine is strong
        accepted = [
            c
            for c in scored
            if c["rerank_score"] >= settings.min_rerank_score or c["dense_score"] >= 0.64
        ][:k]

        if not accepted:
            return {
                "chunks": [],
                "confidence": scored[0]["confidence"] if scored else 0.0,
                "query_vec": query_vec,
            }

        # Sibling context expansion: pull next chunk from same section if helpful & within budget
        selected_ids = {c["id"] for c in accepted}
        expanded = list(accepted)
        total_chars = sum(len(c["content"]) for c in expanded)

        with db_session() as conn:
            for c in accepted[:2]:
                if total_chars >= 5500:
                    break
                siblings = conn.execute(
                    """
                    SELECT id, source_id, source_name, category, section_path, chunk_index, content
                    FROM chunks
                    WHERE source_id = ? AND chunk_index IN (?, ?)
                    ORDER BY chunk_index ASC
                    """,
                    (c["source_id"], c["chunk_index"] - 1, c["chunk_index"] + 1),
                ).fetchall()
                for sib in siblings:
                    sib_d = dict(sib)
                    if sib_d["id"] not in selected_ids and total_chars + len(sib_d["content"]) <= 6000:
                        # Only expand sibling if it belongs to same top-level topic or source
                        sib_d["rerank_score"] = c["rerank_score"] - 0.5
                        sib_d["dense_score"] = c["dense_score"]
                        sib_d["confidence"] = c["confidence"]
                        expanded.append(sib_d)
                        selected_ids.add(sib_d["id"])
                        total_chars += len(sib_d["content"])

        best_confidence = max(c["confidence"] for c in accepted)
        return {
            "chunks": expanded,
            "confidence": best_confidence,
            "query_vec": query_vec,
        }

    def lookup_semantic_cache(
        self, query_vec: np.ndarray, category: Optional[str] = None
    ) -> Optional[dict[str, Any]]:
        settings = get_settings()
        now = time.time()
        cat_val = category or ""

        with db_session() as conn:
            rows = conn.execute(
                """
                SELECT id, embedding, answer, sources_json, suggestions_json, confidence
                FROM semantic_cache
                WHERE expires_at > ? AND category = ?
                """,
                (now, cat_val),
            ).fetchall()
            if not rows:
                return None

            vecs = np.vstack([np.frombuffer(r["embedding"], dtype=np.float32) for r in rows])
            sims = vecs @ query_vec
            best_idx = int(np.argmax(sims))
            best_sim = float(sims[best_idx])
            if best_sim < settings.semantic_cache_threshold:
                return None

            hit = rows[best_idx]
            conn.execute(
                "UPDATE semantic_cache SET hits = hits + 1 WHERE id = ?", (hit["id"],)
            )
            return {
                "answer": hit["answer"],
                "sources": json.loads(hit["sources_json"] or "[]"),
                "suggestions": json.loads(hit["suggestions_json"] or "[]"),
                "confidence": float(hit["confidence"]),
                "similarity": round(best_sim, 3),
            }

    def store_semantic_cache(
        self,
        query: str,
        query_vec: np.ndarray,
        answer: str,
        sources: list[dict[str, Any]],
        suggestions: list[str],
        confidence: float,
        category: Optional[str] = None,
    ) -> None:
        settings = get_settings()
        now = time.time()
        with db_session() as conn:
            conn.execute("DELETE FROM semantic_cache WHERE expires_at <= ?", (now,))
            conn.execute(
                """
                INSERT INTO semantic_cache (
                    query_text, category, embedding, answer, sources_json,
                    suggestions_json, confidence, hits, expires_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (
                    query,
                    category or "",
                    query_vec.astype(np.float32).tobytes(),
                    answer,
                    json.dumps(sources),
                    json.dumps(suggestions),
                    confidence,
                    now + settings.cache_ttl_seconds,
                    now,
                ),
            )

    def suggest_followups(
        self, chunks: list[dict[str, Any]], current_query: str
    ) -> list[str]:
        text_blob = " ".join(
            f"{c.get('section_path', '')} {c.get('content', '')}" for c in chunks
        ).lower()
        q_low = current_query.lower()
        suggestions: list[str] = []

        topic_prompts = [
            ("bill", "How do I download a PDF invoice for a completed order?"),
            ("invoice", "What payment methods can I record when completing an order?"),
            ("qr", "What should I do if a table QR code shows Table Not Found?"),
            ("table", "How do I print QR code stickers for my tables?"),
            ("order", "How do I tell staff orders apart from customer QR orders?"),
            ("menu", "How does the AI Menu Scanner digitize a printed menu?"),
            ("subscription", "What happens when a subscription expires and how do I renew?"),
            ("analytics", "Where can I view revenue and category performance charts?"),
        ]
        for key, prompt in topic_prompts:
            if key in text_blob and key not in q_low and prompt not in suggestions:
                suggestions.append(prompt)
            if len(suggestions) >= 3:
                break

        defaults = [
            "How do I generate a bill and download a PDF receipt?",
            "How do I fix a Table Not Found QR code error?",
            "How can I add menu items using the AI Menu Scanner?",
        ]
        for d in defaults:
            if len(suggestions) >= 3:
                break
            if d not in suggestions and d.lower() != q_low:
                suggestions.append(d)
        return suggestions[:3]


rag_service = RAGService()
