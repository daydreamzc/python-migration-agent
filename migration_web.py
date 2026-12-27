"""Local browser interface for repository dependency migrations."""

from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
import json
import logging
import os
from pathlib import Path
import re
from threading import Lock
from contextlib import asynccontextmanager
import asyncio
from uuid import uuid4

from packaging.version import Version
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from migration_knowledge import DEFAULT_DB
from repository_migration import GITHUB, ROOT, investigate
from job_journal import JobJournal

WEB = Path(__file__).with_name("migration_web_assets")
PACKAGE = r"[A-Za-z][A-Za-z0-9]*(?:[-_.][A-Za-z0-9]+)*"
VERSION = r"v?\d+(?:\.\d+)*(?:(?:a|b|rc)\d+|\.post\d+|\.dev\d+)?"
UPGRADE = re.compile(
    rf"(?P<dependency>{PACKAGE})[ \t]*(?:依赖[ \t]*)?(?:从|由|from\b)\s*"
    rf"(?P<old>{VERSION})\s*(?:版本\s*)?"
    rf"(?:升级到|升级至|升到|升至|更新到|更新至|到|至|to\b|->|→)\s*(?P<new>{VERSION})",
    re.IGNORECASE,
)
GITHUB_IN_TEXT = re.compile(r"https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9_.-]+/?")
FILE_NAMES = {
    "repository-report.json": "任务结果", "discovery.json": "升级前后测试",
    "task.json": "自动生成的任务", "changes.patch": "源码补丁",
    "verification.json": "独立复验", "acceptance.md": "验收报告", "rationale.md": "修复说明",
    "report.json": "完整执行记录", "team_review.json": "协作审查记录",
    "executable-counterexamples.json": "反例执行证据",
}
FINAL = {"repaired", "no_regression", "blocked", "repair_failed"}


def task_options(payload):
    if not isinstance(payload, dict):
        raise ValueError("请输入迁移任务。")
    if any(not isinstance(payload.get(key, ""), str) for key in ("question", "source", "dependency", "old", "new")):
        raise ValueError("请以文本提供任务信息。")
    question = payload.get("question", "").strip()
    if len(question) > 2000:
        raise ValueError("迁移描述最多 2000 字。")
    upgrade = UPGRADE.search(question)
    values = upgrade.groupdict() if upgrade else {}
    url = GITHUB_IN_TEXT.search(question)
    quoted = re.search(r"""["'“]((?:[A-Za-z]:[\\/]|/)[^"'”\n]+)["'”]""", question)
    path = re.search(r"(?i)[a-z]:[\\/][^\n，。；;,“”\"<>|?*]+", question)
    if url:
        values["source"] = url.group().rstrip(".")
    elif quoted:
        values["source"] = quoted.group(1)
    elif path:
        remainder = path.group()
        if upgrade and path.start() < upgrade.start() < path.end():
            remainder = question[path.start():upgrade.start()]
            remainder = re.sub(r"(?:[ \t]*(?:项目目录|源码目录|目录)?(?:里面的|里边的|里的|中的|的|里面|中|里|将|把))+$",
                               "", remainder.strip())
        values["source"] = remainder.strip()
    for key in ("source", "dependency", "old", "new"):
        if override := payload.get(key, "").strip():
            values[key] = override
    labels = {"source": "仓库地址或源码目录", "dependency": "依赖名", "old": "原版本", "new": "目标版本"}
    if missing := [label for key, label in labels.items() if not values.get(key)]:
        raise ValueError("请在任务参数里补充：" + "、".join(missing) + "。")
    source = values["source"].strip()
    if not GITHUB.fullmatch(source):
        path = Path(source)
        if source.startswith(("\\\\", "//")) or not path.is_absolute() or not path.is_dir():
            raise ValueError("请输入一个存在的本地绝对目录，或公开 GitHub 仓库地址。")
        source = str(path.resolve())
    if not re.fullmatch(PACKAGE, values["dependency"]):
        raise ValueError("依赖名应与包名一致，例如 pandas。")
    try:
        old, new = Version(values["old"]), Version(values["new"])
    except ValueError:
        raise ValueError("请输入两个具体的版本号，例如 2.3.3 和 3.0.0。") from None
    if old >= new:
        raise ValueError("目标版本应高于原版本。")
    result = {"source": source, "dependency": values["dependency"], "old": str(old), "new": str(new)}
    if payload.get('acceptance_contract'):
        from acceptance.contracts import CONTRACTS
        identifier=payload['acceptance_contract']
        if not isinstance(identifier,str) or identifier not in CONTRACTS:raise ValueError('未知任务验收规则。')
        selected=CONTRACTS[identifier]
        if selected['dependency']!=result['dependency'] or selected['versions']!=(result['old'],result['new']):
            raise ValueError('验收规则与依赖版本不一致。')
        result['acceptance_contract']=identifier
    if "team" in payload:
        if not isinstance(payload["team"], bool):
            raise ValueError("协作模式应为布尔值。")
        result["team"] = payload["team"]
    if mode := payload.get("retrieval"):
        if not isinstance(mode, str) or mode not in ("bm25", "vector", "hybrid"):
            raise ValueError("请选择关键词、向量或混合检索。")
        result["retrieval"] = mode
    return result


