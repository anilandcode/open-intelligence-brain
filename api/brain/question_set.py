"""Fixed question sets that measure retrieval and answers before a change ships.

A set is a small fictional knowledge base (documents whose sentences are the
facts) and questions about it, stored in `eval_sets/<name>.json`. Loading a
set captures each document through the sources API and approves the proposal
for every fact through the approval endpoint, then records the questions as
`eval_questions` so `answer_eval.run_eval` scores them exactly as it scores a
real workspace.

Every question has a kind: `keyword` reuses the fact's wording,
`paraphrase` does not, and `unrelated` and `near_miss` must abstain.

    python -m brain.question_set [name] [--json PATH] [--markdown PATH]

The command runs against a throwaway SQLite database in strict local mode, with
no memory engine, hosted model or embedding provider, so the numbers measure
the default keyword path and never touch a real Brain or a hosted service.
"""

from __future__ import annotations

import json
import os
import secrets
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

    from .answer_eval import QuestionResult

SETS_DIR = Path(__file__).with_name("eval_sets")
KINDS = ("keyword", "paraphrase", "unrelated", "near_miss")


def read_set(name: str = "baseline") -> dict[str, Any]:
    return json.loads((SETS_DIR / f"{name}.json").read_text(encoding="utf-8"))


def check_set(data: dict[str, Any]) -> list[str]:
    """Problems that would make a set's numbers meaningless; empty when sound."""
    problems: list[str] = []
    facts: dict[str, str] = {}
    for doc in data["documents"]:
        for key, statement in doc["facts"].items():
            if key in facts:
                problems.append(f"duplicate fact key {key}")
            facts[key] = statement
    seen: set[str] = set()
    for item in data["questions"]:
        question = item["question"]
        if question in seen:
            problems.append(f"duplicate question {question!r}")
        seen.add(question)
        if item.get("kind") not in KINDS:
            problems.append(f"unknown kind for {question!r}")
        expected = item.get("expect", [])
        if bool(item.get("abstain")) == bool(expected):
            problems.append(f"{question!r} must either expect facts or abstain")
        problems += [f"{question!r} expects unknown fact {k}" for k in expected if k not in facts]
    return problems


def load_set(client: TestClient, headers: dict[str, str], data: dict[str, Any]) -> dict[str, str]:
    """Capture and approve a set's facts, then add its questions, all over the API.

    Sources go through `POST /api/v1/sources`, every fact is approved through
    the approval endpoint and questions through `POST /api/v1/eval/questions`,
    so the set reaches canonical knowledge the only way a real Brain allows.
    Returns the question id -> kind map. Raises if a fact does not come out of
    extraction as its own proposal, since the set would then test nothing.
    """
    problems = check_set(data)
    if problems:
        raise ValueError("; ".join(problems))

    def call(method: str, path: str, **kwargs: Any) -> Any:
        response = client.request(method, path, headers=headers, **kwargs)
        if response.status_code >= 400:
            raise RuntimeError(f"{method} {path} failed: {response.status_code} {response.text}")
        return response.json()

    knowledge_ids: dict[str, str] = {}
    for doc in data["documents"]:
        facts: dict[str, str] = doc["facts"]
        source = call(
            "POST",
            "/api/v1/sources",
            json={
                "title": doc["title"],
                "kind": doc.get("kind", "note"),
                "sensitivity": doc.get("sensitivity", "internal"),
                "content": " ".join(facts.values()),
            },
        )
        proposals = {
            proposal["statement"]: proposal["id"]
            for proposal in call("GET", "/api/v1/proposals", params={"status": "proposed"})
            if proposal["source_id"] == source["id"]
        }
        for key, statement in facts.items():
            proposal_id = proposals.get(statement)
            if proposal_id is None:
                raise ValueError(f"Fact {key} did not become a proposal")
            approved = call("POST", f"/api/v1/proposals/{proposal_id}/approve", json={})
            knowledge_ids[key] = approved["id"]
    kinds: dict[str, str] = {}
    for item in data["questions"]:
        row = call(
            "POST",
            "/api/v1/eval/questions",
            json={
                "question": item["question"],
                "expected_ids": [knowledge_ids[k] for k in item.get("expect", [])],
                "expect_abstain": bool(item.get("abstain")),
                "note": item["kind"],
            },
        )
        kinds[row["id"]] = item["kind"]
    return kinds


def build_report(
    name: str, summary: dict, results: list[QuestionResult], kinds: dict[str, str]
) -> dict[str, Any]:
    totals: Counter[str] = Counter()
    passed: Counter[str] = Counter()
    for result in results:
        totals[kinds[result.id]] += 1
        passed[kinds[result.id]] += result.passed
    by_kind = {
        kind: {
            "questions": totals[kind],
            "passed": passed[kind],
            "pass_rate": round(passed[kind] / totals[kind], 3) if totals[kind] else None,
        }
        for kind in KINDS
    }
    misses = [
        {"kind": kinds[r.id], "question": r.question, "reason": r.reason, "hit_rank": r.hit_rank}
        for r in sorted(results, key=lambda r: (KINDS.index(kinds[r.id]), r.question))
        if not r.passed
    ]
    return {"set": name, "summary": summary, "by_kind": by_kind, "misses": misses}


