"""Versioned document index and verified case memory for dependency migrations."""

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from migration_rag import RagIndex

SOURCE = "2.3.3"
TARGET = "3.0.0"
VERSIONS = {"dependency": "pandas", "source_version": SOURCE, "target_version": TARGET}
CORPUS = Path(__file__).with_name("migration_docs.json")
DEFAULT_DB = Path(__file__).with_name(".migration") / "knowledge.sqlite3"
COMMON = {"python", "pandas", "version", "error", "file", "repo", "line", "test", "the", "and",
          "data", "for", "from", "with", "expected", "actual", "preserve", "new", "old", "not"}


def keywords(text):
    words = re.findall(r"[a-zA-Z][a-zA-Z0-9_.]{1,79}", text.casefold())
    return [word for word in dict.fromkeys(words) if word not in COMMON]


class Knowledge:
    def __init__(self, path):
        self.path = Path(path).resolve()

    def read(self):
        return closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True))

    def initialize(self):
        content = CORPUS.read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS metadata (id INTEGER PRIMARY KEY, digest TEXT NOT NULL)")
            db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS documents USING fts5("
                       "payload UNINDEXED, target UNINDEXED, words, symbols)")
            db.execute("CREATE TABLE IF NOT EXISTS memories (memory_id TEXT UNIQUE, package TEXT, "
                       "dependency TEXT, source TEXT, target TEXT, signature TEXT, payload TEXT)")
            if db.execute("SELECT digest FROM metadata WHERE id=1").fetchone() != (digest,):
                db.execute("DELETE FROM documents")
                for entry in json.loads(content):
                    record = {key: entry[key] for key in ("id", "title", "url", "text")}
                    db.execute("INSERT INTO documents VALUES (?,?,?,?)",
                               (json.dumps(record, ensure_ascii=False), entry["target"],
                                " ".join(keywords(entry["title"] + " " + entry["text"])),
                                " ".join(keywords(entry["terms"]))))
                db.execute("INSERT OR REPLACE INTO metadata VALUES (1,?)", (digest,))
        RagIndex(self.path).initialize(json.loads(content))

    def search(self, query, dependency, source_version, target_version, mode=None):
        return self.search_with_metadata(query, dependency, source_version, target_version, mode)["records"]

    def search_with_metadata(self, query, dependency, source_version, target_version, mode=None):
        return RagIndex(self.path).search(query, dependency, source_version, target_version, mode)

    def recall(self, query, package, dependency, source_version, target_version):
        words = set(keywords(query))
        if not words:
            return []
        with self.read() as db:
            rows = db.execute("SELECT package,signature,payload FROM memories "
                              "WHERE dependency=? AND source=? AND target=? ORDER BY rowid DESC LIMIT 200",
                              (dependency, source_version, target_version)).fetchall()
        matches = []
        for index, (prior_package, signature, data) in enumerate(rows):
            overlap = len(words.intersection(signature.split()))
            if overlap:
                matches.append((prior_package == package, overlap, -index, data))
        return [json.loads(item[-1]) for item in sorted(matches, reverse=True)[:2]]

    def remember(self, report, query):
        if report.get("passed") is not True or report.get("acceptance", {}).get("passed") is not True:
            return None
        package = report["case"]
        versions = report["knowledge"].get("versions", VERSIONS)
        dependency = versions["dependency"]
        source, target = versions["source_version"], versions["target_version"]
        signature = " ".join(keywords(query)[-90:])
        paths = report["modified"]
        document_ids = sorted({item["id"] for item in report["knowledge"]["documents"]})
        payload = {"package": package, "version_pair": [source, target],
                   "task": report["task"][:400], "files": paths, "document_ids": document_ids,
                   "verification": "passed the task's dual-version and behavior acceptance"}
        raw = json.dumps(payload, ensure_ascii=False)
        identity = raw + signature if dependency == "pandas" else dependency + ":" + raw + signature
        identifier = hashlib.sha256(identity.encode()).hexdigest()[:20]
        payload["memory_id"] = identifier
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT OR IGNORE INTO memories VALUES (?,?,?,?,?,?,?)",
                       (identifier, package, dependency, source, target, signature,
                        json.dumps(payload, ensure_ascii=False)))
        return identifier
