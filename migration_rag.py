"""Version-filtered BM25, dense retrieval and reciprocal-rank fusion.

The small local corpus uses exact cosine search over persisted SQLite vectors.
Embeddings come from an explicitly configured embedding service, never a hash.
"""

from contextlib import closing
import hashlib
import json
import math
import re
import sqlite3
import urllib.error
import urllib.request


MODES = {"bm25", "vector", "hybrid"}


class RetrievalError(RuntimeError):
    pass


def tokens(text):
    english = re.findall(r"[a-zA-Z][a-zA-Z0-9_.]{1,79}", text.casefold())
    chinese = []
    for group in re.findall(r"[\u4e00-\u9fff]+", text):
        chinese.extend(group if len(group) == 1 else (group[i:i + 2] for i in range(len(group) - 1)))
    return list(dict.fromkeys([*english, *chinese]))


def split_text(text, size=520, overlap=80):
    """Bounded character chunks with stable offsets; long input is not discarded."""
    if size < 1 or not 0 <= overlap < size:
        raise ValueError("Require size > overlap >= 0")
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        yield start, end, text[start:end]
        if end == len(text):
            break
        start = end - overlap


def normalized(vector):
    if not isinstance(vector, (list, tuple)) or not vector:
        raise RetrievalError("Embedding must be a nonempty numeric vector")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in vector):
        raise RetrievalError("Embedding contains invalid values")
    norm = math.sqrt(sum(v * v for v in vector))
    if not math.isfinite(norm) or norm == 0:
        raise RetrievalError("Embedding has invalid norm")
    return [v / norm for v in vector]


def reciprocal_rank_fusion(lexical, semantic, k=60):
    scores = {}
    for ranking in (lexical, semantic):
        for rank, identifier in enumerate(dict.fromkeys(ranking), 1):
            scores[identifier] = scores.get(identifier, 0.0) + 1.0 / (k + rank)
    return sorted(scores, key=lambda key: (-scores[key], key)), scores


