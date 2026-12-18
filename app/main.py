import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.config import get_settings
from app.db import db_session, init_db
from app.middleware import RateLimitMiddleware
from app.routes import chat, ingest, system
from app.services.embeddings import embedding_service
from app.services.local_llm import local_llm_service
from app.services.rag import rag_service

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("fooddesk.app")


def bootstrap_knowledge() -> None:
    settings = get_settings()
    with db_session() as conn:
        count = conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0]
    if count == 0:
        default_path = Path(settings.default_knowledge_file)
        if default_path.exists():
            text = default_path.read_text(encoding="utf-8")
            res = rag_service.ingest_document(
                source_name=default_path.name,
                text=text,
                source_type="file",
                category="support",
            )
            logger.info(
                "Auto-ingested default knowledge '%s' (%d chunks)",
                default_path.name,
                res["chunks"],
            )


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    init_db()
    embedding_service.warmup()
    if settings.local_fallback_enabled and local_llm_service.is_model_present():
        local_llm_service.warmup()
    bootstrap_knowledge()
    loaded = rag_service.reload_index()
    logger.info("RAG vector index loaded (%d chunks)", loaded)
    yield


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=f"{settings.brand_name} Customer Support RAG API",
        version="3.0.0",
        description="High-speed, hybrid vector + BM25 + cross-encoder customer support chatbot API.",
        lifespan=lifespan,
    )

    origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()] or ["*"]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(
        RateLimitMiddleware,
        max_per_minute=settings.rate_limit_per_minute,
        ingest_max_per_minute=15,
    )

    app.include_router(chat.router, prefix="/api/v1")
    app.include_router(ingest.router, prefix="/api/v1")
    app.include_router(system.router, prefix="/api/v1")

    static_dir = Path(__file__).resolve().parent.parent / "static"
    if static_dir.exists():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

        @app.get("/", include_in_schema=False)
        async def serve_ui():
            return FileResponse(str(static_dir / "index.html"))

        @app.get("/admin", include_in_schema=False)
        async def serve_admin():
            return FileResponse(str(static_dir / "index.html"))

    return app


app = create_app()

if __name__ == "__main__":
    import uvicorn

    settings = get_settings()
    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=settings.port,
        reload=settings.app_env == "development",
    )
