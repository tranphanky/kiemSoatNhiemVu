"""SQLite database layer with FTS5 full-text index and vector blob storage."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from app.config import (
    DB_PATH,
    DEFAULT_SETTINGS,
    DEFAULT_STATION_PROFILE,
    lookup_model_rpd_limit,
)


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def today_date_str() -> str:
    """Return current local calendar date string (YYYY-MM-DD) for daily quota tracking."""
    return datetime.now().strftime("%Y-%m-%d")


class Database:
    """Thread-safe SQLite manager for knowledge base, chat, drafts, and settings."""

    def __init__(self, db_path: Path | str = DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS station_profile (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS documents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    filename TEXT NOT NULL,
                    stored_path TEXT NOT NULL,
                    file_kind TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'Tài liệu chung',
                    file_size INTEGER NOT NULL DEFAULT 0,
                    content_hash TEXT NOT NULL,
                    summary TEXT NOT NULL DEFAULT '',
                    key_topics TEXT NOT NULL DEFAULT '[]',
                    chunk_count INTEGER NOT NULL DEFAULT 0,
                    total_chars INTEGER NOT NULL DEFAULT 0,
                    estimated_tokens INTEGER NOT NULL DEFAULT 0,
                    extraction_method TEXT NOT NULL DEFAULT '',
                    embedding_model TEXT NOT NULL DEFAULT '',
                    markdown_path TEXT NOT NULL DEFAULT '',
                    markdown_content TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'processing',
                    error_message TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_documents_hash ON documents(content_hash);
                CREATE INDEX IF NOT EXISTS idx_documents_status ON documents(status);

                CREATE TABLE IF NOT EXISTS chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id INTEGER NOT NULL,
                    chunk_index INTEGER NOT NULL,
                    location TEXT NOT NULL DEFAULT '',
                    section_title TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL,
                    content_folded TEXT NOT NULL,
                    char_count INTEGER NOT NULL DEFAULT 0,
                    embedding BLOB,
                    embedding_dim INTEGER NOT NULL DEFAULT 0,
                    FOREIGN KEY (document_id) REFERENCES documents(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_chunks_doc_id ON chunks(document_id);

                CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                    content,
                    content_folded,
                    section_title,
                    location,
                    document_name,
                    content_rowid='id',
                    tokenize='unicode61'
                );

                CREATE TABLE IF NOT EXISTS conversations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    conversation_id INTEGER NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    verification TEXT NOT NULL DEFAULT '',
                    confidence_percent INTEGER NOT NULL DEFAULT 0,
                    verification_reason TEXT NOT NULL DEFAULT '',
                    missing_info TEXT NOT NULL DEFAULT '',
                    citations_json TEXT NOT NULL DEFAULT '[]',
                    retrieval_stats_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_messages_conv_id ON messages(conversation_id);

                CREATE TABLE IF NOT EXISTS draft_documents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    doc_type TEXT NOT NULL,
                    doc_number TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL,
                    recipient TEXT NOT NULL DEFAULT '',
                    prompt TEXT NOT NULL DEFAULT '',
                    body_markdown TEXT NOT NULL,
                    structured_json TEXT NOT NULL DEFAULT '{}',
                    verification TEXT NOT NULL DEFAULT 'yellow',
                    citations_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS api_usage_daily (
                    usage_date TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    model TEXT NOT NULL,
                    task TEXT NOT NULL DEFAULT 'qa',
                    calls INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (usage_date, provider, model, task)
                );

                CREATE TABLE IF NOT EXISTS qa_cache (
                    cache_key TEXT PRIMARY KEY,
                    question TEXT NOT NULL,
                    category_filter TEXT NOT NULL DEFAULT 'all',
                    kb_signature TEXT NOT NULL,
                    response_json TEXT NOT NULL,
                    hit_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS document_assets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id INTEGER NOT NULL,
                    asset_type TEXT NOT NULL DEFAULT 'embedded_image',
                    location TEXT NOT NULL DEFAULT '',
                    caption TEXT NOT NULL DEFAULT '',
                    file_path TEXT NOT NULL,
                    rel_path TEXT NOT NULL DEFAULT '',
                    mime_type TEXT NOT NULL DEFAULT 'image/png',
                    file_size INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (document_id) REFERENCES documents(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_assets_doc_id ON document_assets(document_id);
                """
            )

            # Safe automatic migration for existing local databases
            existing_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(documents)").fetchall()
            }
            if "markdown_path" not in existing_cols:
                conn.execute("ALTER TABLE documents ADD COLUMN markdown_path TEXT NOT NULL DEFAULT ''")
            if "markdown_content" not in existing_cols:
                conn.execute("ALTER TABLE documents ADD COLUMN markdown_content TEXT NOT NULL DEFAULT ''")

            for key, default_val in DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
                    (key, default_val),
                )

            for key, default_val in DEFAULT_STATION_PROFILE.items():
                conn.execute(
                    "INSERT OR IGNORE INTO station_profile(key, value) VALUES (?, ?)",
                    (key, default_val),
                )

    # ---------- Settings & Station Profile ----------

    def get_settings(self) -> dict[str, str]:
        with self.connect() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
            data = dict(DEFAULT_SETTINGS)
            for row in rows:
                data[row["key"]] = row["value"]
            return data

    def update_settings(self, updates: dict[str, Any]) -> dict[str, str]:
        with self.connect() as conn:
            for key, value in updates.items():
                if key in DEFAULT_SETTINGS and value is not None:
                    conn.execute(
                        "INSERT INTO settings(key, value) VALUES (?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        (key, str(value).strip()),
                    )
        return self.get_settings()

    def get_station_profile(self) -> dict[str, str]:
        with self.connect() as conn:
            rows = conn.execute("SELECT key, value FROM station_profile").fetchall()
            data = dict(DEFAULT_STATION_PROFILE)
            for row in rows:
                data[row["key"]] = row["value"]
            return data

    def update_station_profile(self, updates: dict[str, Any]) -> dict[str, str]:
        with self.connect() as conn:
            for key, value in updates.items():
                if key in DEFAULT_STATION_PROFILE and value is not None:
                    conn.execute(
                        "INSERT INTO station_profile(key, value) VALUES (?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        (key, str(value).strip()),
                    )
        return self.get_station_profile()

    # ---------- Documents & Chunks ----------

    def find_document_by_hash(self, content_hash: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM documents WHERE content_hash = ? AND status = 'ready' LIMIT 1",
                (content_hash,),
            ).fetchone()
            return self._row_to_doc(row) if row else None

    def create_document(
        self,
        *,
        filename: str,
        stored_path: str,
        file_kind: str,
        category: str,
        file_size: int,
        content_hash: str,
    ) -> int:
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO documents (
                    filename, stored_path, file_kind, category, file_size,
                    content_hash, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'processing', ?)
                """,
                (
                    filename,
                    stored_path,
                    file_kind,
                    category,
                    file_size,
                    content_hash,
                    utc_now_iso(),
                ),
            )
            return int(cur.lastrowid)

    def complete_document(
        self,
        doc_id: int,
        *,
        summary: str,
        key_topics: list[str],
        chunk_count: int,
        total_chars: int,
        estimated_tokens: int,
        extraction_method: str,
        embedding_model: str,
        markdown_path: str = "",
        markdown_content: str = "",
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE documents
                SET summary = ?, key_topics = ?, chunk_count = ?, total_chars = ?,
                    estimated_tokens = ?, extraction_method = ?, embedding_model = ?,
                    markdown_path = ?, markdown_content = ?,
                    status = 'ready', error_message = ''
                WHERE id = ?
                """,
                (
                    summary,
                    json.dumps(key_topics, ensure_ascii=False),
                    chunk_count,
                    total_chars,
                    estimated_tokens,
                    extraction_method,
                    embedding_model,
                    markdown_path,
                    markdown_content,
                    doc_id,
                ),
            )

    def fail_document(self, doc_id: int, error_message: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE documents SET status = 'error', error_message = ? WHERE id = ?",
                (error_message[:1000], doc_id),
            )

    def insert_chunks(
        self,
        doc_id: int,
        document_name: str,
        chunks: list[dict[str, Any]],
    ) -> None:
        with self.connect() as conn:
            for item in chunks:
                cur = conn.execute(
                    """
                    INSERT INTO chunks (
                        document_id, chunk_index, location, section_title,
                        content, content_folded, char_count, embedding, embedding_dim
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        doc_id,
                        item["chunk_index"],
                        item["location"],
                        item["section_title"],
                        item["content"],
                        item["content_folded"],
                        len(item["content"]),
                        item["embedding_bytes"],
                        item["embedding_dim"],
                    ),
                )
                chunk_id = int(cur.lastrowid)
                conn.execute(
                    """
                    INSERT INTO chunks_fts (
                        rowid, content, content_folded, section_title, location, document_name
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        chunk_id,
                        item["content"],
                        item["content_folded"],
                        item["section_title"],
                        item["location"],
                        document_name,
                    ),
                )

    def replace_document_chunks_and_markdown(
        self,
        *,
        doc_id: int,
        document_name: str,
        markdown_content: str,
        markdown_path: str,
        chunks: list[dict[str, Any]],
        summary: str,
        key_topics: list[str],
        total_chars: int,
        estimated_tokens: int,
        embedding_model: str,
    ) -> None:
        """Atomically replace a document's canonical Markdown and re-index all chunks + FTS5."""
        with self.connect() as conn:
            old_ids = [
                r["id"]
                for r in conn.execute(
                    "SELECT id FROM chunks WHERE document_id = ?", (doc_id,)
                ).fetchall()
            ]
            for cid in old_ids:
                conn.execute("DELETE FROM chunks_fts WHERE rowid = ?", (cid,))
            conn.execute("DELETE FROM chunks WHERE document_id = ?", (doc_id,))

            for item in chunks:
                cur = conn.execute(
                    """
                    INSERT INTO chunks (
                        document_id, chunk_index, location, section_title,
                        content, content_folded, char_count, embedding, embedding_dim
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        doc_id,
                        item["chunk_index"],
                        item["location"],
                        item["section_title"],
                        item["content"],
                        item["content_folded"],
                        len(item["content"]),
                        item["embedding_bytes"],
                        item["embedding_dim"],
                    ),
                )
                chunk_id = int(cur.lastrowid)
                conn.execute(
                    """
                    INSERT INTO chunks_fts (
                        rowid, content, content_folded, section_title, location, document_name
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        chunk_id,
                        item["content"],
                        item["content_folded"],
                        item["section_title"],
                        item["location"],
                        document_name,
                    ),
                )

            conn.execute(
                """
                UPDATE documents
                SET markdown_content = ?, markdown_path = ?, summary = ?, key_topics = ?,
                    chunk_count = ?, total_chars = ?, estimated_tokens = ?, embedding_model = ?,
                    status = 'ready', error_message = ''
                WHERE id = ?
                """,
                (
                    markdown_content,
                    markdown_path,
                    summary,
                    json.dumps(key_topics, ensure_ascii=False),
                    len(chunks),
                    total_chars,
                    estimated_tokens,
                    embedding_model,
                    doc_id,
                ),
            )

    def list_documents(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM documents ORDER BY id DESC"
            ).fetchall()
            return [self._row_to_doc(r) for r in rows]

    def get_document(self, doc_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM documents WHERE id = ?", (doc_id,)
            ).fetchone()
            return self._row_to_doc(row) if row else None

    def get_document_markdown(self, doc_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM documents WHERE id = ?", (doc_id,)
            ).fetchone()
            if not row:
                return None
            doc = self._row_to_doc(row)
            md_text = row["markdown_content"] or ""
            if not md_text and row["markdown_path"]:
                p = Path(row["markdown_path"])
                if p.exists():
                    md_text = p.read_text(encoding="utf-8", errors="replace")
            if not md_text:
                # Backwards compatibility for pre-migration docs: reconstruct from chunks
                chunk_rows = conn.execute(
                    "SELECT location, section_title, content FROM chunks WHERE document_id = ? ORDER BY chunk_index ASC",
                    (doc_id,),
                ).fetchall()
                md_text = "\n\n".join(
                    f"## {cr['location']} — {cr['section_title']}\n\n{cr['content']}"
                    for cr in chunk_rows
                )
            return {
                "document": doc,
                "markdown": md_text,
            }

    def get_document_chunks(self, doc_id: int) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT id, document_id, chunk_index, location, section_title, content, char_count
                FROM chunks WHERE document_id = ? ORDER BY chunk_index ASC
                """,
                (doc_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def insert_document_assets(self, doc_id: int, assets: list[dict[str, Any]]) -> None:
        if not assets:
            return
        now = utc_now_iso()
        with self.connect() as conn:
            for item in assets:
                conn.execute(
                    """
                    INSERT INTO document_assets (
                        document_id, asset_type, location, caption,
                        file_path, rel_path, mime_type, file_size, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        doc_id,
                        item.get("asset_type", "embedded_image"),
                        item.get("location", ""),
                        item.get("caption", ""),
                        item["file_path"],
                        item.get("rel_path", ""),
                        item.get("mime_type", "image/png"),
                        int(item.get("file_size", 0)),
                        now,
                    ),
                )

    def get_document_assets(self, doc_id: int) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM document_assets WHERE document_id = ? ORDER BY id ASC",
                (doc_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_assets_for_document_ids(self, doc_ids: list[int]) -> list[dict[str, Any]]:
        if not doc_ids:
            return []
        placeholders = ",".join("?" for _ in doc_ids)
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT a.*, d.filename AS document_name
                FROM document_assets a
                JOIN documents d ON d.id = a.document_id
                WHERE a.document_id IN ({placeholders})
                ORDER BY a.id ASC
                """,
                doc_ids,
            ).fetchall()
            return [dict(r) for r in rows]

    def delete_document(self, doc_id: int) -> dict[str, Any] | None:
        doc = self.get_document(doc_id)
        if not doc:
            return None
        assets = self.get_document_assets(doc_id)
        doc["asset_paths"] = [a["file_path"] for a in assets if a.get("file_path")]
        with self.connect() as conn:
            chunk_ids = [
                r["id"]
                for r in conn.execute(
                    "SELECT id FROM chunks WHERE document_id = ?", (doc_id,)
                ).fetchall()
            ]
            for cid in chunk_ids:
                conn.execute("DELETE FROM chunks_fts WHERE rowid = ?", (cid,))
            conn.execute("DELETE FROM chunks WHERE document_id = ?", (doc_id,))
            conn.execute("DELETE FROM document_assets WHERE document_id = ?", (doc_id,))
            conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
        return doc

    def get_kb_stats(self) -> dict[str, Any]:
        with self.connect() as conn:
            doc_row = conn.execute(
                """
                SELECT
                    COUNT(*) AS doc_count,
                    COALESCE(SUM(chunk_count), 0) AS total_chunks,
                    COALESCE(SUM(total_chars), 0) AS total_chars,
                    COALESCE(SUM(estimated_tokens), 0) AS total_tokens
                FROM documents WHERE status = 'ready'
                """
            ).fetchone()
            draft_count = conn.execute(
                "SELECT COUNT(*) AS c FROM draft_documents"
            ).fetchone()["c"]
            msg_count = conn.execute(
                "SELECT COUNT(*) AS c FROM messages WHERE role = 'assistant'"
            ).fetchone()["c"]
            green_count = conn.execute(
                "SELECT COUNT(*) AS c FROM messages WHERE role = 'assistant' AND verification = 'green'"
            ).fetchone()["c"]
            return {
                "doc_count": int(doc_row["doc_count"]),
                "total_chunks": int(doc_row["total_chunks"]),
                "total_chars": int(doc_row["total_chars"]),
                "total_tokens": int(doc_row["total_tokens"]),
                "draft_count": int(draft_count),
                "assistant_answers": int(msg_count),
                "green_answers": int(green_count),
            }

    def get_all_ready_chunks_with_embeddings(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    c.id, c.document_id, c.chunk_index, c.location, c.section_title,
                    c.content, c.content_folded, c.char_count, c.embedding, c.embedding_dim,
                    d.filename AS document_name, d.category, d.file_kind, d.embedding_model
                FROM chunks c
                JOIN documents d ON d.id = c.document_id
                WHERE d.status = 'ready'
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def fts_search(self, fts_query: str, limit: int = 25) -> list[tuple[int, float]]:
        if not fts_query.strip():
            return []
        with self.connect() as conn:
            try:
                rows = conn.execute(
                    """
                    SELECT rowid AS id, bm25(chunks_fts) AS rank
                    FROM chunks_fts
                    WHERE chunks_fts MATCH ?
                    ORDER BY rank ASC
                    LIMIT ?
                    """,
                    (fts_query, limit),
                ).fetchall()
                return [(int(r["id"]), float(r["rank"])) for r in rows]
            except sqlite3.OperationalError:
                return []

    def get_chunks_by_ids(self, ids: list[int]) -> list[dict[str, Any]]:
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    c.id, c.document_id, c.chunk_index, c.location, c.section_title,
                    c.content, c.char_count, d.filename AS document_name,
                    d.category, d.file_kind
                FROM chunks c
                JOIN documents d ON d.id = c.document_id
                WHERE c.id IN ({placeholders}) AND d.status = 'ready'
                """,
                ids,
            ).fetchall()
            return [dict(r) for r in rows]

    # ---------- Conversations & Messages ----------

    def create_conversation(self, title: str) -> dict[str, Any]:
        now = utc_now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO conversations(title, created_at, updated_at) VALUES (?, ?, ?)",
                (title[:120], now, now),
            )
            conv_id = int(cur.lastrowid)
        return {"id": conv_id, "title": title[:120], "created_at": now, "updated_at": now}

    def list_conversations(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT c.*,
                    (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id) AS message_count
                FROM conversations c
                ORDER BY c.updated_at DESC, c.id DESC
                LIMIT 50
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def delete_conversation(self, conv_id: int) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))

    def add_message(
        self,
        *,
        conversation_id: int,
        role: str,
        content: str,
        verification: str = "",
        confidence_percent: int = 0,
        verification_reason: str = "",
        missing_info: str = "",
        citations: list[dict[str, Any]] | None = None,
        retrieval_stats: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        citations_json = json.dumps(citations or [], ensure_ascii=False)
        stats_json = json.dumps(retrieval_stats or {}, ensure_ascii=False)
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO messages (
                    conversation_id, role, content, verification, confidence_percent,
                    verification_reason, missing_info, citations_json,
                    retrieval_stats_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    conversation_id,
                    role,
                    content,
                    verification,
                    confidence_percent,
                    verification_reason,
                    missing_info,
                    citations_json,
                    stats_json,
                    now,
                ),
            )
            conn.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?",
                (now, conversation_id),
            )
            msg_id = int(cur.lastrowid)
        return {
            "id": msg_id,
            "conversation_id": conversation_id,
            "role": role,
            "content": content,
            "verification": verification,
            "confidence_percent": confidence_percent,
            "verification_reason": verification_reason,
            "missing_info": missing_info,
            "citations": citations or [],
            "retrieval_stats": retrieval_stats or {},
            "created_at": now,
        }

    def get_messages(self, conversation_id: int) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM messages WHERE conversation_id = ? ORDER BY id ASC",
                (conversation_id,),
            ).fetchall()
            result = []
            for r in rows:
                result.append(
                    {
                        "id": r["id"],
                        "conversation_id": r["conversation_id"],
                        "role": r["role"],
                        "content": r["content"],
                        "verification": r["verification"],
                        "confidence_percent": r["confidence_percent"],
                        "verification_reason": r["verification_reason"],
                        "missing_info": r["missing_info"],
                        "citations": json.loads(r["citations_json"] or "[]"),
                        "retrieval_stats": json.loads(r["retrieval_stats_json"] or "{}"),
                        "created_at": r["created_at"],
                    }
                )
            return result

    # ---------- Official Draft Documents ----------

    def save_draft(
        self,
        *,
        doc_type: str,
        doc_number: str,
        title: str,
        recipient: str,
        prompt: str,
        body_markdown: str,
        structured: dict[str, Any],
        verification: str,
        citations: list[dict[str, Any]],
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO draft_documents (
                    doc_type, doc_number, title, recipient, prompt,
                    body_markdown, structured_json, verification,
                    citations_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    doc_type,
                    doc_number,
                    title,
                    recipient,
                    prompt,
                    body_markdown,
                    json.dumps(structured, ensure_ascii=False),
                    verification,
                    json.dumps(citations, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            draft_id = int(cur.lastrowid)
        return self.get_draft(draft_id)  # type: ignore[return-value]

    def update_draft(self, draft_id: int, updates: dict[str, Any]) -> dict[str, Any] | None:
        existing = self.get_draft(draft_id)
        if not existing:
            return None
        now = utc_now_iso()
        doc_number = updates.get("doc_number", existing["doc_number"])
        title = updates.get("title", existing["title"])
        recipient = updates.get("recipient", existing["recipient"])
        body_markdown = updates.get("body_markdown", existing["body_markdown"])
        structured = updates.get("structured", existing["structured"])
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE draft_documents
                SET doc_number = ?, title = ?, recipient = ?, body_markdown = ?,
                    structured_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    doc_number,
                    title,
                    recipient,
                    body_markdown,
                    json.dumps(structured, ensure_ascii=False),
                    now,
                    draft_id,
                ),
            )
        return self.get_draft(draft_id)

    def list_drafts(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM draft_documents ORDER BY updated_at DESC, id DESC LIMIT 50"
            ).fetchall()
            return [self._row_to_draft(r) for r in rows]

    def get_draft(self, draft_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM draft_documents WHERE id = ?", (draft_id,)
            ).fetchone()
            return self._row_to_draft(row) if row else None

    def delete_draft(self, draft_id: int) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM draft_documents WHERE id = ?", (draft_id,))

    # ---------- Daily API Usage Tracking ----------

    def record_api_usage(self, provider: str, model: str, task: str = "qa") -> None:
        today = today_date_str()
        clean_model = model.removeprefix("models/").strip()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO api_usage_daily(usage_date, provider, model, task, calls)
                VALUES (?, ?, ?, ?, 1)
                ON CONFLICT(usage_date, provider, model, task)
                DO UPDATE SET calls = calls + 1
                """,
                (today, provider, clean_model, task),
            )

    def get_daily_usage(self, usage_date: str | None = None) -> dict[str, Any]:
        target_date = usage_date or today_date_str()
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT provider, model, SUM(calls) AS total_calls
                FROM api_usage_daily
                WHERE usage_date = ?
                GROUP BY provider, model
                ORDER BY total_calls DESC, model ASC
                """,
                (target_date,),
            ).fetchall()
            task_rows = conn.execute(
                """
                SELECT model, task, calls
                FROM api_usage_daily
                WHERE usage_date = ?
                """,
                (target_date,),
            ).fetchall()

        tasks_by_model: dict[str, dict[str, int]] = {}
        for tr in task_rows:
            tasks_by_model.setdefault(tr["model"], {})[tr["task"]] = int(tr["calls"])

        items = []
        total_today = 0
        for r in rows:
            calls = int(r["total_calls"])
            total_today += calls
            model_id = r["model"]
            limit = lookup_model_rpd_limit(model_id) if r["provider"] == "gemini" else None
            items.append(
                {
                    "provider": r["provider"],
                    "model": model_id,
                    "calls": calls,
                    "rpd_limit": limit,
                    "tasks": tasks_by_model.get(model_id, {}),
                }
            )
        return {
            "date": target_date,
            "total_calls": total_today,
            "models": items,
        }

    # ---------- KB-Versioned Q&A Cache ----------

    def get_kb_signature(self) -> str:
        """Compute a fingerprint of ready documents + station profile to auto-invalidate stale cache."""
        with self.connect() as conn:
            doc_rows = conn.execute(
                "SELECT id, content_hash, chunk_count FROM documents WHERE status = 'ready' ORDER BY id ASC"
            ).fetchall()
            prof_rows = conn.execute(
                "SELECT key, value FROM station_profile ORDER BY key ASC"
            ).fetchall()
        payload = json.dumps(
            {
                "docs": [[r["id"], r["content_hash"], r["chunk_count"]] for r in doc_rows],
                "profile": [[r["key"], r["value"]] for r in prof_rows],
            },
            ensure_ascii=False,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    def get_cached_qa(self, cache_key: str, kb_signature: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT response_json, kb_signature FROM qa_cache WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
            if not row or row["kb_signature"] != kb_signature:
                return None
            conn.execute(
                "UPDATE qa_cache SET hit_count = hit_count + 1 WHERE cache_key = ?",
                (cache_key,),
            )
            return json.loads(row["response_json"])

    def set_cached_qa(
        self,
        *,
        cache_key: str,
        question: str,
        category_filter: str,
        kb_signature: str,
        response: dict[str, Any],
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO qa_cache(cache_key, question, category_filter, kb_signature, response_json, hit_count, created_at)
                VALUES (?, ?, ?, ?, ?, 0, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    kb_signature = excluded.kb_signature,
                    response_json = excluded.response_json,
                    created_at = excluded.created_at
                """,
                (
                    cache_key,
                    question[:500],
                    category_filter or "all",
                    kb_signature,
                    json.dumps(response, ensure_ascii=False),
                    utc_now_iso(),
                ),
            )

    def clear_qa_cache(self) -> int:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM qa_cache")
            return int(cur.rowcount)

    def get_cache_stats(self) -> dict[str, int]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS entries, COALESCE(SUM(hit_count), 0) AS hits FROM qa_cache"
            ).fetchone()
            return {"entries": int(row["entries"]), "hits": int(row["hits"])}

    # ---------- Row Mappers ----------

    @staticmethod
    def _row_to_doc(row: sqlite3.Row) -> dict[str, Any]:
        keys = row.keys()
        md_path = row["markdown_path"] if "markdown_path" in keys else ""
        md_content = row["markdown_content"] if "markdown_content" in keys else ""
        return {
            "id": row["id"],
            "filename": row["filename"],
            "stored_path": row["stored_path"],
            "file_kind": row["file_kind"],
            "category": row["category"],
            "file_size": row["file_size"],
            "content_hash": row["content_hash"],
            "summary": row["summary"],
            "key_topics": json.loads(row["key_topics"] or "[]"),
            "chunk_count": row["chunk_count"],
            "total_chars": row["total_chars"],
            "estimated_tokens": row["estimated_tokens"],
            "extraction_method": row["extraction_method"],
            "embedding_model": row["embedding_model"],
            "markdown_path": md_path,
            "has_markdown": bool(md_content or md_path),
            "status": row["status"],
            "error_message": row["error_message"],
            "created_at": row["created_at"],
        }

    @staticmethod
    def _row_to_draft(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "doc_type": row["doc_type"],
            "doc_number": row["doc_number"],
            "title": row["title"],
            "recipient": row["recipient"],
            "prompt": row["prompt"],
            "body_markdown": row["body_markdown"],
            "structured": json.loads(row["structured_json"] or "{}"),
            "verification": row["verification"],
            "citations": json.loads(row["citations_json"] or "[]"),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