def render_markdown(report: dict[str, Any]) -> str:
    summary = report["summary"]
    recall_key = next(key for key in summary if key.startswith("recall_at_"))
    k = recall_key.removeprefix("recall_at_")
    name = report["set"]
    lines = [
        f"# Answer evaluation: {name}",
        "",
        f"Generated by `python -m brain.question_set {name} --markdown ../docs/eval/{name}.md "
        f"--json ../docs/eval/{name}.json` from `api/`. Keyword retrieval on SQLite, "
        "no hosted model and no embeddings.",
        "",
        "| Measure | Value |",
        "| --- | --- |",
        f"| Questions | {summary['questions']} |",
        f"| Pass rate | {summary['passed']}/{summary['questions']} ({summary['pass_rate']}) |",
        f"| Recall@{k} (answerable) | {summary[recall_key]} |",
        f"| MRR (answerable) | {summary['mrr']} |",
        f"| Answered correctly | {summary['answered_correctly']}/{summary['answerable']} |",
        f"| Abstained correctly | {summary['abstained_correctly']}/"
        f"{summary['abstain_questions']} |",
        f"| False answers | {summary['false_answers']} |",
        "",
        "| Kind | Passed | Pass rate |",
        "| --- | --- | --- |",
    ]
    for kind, row in report["by_kind"].items():
        lines.append(f"| {kind} | {row['passed']}/{row['questions']} | {row['pass_rate']} |")
    lines += ["", "## Misses", "", "| Kind | Question | Reason |", "| --- | --- | --- |"]
    for miss in report["misses"]:
        question = miss["question"].replace("|", "\\|")
        lines.append(f"| {miss['kind']} | {question} | {miss['reason']} |")
    return "\n".join(lines) + "\n"


def run_set(
    client: TestClient, headers: dict[str, str], workspace_id: str, name: str = "baseline"
) -> dict[str, Any]:
    """Load a set into an empty workspace and score it with every hosted path off.

    Strict local mode is forced for the run, so capture uses the deterministic
    extractor and no configured memory engine, chat model or embedder is ever
    called, whatever the settings say.
    """
    from .access import ReadScope
    from .answer_eval import run_eval
    from .config import get_settings
    from .database import SessionLocal
    from .embeddings import reset_embedder, set_embedder
    from .llm import reset_chat_model, set_chat_model

    settings = get_settings()
    strict = settings.strict_local
    settings.strict_local = True
    set_chat_model(None)
    set_embedder(None)
    try:
        kinds = load_set(client, headers, read_set(name))
        with SessionLocal() as db:
            summary, results = run_eval(db, ReadScope(workspace_id, "owner"))
    finally:
        settings.strict_local = strict
        reset_chat_model()
        reset_embedder()
    return build_report(name, summary, results, kinds)


def main(argv: list[str] | None = None) -> int:
    args = list(argv if argv is not None else sys.argv[1:])
    outputs: dict[str, str] = {}
    for flag in ("--json", "--markdown"):
        if flag in args:
            index = args.index(flag)
            outputs[flag] = args[index + 1]
            del args[index : index + 2]
    name = args[0] if args else "baseline"
    # Set before the database module is imported, so nothing reaches a real Brain.
    temp_dir = tempfile.mkdtemp(prefix="open_brain_eval_")
    os.environ["BRAIN_DATABASE_URL"] = f"sqlite:///{temp_dir}/eval.db"
    os.environ["BRAIN_SEED_DEMO"] = "false"
    os.environ["BRAIN_STRICT_LOCAL"] = "true"
    os.environ["BRAIN_RATE_LIMIT_ENABLED"] = "false"
    token = secrets.token_urlsafe(32)
    os.environ["BRAIN_OWNER_TOKEN"] = token

    from fastapi.testclient import TestClient

    from .access import ensure_default_workspace
    from .database import SessionLocal
    from .main import app

    with TestClient(app, base_url="http://localhost") as client:
        with SessionLocal() as db:
            workspace_id = ensure_default_workspace(db).id
            db.commit()
        report = run_set(client, {"X-Brain-Token": token}, workspace_id, name)
    if "--json" in outputs:
        Path(outputs["--json"]).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if "--markdown" in outputs:
        Path(outputs["--markdown"]).write_text(render_markdown(report), encoding="utf-8")
    print(json.dumps({"summary": report["summary"], "by_kind": report["by_kind"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
