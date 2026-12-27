"""Deterministic component and LangGraph handoff tests, separate from live-model evaluation."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent import migrate
from migration_rag import RagIndex, RetrievalError, normalized, reciprocal_rank_fusion, split_text
from migration_team import audit


class FixtureEncoder:
    """Explicit test double. It does not measure neural embedding quality."""
    def __init__(self):
        self.calls = []

    def encode(self, texts, kind):
        self.calls.append((kind, list(texts)))
        result = []
        for text in texts:
            lowered = text.casefold()
            result.append([1.0, 0.1, 0.1] if any(w in lowered for w in ("infinity", "inf_as_na", "unbounded"))
                          else [0.1, 1.0, 0.1] if "string" in lowered else [0.1, 0.1, 1.0])
        return result


def document(identifier, text, *, target="3.0.0"):
    return {"id": identifier, "title": identifier, "text": text, "terms": "",
            "url": "https://example.test/" + identifier, "target": target}


class RetrievalTests(unittest.TestCase):
    def setUp(self):
        self.folder = self.enterContext(TemporaryDirectory())
        self.encoder = FixtureEncoder()
        self.index = RagIndex(Path(self.folder) / "rag.sqlite3", self.encoder)
        self.documents = [document("inf", "Handle infinity explicitly with inf_as_na removed."),
                          document("strings", "The string extension dtype changed."),
                          document("old-inf", "infinity old version", target="2.3.3")]
        self.index.initialize(self.documents)

    def test_neural_adapter_is_required_for_vector_mode(self):
        with self.assertRaisesRegex(RetrievalError, "absent"):
            self.index.search("unbounded values", "pandas", "2.3.3", "3.0.0", "vector")
        found = self.index.search("inf_as_na", "pandas", "2.3.3", "3.0.0", "hybrid")
        self.assertTrue(found["metadata"]["degraded"])
        self.assertEqual(found["metadata"]["mode"], "bm25")

    def test_semantic_retrieval_without_literal_overlap_and_version_scope(self):
        lexical = self.index.search("unbounded", "pandas", "2.3.3", "3.0.0", "bm25")
        self.assertEqual(lexical["records"], [])
        self.index.index_vectors("http://127.0.0.1:8015/v1/embeddings", "fixture-model")
        found = self.index.search("unbounded", "pandas", "2.3.3", "3.0.0", "vector")
        self.assertEqual(found["records"][0]["id"], "inf")
        self.assertNotIn("old-inf", [row["id"] for row in found["records"]])
        self.assertIsNone(found["records"][0]["retrieval"]["bm25_rank"])
        self.assertEqual(found["records"][0]["source_start"], 0)
        self.assertEqual(found["records"][0]["url"], "https://example.test/inf")

    def test_hybrid_fusion_has_independent_rank_provenance(self):
        self.index.index_vectors("http://127.0.0.1:8015/v1/embeddings", "fixture-model")
        found = self.index.search("inf_as_na", "pandas", "2.3.3", "3.0.0", "hybrid")
        ranks = found["records"][0]["retrieval"]
        self.assertEqual((ranks["bm25_rank"], ranks["vector_rank"]), (1, 1))
        self.assertAlmostEqual(ranks["rrf_score"], 2 / 61)
        self.assertFalse(found["metadata"]["degraded"])

    def test_embedding_cache_and_changed_content_invalidation(self):
        first = self.index.index_vectors("http://127.0.0.1:8015/v1/embeddings", "fixture-model")
        second = self.index.index_vectors("http://127.0.0.1:8015/v1/embeddings", "fixture-model")
        self.assertEqual((first["embedded"], second["embedded"]), (3, 0))
        self.documents[0]["text"] += " A new verification requirement."
        self.index.initialize(self.documents)
        with self.assertRaisesRegex(RetrievalError, "stale"):
            self.index.search("infinity", "pandas", "2.3.3", "3.0.0", "vector")
        refreshed = self.index.index_vectors("http://127.0.0.1:8015/v1/embeddings", "fixture-model")
        self.assertEqual(refreshed["embedded"], 1)

    def test_dimension_change_and_service_failure_are_not_silent(self):
        self.index.index_vectors("http://127.0.0.1:8015/v1/embeddings", "fixture-model")
        self.encoder.encode = lambda texts, kind: [[1, 0] for _ in texts]
        with self.assertRaisesRegex(RetrievalError, "dimensions"):
            self.index.search("infinity", "pandas", "2.3.3", "3.0.0", "vector")
        fallback = self.index.search("inf_as_na", "pandas", "2.3.3", "3.0.0", "hybrid")
        self.assertEqual(fallback["metadata"]["mode"], "bm25")
        self.assertTrue(fallback["metadata"]["degraded"])

    def test_unknown_scope_does_not_send_query_to_embedding_service(self):
        found = self.index.search("infinity", "other", "1", "2", "vector")
        self.assertEqual(found["records"], [])
        self.assertEqual(self.encoder.calls, [])

    def test_chunk_overlap_and_document_deduplication(self):
        self.assertEqual(list(split_text("abcdefghij", 5, 2)),
                         [(0, 5, "abcde"), (3, 8, "defgh"), (6, 10, "ghij")])
        self.index.initialize([document("long", "infinity " * 200)])
        found = self.index.search("infinity", "pandas", "2.3.3", "3.0.0", "bm25")
        self.assertEqual(len(found["records"]), 1)

    def test_rrf_ties_and_invalid_embeddings(self):
        ranking, scores = reciprocal_rank_fusion(["b", "a"], ["a", "b"])
        self.assertEqual(ranking, ["a", "b"])
        self.assertEqual(scores["a"], scores["b"])
        for vector in ([0, 0], [float("nan"), 1], [True, 1], []):
            with self.assertRaises(RetrievalError):
                normalized(vector)


class SequenceModel:
    name = "scripted-fixture-model"

    def __init__(self, actions):
        self.actions, self.calls = iter(actions), []

    def decide(self, messages):
        self.calls.append(messages)
        return json.dumps(next(self.actions)), self.name, {"total_tokens": 10}


class SourceTrial:
    versions = {"dependency": "fixture", "source_version": "1", "target_version": "2"}

    def __init__(self, folder, reject=False):
        self.output = Path(folder)
        self.source = self.output / "original"
        self.source.mkdir()
        self.original = "def convert(value):\n    return -1\n"
        self.path = self.output / "module.py"
        self.path.write_text(self.original, encoding="utf-8")
        self.files, self.modified = {"module.py": self.path}, set()
        self.reject, self.checks = reject, []

    def visible_source(self):
        return "assert convert(2) == 2"

    def read(self, path, start=1):
        return "\n".join(f"{i}: {line}" for i, line in enumerate(self.files[path].read_text().splitlines(), 1))

    def search(self, text):
        return ["module.py:2 " + line for line in self.path.read_text().splitlines() if text in line]

    def edit(self, path, old, new):
        body = self.files[path].read_text()
        if body.count(old) != 1 or old == new:
            raise ValueError("Invalid exact edit")
        self.files[path].write_text(body.replace(old, new), encoding="utf-8")
        self.modified.add(path)

    def check(self, stage):
        self.checks.append(stage)
        ok = "return -1" not in self.path.read_text()
        return {v: {"ok": ok, "exit": 0 if ok else 1, "log": ""} for v in ("old", "new")}

    def patch_text(self):
        return self.path.read_text() if self.modified else ""

    def accept(self, blockers):
        return {"passed": not blockers and not self.reject and "abs(value)" in self.path.read_text(),
                "blockers": list(blockers), "coverage": "fixture independent behavior check"}

    def save_patch(self):
        (self.output / "changes.patch").write_text(self.patch_text(), encoding="utf-8")

    def save(self, name, value):
        (self.output / name).write_text(json.dumps(value), encoding="utf-8")


BASELINE = {"old": {"ok": True, "exit": 0, "log": ""},
            "new": {"ok": False, "exit": 1, "log": "fixture mismatch"}}
READ = {"action": "read", "path": "module.py", "start": 1}
APPROVE = {"action": "approve", "summary": "Reviewed current conversion behavior; acceptance still required"}
FIX = {"action": "edit", "path": "module.py", "old": "return -1", "new": "return abs(value)"}


class TeamTests(unittest.TestCase):
    def setUp(self):
        self.folder = self.enterContext(TemporaryDirectory())
        self.trial = SourceTrial(self.folder)

    def test_review_cannot_write_source(self):
        result = audit(self.trial, SequenceModel([FIX]), "task", "visible", steps=1)
        self.assertEqual(result["status"], "inconclusive")
        self.assertEqual(self.trial.path.read_text(), self.trial.original)

    def test_approval_requires_current_file_inspection(self):
        self.trial.edit("module.py", "return -1", "return abs(value)")
        result = audit(self.trial, SequenceModel([APPROVE]), "task", "visible", steps=1)
        self.assertEqual(result["status"], "inconclusive")

    def test_fabricated_line_reference_is_rejected(self):
        finding = {"action": "request_changes", "findings": [
            {"path": "module.py", "line": 2, "quote": "does not exist", "message": "example issue"}]}
        result = audit(self.trial, SequenceModel([READ, finding]), "task", "visible", steps=2)
        self.assertEqual(result["status"], "inconclusive")
        self.assertEqual(result["findings"], [])

    def test_graph_handoff_review_revision_and_independent_acceptance(self):
        finding = {"action": "request_changes", "findings": [
            {"path": "module.py", "line": 2, "quote": "return value",
             "message": "Negative input must retain the documented absolute-value behavior; check convert(-2)."}]}
        model = SequenceModel([
            {**FIX, "new": "return value"}, READ, finding,
            {**FIX, "old": "return value"}, READ, APPROVE,
        ])
        self.assertTrue(migrate("fixture", model, 4, task="Preserve absolute-value behavior", trial=self.trial,
                                discovery=BASELINE, review_policy="off", team=True))
        report = json.loads((self.trial.output / "report.json").read_text())
        self.assertEqual([r["status"] for r in report["team"]["reviews"]], ["changes_requested", "approved"])
        self.assertEqual(report["team"]["review_model_calls"], 4)
        self.assertTrue(report["acceptance"]["passed"])
        self.assertIn("role", report["steps"][0])

    def test_review_approval_never_overrides_independent_failure(self):
        self.trial.reject = True
        model = SequenceModel([FIX, READ, APPROVE])
        self.assertFalse(migrate("fixture", model, 2, task="task", trial=self.trial,
                                 discovery=BASELINE, review_policy="off", team=True))
        report = json.loads((self.trial.output / "report.json").read_text())
        self.assertEqual(report["team"]["status"], "approved")
        self.assertFalse(report["passed"])

    def test_review_budget_exhaustion_blocks_delivery(self):
        model = SequenceModel([FIX, READ])
        self.assertFalse(migrate("fixture", model, 2, task="task", trial=self.trial,
                                 discovery=BASELINE, review_policy="off", team=True, review_steps=1))
        report = json.loads((self.trial.output / "report.json").read_text())
        self.assertIn("审查", " ".join(report["acceptance"]["blockers"]))

    def test_single_agent_baseline_does_not_call_reviewer(self):
        model = SequenceModel([FIX])
        self.assertTrue(migrate("fixture", model, 2, task="task", trial=self.trial,
                                discovery=BASELINE, review_policy="off"))
        self.assertEqual(len(model.calls), 1)
        report = json.loads((self.trial.output / "report.json").read_text())
        self.assertNotIn("team", report)

    def test_counterexample_patch_change_requires_fresh_review(self):
        def counterexample(trial, *unused):
            trial.path.write_text(trial.path.read_text() + "# verified boundary\n", encoding="utf-8")
            return {"status": "repaired"}
        model = SequenceModel([FIX, READ, APPROVE, READ, APPROVE])
        with patch("agent.review", side_effect=counterexample):
            self.assertTrue(migrate("fixture", model, 2, task="task", trial=self.trial,
                                    discovery=BASELINE, team=True))
        report = json.loads((self.trial.output / "report.json").read_text())
        self.assertEqual(len(report["team"]["reviews"]), 2)
        self.assertEqual(report["team"]["reviews"][-1]["phase"], "after_counterexample_change")

    def test_changed_patch_cannot_exceed_review_round_budget(self):
        def counterexample(trial, *unused):
            trial.path.write_text(trial.path.read_text() + "# changed\n", encoding="utf-8")
            return {"status": "repaired"}
        model = SequenceModel([FIX, READ, APPROVE])
        with patch("agent.review", side_effect=counterexample):
            self.assertFalse(migrate("fixture", model, 2, task="task", trial=self.trial,
                                     discovery=BASELINE, team=True, team_rounds=1))
        report = json.loads((self.trial.output / "report.json").read_text())
        self.assertEqual(report["team"]["status"], "patch_changed_after_review")
        self.assertEqual(len(model.calls), 3)

    def test_repair_agent_can_request_additional_mcp_knowledge(self):
        from migration_knowledge import VERSIONS
        self.trial.versions = VERSIONS
        model = SequenceModel([{"action": "retrieve", "query": "mode.use_inf_as_na OptionError"}, FIX])
        self.assertTrue(migrate("fixture", model, 3, task="Preserve conversion behavior", trial=self.trial,
                                discovery=BASELINE, review_policy="off",
                                knowledge_db=self.trial.output / "knowledge.sqlite3", retrieval_mode="bm25"))
        report = json.loads((self.trial.output / "report.json").read_text())
        self.assertEqual(report["steps"][0]["feedback"]["migration_documents"][0]["id"], "pd3-inf-option")
        self.assertTrue(any(row.get("document_ids") == ["pd3-inf-option"]
                            for row in report["knowledge"]["retrievals"]))


if __name__ == "__main__":
    unittest.main()
