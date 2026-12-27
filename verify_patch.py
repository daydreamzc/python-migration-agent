"""Apply an exported patch to a fresh source copy and verify it without a model call."""

import argparse
import hashlib
import json
import subprocess
from pathlib import Path

from acceptance import assess
from acceptance.scenarios import CHECKS
from runner import IMAGES, ROOT, Trial


def verify(case, patch):
    patch = patch.resolve(strict=True)
    trial = Trial(case)
    subprocess.run(
        ["git", "apply", "--", str(patch)],
        cwd=trial.repo,
        check=True,
    )
    folder = "review" if case in ("quantstats", "ta") else "checks"
    checks = {
        stage: trial.check_file(ROOT / folder / f"{case}_{stage}.py")
        for stage in ("visible", "holdout")
    }
    report = {
        "case": case,
        "patch_sha256": hashlib.sha256(patch.read_bytes()).hexdigest(),
        "checks": checks,
        "acceptance": assess(trial, checks),
    }
    report["passed"] = report["acceptance"]["passed"]
    trial.save("replay.json", report)
    return trial, report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=tuple(CHECKS))
    parser.add_argument("patch", type=Path)
    args = parser.parse_args()
    if args.case == "quantstats":
        # QuantStats needs the additional dependencies in the benchmark images.
        signature = json.loads((ROOT / "benchmark/frozen.json").read_text())[
            "signature"
        ]
        IMAGES.update(signature["image_ids"])
    trial, report = verify(args.case, args.patch)
    print(trial.output, "PASS" if report["passed"] else "FAIL")
    raise SystemExit(0 if report["passed"] else 1)
