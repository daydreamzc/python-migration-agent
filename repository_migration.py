"""Discover and repair dependency regressions using a repository's existing pytest suite."""

import argparse
import hashlib
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tempfile
import tomllib
from uuid import uuid4

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import Version

from agent import migrate
from migration_knowledge import DEFAULT_DB
from model import Model
from runner import ROOT, Trial, run_container

MARKER = "MIGRATION_PYTEST_RESULT "
BASE_IMAGE = "python:3.12-slim-bookworm"
IGNORED = {".git", ".venv", "venv", "__pycache__", "build", "dist",
           "artifacts", "node_modules", ".tox", ".nox", ".pytest_cache", ".migration"}
TEST_DIRS = {"test", "tests", "testing"}
GITHUB = re.compile(r"https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9_.-]+/?")


def command(args, *, cwd=None, timeout=120, env=None):
    result = subprocess.run(
        args, cwd=cwd, env=env, capture_output=True, encoding="utf-8",
        errors="replace", timeout=timeout,
    )
    if result.returncode:
        raise ValueError(f"{args[0]} exited {result.returncode}\n{(result.stderr + result.stdout)[-4500:]}")
    return result.stdout.strip()


def copy_source(source, destination):
    def ignore(directory, names):
        excluded = []
        for name in names:
            path = Path(directory) / name
            info = path.lstat()
            if (
                name in IGNORED or name == ".env" or name.startswith(".env.")
                or name.endswith(".egg-info") or stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode))
            ):
                excluded.append(name)
        return excluded

    shutil.copytree(source, destination, ignore=ignore)


def prepare_source(value, destination):
    if GITHUB.fullmatch(value):
        env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
               "GIT_TERMINAL_PROMPT": "0", "GIT_LFS_SKIP_SMUDGE": "1"}
        with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
            clone = Path(directory) / "checkout"
            command(["git", "-c", "credential.helper=", "clone", "--depth", "1",
                     "--", value, str(clone)], env=env)
            revision = command(["git", "rev-parse", "HEAD"], cwd=clone, env=env)
            copy_source(clone, destination)
        return revision
    source = Path(value).resolve()
    if not source.is_dir():
        raise ValueError("Provide a local source directory or an HTTPS GitHub repository URL")
    if source.is_relative_to(destination.parent):
        raise ValueError("The source directory must be separate from this run's artifacts")
    copy_source(source, destination)
    return None


def project_requirements(source, extras, additional):
    config = source / "pyproject.toml"
    config = tomllib.loads(config.read_text(encoding="utf-8")) if config.is_file() else {}
    project = config.get("project", {})
    if not SpecifierSet(project.get("requires-python", "")).contains("3.12"):
        raise ValueError("The repository must support the Python 3.12 test runner")
    options = project.get("optional-dependencies", {})
    selected = set(extras) | ({"test", "tests", "testing"} & options.keys())
    if missing := selected - options.keys():
        raise ValueError("Unknown project extras: " + ", ".join(sorted(missing)))
    values = ["pytest>=8,<9", *project.get("dependencies", []), *additional]
    for extra in sorted(selected):
        values.extend(options[extra])
    groups = {canonicalize_name(name): items for name, items in config.get("dependency-groups", {}).items()}

    def collect_group(name, chain):
        if name in chain or name not in groups:
            raise ValueError(f"Invalid test dependency group include: {name}")
        for entry in groups[name]:
            if isinstance(entry, str):
                values.append(entry)
            elif isinstance(entry, dict) and set(entry) == {"include-group"}:
                collect_group(canonicalize_name(entry["include-group"]), (*chain, name))
            else:
                raise ValueError(f"Invalid entry in test dependency group: {name}")

    for name in sorted(TEST_DIRS & groups.keys()):
        collect_group(name, ())
    for name in ("requirements.txt", "requirements-test.txt", "requirements-dev.txt", "test-requirements.txt"):
        path = source / name
        if path.is_file() and (name != "requirements.txt" or not project.get("dependencies")):
            values.extend(line.split(" #", 1)[0].strip() for line in path.read_text(encoding="utf-8-sig").splitlines()
                          if line.strip() and not line.lstrip().startswith("#"))
    requirements = []
    for value in values:
        item = Requirement(value)
        if item.url:
            raise ValueError("Use registry wheel requirements in the test environment")
        if project.get("name") and canonicalize_name(item.name) == canonicalize_name(project["name"]):
            raise ValueError("Use explicit test dependencies for extras that refer to the project itself")
        requirements.append(item)
    return requirements


