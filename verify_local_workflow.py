"""Real Docker/pytest and embedding integration with an explicit scripted decision fixture.

This validates execution, not LLM decision quality. No .env file or external chat
service is used. The small repository-demo is the project's own public example.
"""

from argparse import Namespace
import json
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from migration_knowledge import DEFAULT_DB
from repository_migration import investigate


class ScriptedWorkflowFixture:
    name = "scripted-workflow-fixture-not-a-real-llm"

    def __init__(self, source):
        self.original = (source / "catalog.py").read_text(encoding="utf-8")
        self.repair_turn = 0

    def decide(self, messages):
        if "independent source-review agent" in messages[0]["content"]:
            if len(messages) == 2:
                action = {"action": "read", "path": "catalog.py", "start": 1}
            else:
                action = {"action": "approve", "summary": "Scripted wiring check of valid version inputs only"}
        else:
            self.repair_turn += 1
            if self.repair_turn == 1:
                action = {"action": "retrieve", "query": "packaging LegacyVersion removed"}
            elif self.repair_turn == 2:
                action = {"action": "read", "path": "catalog.py", "start": 1}
            else:
                action = {"action": "edit", "path": "catalog.py", "old": self.original,
                          "new": self.original.replace("LegacyVersion", "Version"),
                          "reason": "Explicit fixture edit for the integration wiring check"}
        return json.dumps(action), self.name, {"total_tokens": 0}


def main():
    root = Path(__file__).resolve().parent
    source = root / "fixtures" / "repository-demo"
    args = Namespace(source=str(source), dependency="packaging", old="21.3", new="22.0", extra=[],
                     test_requirement=[], test_path=[], timeout=180, steps=8, env_file=None,
                     model=ScriptedWorkflowFixture.name, knowledge_db=DEFAULT_DB, retrieval="hybrid",
                     team=True, review_steps=5, team_rounds=2)
    run_id = "rag-team-local-" + uuid4().hex[:10]
    with patch("repository_migration.Model", return_value=ScriptedWorkflowFixture(source)):
        passed = investigate(args, run_id=run_id)
    folder = root / "artifacts" / ("repository-" + run_id)
    report = json.loads((folder / "report.json").read_text(encoding="utf-8"))
    result = {"passed": passed, "scope": "scripted decisions; real MCP, neural embeddings, Docker and pytest",
              "external_chat_calls": 0, "artifact": str(folder),
              "review_status": report.get("team", {}).get("status"),
              "retrieval_modes": [row["retrieval"]["mode"] for row in report.get("knowledge", {}).get("retrievals", [])
                                  if "retrieval" in row],
              "independent_acceptance": report.get("acceptance")}
    (root / ".migration" / "local-workflow-validation.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
