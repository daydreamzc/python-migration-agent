"""Build, inspect and evaluate the migration RAG index."""

import argparse
import hashlib
import json
from pathlib import Path
import time

from migration_knowledge import DEFAULT_DB, Knowledge, VERSIONS
from migration_rag import RagIndex


def evaluate(index, cases):
    results = []
    for mode in ("bm25", "vector", "hybrid"):
        details = []
        for case in cases:
            started = time.perf_counter()
            found = index.search(case["query"], **case.get("versions", VERSIONS), mode=mode)
            identifiers = [row["id"] for row in found["records"]]
            gold = set(case["relevant"])
            hits = [i for i, identifier in enumerate(identifiers, 1) if identifier in gold]
            details.append({"query": case["query"], "relevant": sorted(gold), "retrieved": identifiers,
                            "hit_at_1": bool(hits and hits[0] == 1),
                            "recall_at_3": len(gold.intersection(identifiers)) / len(gold),
                            "reciprocal_rank_at_3": 1 / hits[0] if hits else 0,
                            "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
                            "metadata": found["metadata"]})
        size = len(details)
        results.append({"mode": mode, "queries": size,
                        "hit_at_1": sum(row["hit_at_1"] for row in details) / size,
                        "recall_at_3": sum(row["recall_at_3"] for row in details) / size,
                        "mrr_at_3": sum(row["reciprocal_rank_at_3"] for row in details) / size,
                        "degraded_queries": sum(row["metadata"]["degraded"] for row in details),
                        "details": details})
    with index.connect() as db:
        corpus_digest = db.execute("SELECT value FROM rag_settings WHERE key='corpus'").fetchone()[0]
        chunks = db.execute("SELECT COUNT(*) FROM rag_chunks").fetchone()[0]
    return {"scope": "Hand-authored retrieval smoke set; not an independent downstream task benchmark",
            "corpus_sha256": corpus_digest,
            "cases_sha256": hashlib.sha256(json.dumps(cases, ensure_ascii=False, sort_keys=True).encode()).hexdigest(),
            "chunks": chunks, "embedding": index.configuration(), "results": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("index")
    build.add_argument("--url", default="http://127.0.0.1:8015/v1/embeddings")
    build.add_argument("--model", default=None)
    search = commands.add_parser("search")
    search.add_argument("query")
    search.add_argument("--mode", choices=["bm25", "vector", "hybrid"], default="hybrid")
    search.add_argument("--dependency", default="pandas")
    search.add_argument("--source-version", default="2.3.3")
    search.add_argument("--target-version", default="3.0.0")
    check = commands.add_parser("evaluate")
    check.add_argument("--cases", type=Path, default=Path(__file__).with_name("rag_eval_cases.json"))
    check.add_argument("--output", type=Path, default=Path(__file__).with_name(".migration") / "rag-evaluation.json")
    args = parser.parse_args()
    store = Knowledge(args.db)
    store.initialize()
    index = RagIndex(store.path)
    if args.command == "index":
        runtime_path = Path(__file__).with_name("rag_runtime.json")
        runtime = json.loads(runtime_path.read_text(encoding="utf-8")) if runtime_path.is_file() else {}
        result = index.index_vectors(args.url, args.model or runtime.get("model_id", "intfloat/multilingual-e5-small"))
    elif args.command == "search":
        result = index.search(args.query, args.dependency, args.source_version, args.target_version, args.mode)
    else:
        result = evaluate(index, json.loads(args.cases.read_text(encoding="utf-8")))
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        result = {"output": str(args.output), "results": [
            {key: value for key, value in row.items() if key != "details"} for row in result["results"]]}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