BUILD = """FROM {base}
COPY requirements.txt /migration-requirements.txt
COPY constraints.txt /migration-constraints.txt
RUN --mount=type=cache,target=/root/.cache/pip python -m pip --isolated install --disable-pip-version-check --timeout 30 --retries 2 --only-binary=:all: -c /migration-constraints.txt -r /migration-requirements.txt && python -m pip check
ENV MPLBACKEND=Agg MPLCONFIGDIR=/tmp/mpl
"""


def prepare_images(trial, args):
    if command(["docker", "info", "--format", "{{.OSType}}"], timeout=20) != "linux":
        raise ValueError("Start the Docker Linux engine")
    if subprocess.run(["docker", "image", "inspect", BASE_IMAGE], capture_output=True).returncode:
        command(["docker", "pull", BASE_IMAGE], timeout=240)
    base = command(["docker", "image", "inspect", "--format", "{{.Id}}", BASE_IMAGE])
    dependency = trial.versions["dependency"]
    requirements = project_requirements(trial.source, args.extra, args.test_requirement)
    common = [str(item) for item in requirements if canonicalize_name(item.name) != dependency]
    build = trial.output / "environment"
    build.mkdir(exist_ok=True)
    # A common local tag pins both builds to the same image. The build context contains only generated input.
    base_tag = f"migration-env:{trial.run_id}-base"
    command(["docker", "tag", base, base_tag])
    (build / "Dockerfile").write_text(BUILD.format(base=base_tag), encoding="utf-8")
    freezes = {}
    pins = []
    for group, version in (("old", args.old), ("new", args.new)):
        trial.progress("build_" + group)
        print(f"Building {group} environment ({dependency} {version})", flush=True)
        (build / "requirements.txt").write_text(
            "\n".join([*common, *pins, f"{dependency}=={version}"]) + "\n", encoding="utf-8"
        )
        (build / "constraints.txt").write_text("\n".join(pins) + "\n", encoding="utf-8")
        tag = f"migration-env:{trial.run_id}-{group}"
        command(["docker", "build", "--progress=plain", "-t", tag, str(build)], timeout=600)
        image = command(["docker", "image", "inspect", "--format", "{{.Id}}", tag])
        trial.images[group] = image
        code, stdout, stderr = run_container(
            image, trial.source, ["python", "-I", "-m", "pip", "list", "--format=json"]
        )
        if code:
            raise ValueError(f"Could not verify the {group} environment: {stderr[-1000:]}")
        freeze = {canonicalize_name(item["name"]): item["version"] for item in json.loads(stdout)}
        if dependency not in freeze or Version(freeze.pop(dependency)) != Version(version):
            raise ValueError(f"The {group} environment installed an unexpected {dependency} version")
        freezes[group] = {"image": image, "dependency_version": version, "other_packages": freeze}
        pins = [f"{name}=={installed}" for name, installed in sorted(freeze.items())]
    trial.save("environments.json", {"base_image": base, "images": freezes})
    if freezes["old"]["other_packages"] != freezes["new"]["other_packages"]:
        raise ValueError("The two environments differ in packages besides the requested dependency")


def decode_suite(code, stdout, stderr):
    payload = next((line[len(MARKER):] for line in reversed(stdout.splitlines())
                    if line.startswith(MARKER)), None)
    parsed = json.loads(payload) if payload is not None else {}
    return {"exit": code, "reported": payload is not None, "tests": parsed.get("tests", {}),
            "collection_errors": parsed.get("collection_errors", {}), "collected": parsed.get("collected", []),
            "log": (stderr + "\n" + "\n".join(line for line in stdout.splitlines()
                                               if not line.startswith(MARKER)))[-5500:]}


def passed_ids(suite):
    return {key for key, test in suite["tests"].items() if test["status"] == "passed"}


def healthy(suite):
    return suite["reported"] and suite["exit"] in (0, 1) and not suite["collection_errors"]


