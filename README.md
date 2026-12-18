# FoodDesk Customer Support RAG API (Python + FastAPI + ONNX Hybrid Search + Local LLM Fallback)

A free, high-speed, high-accuracy Customer Support Chatbot API & Dashboard built with **FastAPI**, **FastEmbed (ONNX Runtime + Rust tokenizers)**, **SQLite FTS5 BM25 + NumPy BLAS Hybrid Search**, **Cross-Encoder Reranking**, and **automatic Groq → Local GGUF (`Qwen2.5-1.5B-Instruct` via `llama.cpp`) fallback**.

## Automatic Local Model Fallback
- If `GROQ_API_KEY` is blank in `.env` **or** Groq fails / times out / returns no answer, requests automatically fall back to the local CPU model at `models/qwen2.5-1.5b-instruct-q4_k_m.gguf` (`~20 tok/s`).
- Set `GROQ_API_KEY=...` in `.env` whenever you want cloud speed via Groq (`llama-3.3-70b-versatile`) with automatic local fallback.

## Quick Start

1. Create `.env` from `.env.example` and add your free `GROQ_API_KEY` (or configure `LLM_PROVIDER=ollama` / `gemini`):
   ```bash
   cp .env.example .env
   ```
2. Start the server:
   ```bash
   ./run.sh
   # or: .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 3000 --reload
   ```
3. Open:
   - **Support Chat & Admin Console:** `http://localhost:3000/`
   - **Swagger API Docs:** `http://localhost:3000/docs`
   - **Embeddable Widget Script:** `http://localhost:3000/static/widget.js`

## Key Endpoints

- `POST /api/v1/chat` — Complete step-by-step customer support answer
- `POST /api/v1/chat/stream` — Real-time Server-Sent Events (SSE) token stream
- `POST /api/v1/chat/feedback` — Thumbs up/down rating (`+1` / `-1`)
- `POST /api/v1/ingest/file` — Upload `.txt`, `.md`, `.pdf`, `.docx`
- `POST /api/v1/ingest/text` — Add FAQ / troubleshooting text directly
- `POST /api/v1/ingest/url` — Scrape & index public help pages (with SSRF guard)
- `GET  /api/v1/sources` & `DELETE /api/v1/sources/{id}` — Manage knowledge sources
- `GET  /api/v1/sessions` & `DELETE /api/v1/sessions/{session_id}` — Multi-turn sessions
- `GET  /api/v1/analytics` — Latency, cache hits, feedback & knowledge gaps
- `GET  /api/v1/health` — System health & model status
