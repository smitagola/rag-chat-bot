from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from app.config import get_settings
from app.schemas import IngestResponse, IngestTextRequest, IngestUrlRequest
from app.services.loader import SUPPORTED_EXTENSIONS, load_file_bytes, load_url
from app.services.rag import rag_service

router = APIRouter(prefix="/ingest", tags=["ingest"])


@router.post("/file", response_model=IngestResponse, status_code=201)
async def ingest_file(
    file: UploadFile = File(...),
    category: str = Form(default="support"),
) -> IngestResponse:
    settings = get_settings()
    filename = (file.filename or "").strip()
    if not filename:
        raise HTTPException(status_code=400, detail="Missing filename.")

    ext = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in SUPPORTED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f'Unsupported file type "{ext}". Allowed: {", ".join(sorted(SUPPORTED_EXTENSIONS))}',
        )

    max_bytes = settings.max_file_size_mb * 1024 * 1024
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    if len(raw) > max_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds {settings.max_file_size_mb} MB limit.",
        )

    try:
        text = load_file_bytes(filename, raw)
        result = rag_service.ingest_document(
            source_name=filename,
            text=text,
            source_type="file",
            category=category.strip() or "support",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return IngestResponse(**result)


@router.post("/text", response_model=IngestResponse, status_code=201)
async def ingest_text(req: IngestTextRequest) -> IngestResponse:
    try:
        result = rag_service.ingest_document(
            source_name=req.title.strip(),
            text=req.content.strip(),
            source_type="text",
            category=req.category.strip() or "support",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return IngestResponse(**result)


@router.post("/url", response_model=IngestResponse, status_code=201)
async def ingest_url(req: IngestUrlRequest) -> IngestResponse:
    try:
        text = await load_url(req.url.strip())
        result = rag_service.ingest_document(
            source_name=req.url.strip(),
            text=text,
            source_type="url",
            category=req.category.strip() or "support",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to fetch URL: {exc}") from exc
    return IngestResponse(**result)
