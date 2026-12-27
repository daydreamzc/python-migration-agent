"""One independent behavior probe against original/old and candidate/new."""

import ast
import difflib
import json
import math
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from runner import IMAGES

PROMPT = """You review a pandas migration after visible checks pass. Use ONLY the task, visible test and candidate diff.
Choose ONE uncovered behavior within the task. Return one JSON object with reason and script, or skip=true with reason when every meaningful behavior is covered.
script is a short Python program: use a public API, construct deterministic inputs, and set result to a concise JSON-compatible value (convert NumPy to float/list).
Compare behavior required to stay equivalent. If the visible tests expect a different representation across versions, compare the shared semantic result instead.
The harness sets the import paths. Use direct public attributes instead of reflection, and represent non-finite numbers by a descriptive string or None.
Let expected public exceptions propagate; the harness records exception type and message, including on the old version.
When the task explicitly requires rejecting an input, capture the outcome as result in both versions so that success can be compared to the expected error.
No assertions, prints, filesystem, subprocesses, random inputs or version detection. Probe the same behavior in both environments."""
CHECKLIST = """Follow this fixed checklist in order; select its first applicable uncovered item: opposite range endpoint, missing input, different input dtype, singleton input. If none applies, skip. Implement only that probe."""
SELF_SELECT = """Select the probe yourself from the requirement and diff. Give the specific unverified behavior."""
WRAPPER = """
import json
import sys
import traceback
import warnings
warnings.filterwarnings("ignore")
sys.path[:0] = ["/repo/src", "/repo"]
try:
    exec(compile(PROBE, "<probe>", "exec"))
    observation = {"value": result}
except Exception as error:
    observation = {"exception": type(error).__name__, "message": str(error)}
    if not any(f.filename.startswith("/repo/") for f in traceback.extract_tb(error.__traceback__)):
        observation["invalid_probe"] = True
print("OBSERVATION=" + json.dumps(observation, allow_nan=False, sort_keys=True))
"""