def read_report(folder, name):
    file = folder / name
    return json.loads(file.read_text(encoding="utf-8")) if file.is_file() else {}


def counts(data):
    return {version: {
        "passed": sum(item["status"] == "passed" for item in result["tests"].values()),
        "failed": sum(item["status"] == "failed" for item in result["tests"].values()),
        "collection_errors": len(result["collection_errors"]),
        "total": len(result["collected"]),
    } for version, result in data.items()}


def run_result(folder):
    report = read_report(folder, "repository-report.json")
    details = read_report(folder, "report.json")
    acceptance = read_report(folder, "acceptance.json")
    baseline = read_report(folder, "discovery.json").get("baseline", {})
    patch = folder / "changes.patch"
    return {
        "status": report.get("status", "blocked"),
        "error": report.get("error") or details.get("error", ""),
        "blockers": acceptance.get("blockers", []),
        "regressions": report.get("failed_tests", []) + report.get("collection_errors", []),
        "coverage_gaps": report.get("coverage_gaps", []),
        "baseline": counts(baseline),
        "verification": counts(read_report(folder, "verification.json")),
        "patch": patch.read_text(encoding="utf-8")[:10000] if patch.is_file() else "",
        "files": [{"name": name, "label": label} for name, label in FILE_NAMES.items() if (folder / name).is_file()],
        "team": details.get("team"),
        "retrievals": [item for item in details.get("knowledge", {}).get("retrievals", [])
                       if item.get("tool") == "search_migration_docs"],
    }


class JobStore:
    def __init__(self, artifacts, runner, env_file):
        self.artifacts = artifacts
        self.runner = runner
        self.env_file = env_file
        self.lock = Lock()
        self.journal = JobJournal(artifacts, 'migration-jobs')
        self.pool = ThreadPoolExecutor(max_workers=1)

    def folder(self, job_id):
        return self.artifacts / f"repository-{job_id}"

    def get(self, job_id):
        with self.lock:
            return self.journal.get(job_id)

    def update(self, job_id, **fields):
        with self.lock:
            self.journal.update(job_id, **fields)

    def submit(self, task, token=None):
        with self.lock:
            active = next((job for job in self.journal.list() if job["status"] in ("running", "queued")), None)
            if active:
                return dict(active), False
            job, created = self.journal.submit(task, token)
            if not created: return job, False
            job_id = job['id']
            self.journal.claim(job_id)
            self.journal.update(job_id, stage='source')
            self.pool.submit(self.run, job_id, task)
            return self.journal.get(job_id), True

    def resume(self, job_id):
        with self.lock:
            if any(job['status'] in ('running','queued') for job in self.journal.list()):
                raise ValueError('Another task is running')
            previous=self.journal.get(job_id)
            if not self.journal.claim(job_id, True): raise ValueError('Only interrupted or failed tasks can resume')
            job=self.journal.get(job_id)
            self.pool.submit(self.run,job_id,job['task'],bool(previous['attempts']))
            return self.journal.get(job_id)

    def close(self):
        self.pool.shutdown(wait=True,cancel_futures=True)
        self.journal.close()

    def run(self, job_id, task, resume=False):
        args = Namespace(**task, extra=[], test_requirement=[], test_path=[], timeout=180,
                         env_file=self.env_file, model=os.getenv("MIGRATION_MODEL", "coding-glm-5-free"),
                         steps=14, knowledge_db=DEFAULT_DB)
        try:
            options={'run_id':job_id,'on_progress':lambda stage:self.update(job_id,stage=stage)}
            if resume: options['resume']=True
            self.runner(args, **options)
            result = run_result(self.folder(job_id))
            self.update(job_id, status=result["status"], result=result)
        except Exception as exc:
            logging.getLogger(__name__).exception("Migration job %s failed", job_id)
            self.update(job_id, status="failed", error=f"任务执行失败（{type(exc).__name__}）。", result={"error": f"任务执行失败（{type(exc).__name__}）。"})


