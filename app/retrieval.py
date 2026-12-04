"""Fast zero-re-read Hybrid Retrieval Engine (Dense Vector + SQLite FTS5 BM25 + RRF)."""

from __future__ import annotations

import re
import time
from typing import Any

import numpy as np

from app.ai_provider import AIProvider, deserialize_embedding, local_embed_text
from app.config import estimate_tokens, strip_vietnamese_accents
from app.database import Database

VIETNAMESE_STOPWORDS = {
    "la", "cua", "va", "cac", "nhung", "mot", "co", "khong", "duoc", "trong",
    "cho", "voi", "ve", "tu", "den", "tai", "khi", "nao", "bao", "nhieu",
    "hay", "hoac", "thi", "ma", "de", "nhu", "the", "gi", "sao", "toi", "ban",
    "cho", "xin", "hoi", "ve", "tram", "y", "te", "nay", "do", "sau", "truoc",
    "co", "phai", "can", "lam", "nao", "vui", "long", "giup", "biet",
}


def _extract_query_terms(query: str) -> list[str]:
    folded = strip_vietnamese_accents(query)
    raw_tokens = re.findall(r"[a-z0-9/.\-_]+", folded)
    terms: list[str] = []
    for tok in raw_tokens:
        clean = tok.strip(".,;:!?()[]{}\"'")
        if not clean:
            continue
        if len(clean) >= 2 and clean not in VIETNAMESE_STOPWORDS:
            terms.append(clean)
    if not terms:
        terms = [t for t in raw_tokens if len(t) >= 2]
    # Deduplicate preserving order
    return list(dict.fromkeys(terms))[:14]


def _build_fts_queries(query: str) -> list[str]:
    """Build safe FTS5 queries (strict AND first, then relaxed OR)."""
    terms = _extract_query_terms(query)
    if not terms:
        return []
    quoted = [f'"{t.replace(chr(34), "")}"' for t in terms]
    queries = []
    if len(quoted) >= 2:
        queries.append(" AND ".join(quoted[:5]))
    queries.append(" OR ".join(quoted))
    return queries


def _extract_reference_codes(query: str) -> list[str]:
    """Extract Vietnamese document codes, numbers, or percentages for exact boosting."""
    codes = re.findall(r"\b\d+/[A-Za-zĐđ\-]+\b|\b\d{1,2}/\d{1,2}/\d{2,4}\b|\b\d+(?:[.,]\d+)?%", query)
    return [strip_vietnamese_accents(c) for c in codes]