class EmbeddingClient:
    def __init__(self, url, model, timeout=20):
        if not (url.startswith("https://") or url.startswith("http://127.0.0.1:")):
            raise ValueError("Use HTTPS or an explicit loopback embedding service")
        self.url, self.model, self.timeout = url, model, timeout

    def encode(self, texts, kind):
        request = urllib.request.Request(
            self.url,
            data=json.dumps({"model": self.model, "input": texts, "input_type": kind}).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                data = json.loads(response.read(12_000_001))
            if data.get("model") != self.model:
                raise RetrievalError("Embedding model identity changed; rebuild the vector index")
            rows = sorted(data["data"], key=lambda item: item["index"])
            if [row["index"] for row in rows] != list(range(len(texts))):
                raise RetrievalError("Embedding response does not match the input batch")
            return [normalized(row["embedding"]) for row in rows]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise RetrievalError(f"Embedding service unavailable ({type(exc).__name__})") from exc


class RagIndex:
    def __init__(self, path, encoder=None):
        self.path, self.encoder = path, encoder

    def connect(self):
        return closing(sqlite3.connect(self.path, timeout=20))

    def initialize(self, entries):
        chunks = []
        for entry in entries:
            for start, end, text in split_text(entry["text"]):
                identifier = f"{entry['id']}:{start}-{end}"
                payload = {key: entry[key] for key in ("id", "title", "url")}
                payload.update(text=text, chunk_id=identifier, source_start=start, source_end=end)
                body = entry["title"] + "\n" + text + "\n" + entry.get("terms", "")
                digest = hashlib.sha256(body.encode()).hexdigest()
                chunks.append((identifier, entry.get("dependency", "pandas"),
                               entry.get("source", "2.3.3"), entry["target"], digest, body,
                               json.dumps(payload, ensure_ascii=False),
                               " ".join(tokens(entry["title"] + " " + text)),
                               " ".join(tokens(entry.get("terms", "")))))
        fingerprint = hashlib.sha256(json.dumps(chunks, ensure_ascii=False).encode()).hexdigest()
        with self.connect() as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS rag_chunks (chunk_id TEXT PRIMARY KEY, dependency TEXT, "
                       "source TEXT, target TEXT, digest TEXT, body TEXT, payload TEXT)")
            db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS rag_fts USING fts5(chunk_id UNINDEXED, words, symbols)")
            db.execute("CREATE TABLE IF NOT EXISTS rag_vectors (chunk_id TEXT, digest TEXT, model TEXT, "
                       "dimension INTEGER, vector TEXT, PRIMARY KEY(chunk_id, model))")
            db.execute("CREATE TABLE IF NOT EXISTS rag_settings (key TEXT PRIMARY KEY, value TEXT)")
            prior = db.execute("SELECT value FROM rag_settings WHERE key='corpus'").fetchone()
            if prior != (fingerprint,):
                db.execute("DELETE FROM rag_fts")
                db.execute("DELETE FROM rag_chunks")
                db.executemany("INSERT INTO rag_chunks VALUES (?,?,?,?,?,?,?)", [row[:7] for row in chunks])
                db.executemany("INSERT INTO rag_fts VALUES (?,?,?)", [(row[0], row[7], row[8]) for row in chunks])
                db.execute("DELETE FROM rag_vectors WHERE NOT EXISTS (SELECT 1 FROM rag_chunks c "
                           "WHERE c.chunk_id=rag_vectors.chunk_id AND c.digest=rag_vectors.digest)")
                db.execute("INSERT OR REPLACE INTO rag_settings VALUES ('corpus',?)", (fingerprint,))

    def configuration(self):
        with self.connect() as db:
            row = db.execute("SELECT value FROM rag_settings WHERE key='embedding'").fetchone()
        return json.loads(row[0]) if row else None

    def client(self, configuration):
        return self.encoder or EmbeddingClient(configuration["url"], configuration["model"])

    def index_vectors(self, url, model):
        configuration = {"url": url, "model": model}
        client = self.client(configuration)
        with self.connect() as db:
            chunks = db.execute("SELECT chunk_id,digest,body FROM rag_chunks ORDER BY chunk_id").fetchall()
            cached = {(row[0], row[1]) for row in db.execute(
                "SELECT chunk_id,digest FROM rag_vectors WHERE model=?", (model,))}
        pending = [row for row in chunks if row[:2] not in cached]
        records = []
        for offset in range(0, len(pending), 16):
            batch = pending[offset:offset + 16]
            vectors = client.encode([row[2] for row in batch], "document")
            if len(vectors) != len(batch):
                raise RetrievalError("Embedding batch length mismatch")
            for row, vector in zip(batch, vectors):
                vector = normalized(vector)
                records.append((*row[:2], model, len(vector), json.dumps(vector)))
        with self.connect() as db, db:
            db.executemany("INSERT OR REPLACE INTO rag_vectors VALUES (?,?,?,?,?)", records)
            dimensions = {row[0] for row in db.execute(
                "SELECT DISTINCT dimension FROM rag_vectors v JOIN rag_chunks c "
                "ON c.chunk_id=v.chunk_id AND c.digest=v.digest WHERE v.model=?", (model,))}
            if len(dimensions) != 1:
                raise RetrievalError("Embedding dimensions are inconsistent")
            db.execute("INSERT OR REPLACE INTO rag_settings VALUES ('embedding',?)",
                       (json.dumps(configuration),))
        return {"chunks": len(chunks), "embedded": len(records), "cached": len(chunks) - len(records),
                "model": model, "dimension": next(iter(dimensions))}

    def search(self, query, dependency, source_version, target_version, mode=None, limit=3):
        if mode is not None and mode not in MODES:
            raise ValueError("Retrieval mode must be bm25, vector or hybrid")
        configuration = self.configuration()
        requested = mode or ("hybrid" if configuration else "bm25")
        metadata = {"requested_mode": requested, "mode": requested, "degraded": False,
                    "model": configuration["model"] if configuration else None}
        if not isinstance(query, str) or not query.strip():
            return {"records": [], "metadata": metadata}
        query, limit = query[-14000:], max(1, min(int(limit), 20))
        filters = (dependency, source_version, target_version)
        with self.connect() as db:
            rows = db.execute("SELECT chunk_id,payload,digest FROM rag_chunks "
                              "WHERE dependency=? AND source=? AND target=? ORDER BY chunk_id", filters).fetchall()
            eligible = {row[0]: (json.loads(row[1]), row[2]) for row in rows}
            if not eligible:
                metadata.update(eligible_chunks=0, lexical_candidates=0, vector_candidates=0)
                return {"records": [], "metadata": metadata}
            terms = tokens(query)[-90:]
            lexical, sparse_scores = [], {}
            if terms and requested != "vector":
                match = " OR ".join('"' + term.replace('"', '""') + '"' for term in terms)
                matches = db.execute("SELECT f.chunk_id,bm25(rag_fts,0,1,5) FROM rag_fts f "
                                     "JOIN rag_chunks c ON c.chunk_id=f.chunk_id "
                                     "WHERE rag_fts MATCH ? AND c.dependency=? AND c.source=? AND c.target=? "
                                     "ORDER BY bm25(rag_fts,0,1,5),f.chunk_id LIMIT 20", (match, *filters)).fetchall()
                lexical = [row[0] for row in matches]
                sparse_scores = dict(matches)
            vector_rows = [] if not configuration else db.execute(
                "SELECT v.chunk_id,v.vector FROM rag_vectors v JOIN rag_chunks c "
                "ON c.chunk_id=v.chunk_id AND c.digest=v.digest "
                "WHERE c.dependency=? AND c.source=? AND c.target=? AND v.model=?",
                (*filters, configuration["model"])).fetchall()
        semantic, dense_scores = [], {}
        if requested != "bm25":
            try:
                if not configuration or len(vector_rows) != len(eligible):
                    raise RetrievalError("Vector index absent or stale; run rag_cli.py index")
                encoded = self.client(configuration).encode([query], "query")
                if len(encoded) != 1:
                    raise RetrievalError("Expected one query embedding")
                vector = normalized(encoded[0])
                for identifier, raw in vector_rows:
                    stored = normalized(json.loads(raw))
                    if len(vector) != len(stored):
                        raise RetrievalError("Query and document embedding dimensions differ")
                    dense_scores[identifier] = sum(a * b for a, b in zip(vector, stored))
                semantic = sorted(dense_scores, key=lambda key: (-dense_scores[key], key))[:20]
            except RetrievalError as exc:
                if requested == "vector":
                    raise
                metadata.update(mode="bm25", degraded=True, reason=str(exc))
        if metadata["mode"] == "hybrid":
            ranking, fusion = reciprocal_rank_fusion(lexical, semantic)
        elif requested == "vector":
            ranking, fusion = semantic, {}
        else:
            ranking, fusion = lexical, {}
        records, documents = [], set()
        for identifier in ranking:
            record = dict(eligible[identifier][0])
            if record["id"] in documents:
                continue
            documents.add(record["id"])
            record["retrieval"] = {
                "mode": metadata["mode"], "bm25_rank": lexical.index(identifier) + 1 if identifier in lexical else None,
                "vector_rank": semantic.index(identifier) + 1 if identifier in semantic else None,
                "bm25_score": sparse_scores.get(identifier), "cosine": dense_scores.get(identifier),
                "rrf_score": fusion.get(identifier),
            }
            records.append(record)
            if len(records) >= limit:
                break
        metadata.update(eligible_chunks=len(eligible), lexical_candidates=len(lexical), vector_candidates=len(semantic))
        return {"records": records, "metadata": metadata}
