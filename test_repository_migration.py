from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from repository_migration import decode_suite, discover, project_requirements


def suite(cases, *, exit_code=0, errors=None):
    return {"reported": True, "exit": exit_code,
            "tests": {key: {"status": status} for key, status in cases.items()},
            "collection_errors": errors or {}}


class DiscoveryTests(unittest.TestCase):
    def test_reports_only_new_comparable_failures(self):
        old = suite({"test_x.py::test_same": "failed", "test_x.py::test_new": "passed"}, exit_code=1)
        new = suite({"test_x.py::test_same": "failed", "test_x.py::test_new": "failed"}, exit_code=1)
        findings = discover(old, new)
        self.assertEqual(findings["failed_tests"], ["test_x.py::test_new"])
        self.assertEqual(findings["coverage_gaps"], [])

    def test_collector_failure_and_skips_are_distinct(self):
        old = suite({"test_x.py::test_value": "passed", "test_y.py::test_value": "passed"})
        new = suite({"test_y.py::test_value": "skipped"}, exit_code=1, errors={"test_x.py": "import error"})
        findings = discover(old, new)
        self.assertEqual(findings["collection_errors"], ["test_x.py"])
        self.assertEqual(findings["coverage_gaps"], ["test_y.py::test_value"])

    def test_unpaired_new_failure_is_reported(self):
        old = suite({"test_x.py::test_old": "passed", "test_x.py::test_new": "skipped"})
        new = suite({"test_x.py::test_old": "passed", "test_x.py::test_new": "failed"}, exit_code=1)
        self.assertEqual(discover(old, new)["unpaired_failures"], ["test_x.py::test_new"])

    def test_missing_runner_report_cannot_be_a_clean_result(self):
        old = suite({"test_x.py::test_old": "passed"})
        with self.assertRaisesRegex(ValueError, "usable comparison"):
            discover(old, decode_suite(0, "no structured output", ""))

    def test_equal_passing_outcomes_need_no_repair(self):
        original = suite({"test_x.py::test_old": "passed"})
        self.assertTrue(all(not group for group in discover(original, original).values()))

    def test_test_dependency_group_includes_shared_group(self):
        with TemporaryDirectory() as directory:
            source = Path(directory)
            (source / "pyproject.toml").write_text(
                '[dependency-groups]\ntests = [{include-group = "test-core"}, "freezegun"]\n'
                'test-core = ["pytest"]\ndocs = ["sphinx"]\n', encoding="utf-8",
            )
            names = {item.name for item in project_requirements(source, [], [])}
            self.assertEqual(names, {"pytest", "freezegun"})