def discover(old, new):
    if not healthy(old) or not passed_ids(old):
        raise ValueError("The old environment must collect tests and establish a passing baseline")
    if not new["reported"] or new["exit"] not in (0, 1, 2, 5):
        raise ValueError("The new test run did not produce usable comparison results")
    if new["exit"] == 2 and not new["collection_errors"]:
        raise ValueError("The new test run was interrupted before tests could be compared")
    failures = sorted(key for key in passed_ids(old)
                      if new["tests"].get(key, {}).get("status") == "failed")
    inconclusive = sorted(key for key, result in new["tests"].items()
                          if result["status"] == "failed" and old["tests"].get(key, {}).get("status")
                          not in ("passed", "failed"))
    collection = sorted(path for path in new["collection_errors"]
                        if path and any(key.startswith(path + "::") for key in passed_ids(old)))
    if set(new["collection_errors"]) - set(collection):
        raise ValueError("A new collection error cannot be matched to a passing baseline test file")
    missing = sorted(key for key in passed_ids(old) - passed_ids(new) - set(failures)
                     if not any(key.startswith(path + "::") for path in collection))
    return {"failed_tests": failures, "collection_errors": collection, "coverage_gaps": missing,
            "unpaired_failures": inconclusive}


class RepositoryTrial(Trial):
    def __init__(self, args, *, run_id=None, on_progress=None, resume=False):
        self.run_id = run_id or uuid4().hex[:12]
        self.on_progress = on_progress
        self.case = Path(args.source.rstrip("/")).name.removesuffix(".git")
        self.output = ROOT / "artifacts" / f"repository-{self.run_id}"
        self.output.mkdir(parents=True, exist_ok=resume)
        self.source = self.output / "original"
        self.repo = self.output / "repository"
        self.images = {}
        self.versions = {"dependency": canonicalize_name(args.dependency),
                         "source_version": args.old, "target_version": args.new}
        self.timeout = args.timeout
        self.scope = args.test_path
        self.modified = set()
        self.revision = None
        self.request_configuration = {"source":args.source,"scope":args.test_path,
                                      "extra":getattr(args,'extra',[]),"test_requirement":getattr(args,'test_requirement',[])}
        if getattr(args,'acceptance_contract',None):self.request_configuration['acceptance_contract']=args.acceptance_contract

    def progress(self, stage):
        if self.on_progress:
            self.on_progress(stage)

    def load(self, source):
        self.revision = prepare_source(source, self.source)
        for selector in self.scope:
            path = PurePosixPath(selector)
            if (path.is_absolute() or ".." in path.parts or selector.startswith("-")
                    or not (self.source / selector).resolve().is_relative_to(self.source)
                    or not (self.source / selector).exists()):
                raise ValueError(f"Test path must be inside the source checkout: {selector}")
        shutil.copytree(self.source, self.repo)
        self.index_files()

    def index_files(self):
        self.files = {}
        for path in sorted(self.repo.rglob("*.py")):
            relative = path.relative_to(self.repo)
            if not (
                TEST_DIRS.intersection(relative.parts[:-1])
                or path.name in {"setup.py", "conftest.py", "test.py"}
                or path.name.startswith("test_") or path.name.endswith("_test.py")
            ):
                self.files[relative.as_posix()] = path

    def checkpoint(self, stage):
        from recovery import write, sha
        write(self.output / 'repository-state.json', {'stage':stage,'images':self.images,'versions':self.versions,
              'request':self.request_configuration,'revision':self.revision,
              'origin':{str(path.relative_to(self.source)):sha(path) for path in self.source.rglob('*.py') if path.is_file()}})

    def restore(self):
        from recovery import sha
        path=self.output/'repository-state.json'
        if not path.exists():raise ValueError('No completed repository stage checkpoint; create a new task')
        state=json.loads(path.read_text(encoding='utf-8'))
        if state.get('request')!=self.request_configuration:raise ValueError('Resume source or test scope changed')
        if state['versions']!=self.versions:raise ValueError('Resume dependency or versions changed')
        actual={str(path.relative_to(self.source)):sha(path) for path in self.source.rglob('*.py') if path.is_file()}
        if actual!=state['origin']:raise ValueError('Original source snapshot changed')
        self.images=state['images'];self.revision=state.get('revision');self.index_files()
        for image in self.images.values():command(['docker','image','inspect',image],timeout=20)
        return state['stage']

    def suite(self, repo, selectors):
        hook = ROOT / "migration_pytest.py"
        args = ["python", "-B", "-m", "pytest", "-q", "--tb=short",
                "--continue-on-collection-errors", "-p", "no:cacheprovider", "-p", "migration_pytest",
                "-o", "addopts=", "--", *selectors]

        def run(version):
            return version, decode_suite(*run_container(
                self.images[version], repo, args, mounts=[(hook, "/migration_hooks/migration_pytest.py")],
                pythonpath="/migration_hooks:/repo/src:/repo", timeout=self.timeout,
            ))

        with ThreadPoolExecutor(max_workers=2) as pool:
            return dict(pool.map(run, ("old", "new")))

    def configure(self, baseline, findings):
        self.baseline = baseline
        self.findings = findings
        self.selectors = [*findings["collection_errors"],
                          *(key for key in findings["failed_tests"] if not any(
                              key.startswith(path + "::") for path in findings["collection_errors"]))]
        self.expected = {key for key in passed_ids(baseline["old"]) if
                         key in self.selectors or any(key.startswith(path + "::")
                                                      for path in findings["collection_errors"])}
        if sum(map(len, self.selectors)) > 3500:
            self.selectors = self.scope

    def visible_source(self):
        snippets = []
        for key in dict.fromkeys([*self.findings["failed_tests"], *self.findings["collection_errors"]]):
            name = key.split("::", 1)[0]
            path = (self.source / name).resolve()
            if path.is_relative_to(self.source) and path.suffix == ".py" and path.is_file():
                snippets.append(f"# {key}\n" + path.read_text(encoding="utf-8", errors="replace")[:1400])
            if len(snippets) == 2:
                break
        return "\n\n".join(snippets)

    def check(self, stage):
        results = self.suite(self.repo, self.selectors)
        return {
            name: {"ok": healthy(run) and self.expected <= passed_ids(run), "exit": run["exit"],
                   "log": run["log"], "unresolved": sorted(self.expected - passed_ids(run)),
                   "failed": sorted(key for key, test in run["tests"].items() if test["status"] == "failed"),
                   "collection_errors": sorted(run["collection_errors"])}
            for name, run in results.items()
        }

    def accept(self, blockers, contract_id=None):
        self.save_patch()
        if self.patch_text() and not blockers:
            self.progress("verify")
            clean = self.output / "verification"
            if clean.exists():
                clean = self.output / ('verification-resume-' + uuid4().hex[:10])
            shutil.copytree(self.source, clean)
            self.save('verification-directory.json', {'path':clean.name})
            command(["git", "apply", "--ignore-space-change", str(self.output / "changes.patch")], cwd=clean)
            candidate = self.suite(clean, self.scope)
            self.save("verification.json", candidate)
            for version, run in candidate.items():
                if not healthy(run):
                    blockers.append(f"{version} environment did not complete regression checks")
                required = passed_ids(self.baseline[version])
                if version == "new":
                    required |= self.expected
                missing = sorted(required - passed_ids(run))
                if missing:
                    blockers.append(f"{version} lost or did not pass {len(missing)} required tests: {missing[:10]}")
                previous = self.baseline[version]["tests"]
                additional = sorted(key for key, test in run["tests"].items()
                                    if test["status"] == "failed" and previous.get(key, {}).get("status") != "failed")
                if additional:
                    blockers.append(f"{version} has {len(additional)} additional failures: {additional[:10]}")
        else:
            blockers.append("No independently verified patch")
        if contract_id and not blockers:
            from acceptance.contracts import assess_contract
            bound=assess_contract(self,contract_id,blockers=blockers,source=clean)
            blockers.extend(bound['blockers'])
            self.save('task-contract-acceptance.json',bound)
        result = {"passed": not blockers, "blockers": blockers, "test_scope": self.scope or ["pytest defaults"],
                  "contract_id":contract_id,
                  "regressions": self.findings, "coverage": "Existing repository tests in both environments"}
        self.save("acceptance.json", result)
        (self.output / "acceptance.md").write_text(
            "# Repository acceptance\n\n"
            + ("PASS" if result["passed"] else "FAIL") + "\n\n"
            + "\n".join(f"- {message}" for message in blockers)
            + "\n\n[Original tests](discovery.json) · [Acceptance details](acceptance.json)\n",
            encoding="utf-8",
        )
        return result


