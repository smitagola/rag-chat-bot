import logging
import threading
from pathlib import Path
from typing import Optional

import numpy as np
from fastembed import TextEmbedding
from fastembed.rerank.cross_encoder import TextCrossEncoder

from app.config import get_settings

logger = logging.getLogger("fooddesk.embeddings")


class EmbeddingService:
    """Thread-safe local ONNX Runtime embedding and cross-encoder reranking."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._embedder: Optional[TextEmbedding] = None
        self._reranker: Optional[TextCrossEncoder] = None

    def _cache_dir(self) -> str:
        cache_path = Path(get_settings().onnx_cache_dir)
        cache_path.mkdir(parents=True, exist_ok=True)
        return str(cache_path)

    def _get_embedder(self) -> TextEmbedding:
        if self._embedder is None:
            with self._lock:
                if self._embedder is None:
                    model_name = get_settings().embed_model
                    cache_dir = self._cache_dir()
                    logger.info("Loading embedding model: %s", model_name)
                    try:
                        self._embedder = TextEmbedding(
                            model_name, cache_dir=cache_dir, local_files_only=True
                        )
                    except Exception:
                        self._embedder = TextEmbedding(model_name, cache_dir=cache_dir)
        return self._embedder

    def _get_reranker(self) -> TextCrossEncoder:
        if self._reranker is None:
            with self._lock:
                if self._reranker is None:
                    model_name = get_settings().rerank_model
                    cache_dir = self._cache_dir()
                    logger.info("Loading reranker model: %s", model_name)
                    try:
                        self._reranker = TextCrossEncoder(
                            model_name, cache_dir=cache_dir, local_files_only=True
                        )
                    except Exception:
                        self._reranker = TextCrossEncoder(
                            model_name, cache_dir=cache_dir
                        )
        return self._reranker

    def warmup(self) -> None:
        """Preload both ONNX models on startup for zero cold-start latency."""
        emb = self._get_embedder()
        list(emb.query_embed(["warmup"]))
        rr = self._get_reranker()
        list(rr.rerank("warmup", ["warmup passage"]))
        logger.info("Local ONNX models warmed up and ready")

    @property
    def is_ready(self) -> bool:
        return self._embedder is not None and self._reranker is not None

    def embed_query(self, text: str) -> np.ndarray:
        emb = self._get_embedder()
        vec = next(emb.query_embed([text]))
        arr = np.asarray(vec, dtype=np.float32)
        norm = np.linalg.norm(arr)
        return arr / norm if norm > 0 else arr

    def embed_passages(self, texts: list[str], batch_size: int = 32) -> np.ndarray:
        if not texts:
            return np.empty((0, 0), dtype=np.float32)
        emb = self._get_embedder()
        vecs = list(emb.passage_embed(texts, batch_size=batch_size))
        arr = np.asarray(vecs, dtype=np.float32)
        norms = np.linalg.norm(arr, axis=1, keepdims=True)
        norms = np.where(norms > 0, norms, 1.0)
        return arr / norms

    def rerank(self, query: str, documents: list[str]) -> list[float]:
        if not documents:
            return []
        rr = self._get_reranker()
        return [float(s) for s in rr.rerank(query, documents)]


embedding_service = EmbeddingService()