def configured_env():
    candidates = (ROOT / ".env", ROOT.parent / "deer-flow" / ".env", ROOT.parent / ".env")
    return os.getenv("MIGRATION_ENV_FILE") or next((str(path) for path in candidates if path.is_file()), None)


async def home(request):
    return FileResponse(WEB / "index.html")


async def example(request):
    demo = ROOT / "fixtures" / "repository-demo"
    return JSONResponse({
        "question": f'检查 "{demo}"，将 packaging 从 21.3 升级到 22.0，修复发现的回归。'
    })


async def create_job(request):
    origin = request.headers.get("origin")
    if origin and origin != "http://" + request.headers.get("host", ""):
        return JSONResponse({"error": "请从本机迁移页面提交任务。"}, status_code=403)
    if request.headers.get("content-type", "").split(";", 1)[0] != "application/json":
        return JSONResponse({"error": "请以 JSON 提交任务。"}, status_code=415)
    try:
        payload = await request.json()
        task = task_options(payload)
    except (ValueError, OSError) as exc:
        message = "任务内容格式有误。" if isinstance(exc, json.JSONDecodeError) else str(exc)
        return JSONResponse({"error": message}, status_code=422)
    try:
        job, created = request.app.state.jobs.submit(task, request.headers.get('idempotency-key'))
    except ValueError as exc:
        return JSONResponse({'error':str(exc)},status_code=409)
    return JSONResponse(job, status_code=202 if created else 409)


async def show_job(request):
    job = request.app.state.jobs.get(request.path_params["job_id"])
    if not job:
        return JSONResponse({"error": "当前服务会话中没有找到该任务。"}, status_code=404)
    return JSONResponse(job)


async def resume_job(request):
    origin=request.headers.get('origin')
    if origin and origin!='http://'+request.headers.get('host',''):
        return JSONResponse({'error':'请从本机迁移页面恢复任务。'},status_code=403)
    try:
        return JSONResponse(request.app.state.jobs.resume(request.path_params['job_id']),status_code=202)
    except ValueError as exc:
        return JSONResponse({'error':str(exc)},status_code=409)


async def download(request):
    store = request.app.state.jobs
    job_id, name = request.path_params["job_id"], request.path_params["name"]
    job = store.get(job_id)
    if job and job["status"] in FINAL and name in FILE_NAMES:
        file = store.folder(job_id) / name
        if file.is_file():
            return FileResponse(file, filename=name)
    return JSONResponse({"error": "任务尚未生成该文件。"}, status_code=404)


def create_app(artifacts=None, runner=investigate):
    @asynccontextmanager
    async def lifespan(app):
        try: yield
        finally: await asyncio.to_thread(app.state.jobs.close)
    app = Starlette(routes=[
        Route("/", home), Route("/api/example", example),
        Route("/api/jobs", create_job, methods=["POST"]),
        Route("/api/jobs/{job_id}", show_job),
        Route("/api/jobs/{job_id}/resume", resume_job, methods=['POST']),
        Route("/api/jobs/{job_id}/files/{name}", download),
        Mount("/static", StaticFiles(directory=WEB)),
    ], middleware=[Middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])], lifespan=lifespan)
    app.state.jobs = JobStore(artifacts or ROOT / "artifacts", runner, configured_env())
    return app
