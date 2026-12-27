"""Bounded executable counterexamples tied to the exact candidate patch."""

import hashlib
import json
import keyword
import math
from pathlib import Path, PurePosixPath
import re

from runner import IMAGES, run_container


WORKER = Path(__file__).with_name("probe_worker.py")
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,79}\Z")
CASE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}\Z")
WORLDS = ("reference_old", "candidate_old", "candidate_new")


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest_patch(trial):
    return hashlib.sha256(trial.patch_text().encode()).hexdigest()


def validate_value(value, depth=0):
    if depth > 6:
        raise ValueError("Probe input nesting is too deep")
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, str) and len(value) <= 1024:
        return
    if isinstance(value, int) and not isinstance(value, bool) and value.bit_length() <= 256:
        return
    if isinstance(value, float) and math.isfinite(value):
        return
    if isinstance(value, list) and len(value) <= 40:
        for item in value:
            validate_value(item, depth + 1)
        return
    if isinstance(value, dict) and len(value) <= 40 and all(isinstance(key, str) and len(key) <= 80 for key in value):
        for item in value.values():
            validate_value(item, depth + 1)
        return
    raise ValueError("Probe supports bounded JSON data only")


def validate_claim(claim):
    if claim is None:
        return None
    if not isinstance(claim, dict) or not claim or set(claim) - {"relation", "candidate_new"}:
        raise ValueError("Claim may contain relation and/or candidate_new")
    if "relation" in claim and claim["relation"] not in ("changed", "preserved"):
        raise ValueError("Claim relation must be changed or preserved")
    if "candidate_new" in claim:
        expected = claim["candidate_new"]
        if not isinstance(expected, dict):
            raise ValueError("candidate_new claim must be an outcome object")
        if expected.get("kind") == "return" and set(expected) == {"kind", "value"}:
            validate_value(expected["value"])
        elif expected.get("kind") == "raises" and set(expected) == {"kind", "type"}:
            if not isinstance(expected["type"], str) or not IDENTIFIER.fullmatch(expected["type"]):
                raise ValueError("Claim exception type must be a simple identifier")
        else:
            raise ValueError("Claim must specify a returned JSON value or an exception type")
    return claim


def validate_request(trial, specification):
    if not isinstance(specification, dict) or set(specification) != {"path", "function", "cases"}:
        raise ValueError("Probe accepts path, function and cases; no code or shell commands")
    path, function, cases = specification["path"], specification["function"], specification["cases"]
    if not isinstance(path, str) or path not in trial.files:
        raise ValueError("Probe path must be an allowed production source file")
    if not isinstance(function, str) or not IDENTIFIER.fullmatch(function) or function.startswith("__") or keyword.iskeyword(function):
        raise ValueError("Probe function must be a public, simple function name")
    relative = PurePosixPath(path)
    if relative.is_absolute() or ".." in relative.parts or relative.suffix != ".py":
        raise ValueError("Invalid probe source path")
    for root in (trial.source, trial.repo):
        resolved = (Path(root) / path).resolve()
        if not resolved.is_relative_to(Path(root).resolve()) or not resolved.is_file():
            raise ValueError("Probe source must exist inside both isolated source trees")
    parts = list(relative.with_suffix("").parts)
    if parts and parts[0] == "src":
        parts.pop(0)
    if parts and parts[-1] == "__init__":
        parts.pop()
    if not parts or any(not part.isidentifier() or keyword.iskeyword(part) for part in parts):
        raise ValueError("Source path cannot be imported as a supported module")
    if not isinstance(cases, list) or not 1 <= len(cases) <= 3:
        raise ValueError("A probe accepts one to three cases")
    normalized, known = [], set()
    for case in cases:
        if not isinstance(case, dict) or set(case) - {"id", "args", "kwargs", "claim"}:
            raise ValueError("Probe case contains unknown fields")
        identifier = case.get("id")
        if not isinstance(identifier, str) or not CASE_ID.fullmatch(identifier) or identifier in known:
            raise ValueError("Probe case IDs must be short and unique")
        args, kwargs = case.get("args", []), case.get("kwargs", {})
        if not isinstance(args, list) or len(args) > 8 or not isinstance(kwargs, dict) or len(kwargs) > 8:
            raise ValueError("Use bounded JSON positional and keyword arguments")
        validate_value(args)
        validate_value(kwargs)
        normalized.append({"id": identifier, "args": args, "kwargs": kwargs, "claim": validate_claim(case.get("claim"))})
        known.add(identifier)
    request = {"path": path, "module": ".".join(parts), "function": function, "cases": normalized}
    if len(canonical(request)) > 9000:
        raise ValueError("Probe request is too large")
    return request


def outcome_signature(outcome):
    if not isinstance(outcome, dict):
        raise ValueError("Missing executable outcome")
    if outcome.get("kind") == "return" and "value" in outcome:
        return canonical({"kind": "return", "value": outcome["value"]})
    if outcome.get("kind") == "raises" and isinstance(outcome.get("type"), str):
        return canonical({"kind": "raises", "type": outcome["type"]})
    raise ValueError("Unsupported executable outcome")


