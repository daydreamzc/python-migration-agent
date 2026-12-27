import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest

from starlette.testclient import TestClient

from migration_web import create_app, task_options


class WebMigrationTests(unittest.TestCase):
    def test_retrieval_and_team_options_are_validated(self):
        payload = {"question": "https://github.com/pallets/itsdangerous packaging 从 21.3 升级到 22.0",
                   "retrieval": "hybrid", "team": True}
        parsed = task_options(payload)
        self.assertEqual(parsed["retrieval"], "hybrid")
        self.assertIs(parsed["team"], True)
        with self.assertRaises(ValueError):
            task_options({**payload, "team": "true"})
        with self.assertRaises(ValueError):
            task_options({**payload, "retrieval": "unknown"})

    def test_extracts_question_and_uses_explicit_overrides(self):
        question = "检查 https://github.com/pallets/itsdangerous，把 packaging 从 24.2 升级到 25.0。"
        parsed = task_options({"question": question, "new": "26.0"})
        self.assertEqual(parsed, {"source": "https://github.com/pallets/itsdangerous",
                                  "dependency": "packaging", "old": "24.2", "new": "26.0"})

    def test_runs_background_job_and_serves_allowed_reports(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            started, release = Event(), Event()

            def runner(args, *, run_id, on_progress):
                self.assertEqual(args.source, str(root.resolve()))
                on_progress("build_old")
                started.set()
                release.wait(3)
                folder = root / f"repository-{run_id}"
                folder.mkdir()
                (folder / "repository-report.json").write_text(
                    json.dumps({"status": "no_regression"}), encoding="utf-8"
                )

            app = create_app(root, runner)
            with TestClient(app, base_url="http://127.0.0.1:8014") as client:
                self.assertIn("Python 依赖迁移 Agent", client.get("/").text)
                self.assertEqual(client.get("/static/migration.js").status_code, 200)
                self.assertEqual(client.post("/api/jobs", json={"question": "这次升级准备好了吗"}).status_code, 422)
                payload = {"question": f'检查 "{root}"，将 packaging 从 21.3 升级到 22.0。'}
                self.assertEqual(client.post("/api/jobs", json=payload,
                                             headers={"Origin": "https://foreign.example"}).status_code, 403)
                queued = client.post("/api/jobs", json=payload)
                self.assertEqual(queued.status_code, 202)
                job_id = queued.json()["id"]
                url = f"/api/jobs/{job_id}"
                self.assertTrue(started.wait(3))
                self.assertEqual(client.get(url).json()["stage"], "build_old")
                self.assertEqual(client.post("/api/jobs", json=payload).status_code, 409)
                release.set()
                deadline = monotonic() + 3
                while monotonic() < deadline:
                    if client.get(url).json()["status"] == "no_regression":
                        break
                    sleep(.02)
                self.assertEqual(client.get(url).json()["status"], "no_regression")
                self.assertEqual(client.get(url + "/files/repository-report.json").status_code, 200)
                self.assertEqual(client.get(url + "/files/original").status_code, 404)
            app.state.jobs.pool.shutdown()
