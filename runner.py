"""Read a source checkout, edit an isolated copy, and run trusted checks in Docker."""

import difflib
import json
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parent
IMAGES = {"old": "py-migration-check:pd2", "new": "py-migration-check:pd3"}


def run_container(image, repo, command, *, mounts=(), pythonpath="/repo", timeout=55):
    container = f"migration-{uuid4().hex}"
    cmd = [
        "docker", "run", "--rm", "--name", container, "--network", "none",
        "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--pids-limit", "96", "--memory", "768m", "--cpus", "1",
        "--user", "65534:65534", "--tmpfs", "/tmp:rw,size=128m",
        "-v", f"{repo}:/repo:ro", "-w", "/repo", "-e", f"PYTHONPATH={pythonpath}",
        "-e", "HOME=/tmp", "-e", "OPENBLAS_NUM_THREADS=1",
    ]
    for local, target in mounts:
        cmd.extend(["-v", f"{local}:{target}:ro"])
    try:
        result = subprocess.run(
            [*cmd, image, *command], check=False, capture_output=True,
            encoding="utf-8", errors="replace", timeout=timeout,
        )
        return result.returncode, result.stdout, result.stderr
    except subprocess.TimeoutExpired:
        try:
            subprocess.run(["docker", "rm", "-f", container], check=False, capture_output=True, timeout=15)
        except subprocess.TimeoutExpired:
            pass
        return 124, "", "test timed out"


class Trial:
    def __init__(self, case):
        self.case = case
        self.source = ROOT / "fixtures" / case
        package = Path(case) if (self.source / case).is_dir() else Path("src") / case
        if not (self.source / package).is_dir():
            raise ValueError("Fetch the source release first")
        self.output = ROOT / "artifacts" / f"{case}-{uuid4().hex[:12]}"
        self.repo = self.output / "repository"
        self.output.mkdir(parents=True)
        shutil.copytree(self.source, self.repo)
        self.files = {}
        for path in sorted((self.repo / package).rglob("*.py")):
            relative = path.relative_to(self.repo)
            if not {"tests", "testing", "__pycache__"}.intersection(
                relative.parts
            ) and not path.name.startswith("test_"):
                self.files[relative.as_posix()] = path
        self.modified = set()

    def search(self, query):
        if not query or len(query) > 150:
            raise ValueError(
                "Use a nonempty literal search term, at most 150 characters"
            )
        matches = []
        for name, path in self.files.items():
            for line, content in enumerate(
                path.read_text(encoding="utf-8").splitlines(), 1
            ):
                if query in content:
                    matches.append(f"{name}:{line} {content.strip()[:180]}")
                    if len(matches) == 25:
                        return matches
        return matches

    def read(self, name, start):
        path = self.files[name]
        lines = path.read_text(encoding="utf-8").splitlines()
        start = max(1, int(start))
        return "\n".join(
            f"{i}: {lines[i - 1]}"
            for i in range(start, min(start + 55, len(lines) + 1))
        )

    def edit(self, name, old, new):
        path = self.files[name]
        content = path.read_text(encoding="utf-8")
        if (
            not old
            or old == new
            or content.count(old) != 1
            or max(len(old), len(new)) > 5000
        ):
            raise ValueError(
                "Use one exact, unique, nonempty existing block and a changed replacement"
            )
        updated = content.replace(old, new)
        compile(updated, name, "exec")
        with path.open("w", encoding="utf-8", newline="\n") as out:
            out.write(updated)
        self.modified.add(name)

    def check(self, stage, versions=("old", "new")):
        # Mount only one test. Neither credentials nor held-out tests enter the visible test containers.
        check = ROOT / "checks" / f"{self.case}_{stage}.py"

        return self.check_file(check, versions)

    def check_file(self, check, versions=("old", "new")):
        def execute(version):
            code, stdout, stderr = run_container(
                IMAGES[version], self.repo, ["python", "-B", "/check.py"],
                mounts=[(check, "/check.py")],
            )
            return version, {"ok": code == 0, "exit": code, "log": (stderr + stdout)[-4400:]}

        with ThreadPoolExecutor(max_workers=2) as pool:
            return dict(pool.map(execute, versions))

    def patch_text(self):
        lines = []
        for name in sorted(self.modified):
            before = (self.source / name).read_text(encoding="utf-8").splitlines(True)
            after = self.files[name].read_text(encoding="utf-8").splitlines(True)
            for line in difflib.unified_diff(before, after, fromfile=f"a/{name}", tofile=f"b/{name}"):
                lines.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
        return "".join(lines)

    def save_patch(self):
        with (self.output / "changes.patch").open(
            "w", encoding="utf-8", newline="\n"
        ) as dest:
            dest.write(self.patch_text())

    def save(self, name, value):
        (self.output / name).write_text(
            json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8"
        )
