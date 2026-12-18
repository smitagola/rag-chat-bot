import asyncio
import logging
import os
import threading
from pathlib import Path
from typing import Any, AsyncGenerator, Optional

from app.config import get_settings

logger = logging.getLogger("fooddesk.local_llm")


class LocalLLMService:
    """In-process local GGUF LLM powered by llama.cpp (CPU/AVX2)."""

    def __init__(self) -> None:
        self._load_lock = threading.Lock()
        self._infer_lock = threading.Lock()
        self._llm: Any = None

    def model_file_path(self) -> Path:
        return Path(get_settings().local_llm_model_path)

    def is_model_present(self) -> bool:
        path = self.model_file_path()
        return path.is_file() and path.stat().st_size > 10_000_000

    def is_loaded(self) -> bool:
        return self._llm is not None

    def _ensure_model_file(self) -> Optional[Path]:
        settings = get_settings()
        path = self.model_file_path()
        if path.is_file() and path.stat().st_size > 10_000_000:
            return path
        if not settings.local_llm_auto_download:
            return None

        from huggingface_hub import hf_hub_download

        path.parent.mkdir(parents=True, exist_ok=True)
        logger.info(
            "Downloading local fallback model %s/%s...",
            settings.local_llm_repo,
            settings.local_llm_file,
        )
        downloaded = hf_hub_download(
            repo_id=settings.local_llm_repo,
            filename=settings.local_llm_file,
            local_dir=str(path.parent),
        )
        return Path(downloaded)

    def _get_llm(self) -> Optional[Any]:
        settings = get_settings()
        if not settings.local_fallback_enabled:
            return None
        if self._llm is not None:
            return self._llm

        with self._load_lock:
            if self._llm is not None:
                return self._llm
            model_path = self._ensure_model_file()
            if not model_path:
                return None

            from llama_cpp import Llama

            threads = min(settings.local_llm_threads, os.cpu_count() or 4)
            logger.info("Loading local GGUF model: %s (threads=%d)", model_path, threads)
            self._llm = Llama(
                model_path=str(model_path),
                n_ctx=settings.local_llm_ctx,
                n_threads=threads,
                n_threads_batch=threads,
                verbose=False,
            )
            logger.info("Local GGUF model ready")
        return self._llm

    def warmup(self) -> bool:
        """Load the local GGUF model if present on disk."""
        if not self.is_model_present():
            return False
        return self._get_llm() is not None

    async def stream_chat(
        self,
        messages: list[dict[str, str]],
        max_tokens: int = 512,
        temperature: float = 0.25,
    ) -> AsyncGenerator[str, None]:
        """Stream completion tokens asynchronously without blocking the event loop."""
        llm = await asyncio.to_thread(self._get_llm)
        if llm is None:
            raise RuntimeError(
                "Local fallback GGUF model is not available on disk."
            )

        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()

        def _worker() -> None:
            try:
                with self._infer_lock:
                    stream = llm.create_chat_completion(
                        messages=messages,
                        max_tokens=max_tokens,
                        temperature=temperature,
                        stream=True,
                    )
                    for chunk in stream:
                        choices = chunk.get("choices") or []
                        if not choices:
                            continue
                        delta = choices[0].get("delta", {}).get("content")
                        if delta:
                            loop.call_soon_threadsafe(queue.put_nowait, ("token", delta))
                loop.call_soon_threadsafe(queue.put_nowait, ("done", None))
            except Exception as exc:
                loop.call_soon_threadsafe(queue.put_nowait, ("error", exc))

        worker_task = asyncio.create_task(asyncio.to_thread(_worker))
        try:
            while True:
                kind, payload = await queue.get()
                if kind == "token":
                    yield payload
                elif kind == "done":
                    break
                elif kind == "error":
                    raise payload
        finally:
            await worker_task


local_llm_service = LocalLLMService()
