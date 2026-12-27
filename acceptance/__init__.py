"""Run a task's behavior checks and write the scope of the acceptance decision."""

import json
from hashlib import sha256

from runner import IMAGES, ROOT

from .scenarios import CHECKS

SCOPE = {
    "mplfinance": "mplfinance.plot 中线段注释的日期范围和数值坐标",
    "quantstats": "gain_to_pain_ratio 中列出的周期和锚定形式",
    "ta": "PSARIndicator.psar 的列出走势、索引、值和输入保留",
    "xarray": "xarray.concat 的列出命名索引、坐标与缺失语义",
    "seaborn": "seaborn.lineplot 的单轴折线、文本标签和非有限值",
}
GAPS = {
    "mplfinance": "时区、其他注释类型、非日线图",
    "quantstats": "目录外的别名、复合 offset、含时区的索引和其他指标",
    "ta": "其他走势参数、缺失行情和额外 PSAR 输出",
    "xarray": "显式自定义 StringDtype、MultiIndex、Dataset 等其他入口",
    "seaborn": "分组和误差带、其他绘图入口、复杂坐标轴",
}
PANDAS = {"old": "2.3.3", "new": "3.0.0"}
MARKER = "BEHAVIOR_RESULTS="
SCRIPT = """
import json
import warnings
import pandas as pd

warnings.filterwarnings("ignore", category=FutureWarning)
results = {}
for check in CHECKS[case]:
    try:
        check.run(*check.args)
    except Exception as error:
        results[check.id] = {"ok": False, "detail": f"{type(error).__name__}: {error}"[:120]}
    else:
        results[check.id] = {"ok": True}
print("BEHAVIOR_RESULTS=" + json.dumps({"pandas": pd.__version__, "results": results}))
"""


def behavior_results(runs, keys):
    evidence = {}
    for version, expected_version in PANDAS.items():
        result = runs.get(version, {})
        error = f"执行未完成（退出码 {result.get('exit', '未知')}）"
        rows = {}
        if result.get("ok"):
            markers = [
                line.removeprefix(MARKER)
                for line in result["log"].splitlines()
                if line.startswith(MARKER)
            ]
            error = "缺少有效的行为检查记录"
            if len(markers) == 1:
                try:
                    payload = json.loads(markers[0])
                    actual_version = payload["pandas"]
                    if actual_version == expected_version:
                        rows = payload["results"]
                        if not isinstance(rows, dict):
                            rows = {}
                    else:
                        error = f"预期 pandas {expected_version}，运行结果为 {actual_version}"
                except (KeyError, TypeError, ValueError):
                    pass
        evidence[version] = {}
        for key in keys:
            row = rows.get(key)
            if isinstance(row, dict) and type(row.get("ok")) is bool:
                evidence[version][key] = {
                    "status": "passed" if row["ok"] else "failed",
                    "detail": str(row.get("detail", "")),
                }
            else:
                evidence[version][key] = {"status": "missing_evidence", "detail": error}
    return evidence


def assess_legacy(trial, legacy_checks, blockers=()):
    """Judge the candidate after repair; only the acceptance runner reads these checks."""
    case = trial.case
    scenarios = CHECKS[case]
    source = (ROOT / "acceptance" / "scenarios.py").read_text(encoding="utf-8")
    script = trial.output / "behavior_checks.py"
    script.write_text(source + f"\ncase = {case!r}\n" + SCRIPT, encoding="utf-8")
    try:
        runs = trial.check_file(script)
    except (OSError, RuntimeError) as exc:
        runs = {"error": f"{type(exc).__name__}: {exc}"}
    evidence = behavior_results(runs, [check.id for check in scenarios])
    checks = []
    for check in scenarios:
        versions = {version: rows[check.id] for version, rows in evidence.items()}
        statuses = {row["status"] for row in versions.values()}
        status = "expected_change" if check.expected_change else "verified"
        if "failed" in statuses:
            status = "failed"
        elif "missing_evidence" in statuses:
            status = "missing_evidence"
        checks.append(
            {
                "id": check.id,
                "behavior": check.label,
                "status": status,
                "expected_change": check.expected_change,
                "versions": versions,
            }
        )
    blockers = list(blockers)
    for stage in ("visible", "holdout"):
        for version in PANDAS:
            if not legacy_checks.get(stage, {}).get(version, {}).get("ok"):
                blockers.append(f"{stage}/{version} 未通过或缺少结果")
    report = {
        "case": case,
        "passed": not blockers
        and all(check["status"] in {"verified", "expected_change"} for check in checks),
        "scope": SCOPE[case],
        "outside_scope": GAPS[case],
        "images": {version: IMAGES[version] for version in PANDAS},
        "pandas": PANDAS,
        "check_sha256": sha256(script.read_bytes()).hexdigest(),
        "blockers": blockers,
        "behaviors": checks,
        "execution": runs,
    }
    trial.save("acceptance.json", report)
    write_summary(trial, report)
    return report


def assess(trial,legacy_checks,blockers=(),*,contract_id=None):
    if contract_id is None:return assess_legacy(trial,legacy_checks,blockers)
    from .contracts import assess_contract
    return assess_contract(trial,contract_id,legacy_checks,blockers)


def write_summary(trial, report):
    names = {
        "verified": "已验证",
        "expected_change": "预期变化已验证",
        "passed": "通过",
        "failed": "失败",
        "missing_evidence": "缺少证据",
    }
    heading = "通过" if report["passed"] else "未通过"
    lines = [
        f"# {report['case']} 补丁验收",
        "",
        f"判定为**{heading}**。",
        "",
        f"本次验证覆盖{report['scope']}。",
        "",
        f"本次未覆盖{report['outside_scope']}。",
        "",
        "| 行为 | pandas 2.3.3 | pandas 3.0.0 | 判定 |",
        "|---|---|---|---|",
    ]
    details = []
    for check in report["behaviors"]:
        old = names[check["versions"]["old"]["status"]]
        new = names[check["versions"]["new"]["status"]]
        lines.append(
            f"| {check['behavior']} | {old} | {new} | {names[check['status']]} |"
        )
        if check["status"] == "expected_change":
            details.append(
                f"- {check['behavior']}的预期差异为{check['expected_change']}。"
            )
        for version, row in check["versions"].items():
            if row["detail"]:
                message = " ".join(row["detail"].split()).replace("`", "'")
                details.append(
                    f"- {check['behavior']}（{version}）记录为 `{message}`。"
                )
    details.extend(f"- {blocker}" for blocker in report["blockers"])
    if details:
        lines.extend(["", *details])
    lines.extend(["", "[运行结果与原始日志](acceptance.json)", ""])
    (trial.output / "acceptance.md").write_text("\n".join(lines), encoding="utf-8")