def investigate(args, *, run_id=None, on_progress=None, resume=False):
    trial = RepositoryTrial(args, run_id=run_id, on_progress=on_progress, resume=resume)
    report = {"source": args.source, "versions": trial.versions, "status": "blocked"}
    try:
        trial.progress("source")
        if resume:
            trial.restore()
        else:
            trial.load(args.source)
            trial.checkpoint('source')
        report["revision"] = trial.revision
        if not (resume and (trial.output/'environments.json').is_file()):
            prepare_images(trial, args)
            trial.checkpoint('environments')
        trial.progress("baseline")
        print("Comparing the original pytest results", flush=True)
        previous = trial.output/'discovery.json'
        baseline = json.loads(previous.read_text(encoding='utf-8'))['baseline'] if resume and previous.exists() else trial.suite(trial.source, trial.scope)
        trial.save("discovery.json", {"baseline": baseline})
        findings = discover(baseline["old"], baseline["new"])
        report.update(findings)
        trial.save("discovery.json", {"baseline": baseline, **findings})
        if findings["coverage_gaps"]:
            raise ValueError("Previously passing tests were skipped or absent after the upgrade")
        if findings["unpaired_failures"]:
            raise ValueError("Some new failures had no comparable old test outcome")
        if not findings["failed_tests"] and not findings["collection_errors"]:
            report["status"] = "no_regression"
        else:
            trial.configure(baseline, findings)
            trial.checkpoint('discovery')
            trial.progress("reproduce")
            saved_task = trial.output/'task.json'
            observed = json.loads(saved_task.read_text(encoding='utf-8'))['evidence'] if resume and saved_task.exists() else trial.check("visible")
            new_check = observed["new"]
            if (
                not observed["old"]["ok"] or new_check["ok"] or new_check["exit"] not in (1, 2)
                or set(findings["failed_tests"]) - set(new_check["failed"])
                or set(findings["collection_errors"]) - set(new_check["collection_errors"])
            ):
                raise ValueError("The newly failing tests could not be reproduced in a focused rerun")
            new_check["pytest_exit"] = new_check["exit"]
            new_check["exit"] = 1  # Legacy repair loop expects a confirmed, reproducible failure.
            task = "Repair regressions detected by original repository tests after upgrading "
            task += f"{args.dependency} {args.old} -> {args.new}.\n"
            observed_ids = [*findings["collection_errors"], *findings["failed_tests"]]
            task += "\n".join(f"- {item}" for item in observed_ids[:20])
            trial.save("task.json", {"task": task, "selectors": trial.selectors, "evidence": observed})
            trial.progress("repair")
            print(f"Sending {len(observed_ids)} confirmed regressions to the repair Agent", flush=True)
            passed = migrate(trial.case, Model(args.env_file, args.model), args.steps, trial=trial, task=task,
                             discovery=observed, review_policy="off", knowledge_db=args.knowledge_db,
                             retrieval_mode=getattr(args, "retrieval", None), team=getattr(args, "team", False),
                             review_steps=getattr(args, "review_steps", 5), team_rounds=getattr(args, "team_rounds", 2),
                             acceptance_contract=getattr(args,'acceptance_contract',None))
            report["status"] = "repaired" if passed else "repair_failed"
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
        report["error"] = str(exc)
    trial.save("repository-report.json", report)
    print(report["status"], str(trial.output), report.get("error", ""), flush=True)
    return report["status"] in {"repaired", "no_regression"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", help="Local checkout or a public https://github.com/OWNER/REPO URL")
    parser.add_argument("--dependency", required=True)
    parser.add_argument("--old", required=True, type=Version)
    parser.add_argument("--new", required=True, type=Version)
    parser.add_argument("--extra", action="append", default=[])
    parser.add_argument("--test-requirement", action="append", default=[])
    parser.add_argument("--test-path", action="append", default=[])
    parser.add_argument("--timeout", type=int, default=180)
    parser.add_argument("--steps", type=int, choices=range(1, 31), default=14, metavar="1..30")
    parser.add_argument("--env-file")
    parser.add_argument("--model", default="coding-glm-5-free")
    parser.add_argument("--knowledge-db", default=DEFAULT_DB)
    parser.add_argument("--retrieval", choices=["bm25", "vector", "hybrid"], default=None)
    parser.add_argument("--team", action="store_true")
    parser.add_argument("--review-steps", type=int, choices=range(1, 11), default=5)
    parser.add_argument("--team-rounds", type=int, choices=range(1, 4), default=2)
    parser.add_argument("--resume", metavar="RUN_ID", help="Resume an existing repository task with the same source and version arguments")
    from acceptance.contracts import CONTRACTS
    parser.add_argument('--acceptance-contract',choices=CONTRACTS,help='Bind an explicit registered task acceptance contract')
    args = parser.parse_args()
    if args.old >= args.new or args.timeout <= 0 or not re.fullmatch(r"[A-Za-z0-9]+(?:[-_.][A-Za-z0-9]+)*", args.dependency):
        parser.error("Provide a dependency name, ascending versions and a positive timeout")
    args.old, args.new = str(args.old), str(args.new)
    if args.resume and not re.fullmatch(r'[a-zA-Z0-9_-]{1,100}',args.resume):parser.error('Invalid run ID')
    return 0 if investigate(args,run_id=args.resume,resume=bool(args.resume)) else 1


if __name__ == "__main__":
    raise SystemExit(main())