def validate(script, package):
    if not isinstance(script, str) or len(script) > 5000:
        raise ValueError("Invalid probe size")
    tree = ast.parse(script)
    allows = {package, "pandas", "numpy", "matplotlib", "math", "datetime", "json"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            imports = [node.module or ""]
        else:
            imports = []
        if any(name.split(".")[0] not in allows for name in imports):
            raise ValueError("Unsupported probe import")
        if isinstance(node, ast.Name) and node.id in {
            "open",
            "eval",
            "exec",
            "compile",
            "globals",
            "locals",
            "getattr",
            "setattr",
            "__import__",
            "print",
            "sys",
        }:
            raise ValueError("Unsupported probe operation")
        if isinstance(node, ast.Attribute) and node.attr.startswith("__"):
            # Return the type name of an observed exception without exposing
            # arbitrary dunder attributes.
            call = node.value
            type_name = (
                node.attr == "__name__"
                and isinstance(call, ast.Call)
                and isinstance(call.func, ast.Name)
                and call.func.id == "type"
                and len(call.args) == 1
                and isinstance(call.args[0], ast.Name)
                and not call.keywords
            )
            if not type_name:
                raise ValueError("Probe must use public behavior")
    if not any(
        isinstance(n, ast.Name) and n.id == "result" and isinstance(n.ctx, ast.Store)
        for n in ast.walk(tree)
    ):
        raise ValueError("Probe must assign result")


def compare(trial, script):
    if not isinstance(script, str) or len(script) > 5000:
        raise ValueError("Invalid probe size")
    # The harness owns source paths and serialization. Strip the exact legacy
    # preamble and output statement if the generated probe includes them.
    preamble = ast.parse(script)
    clean = []
    for node in preamble.body:
        expression = ast.unparse(node)
        if expression in (
            "import sys",
            "sys.path.insert(0, '/repo/src')",
            "sys.path.insert(0, '/repo')",
            "print(json.dumps(result))",
        ):
            continue
        clean.append(node)
    preamble.body = clean
    script = ast.unparse(preamble)
    validate(script, trial.case)
    file = trial.output / "behavior_probe.py"
    file.write_text("PROBE = " + repr(script) + "\n" + WRAPPER, encoding="utf-8")

    def execute(version):
        repo = trial.source if version == "old" else trial.repo
        name = "migration-probe-" + uuid4().hex
        cmd = [
            "docker",
            "run",
            "--rm",
            "--name",
            name,
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            "64",
            "--memory",
            "768m",
            "--cpus",
            "1",
            "--user",
            "65534:65534",
            "--tmpfs",
            "/tmp:rw,size=64m",
            "-e",
            "HOME=/tmp",
            "-e",
            "MPLBACKEND=Agg",
            "-e",
            "MPLCONFIGDIR=/tmp/mpl",
            "-e",
            "OPENBLAS_NUM_THREADS=1",
            "-v",
            f"{repo}:/repo:ro",
            "-v",
            f"{file}:/probe.py:ro",
            IMAGES[version],
            "python",
            "-IB",
            "/probe.py",
        ]
        try:
            p = subprocess.run(
                cmd,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=45,
                check=False,
            )
        except subprocess.TimeoutExpired:
            subprocess.run(
                ["docker", "rm", "-f", name],
                capture_output=True,
                timeout=15,
                check=False,
            )
            return version, {"invalid_probe": True, "error": "timeout"}
        markers = [
            s[12:] for s in p.stdout.splitlines() if s.startswith("OBSERVATION=")
        ]
        if p.returncode or len(markers) != 1 or len(markers[0]) > 5000:
            return version, {
                "invalid_probe": True,
                "error": p.stderr[-500:] or "invalid output",
            }
        return version, json.loads(markers[0])

    with ThreadPoolExecutor(2) as pool:
        pair = dict(pool.map(execute, ["old", "new"]))

    def equal(a, b):
        if type(a) in (int, float) and type(b) in (int, float):
            return math.isclose(a, b, rel_tol=1e-8, abs_tol=1e-12)
        if type(a) != type(b):
            return False
        if isinstance(a, dict):
            return a.keys() == b.keys() and all(equal(a[k], b[k]) for k in a)
        if isinstance(a, list):
            return len(a) == len(b) and all(equal(x, y) for x, y in zip(a, b))
        return a == b

    if any("invalid_probe" in x for x in pair.values()):
        status = "inconclusive"
    elif "exception" in pair["old"] and "value" in pair["new"]:
        # The old version provides no successful result to use as the oracle.
        # Required rejection behavior can be captured explicitly as a value.
        status = "baseline_rejected"
    else:
        status = "match" if equal(pair["old"], pair["new"]) else "difference"
    return {"status": status, **pair}


def review(trial, model, task, visible, policy, limit=3):
    started = time.perf_counter()
    trial.save_patch()
    patch = (trial.output / "changes.patch").read_text(encoding="utf-8")
    messages = [
        {
            "role": "system",
            "content": PROMPT + " " + (CHECKLIST if policy == "fixed" else SELF_SELECT),
        },
        {
            "role": "user",
            "content": json.dumps({"task": task, "visible": visible, "diff": patch}),
        },
    ]
    record = {"policy": policy, "decisions": [], "status": "inconclusive"}
    initial_files = {}
    initial_modified = trial.modified.copy()

    def decide():
        raw, served, usage = model.decide(messages)
        record["decisions"].append({"model": served, "usage": usage, "raw": raw})
        messages.append({"role": "assistant", "content": raw})
        value = json.loads(
            raw.strip().removeprefix("```json").removesuffix("```").strip()
        )
        if not isinstance(value, dict):
            raise TypeError("Expected one JSON object")
        return value

    try:
        # A malformed script gets one chance to fix its format within the same
        # budget. The first executed probe is the only behavior we evaluate.
        for attempt in range(min(2, limit)):
            try:
                decision = decide()
                if (
                    decision.get("skip") is True
                    and decision.get("reason")
                    and attempt == 0
                ):
                    record.update(status="skipped", reason=decision["reason"])
                    return record
                script = decision["script"]
                record["probe"] = script
                record["reason"] = decision.get("reason", "")
                before = compare(trial, script)
                break
            except (KeyError, ValueError, TypeError, SyntaxError) as exc:
                if attempt + 1 == min(2, limit):
                    raise
                record["format_error"] = str(exc)
                messages.append(
                    {
                        "role": "user",
                        "content": f"{exc}. Return the same behavior and input as a valid probe.",
                    }
                )
        else:
            raise ValueError("A positive review budget is required")
        record.update(initial=before, status=before["status"])
        if before["status"] != "difference":
            return record
        source = {}
        for file in sorted(trial.modified):
            lines = trial.files[file].read_text(encoding="utf-8").splitlines()
            original = (trial.source / file).read_text(encoding="utf-8").splitlines()
            matcher = difflib.SequenceMatcher(None, original, lines, autojunk=False)
            source[file] = [
                "\n".join(lines[max(0, i - 20) : j + 20])
                for tag, _, __, i, j in matcher.get_opcodes()
                if tag != "equal"
            ][:4]
        messages.append(
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "observation": before,
                        "near_edits": source,
                        "instruction": "Return JSON path,old,new,reason for one unique exact block edit to restore old behavior. Use surrounding lines to disambiguate. Same probe will be replayed.",
                    }
                ),
            }
        )
        while len(record["decisions"]) < limit:
            try:
                edit = decide()
                path = edit["path"]
                if path not in initial_files:
                    initial_files[path] = trial.files[path].read_bytes()
                trial.edit(path, edit["old"], edit["new"])
                tests = trial.check("visible")
                after = compare(trial, script)
                record.setdefault("rechecks", []).append(
                    {"edit": edit, "tests": tests, "probe": after}
                )
                if after["status"] == "match" and all(v["ok"] for v in tests.values()):
                    record["status"] = "repaired"
                    break
                feedback = {"visible": tests, "probe": after}
            except (KeyError, ValueError, TypeError, SyntaxError) as exc:
                feedback = {"error": str(exc)}
            messages.append({"role": "user", "content": json.dumps(feedback)})
    except Exception as exc:  # noqa: BLE001 -- record the failure at the review boundary
        record["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if initial_files and record["status"] != "repaired":
            for path, content in initial_files.items():
                trial.files[path].write_bytes(content)
            trial.modified.intersection_update(initial_modified)
            record["restored_seed"] = True
        record["seconds"] = round(time.perf_counter() - started, 2)
        trial.save("counterexample.json", record)
    return record