async def hybrid_search(
    *,
    db: Database,
    query: str,
    top_k: int | None = None,
    category_filter: str | None = None,
) -> dict[str, Any]:
    """
    Retrieve ONLY the top-K most relevant indexed chunks without re-reading source files.

    Returns both ranked chunks and transparent token-saving statistics.
    """
    t0 = time.perf_counter()
    settings = db.get_settings()
    k = top_k or int(settings.get("top_k_chunks", "6") or 6)
    k = max(1, min(k, 12))

    all_chunks = db.get_all_ready_chunks_with_embeddings()
    if category_filter and category_filter != "all":
        all_chunks = [c for c in all_chunks if c.get("category") == category_filter]

    kb_stats = db.get_kb_stats()
    if not all_chunks:
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        return {
            "chunks": [],
            "stats": {
                "elapsed_ms": elapsed_ms,
                "total_docs": kb_stats["doc_count"],
                "total_chunks": kb_stats["total_chunks"],
                "retrieved_chunks": 0,
                "total_kb_tokens": kb_stats["total_tokens"],
                "used_context_tokens": 0,
                "token_saved_percent": 100.0,
                "top_score": 0.0,
                "search_mode": "empty",
            },
        }

    # 1. FTS5 BM25 keyword search (fast SQLite index, milliseconds)
    fts_ranks: dict[int, int] = {}
    rank_counter = 1
    for fts_q in _build_fts_queries(query):
        hits = db.fts_search(fts_q, limit=30)
        for cid, _bm25 in hits:
            if cid not in fts_ranks:
                fts_ranks[cid] = rank_counter
                rank_counter += 1
        if len(fts_ranks) >= 15:
            break

    # 2. Vector similarity (dense AI embeddings if matching model + local hash similarity)
    ai = AIProvider(settings, db=db)
    query_vec: np.ndarray | None = None
    query_emb_model = "local-hash-384"

    # Only call remote embedding API if chunks were actually indexed with remote embeddings
    has_remote_embeddings = any(
        c.get("embedding_model") and not str(c["embedding_model"]).startswith("local-")
        for c in all_chunks
    )
    if ai.has_api_key and has_remote_embeddings:
        try:
            vecs, query_emb_model = await ai.embed_texts([query])
            if vecs:
                v = vecs[0]
                norm = float(np.linalg.norm(v))
                query_vec = v / norm if norm > 0 else v
        except Exception:
            query_vec = None

    local_q_vec = local_embed_text(query)
    query_terms = _extract_query_terms(query)
    ref_codes = _extract_reference_codes(query)

    vec_scores: dict[int, float] = {}
    lexical_overlap: dict[int, float] = {}

    for chunk in all_chunks:
        cid = int(chunk["id"])
        folded_text = chunk.get("content_folded") or strip_vietnamese_accents(chunk["content"])
        doc_folded = strip_vietnamese_accents(chunk.get("document_name", ""))

        # Dense cosine similarity when dimensions match
        best_sim = 0.0
        stored_vec = deserialize_embedding(chunk.get("embedding"), int(chunk.get("embedding_dim") or 0))
        if query_vec is not None and stored_vec is not None and stored_vec.shape == query_vec.shape:
            best_sim = max(0.0, float(np.dot(query_vec, stored_vec)))
        elif stored_vec is not None and stored_vec.shape == local_q_vec.shape:
            best_sim = max(0.0, float(np.dot(local_q_vec, stored_vec)))
        else:
            # Cross-model safety: compute quick local cosine on chunk text
            c_local = local_embed_text(chunk["content"][:1200])
            best_sim = max(0.0, float(np.dot(local_q_vec, c_local)))

        vec_scores[cid] = best_sim

        # Term coverage & exact official document code boost
        if query_terms:
            matched = sum(1 for t in query_terms if t in folded_text or t in doc_folded)
            coverage = matched / len(query_terms)
        else:
            coverage = 0.0

        code_boost = 0.0
        for code in ref_codes:
            if code in folded_text or code in doc_folded:
                code_boost += 0.35

        lexical_overlap[cid] = min(1.0, coverage + code_boost)

    # Sort vector ranks
    vec_sorted = sorted(vec_scores.items(), key=lambda x: x[1], reverse=True)
    vec_ranks = {cid: idx + 1 for idx, (cid, score) in enumerate(vec_sorted) if score > 0.05}

    # 3. Reciprocal Rank Fusion + Semantic Score Blending
    rrf_k = 40.0
    combined: list[tuple[float, float, dict[str, Any]]] = []
    for chunk in all_chunks:
        cid = int(chunk["id"])
        rrf = 0.0
        if cid in fts_ranks:
            rrf += 1.25 / (rrf_k + fts_ranks[cid])
        if cid in vec_ranks:
            rrf += 1.0 / (rrf_k + vec_ranks[cid])

        sem = vec_scores.get(cid, 0.0)
        lex = lexical_overlap.get(cid, 0.0)
        # Normalized intuitive relevance score in [0, 1]
        relevance = min(1.0, 0.50 * sem + 0.35 * lex + (0.20 if cid in fts_ranks else 0.0))
        final_rank_score = rrf * 20.0 + relevance

        if relevance >= 0.09 or cid in fts_ranks:
            combined.append((final_rank_score, relevance, chunk))

    combined.sort(key=lambda x: x[0], reverse=True)
    selected = combined[:k]

    results: list[dict[str, Any]] = []
    used_chars = 0
    for _rank_score, relevance, chunk in selected:
        used_chars += len(chunk["content"])
        results.append(
            {
                "id": int(chunk["id"]),
                "document_id": int(chunk["document_id"]),
                "document_name": chunk["document_name"],
                "category": chunk["category"],
                "file_kind": chunk["file_kind"],
                "location": chunk["location"],
                "section_title": chunk["section_title"],
                "content": chunk["content"],
                "relevance": round(float(relevance), 3),
                "fts_matched": int(chunk["id"]) in fts_ranks,
            }
        )

    total_kb_tokens = max(1, kb_stats["total_tokens"])
    used_tokens = estimate_tokens(" " * used_chars) if used_chars > 0 else 0
    saved_pct = round(max(0.0, (1.0 - (used_tokens / total_kb_tokens)) * 100.0), 1)
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)

    return {
        "chunks": results,
        "stats": {
            "elapsed_ms": elapsed_ms,
            "total_docs": kb_stats["doc_count"],
            "total_chunks": kb_stats["total_chunks"],
            "retrieved_chunks": len(results),
            "total_kb_tokens": kb_stats["total_tokens"],
            "used_context_tokens": used_tokens,
            "token_saved_percent": saved_pct,
            "top_score": results[0]["relevance"] if results else 0.0,
            "search_mode": f"Hybrid ({query_emb_model} + FTS5)",
        },
    }