def compare_case(case, observations):
    result = {"id": case["id"], "args": case["args"], "kwargs": case["kwargs"], "observations": observations,
              "comparable": False, "difference": None, "claim_status": "inconclusive"}
    if any(observations.get(world, {}).get("status") != "executed" or
           observations.get(world, {}).get("phase") != "call" for world in WORLDS):
        return result
    try:
        signatures = {world: outcome_signature(observations[world]["outcome"]) for world in WORLDS}
    except (ValueError, TypeError):
        return result
    difference = any(signatures[world] != signatures["reference_old"] for world in WORLDS[1:])
    result.update(comparable=True, difference=difference, claim_status="not_supplied")
    claim = case.get("claim")
    if claim:
        checks = {}
        if "relation" in claim:
            checks["relation"] = difference == (claim["relation"] == "changed")
        if "candidate_new" in claim:
            checks["candidate_new"] = outcome_signature(claim["candidate_new"]) == signatures["candidate_new"]
        result.update(claim_status="supported" if all(checks.values()) else "refuted", claim_checks=checks, claim=claim)
    return result


class ProbeRunner:
    def __init__(self, trial, *, max_calls=2, execute=run_container):
        self.trial, self.max_calls, self.execute = trial, max_calls, execute
        self.records, self.calls = {}, 0
        self.patch_sha256 = digest_patch(trial)
        images = getattr(trial, "images", IMAGES)
        if not all(images.get(version) for version in ("old", "new")):
            raise ValueError("Executable probes require both prepared dependency environments")
        self.images = dict(images)

    @classmethod
    def for_trial(cls, trial):
        if not all(hasattr(trial, key) for key in ("repo", "source", "files", "output", "patch_text")):
            return None
        return cls(trial)

    def assert_current(self):
        if digest_patch(self.trial) != self.patch_sha256:
            raise ValueError("Executable evidence is stale after a patch change")

    def probe(self, specification):
        self.assert_current()
        request = validate_request(self.trial, specification)
        identity = canonical({"request": request, "patch_sha256": self.patch_sha256, "images": self.images})
        identifier = "probe-" + hashlib.sha256(identity.encode()).hexdigest()[:20]
        if identifier in self.records:
            return {**self.records[identifier], "cached": True}
        if self.calls >= self.max_calls:
            raise ValueError("Executable probe budget exhausted for this review round")
        self.calls += 1
        folder = Path(self.trial.output) / "review-probes"
        folder.mkdir(exist_ok=True)
        input_path = folder / (identifier + "-input.json")
        input_path.write_text(canonical(request), encoding="utf-8")
        worlds = {}
        for world, version, repo in (("reference_old", "old", self.trial.source),
                                     ("candidate_old", "old", self.trial.repo),
                                     ("candidate_new", "new", self.trial.repo)):
            code, stdout, stderr = self.execute(
                self.images[version], repo, ["python", "-I", "-B", "/probe_worker.py"],
                mounts=[(WORKER, "/probe_worker.py"), (input_path, "/probe-input.json")], timeout=30,
            )
            try:
                payload = json.loads(stdout) if code == 0 else {}
                rows = payload["cases"]
                if payload.get("schema") != 1 or not isinstance(rows, list) or [row["id"] for row in rows] != [case["id"] for case in request["cases"]]:
                    raise ValueError("Malformed probe result")
                worlds[world] = {row["id"]: row for row in rows}
            except (KeyError, TypeError, ValueError):
                worlds[world] = {case["id"]: {"status": "unavailable", "phase": "timeout" if code == 124 else "protocol",
                                              "exit": code, "message": stderr[-500:]} for case in request["cases"]}
        self.assert_current()
        cases = [compare_case(case, {world: worlds[world][case["id"]] for world in WORLDS}) for case in request["cases"]]
        result = {"probe_id": identifier, "patch_sha256": self.patch_sha256, "path": request["path"],
                  "function": request["function"], "cases": cases, "images": self.images,
                  "calls_used": self.calls, "call_budget": self.max_calls}
        self.records[identifier] = result
        (folder / (identifier + ".json")).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return result

    def confirmed_finding(self, finding):
        self.assert_current()
        record = self.records.get(finding.get("probe_id"))
        if not record or record["path"] != finding["path"]:
            raise ValueError("Finding must cite this review's executable probe for the same source file")
        case = next((case for case in record["cases"] if case["id"] == finding.get("case_id")), None)
        if not case or not case["comparable"] or not case["difference"]:
            raise ValueError("Finding needs an executed example demonstrating changed behavior")
        if case["claim_status"] == "refuted":
            raise ValueError("The claimed behavior was refuted by execution; correct it before submitting")
        def short(value):
            text = canonical(value)
            return text if len(text) <= 180 else text[:177] + "..."
        outcomes = {world: case["observations"][world]["outcome"] for world in WORLDS}
        message = (f"Executable example args={short(case['args'])}, kwargs={short(case['kwargs'])}: "
                   + "; ".join(world + "=" + short(outcome) for world, outcome in outcomes.items())
                   + ". Behavior differs from the original old-version implementation for this input.")
        return {**{key: finding[key] for key in ("path", "line", "quote")}, "message": message,
                "probe_id": record["probe_id"], "case_id": case["id"],
                "executable_evidence": {"status": "confirmed_difference", "claim_status": case["claim_status"],
                                        "patch_sha256": self.patch_sha256, "observations": outcomes}}

    def approval_evidence(self):
        self.assert_current()
        cases = [case for record in self.records.values() for case in record["cases"]]
        if any(case["comparable"] and case["difference"] for case in cases):
            raise ValueError("An executed behavior difference remains; submit an evidence-backed finding")
        if not any(case["comparable"] and case["claim_status"] in ("supported", "not_supplied") for case in cases):
            raise ValueError("Run at least one successful preserved-behavior probe before approving")
        return [record["probe_id"] for record in self.records.values() if any(
            case["comparable"] and not case["difference"] and case["claim_status"] != "refuted" for case in record["cases"])]
