import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Generator, Optional

from app.config import get_settings


def _ensure_parent(db_path: str) -> None:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)


def get_connection(db_path: Optional[str] = None) -> sqlite3.Connection:
    path = db_path or get_settings().db_path
    _ensure_parent(path)
    conn = sqlite3.connect(path, check_same_thread=False, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


@contextmanager
def db_session(db_path: Optional[str] = None) -> Generator[sqlite3.Connection, None, None]:
    conn = get_connection(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Optional[str] = None) -> None:
    with db_session(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS sources (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                source_type TEXT NOT NULL DEFAULT 'file',
                category TEXT NOT NULL DEFAULT 'support',
                chunk_count INTEGER NOT NULL DEFAULT 0,
                char_count INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS chunks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_id INTEGER NOT NULL,
                source_name TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'support',
                section_path TEXT NOT NULL DEFAULT '',
                chunk_index INTEGER NOT NULL,
                content TEXT NOT NULL,
                embedding BLOB NOT NULL,
                created_at REAL NOT NULL,
                FOREIGN KEY (source_id) REFERENCES sources(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_chunks_source_id ON chunks(source_id);
            CREATE INDEX IF NOT EXISTS idx_chunks_category ON chunks(category);

            CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                content,
                section_path,
                source_name,
                content='chunks',
                content_rowid='id',
                tokenize='porter unicode61'
            );

            CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
                INSERT INTO chunks_fts(rowid, content, section_path, source_name)
                VALUES (new.id, new.content, new.section_path, new.source_name);
            END;

            CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
                INSERT INTO chunks_fts(chunks_fts, rowid, content, section_path, source_name)
                VALUES ('delete', old.id, old.content, old.section_path, old.source_name);
            END;

            CREATE TRIGGER IF NOT EXISTS chunks_au AFTER UPDATE ON chunks BEGIN
                INSERT INTO chunks_fts(chunks_fts, rowid, content, section_path, source_name)
                VALUES ('delete', old.id, old.content, old.section_path, old.source_name);
                INSERT INTO chunks_fts(rowid, content, section_path, source_name)
                VALUES (new.id, new.content, new.section_path, new.source_name);
            END;

            CREATE TABLE IF NOT EXISTS sessions (
                session_id TEXT PRIMARY KEY,
                title TEXT NOT NULL DEFAULT 'New Support Chat',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                sources_json TEXT NOT NULL DEFAULT '[]',
                confidence REAL,
                escalated INTEGER NOT NULL DEFAULT 0,
                feedback INTEGER,
                latency_ms INTEGER,
                created_at REAL NOT NULL,
                FOREIGN KEY (session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, id);

            CREATE TABLE IF NOT EXISTS semantic_cache (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                query_text TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT '',
                embedding BLOB NOT NULL,
                answer TEXT NOT NULL,
                sources_json TEXT NOT NULL DEFAULT '[]',
                suggestions_json TEXT NOT NULL DEFAULT '[]',
                confidence REAL NOT NULL DEFAULT 0.0,
                hits INTEGER NOT NULL DEFAULT 0,
                expires_at REAL NOT NULL,
                created_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS knowledge_gaps (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                query TEXT NOT NULL,
                reason TEXT NOT NULL,
                resolved INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL
            );
            """
        )


def ensure_session(
    conn: sqlite3.Connection, session_id: str, title: Optional[str] = None
) -> None:
    now = time.time()
    row = conn.execute(
        "SELECT session_id FROM sessions WHERE session_id = ?", (session_id,)
    ).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO sessions (session_id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (session_id, (title or "New Support Chat")[:80], now, now),
        )
    else:
        conn.execute(
            "UPDATE sessions SET updated_at = ? WHERE session_id = ?",
            (now, session_id),
        )


def add_message(
    conn: sqlite3.Connection,
    session_id: str,
    role: str,
    content: str,
    sources: Optional[list[dict[str, Any]]] = None,
    confidence: Optional[float] = None,
    escalated: bool = False,
    latency_ms: Optional[int] = None,
) -> int:
    now = time.time()
    default_title = (
        content.strip().splitlines()[0][:60]
        if role == "user" and content.strip()
        else "New Support Chat"
    )
    ensure_session(conn, session_id, title=default_title)
    if role == "user" and default_title:
        conn.execute(
            """
            UPDATE sessions
            SET title = CASE WHEN title = 'New Support Chat' THEN ? ELSE title END,
                updated_at = ?
            WHERE session_id = ?
            """,
            (default_title, now, session_id),
        )
    cur = conn.execute(
        """
        INSERT INTO messages (
            session_id, role, content, sources_json, confidence, escalated, latency_ms, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            session_id,
            role,
            content,
            json.dumps(sources or []),
            confidence,
            1 if escalated else 0,
            latency_ms,
            now,
        ),
    )
    return int(cur.lastrowid)


def get_session_messages(
    conn: sqlite3.Connection, session_id: str, limit: int = 20
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT id, role, content, sources_json, confidence, escalated, feedback, latency_ms, created_at
        FROM messages
        WHERE session_id = ?
        ORDER BY id DESC
        LIMIT ?
        """,
        (session_id, limit),
    ).fetchall()
    return [
        {
            "id": r["id"],
            "role": r["role"],
            "content": r["content"],
            "sources": json.loads(r["sources_json"] or "[]"),
            "confidence": r["confidence"],
            "escalated": bool(r["escalated"]),
            "feedback": r["feedback"],
            "latency_ms": r["latency_ms"],
            "created_at": r["created_at"],
        }
        for r in reversed(rows)
    ]


def log_knowledge_gap(
    conn: sqlite3.Connection, session_id: str, query: str, reason: str
) -> None:
    conn.execute(
        "INSERT INTO knowledge_gaps (session_id, query, reason, created_at) VALUES (?, ?, ?, ?)",
        (session_id, query.strip(), reason, time.time()),
    )
