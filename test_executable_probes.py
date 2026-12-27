"""Probe protocol and reviewer gate tests with an explicitly fake Docker executor."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from executable_probe import ProbeRunner, compare_case, validate_request
from migration_team import audit, compact_probe, validate_findings
from probe_worker import json_value
from test_rag_team import SequenceModel


def returned(value):
    return {"kind": "return", "value": value}


def executed(outcome):
    return {"status": "executed", "phase": "call", "outcome": outcome}


class ProbeTrial:
    images = {"old": "fixture-old", "new": "fixture-new"}

    def __init__(self, root):
        self.source, self.repo, self.output = root / "original", root / "candidate", root / "output"
        for folder in (self.source, self.repo, self.output):
            folder.mkdir()
        (self.source / "catalog.py").write_text("def release_label(value):\n    return str(value)\n", encoding="utf-8")
        self.path = self.repo / "catalog.py"
        self.path.write_text("def release_label(value):\n    return str(Version(value))\n", encoding="utf-8")
        self.files, self.modified = {"catalog.py": self.path}, {"catalog.py"}

    def patch_text(self):
        return self.path.read_text(encoding="utf-8")

    def read(self, path, start=1):
        return "\n".join(f"{i}: {line}" for i, line in enumerate(self.files[path].read_text().splitlines(), 1))

    def search(self, query):
        return []


class FakeDocker:
    """Protocol fixture, not real execution or a model-quality assessment."""
    def __init__(self, trial, outcomes=None):
        self.trial, self.calls = trial, []
        self.outcomes = outcomes or {
            "reference_old": executed(returned("1.0.alpha1")),
            "candidate_old": executed(returned("1.0a1")),
            "candidate_new": executed(returned("1.0a1")),
        }
        self.timeout = False

    def __call__(self, image, repo, command, *, mounts, timeout):
        self.calls.append((image, repo, command, mounts, timeout))
        if self.timeout:
            return 124, "", "fixture timeout"
        world = "reference_old" if repo == self.trial.source else "candidate_old" if image == "fixture-old" else "candidate_new"
        request = json.loads(next(path for path, target in mounts if target == "/probe-input.json").read_text())
        rows = [{"id": case["id"], **self.outcomes[world]} for case in request["cases"]]
        return 0, json.dumps({"schema": 1, "cases": rows}), ""


def specification(claim=None, identifier="alpha"):
    case = {"id": identifier, "args": ["1.0.alpha1"], "kwargs": {}}
    if claim is not None:
        case["claim"] = claim
    return {"path": "catalog.py", "function": "release_label", "cases": [case]}


READ = {"action": "read", "path": "catalog.py", "start": 1}
APPROVE = {"action": "approve", "summary": "Sampled executable behavior preserved"}


class ExecutableProbeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.trial = ProbeTrial(self.root)
        self.docker = FakeDocker(self.trial)
        self.runner = ProbeRunner(self.trial, execute=self.docker)

    def finding(self, identifier, case="alpha"):
        return {"path": "catalog.py", "line": 2, "quote": "return str(Version(value))",
                "message": "This free text may be wrong and must not become the verified factual message.",
                "probe_id": identifier, "case_id": case}

    def test_rejects_code_commands_unsafe_names_and_large_inputs(self):
        bad = [
            {**specification(), "code": "print('not accepted')"},
            {**specification(), "path": "../catalog.py"},
            {**specification(), "function": "__subclasses__"},
            {**specification(), "function": "os.system"},
            {**specification(), "cases": [{"id": "x", "args": [float("nan")]}]},
            {**specification(), "cases": [{"id": "x", "args": ["x" * 1025]}]},
            {**specification(), "cases": [{"id": "x"}] * 2},
            {**specification(), "cases": [{"id": str(i)} for i in range(4)]},
        ]
        for item in bad:
            with self.subTest(item=item), self.assertRaises(ValueError):
                validate_request(self.trial, item)
        self.assertEqual(self.docker.calls, [])

    def test_false_exception_claim_is_refuted_despite_real_behavior_change(self):
        result = self.runner.probe(specification({"relation": "changed", "candidate_new": {"kind": "raises", "type": "InvalidVersion"}}))
        case = result["cases"][0]
        self.assertTrue(case["difference"])
        self.assertEqual(case["claim_status"], "refuted")
        self.assertFalse(case["claim_checks"]["candidate_new"])
        with self.assertRaisesRegex(ValueError, "refuted"):
            self.runner.confirmed_finding(self.finding(result["probe_id"]))

    def test_supported_return_claim_creates_program_generated_facts(self):
        result = self.runner.probe(specification({"relation": "changed", "candidate_new": returned("1.0a1")}))
        finding = self.runner.confirmed_finding(self.finding(result["probe_id"]))
        self.assertEqual(finding["executable_evidence"]["status"], "confirmed_difference")
        self.assertIn("1.0a1", finding["message"])
        self.assertNotIn("free text", finding["message"])
        self.assertEqual(len(self.docker.calls), 3)

    def test_unchanged_behavior_cannot_support_a_finding(self):
        self.docker.outcomes = {world: executed(returned("1.0.alpha1")) for world in self.docker.outcomes}
        result = self.runner.probe(specification({"relation": "changed"}))
        self.assertEqual(result["cases"][0]["claim_status"], "refuted")
        with self.assertRaises(ValueError):
            self.runner.confirmed_finding(self.finding(result["probe_id"]))
        with self.assertRaises(ValueError):
            self.runner.approval_evidence()
        second = self.runner.probe(specification({"relation": "preserved"}))
        self.assertIn(second["probe_id"], self.runner.approval_evidence())

    def test_import_failure_is_inconclusive_not_a_function_exception(self):
        self.docker.outcomes["candidate_new"] = {"status": "unavailable", "phase": "import", "error": "InvalidVersion"}
        result = self.runner.probe(specification({"candidate_new": {"kind": "raises", "type": "InvalidVersion"}}))
        case = result["cases"][0]
        self.assertFalse(case["comparable"])
        self.assertIsNone(case["difference"])
        self.assertEqual(case["claim_status"], "inconclusive")

    def test_timeout_cannot_be_used_as_approval_evidence(self):
        self.docker.timeout = True
        result = self.runner.probe(specification())
        self.assertEqual(result["cases"][0]["claim_status"], "inconclusive")
        with self.assertRaises(ValueError):
            self.runner.approval_evidence()

    def test_patch_change_invalidates_executable_evidence(self):
        result = self.runner.probe(specification())
        self.trial.path.write_text("def release_label(value):\n    return str(value)\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "stale"):
            self.runner.confirmed_finding(self.finding(result["probe_id"]))
        with self.assertRaisesRegex(ValueError, "stale"):
            self.runner.approval_evidence()

    def test_cache_and_probe_budget(self):
        first = self.runner.probe(specification())
        cached = self.runner.probe(specification())
        self.assertEqual(first["probe_id"], cached["probe_id"])
        self.assertTrue(cached["cached"])
        self.assertEqual(len(self.docker.calls), 3)
        self.runner.probe(specification(identifier="second"))
        with self.assertRaisesRegex(ValueError, "budget"):
            self.runner.probe(specification(identifier="third"))
        self.assertEqual(len(self.docker.calls), 6)

    def test_made_up_probe_reference_is_rejected(self):
        with self.assertRaises(ValueError):
            self.runner.confirmed_finding(self.finding("invented-probe"))

    def test_source_and_executable_evidence_are_both_required(self):
        result = self.runner.probe(specification())
        observed = {("catalog.py", 2): "    return str(Version(value))"}
        good = self.finding(result["probe_id"])
        verified = validate_findings([good], self.trial, observed, self.runner)
        self.assertEqual(verified[0]["probe_id"], result["probe_id"])
        with self.assertRaises(ValueError):
            validate_findings([{**good, "quote": "invented line"}], self.trial, observed, self.runner)
        with self.assertRaises(ValueError):
            validate_findings([{key: value for key, value in good.items() if key != "probe_id"}], self.trial, observed, self.runner)

    def test_auditor_corrects_a_refuted_claim_before_handoff(self):
        wrong = specification({"candidate_new": {"kind": "raises", "type": "InvalidVersion"}})
        corrected = specification({"relation": "changed", "candidate_new": returned("1.0a1")})
        wrong_id = self.runner.probe(wrong)["probe_id"]
        good_id = self.runner.probe(corrected)["probe_id"]
        self.runner.records.clear()
        self.runner.calls = 0
        model = SequenceModel([
            READ, {"action": "probe", **wrong},
            {"action": "request_changes", "findings": [self.finding(wrong_id)]},
            {"action": "probe", **corrected},
            {"action": "request_changes", "findings": [self.finding(good_id)]},
        ])
        result = audit(self.trial, model, "Preserve display labels", "visible", steps=5, probe_runner=self.runner)
        self.assertEqual(result["status"], "changes_requested")
        self.assertIn("refuted", result["steps"][2]["feedback"])
        self.assertEqual(result["findings"][0]["executable_evidence"]["claim_status"], "supported")

    def test_auditor_cannot_approve_without_executed_evidence(self):
        result = audit(self.trial, SequenceModel([READ, APPROVE]), "task", "visible", steps=2, probe_runner=self.runner)
        self.assertEqual(result["status"], "inconclusive")
        self.assertIn("probe", result["steps"][-1]["feedback"])

    def test_auditor_can_approve_a_preserved_probe(self):
        self.docker.outcomes = {world: executed(returned("1.0.alpha1")) for world in self.docker.outcomes}
        model = SequenceModel([READ, {"action": "probe", **specification({"relation": "preserved"})}, APPROVE])
        result = audit(self.trial, model, "task", "visible", steps=3, probe_runner=self.runner)
        self.assertEqual(result["status"], "approved")
        self.assertEqual(len(result["approval_probe_ids"]), 1)

    def test_approve_is_blocked_while_an_observed_difference_remains(self):
        model = SequenceModel([READ, {"action": "probe", **specification()}, APPROVE])
        result = audit(self.trial, model, "task", "visible", steps=3, probe_runner=self.runner)
        self.assertEqual(result["status"], "inconclusive")
        self.assertIn("difference", result["steps"][-1]["feedback"])

    def test_result_previews_do_not_masquerade_as_full_values(self):
        self.docker.outcomes = {world: executed(returned("x" * 500)) for world in self.docker.outcomes}
        result = self.runner.probe(specification())
        compact = compact_probe(result)
        outcome = compact["cases"][0]["observations"]["candidate_new"]["outcome"]
        self.assertTrue(outcome["preview_only"])
        self.assertNotIn("value", outcome)
        self.assertEqual(result["cases"][0]["observations"]["candidate_new"]["outcome"]["value"], "x" * 500)

    def test_worker_rejects_non_json_results_and_import_phase_is_not_comparable(self):
        for value in (object(), (1, 2), float("nan")):
            with self.assertRaises(ValueError):
                json_value(value)
        case = {"id": "x", "args": [], "kwargs": {}, "claim": None}
        observations = {world: {**executed(returned(1)), "phase": "import"} for world in self.docker.outcomes}
        self.assertFalse(compare_case(case, observations)["comparable"])


if __name__ == "__main__":
    unittest.main()
