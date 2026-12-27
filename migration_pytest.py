"""Small in-container adapter that reports test identity and phase outcomes."""

import json

from pytest import hookimpl

REPORT_MARKER = "MIGRATION_PYTEST_RESULT "

_tests = {}
_collection_errors = {}


def pytest_sessionstart(session):
    _tests.clear()
    _collection_errors.clear()


def pytest_collectreport(report):
    if report.failed:
        _collection_errors[report.nodeid] = str(report.longrepr)[-3000:]


def pytest_runtest_logreport(report):
    case = _tests.setdefault(report.nodeid, {"status": "unknown"})
    if report.failed:
        case.update(status="failed", phase=report.when, detail=report.longreprtext[-3000:])
    elif case["status"] != "failed":
        if report.skipped:
            case["status"] = "xfail" if hasattr(report, "wasxfail") else "skipped"
        elif report.when == "call":
            case["status"] = "xpass" if hasattr(report, "wasxfail") else "passed"


@hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):
    print("\n" + REPORT_MARKER + json.dumps({
        "tests": _tests,
        "collection_errors": _collection_errors,
        "collected": [item.nodeid for item in session.items],
    }, ensure_ascii=True))
