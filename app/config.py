from functools import lru_cache
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables and .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    port: int = Field(default=3000, alias="PORT")
    app_env: str = Field(default="development", alias="APP_ENV")

    # Primary LLM Provider: "groq" | "gemini" | "ollama" | "openai_compatible" | "local"
    llm_provider: str = Field(default="groq", alias="LLM_PROVIDER")
    groq_api_key: str = Field(default="", alias="GROQ_API_KEY")
    llm_model: str = Field(default="llama-3.3-70b-versatile", alias="LLM_MODEL")
    fast_llm_model: str = Field(default="llama-3.1-8b-instant", alias="FAST_LLM_MODEL")

    # Automatic Local LLM Fallback (runs in-process via llama.cpp on CPU)
    local_fallback_enabled: bool = Field(default=True, alias="LOCAL_FALLBACK_ENABLED")
    local_llm_model_path: str = Field(
        default="models/qwen2.5-1.5b-instruct-q4_k_m.gguf",
        alias="LOCAL_LLM_MODEL_PATH",
    )
    local_llm_repo: str = Field(
        default="Qwen/Qwen2.5-1.5B-Instruct-GGUF",
        alias="LOCAL_LLM_REPO",
    )
    local_llm_file: str = Field(
        default="qwen2.5-1.5b-instruct-q4_k_m.gguf",
        alias="LOCAL_LLM_FILE",
    )
    local_llm_ctx: int = Field(default=2048, alias="LOCAL_LLM_CTX")
    local_llm_threads: int = Field(default=4, alias="LOCAL_LLM_THREADS")
    local_llm_max_tokens: int = Field(default=240, alias="LOCAL_LLM_MAX_TOKENS")
    local_llm_auto_download: bool = Field(
        default=False, alias="LOCAL_LLM_AUTO_DOWNLOAD"
    )

    gemini_api_key: str = Field(default="", alias="GEMINI_API_KEY")
    gemini_model: str = Field(default="gemini-2.0-flash", alias="GEMINI_MODEL")

    ollama_base_url: str = Field(
        default="http://localhost:11434/v1", alias="OLLAMA_BASE_URL"
    )
    openai_compatible_base_url: str = Field(
        default="", alias="OPENAI_COMPATIBLE_BASE_URL"
    )
    openai_compatible_api_key: str = Field(
        default="", alias="OPENAI_COMPATIBLE_API_KEY"
    )
    max_tokens: int = Field(default=768, alias="MAX_TOKENS")

    # Local ONNX Embedding & Reranking models (free, C++/Rust accelerated)
    embed_model: str = Field(default="BAAI/bge-small-en-v1.5", alias="EMBED_MODEL")
    rerank_model: str = Field(
        default="Xenova/ms-marco-MiniLM-L-6-v2", alias="RERANK_MODEL"
    )
    onnx_cache_dir: str = Field(default="models/onnx_cache", alias="ONNX_CACHE_DIR")

    # Storage & Retrieval
    db_path: str = Field(default="data/support_bot.db", alias="DB_PATH")
    upload_dir: str = Field(default="uploads", alias="UPLOAD_DIR")
    max_file_size_mb: int = Field(default=50, alias="MAX_FILE_SIZE_MB")
    chunk_size: int = Field(default=850, alias="CHUNK_SIZE")
    chunk_overlap: int = Field(default=120, alias="CHUNK_OVERLAP")
    default_top_k: int = Field(default=5, alias="DEFAULT_TOP_K")
    min_rerank_score: float = Field(default=-4.5, alias="MIN_RERANK_SCORE")

    # Cache & Rate limiting
    semantic_cache_threshold: float = Field(
        default=0.94, alias="SEMANTIC_CACHE_THRESHOLD"
    )
    cache_ttl_seconds: int = Field(default=3600, alias="CACHE_TTL_SECONDS")
    rate_limit_per_minute: int = Field(default=60, alias="RATE_LIMIT_PER_MINUTE")

    # Customer Support Branding & Escalation
    brand_name: str = Field(default="FoodDesk", alias="BRAND_NAME")
    support_contact_url: str = Field(default="", alias="SUPPORT_CONTACT_URL")
    support_contact_label: str = Field(
        default="Human Support", alias="SUPPORT_CONTACT_LABEL"
    )
    default_knowledge_file: str = Field(
        default="knowledge/FOODDESK_KNOWLEDGE.md", alias="DEFAULT_KNOWLEDGE_FILE"
    )
    cors_origins: str = Field(default="*", alias="CORS_ORIGINS")


@lru_cache
def get_settings() -> Settings:
    return Settings()
