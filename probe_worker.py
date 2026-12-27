"""Trusted, fixed Docker probe driver. Requests contain data, not Python code."""

import contextlib
import importlib
import inspect
import io
import json
import math
from pathlib import Path
import subprocess
import sys
import time


class CappedText(io.StringIO):
    def write(self, value):
        remaining = max(0, 2048 - self.tell())
        super().write(value[:remaining])
        return len(value)


def json_value(value, depth=0):
    if depth > 6:
        raise ValueError("Result nesting exceeds probe support")
    if value is None or isinstance(value, (bool, str, int)):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    if isinstance(value, list) and len(value) <= 40:
        return [json_value(item, depth + 1) for item in value]
    if isinstance(value, dict) and len(value) <= 40 and all(isinstance(key, str) for key in value):
        return {key: json_value(item, depth + 1) for key, item in value.items()}
    raise ValueError("Result is not a supported JSON value")


def execute_case(request, case):
    stdout, stderr = CappedText(), CappedText()
    result = {"id": case["id"], "status": "unavailable"}
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        sys.path[:0] = ["/repo/src", "/repo"]
        try:
            module = importlib.import_module(request["module"])
            actual_path = getattr(module, "__file__", None)
            if not actual_path or Path(actual_path).resolve() != (Path("/repo") / request["path"]).resolve():
                raise ValueError("Imported module does not match the allowed source path")
            target = getattr(module, request["function"])
            if not callable(target) or inspect.isclass(target) or inspect.iscoroutinefunction(target):
                raise ValueError("Only synchronous module-level callables are supported")
        except Exception as exc:
            result.update(phase="import", error=type(exc).__name__, message=str(exc)[:300])
        else:
            try:
                value = target(*case["args"], **case["kwargs"])
            except Exception as exc:
                result.update(status="executed", phase="call",
                              outcome={"kind": "raises", "type": type(exc).__name__, "message": str(exc)[:400]})
            else:
                try:
                    if inspect.isawaitable(value):
                        if inspect.iscoroutine(value):
                            value.close()
                        raise ValueError("Awaitable results are unsupported")
                    value = json_value(value)
                    if len(json.dumps(value, ensure_ascii=False, allow_nan=False)) > 2048:
                        raise ValueError("Result exceeds the supported size")
                    result.update(status="executed", phase="call", outcome={"kind": "return", "value": value})
                except Exception as exc:
                    result.update(phase="serialize", error=type(exc).__name__, message=str(exc)[:300])
    result.update(stdout=stdout.getvalue(), stderr=stderr.getvalue())
    return result


def main():
    request = json.loads(Path("/probe-input.json").read_text(encoding="utf-8"))
    if len(sys.argv) == 3 and sys.argv[1] == "--case":
        case = request["cases"][int(sys.argv[2])]
        print(json.dumps(execute_case(request, case), ensure_ascii=False, allow_nan=False))
        return
    rows = []
    for index, case in enumerate(request["cases"]):
        started = time.perf_counter()
        try:
            child = subprocess.run([sys.executable, "-I", "-B", __file__, "--case", str(index)],
                                   capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8)
            row = json.loads(child.stdout) if child.returncode == 0 else {
                "id": case["id"], "status": "unavailable", "phase": "process", "exit": child.returncode,
                "message": child.stderr[-500:],
            }
            if not isinstance(row, dict) or row.get("id") != case["id"]:
                raise ValueError("Malformed child result")
        except subprocess.TimeoutExpired:
            row = {"id": case["id"], "status": "unavailable", "phase": "timeout"}
        except (OSError, ValueError):
            row = {"id": case["id"], "status": "unavailable", "phase": "protocol"}
        row["elapsed_s"] = round(time.perf_counter() - started, 4)
        rows.append(row)
    print(json.dumps({"schema": 1, "cases": rows}, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
