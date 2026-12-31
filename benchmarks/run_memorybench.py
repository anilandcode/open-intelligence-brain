#!/usr/bin/env python3
"""Run Open Brain on public memory benchmarks from Supermemory's memorybench.

memorybench (https://github.com/supermemoryai/memorybench, MIT) pins each
benchmark's upstream dataset by commit and sha256. This runner downloads the
same files at run time, verifies the same hashes, and plays them through Open
Brain the way a person would use it:

1. every benchmark unit (one LongMemEval question's haystack, or one LoCoMo
   conversation) gets a fresh, empty workspace in a throwaway SQLite database;
2. each chat session is captured oldest first through `POST /api/v1/sources`
   as a speaker-attributed transcript;
3. every proposal extraction produced is approved through
   `POST /api/v1/proposals/{id}/approve`, the only path to canonical knowledge;
4. each question is asked through `POST /api/v1/chat`, and `GET /api/v1/search`
   gives the ranked items used for evidence recall.

Gold answers and evidence labels are only read when scoring; they never reach
the workspace. By default the run is strict local: deterministic extraction,
keyword retrieval, quoted answers, no memory engine, chat model or embedder,
and no network call after the download. `--with-model` uses the configured
OpenAI-compatible model (`BRAIN_LLM_*`) and embedder (`BRAIN_EMBEDDING_*`)
instead; `--judge` additionally grades answers with the benchmarks' own LLM
judge prompts on that model.

    python benchmarks/run_memorybench.py longmemeval --per-type 2
    python benchmarks/run_memorybench.py locomo --conversations 1

Datasets keep their own licenses (LongMemEval: MIT; LoCoMo: CC BY-NC 4.0) and
are cached outside the repository. Nothing here is part of the default test run.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import string
import sys
import tempfile
import time
import urllib.request
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

DEFAULT_CACHE = Path(
    os.environ.get("OPEN_BRAIN_BENCH_CACHE")
    or Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    / "open-brain-memorybench"
)


@dataclass(frozen=True)
class Pin:
    """One upstream file, at the commit and sha256 memorybench pins it to."""

    name: str
    url: str
    sha256: str
    license: str


_LME = "https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned/resolve/98d7416c24c778c2fee6e6f3006e7a073259d48f/"
_LOCOMO = "https://raw.githubusercontent.com/snap-research/locomo/3eb6f2c585f5e1699204e3c3bdf7adc5c28cb376/"
PINS = {
    "longmemeval_s": Pin(
        "longmemeval_s_cleaned.json",
        _LME + "longmemeval_s_cleaned.json",
        "d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442",
        "MIT",
    ),
    "longmemeval_judge": Pin(
        "longmemeval_evaluate_qa.py",
        "https://raw.githubusercontent.com/xiaowu0162/LongMemEval/"
        "9e0b455f4ef0e2ab8f2e582289761153549043fc/src/evaluation/evaluate_qa.py",
        "ecce9c4c79dc89d99534ac17b383a5cbb5b9f0c69ee98adaf0684742e3d95251",
        "MIT",
    ),
    "locomo": Pin(
        "locomo10.json",
        _LOCOMO + "data/locomo10.json",
        "79fa87e90f04081343b8c8debecb80a9a6842b76a7aa537dc9fdf651ea698ff4",
        "CC BY-NC 4.0",
    ),
    "locomo_judge": Pin(
        "mem0_llm_judge.py",
        "https://raw.githubusercontent.com/mem0ai/mem0/"
        "aae5989e78a6188b3b047c104d960c9ad0927e75/evaluation/metrics/llm_judge.py",
        "ac2e242f6ea0b817ba1b229ff9e5271f6846b7b8a9aefa8a5a5a81ea58df3b3c",
        "Apache-2.0",
    ),
}


def fetch(pin: Pin, cache_dir: Path = DEFAULT_CACHE) -> Path:
    """The pinned file from the cache, downloading it once; refuses a hash mismatch."""
    path = Path(cache_dir) / pin.name
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_suffix(path.suffix + ".part")
        print(f"Downloading {pin.url}", file=sys.stderr)
        with (
            urllib.request.urlopen(pin.url, timeout=120) as response,
            open(partial, "wb") as out,
        ):
            shutil.copyfileobj(response, out)
        partial.replace(path)
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    if digest.hexdigest() != pin.sha256:
        raise ValueError(
            f"{path} has sha256 {digest.hexdigest()}, expected {pin.sha256}"
        )
    return path


# ---------------------------------------------------------------- datasets


@dataclass
class Session:
    date: str
    turns: list[tuple[str, str]]  # (speaker, text)
    label: str  # dataset's own id, used only to score evidence recall


@dataclass
class Question:
    qid: str
    text: str
    gold: str
    kind: str  # LongMemEval question type or LoCoMo category name
    evidence: set[str]  # session labels holding the answer; empty when unanswerable
    abstain: bool = False
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class Unit:
    key: str
    sessions: list[Session]
    questions: list[Question]


def _lme_date(value: str) -> datetime:
    return datetime.strptime(value.strip(), "%Y/%m/%d (%a) %H:%M")


def longmemeval_units(
    data: list[dict], per_type: int | None = None, limit: int | None = None
):
    """One unit per question: its haystack of sessions, oldest first.

    `per_type` keeps the first N questions of each type in dataset order, so a
    small sample still covers every type and is the same on every run.
    """
    taken: Counter[str] = Counter()
    units: list[Unit] = []
    for entry in data:
        kind = entry["question_type"]
        if per_type is not None and taken[kind] >= per_type:
            continue
        taken[kind] += 1
        rows = sorted(
            zip(
                entry["haystack_dates"],
                entry["haystack_session_ids"],
                entry["haystack_sessions"],
            ),
            key=lambda row: _lme_date(row[0]),
        )
        sessions = [
            Session(
                date=date,
                label=str(label),
                turns=[(turn["role"].capitalize(), turn["content"]) for turn in turns],
            )
            for date, label, turns in rows
        ]
        abstain = "_abs" in entry["question_id"]
        question = Question(
            qid=entry["question_id"],
            text=entry["question"],
            gold=str(entry["answer"]),
            kind=kind,
            evidence=set()
            if abstain
            else {str(s) for s in entry.get("answer_session_ids", [])},
            abstain=abstain,
            meta={"question_date": entry["question_date"]},
        )
        units.append(
            Unit(key=entry["question_id"], sessions=sessions, questions=[question])
        )
        if limit is not None and len(units) >= limit:
            break
    return units


LOCOMO_CATEGORIES = {
    1: "multi-hop",
    2: "temporal",
    3: "open-domain",
    4: "single-hop",
    5: "adversarial",
}


def locomo_units(
    data: list[dict], conversations: int | None = None, questions: int | None = None
) -> list[Unit]:
    """One unit per conversation, with every question asked about it."""
    units: list[Unit] = []
    for sample in data[:conversations] if conversations else data:
        conv = sample["conversation"]
        numbers = sorted(
            int(m.group(1))
            for key in conv
            if (m := re.fullmatch(r"session_(\d+)", key))
        )
        sessions = []
        for number in numbers:
            turns = []
            for turn in conv[f"session_{number}"]:
                text = turn.get("text", "")
                if turn.get("blip_caption"):
                    text = f"{text} [{turn['speaker']} shared a photo of {turn['blip_caption']}]"
                turns.append((turn["speaker"], text))
            sessions.append(
                Session(
                    date=conv[f"session_{number}_date_time"],
                    turns=turns,
                    label=f"S{number}",
                )
            )
        qs = []
        for index, qa in enumerate(
            sample["qa"][:questions] if questions else sample["qa"]
        ):
            category = int(qa["category"])
            evidence = set()
            for ref in qa.get("evidence", []):
                for m in re.finditer(r"D(\d+):", str(ref)):
                    evidence.add(f"S{m.group(1)}")
            qs.append(
                Question(
                    qid=f"{sample['sample_id']}-q{index}",
                    text=qa["question"],
                    gold=str(qa.get("answer", qa.get("adversarial_answer", ""))),
                    kind=LOCOMO_CATEGORIES[category],
                    evidence=set() if category == 5 else evidence,
                    abstain=category == 5,
                    meta={"category": category},
                )
            )
        units.append(
            Unit(key=str(sample["sample_id"]), sessions=sessions, questions=qs)
        )
    return units


# ---------------------------------------------------------------- scoring

try:  # LoCoMo's evaluation.py stems with NLTK's Porter stemmer.
    from nltk.stem import PorterStemmer

    _stem = PorterStemmer().stem
    STEMMING = True
except ImportError:  # pragma: no cover - depends on the optional bench extra
    STEMMING = False

    def _stem(word: str) -> str:
        return word


def normalize_answer(text: str) -> str:
    """LoCoMo's `normalize_answer` (task_eval/evaluation.py at the pinned commit)."""
    text = text.replace(",", "").lower()
    text = "".join(ch for ch in text if ch not in set(string.punctuation))
    text = re.sub(r"\b(a|an|the|and)\b", " ", text)
    return " ".join(text.split())


def f1_score(prediction: str, gold: str) -> float:
    pred = [_stem(w) for w in normalize_answer(prediction).split()]
    truth = [_stem(w) for w in normalize_answer(gold).split()]
    same = sum((Counter(pred) & Counter(truth)).values())
    if same == 0:
        return 0.0
    precision, recall = same / len(pred), same / len(truth)
    return 2 * precision * recall / (precision + recall)


def locomo_f1(prediction: str, gold: str, category: int) -> float:
    """LoCoMo's per-category scoring from `eval_question_answering`."""
    if category == 5:
        lowered = prediction.lower()
        return float(
            "no information available" in lowered or "not mentioned" in lowered
        )
    if category == 3:
        gold = gold.split(";")[0].strip()
    if category == 1:
        preds = [p.strip() for p in prediction.split(",")]
        golds = [g.strip() for g in gold.split(",")]
        return sum(max(f1_score(p, g) for p in preds) for g in golds) / len(golds)
    return f1_score(prediction, gold)


def gold_recall(prediction: str, gold: str) -> float:
    """Share of the gold answer's normalised tokens present in the prediction."""
    truth = [_stem(w) for w in normalize_answer(gold).split()]
    if not truth:
        return 0.0
    pred = {_stem(w) for w in normalize_answer(prediction).split()}
    return sum(1 for w in truth if w in pred) / len(truth)


# Open Brain abstains instead of answering; LoCoMo's adversarial check and the
# benchmarks' judges read an abstention as this sentence.
ABSTAIN_TEXT = "Not mentioned."


def _extract_def(path: Path, name: str) -> str:
    """Source of one top-level function or assignment from a pinned upstream file."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        targets = [
            t.id for t in getattr(node, "targets", []) if isinstance(t, ast.Name)
        ]
        if getattr(node, "name", None) == name or name in targets:
            return ast.get_source_segment(path.read_text(encoding="utf-8"), node) or ""
    raise ValueError(f"{name} not found in {path}")


class Judge:
    """The benchmarks' own LLM-judge prompts, sent to the configured chat model."""

    def __init__(self, cache_dir: Path, complete: Callable[[str], str] | None = None):
        lme = fetch(PINS["longmemeval_judge"], cache_dir)
        namespace: dict[str, Any] = {}
        exec(_extract_def(lme, "get_anscheck_prompt"), namespace)  # noqa: S102 - pinned by sha256
        self._anscheck = namespace["get_anscheck_prompt"]
        mem0 = fetch(PINS["locomo_judge"], cache_dir)
        self._accuracy_prompt = ast.literal_eval(
            _extract_def(mem0, "ACCURACY_PROMPT").split("=", 1)[1].strip()
        )
        self.complete = complete or _configured_completion()

    def longmemeval(self, q: Question, hypothesis: str) -> bool:
        prompt = self._anscheck(
            q.kind, q.text, q.gold, hypothesis, abstention=q.abstain
        )
        return "yes" in self.complete(prompt).strip().lower()

    def locomo(self, q: Question, hypothesis: str) -> bool:
        reply = self.complete(
            self._accuracy_prompt.format(
                question=q.text, gold_answer=q.gold, generated_answer=hypothesis
            )
        )
        match = re.search(r'"label"\s*:\s*"(\w+)"', reply)
        label = (
            match.group(1)
            if match
            else reply.strip().split()[-1]
            if reply.strip()
            else ""
        )
        return label.strip().upper() == "CORRECT"


def _configured_completion() -> Callable[[str], str]:
    import httpx
    from brain.config import get_settings

    settings = get_settings()
    if not settings.llm_base_url.strip():
        raise SystemExit(
            "--judge needs BRAIN_LLM_BASE_URL (and usually BRAIN_LLM_API_KEY)"
        )
    base = settings.llm_base_url.rstrip("/")
    headers = (
        {"Authorization": f"Bearer {settings.llm_api_key}"}
        if settings.llm_api_key
        else {}
    )

    def complete(prompt: str) -> str:
        response = httpx.post(
            f"{base}/chat/completions",
            headers=headers,
            json={
                "model": settings.llm_model,
                "temperature": 0,
                "messages": [{"role": "user", "content": prompt}],
            },
            timeout=max(settings.llm_timeout, 60.0),
        )
        response.raise_for_status()
        return response.json()["choices"][0]["message"]["content"] or ""

    return complete


# ---------------------------------------------------------------- running


def configure_environment(
    db_dir: str, *, with_model: bool = False, max_proposals: int | None = None
) -> str:
    """Point Open Brain at a throwaway database; call before importing `brain`.

    Returns the owner token for the run. The hosted Supermemory engine is
    always off: this measures Open Brain, not the engine it can delegate to.
    """
    token = secrets.token_urlsafe(32)
    os.environ.update(
        {
            "BRAIN_DATABASE_URL": f"sqlite:///{db_dir}/memorybench.db",
            "BRAIN_OWNER_TOKEN": token,
            "BRAIN_SEED_DEMO": "false",
            "BRAIN_RATE_LIMIT_ENABLED": "false",
            "BRAIN_VAULT_KEY_FILE": "",
            "BRAIN_SUPERMEMORY_API_KEY": "",
            "BRAIN_STRICT_LOCAL": "false" if with_model else "true",
        }
    )
    if not with_model:
        os.environ["BRAIN_EMBEDDING_BASE_URL"] = ""
    if max_proposals is not None:
        os.environ["BRAIN_MAX_PROPOSALS_PER_VERSION"] = str(max_proposals)
        os.environ["BRAIN_LLM_MAX_CLAIMS_PER_VERSION"] = str(max_proposals)
    return token


MAX_SOURCE_CHARS = 90_000


def session_sources(session: Session, number: int) -> list[dict[str, Any]]:
    """A session as transcript sources: one "Speaker: text" line per turn."""
    lines = []
    for speaker, text in session.turns:
        text = re.sub(r"\s+", " ", text).strip()
        if text:
            lines.append(f"{speaker}: {text}")
    parts: list[list[str]] = [[]]
    size = 0
    for line in lines:
        line = line[:MAX_SOURCE_CHARS]
        if parts[-1] and size + len(line) + 1 > MAX_SOURCE_CHARS:
            parts.append([])
            size = 0
        parts[-1].append(line)
        size += len(line) + 1
    title = f"Session {number} ({session.date})"
    sources = []
    for index, part in enumerate(parts, start=1):
        content = "\n".join(part)
        if len(content) < 20:
            continue
        suffix = f" part {index}" if len(parts) > 1 else ""
        sources.append(
            {
                "title": f"{title}{suffix}"[:240],
                "kind": "transcript",
                "sensitivity": "private",
                "content": content,
            }
        )
    return sources


class BrainClient:
    """In-process HTTP calls to the Brain API, scoped to one workspace."""

    def __init__(self, client: Any, token: str):
        self.client = client
        self.token = token
        self.workspace: str | None = None

    def call(self, method: str, path: str, **kwargs: Any) -> Any:
        headers = {"X-Brain-Token": self.token}
        if self.workspace:
            headers["X-Brain-Workspace"] = self.workspace
        response = self.client.request(method, path, headers=headers, **kwargs)
        if response.status_code >= 400:
            raise RuntimeError(
                f"{method} {path}: {response.status_code} {response.text[:300]}"
            )
        return response.json()

    def fresh_workspace(self, key: str) -> str:
        # Created while scoped to the previous workspace (or none, the first time):
        # once the owner reaches several workspaces every call must name one.
        digest = hashlib.sha256(key.encode()).hexdigest()[:10]
        slug = (
            f"bench-{re.sub(r'[^a-z0-9]+', '-', key.lower()).strip('-')[:40]}-{digest}"
        )
        self.call(
            "POST",
            "/api/v1/workspaces",
            json={"slug": slug, "name": f"memorybench {key}"},
        )
        self.workspace = slug
        return slug


@dataclass
class IngestStats:
    sessions: int = 0
    sources: int = 0
    proposals: int = 0
    approved: int = 0
    approval_conflicts: int = 0
    seconds: float = 0.0


def ingest(brain: BrainClient, unit: Unit) -> tuple[dict[str, str], IngestStats]:
    """Capture every session and approve its proposals; returns source id -> session label."""
    stats = IngestStats()
    started = time.monotonic()
    source_session: dict[str, str] = {}
    for number, session in enumerate(unit.sessions, start=1):
        stats.sessions += 1
        for payload in session_sources(session, number):
            try:
                source = brain.call("POST", "/api/v1/sources", json=payload)
            except RuntimeError as exc:
                if "already exists" in str(exc) or ": 409 " in str(exc):
                    continue  # a session repeated verbatim in the haystack
                raise
            stats.sources += 1
            source_session[source["id"]] = session.label
            pending = [
                p
                for p in brain.call(
                    "GET", "/api/v1/proposals", params={"status": "proposed"}
                )
                if p["source_id"] == source["id"]
            ]
            stats.proposals += len(pending)
            for proposal in pending:
                try:
                    brain.call(
                        "POST", f"/api/v1/proposals/{proposal['id']}/approve", json={}
                    )
                    stats.approved += 1
                except RuntimeError:
                    stats.approval_conflicts += 1
    stats.seconds = round(time.monotonic() - started, 1)
    return source_session, stats


@dataclass
class Result:
    qid: str
    kind: str
    question: str
    gold: str
    answer: str
    grounded: bool
    abstain_expected: bool
    hit_rank: int | None  # 1-based rank of the first item from an evidence session
    cited_evidence: bool
    score: float  # LoCoMo token F1, or gold-token recall for LongMemEval
    judged: bool | None = None


SEARCH_K = 10


def ask(
    brain: BrainClient, question: Question, source_session: dict[str, str]
) -> tuple[str, bool, int | None, bool]:
    reply = brain.call("POST", "/api/v1/chat", json={"question": question.text[:2000]})
    ranked = brain.call(
        "GET", "/api/v1/search", params={"q": question.text, "limit": SEARCH_K}
    )
    rank = next(
        (
            i
            for i, item in enumerate(ranked, start=1)
            if source_session.get(item["source_id"]) in question.evidence
        ),
        None,
    )
    cited = any(
        source_session.get(c["source_id"]) in question.evidence
        for c in reply["citations"]
    )
    answer = reply["answer"] if reply["grounded"] else ABSTAIN_TEXT
    return answer, bool(reply["grounded"]), rank, cited


def _share(part: float, whole: int) -> float | None:
    return round(part / whole, 3) if whole else None


def summarize(benchmark: str, results: list[Result]) -> dict[str, Any]:
    def block(rows: list[Result]) -> dict[str, Any]:
        answerable = [r for r in rows if not r.abstain_expected]
        unanswerable = [r for r in rows if r.abstain_expected]
        out: dict[str, Any] = {
            "questions": len(rows),
            "answerable": len(answerable),
            "answered": _share(sum(r.grounded for r in answerable), len(answerable)),
            "evidence_recall_at_5": _share(
                sum(r.hit_rank is not None and r.hit_rank <= 5 for r in answerable),
                len(answerable),
            ),
            f"evidence_recall_at_{SEARCH_K}": _share(
                sum(r.hit_rank is not None for r in answerable), len(answerable)
            ),
            "cited_evidence": _share(
                sum(r.cited_evidence for r in answerable), len(answerable)
            ),
            "abstained_correctly": _share(
                sum(not r.grounded for r in unanswerable), len(unanswerable)
            ),
        }
        if benchmark == "locomo":
            out["f1"] = _share(sum(r.score for r in rows), len(rows))
            scored = [r for r in rows if r.kind != "adversarial"]
            out["f1_categories_1_4"] = _share(sum(r.score for r in scored), len(scored))
        else:
            out["gold_token_recall"] = _share(
                sum(r.score for r in answerable), len(answerable)
            )
        judged = [r for r in rows if r.judged is not None]
        if judged:
            out["judge_accuracy"] = _share(
                sum(bool(r.judged) for r in judged), len(judged)
            )
        return out

    kinds = list(dict.fromkeys(r.kind for r in results))
    return {
        "overall": block(results),
        "by_kind": {k: block([r for r in results if r.kind == k]) for k in kinds},
    }


def run(
    benchmark: str,
    units: list[Unit],
    *,
    token: str,
    judge: Judge | None = None,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    from brain.config import get_settings
    from brain.embeddings import get_embedder
    from brain.main import app
    from fastapi.testclient import TestClient

    results: list[Result] = []
    ingests: list[dict[str, Any]] = []
    with TestClient(app) as client:
        brain = BrainClient(client, token)
        for index, unit in enumerate(units, start=1):
            brain.fresh_workspace(unit.key)
            source_session, stats = ingest(brain, unit)
            ingests.append({"unit": unit.key, **stats.__dict__})
            for q in unit.questions:
                answer, grounded, rank, cited = ask(brain, q, source_session)
                if benchmark == "locomo":
                    score = locomo_f1(answer, q.gold, q.meta["category"])
                else:
                    score = 0.0 if q.abstain else gold_recall(answer, q.gold)
                judged = None
                if judge is not None:
                    if benchmark == "locomo":
                        judged = judge.locomo(q, answer) if not q.abstain else None
                    else:
                        judged = judge.longmemeval(q, answer)
                results.append(
                    Result(
                        q.qid,
                        q.kind,
                        q.text,
                        q.gold,
                        answer,
                        grounded,
                        q.abstain,
                        rank,
                        cited,
                        score,
                        judged,
                    )
                )
            if progress:
                progress(
                    f"[{index}/{len(units)}] {unit.key}: {stats.sessions} sessions, "
                    f"{stats.approved} approved in {stats.seconds}s, {len(unit.questions)} questions"
                )
    settings = get_settings()
    embedder = get_embedder()
    return {
        "benchmark": benchmark,
        "config": {
            "strict_local": settings.strict_local,
            "chat_model": None
            if settings.strict_local or not settings.llm_base_url
            else settings.llm_model,
            "embedding_model": embedder.model if embedder is not None else None,
            "max_proposals_per_version": settings.max_proposals_per_version,
            "porter_stemming": STEMMING,
            "judge": bool(judge),
        },
        "units": len(units),
        "summary": summarize(benchmark, results),
        "ingest": {
            "sessions": sum(i["sessions"] for i in ingests),
            "approved": sum(i["approved"] for i in ingests),
            "approval_conflicts": sum(i["approval_conflicts"] for i in ingests),
            "seconds": round(sum(i["seconds"] for i in ingests), 1),
        },
        "results": [r.__dict__ for r in results],
    }


def render_markdown(report: dict[str, Any]) -> str:
    cols = [k for k in report["summary"]["overall"] if k not in ("answerable",)]
    lines = [
        f"### {report['benchmark']} ({report['units']} units)",
        "",
        "| Slice | " + " | ".join(cols) + " |",
        "| --- |" + " --- |" * len(cols),
    ]
    rows: Iterable[tuple[str, dict]] = [("overall", report["summary"]["overall"])]
    rows = [*rows, *report["summary"]["by_kind"].items()]
    for name, row in rows:
        lines.append(f"| {name} | " + " | ".join(str(row.get(c)) for c in cols) + " |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("benchmark", choices=["longmemeval", "locomo"])
    parser.add_argument(
        "--per-type", type=int, help="LongMemEval: first N questions per type"
    )
    parser.add_argument("--limit", type=int, help="LongMemEval: at most N questions")
    parser.add_argument(
        "--conversations", type=int, help="LoCoMo: first N conversations"
    )
    parser.add_argument(
        "--questions", type=int, help="LoCoMo: first N questions per conversation"
    )
    parser.add_argument(
        "--with-model", action="store_true", help="use BRAIN_LLM_* / BRAIN_EMBEDDING_*"
    )
    parser.add_argument(
        "--judge", action="store_true", help="grade with the LLM judge (needs a model)"
    )
    parser.add_argument(
        "--max-proposals", type=int, help="proposals kept per source (0 = no cap)"
    )
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE)
    parser.add_argument("--json", type=Path, help="write the full report here")
    parser.add_argument("--markdown", type=Path, help="write the summary table here")
    args = parser.parse_args(argv)
    if args.judge and not args.with_model:
        parser.error("--judge uses the configured model; pass --with-model as well")

    if args.benchmark == "longmemeval":
        pin = PINS["longmemeval_s"]
        data = json.loads(fetch(pin, args.cache_dir).read_text(encoding="utf-8"))
        units = longmemeval_units(data, per_type=args.per_type, limit=args.limit)
    else:
        data = json.loads(
            fetch(PINS["locomo"], args.cache_dir).read_text(encoding="utf-8")
        )
        units = locomo_units(
            data, conversations=args.conversations, questions=args.questions
        )
    logging.disable(logging.INFO)  # per-request access logs
    db_dir = tempfile.mkdtemp(prefix="open_brain_memorybench_")
    try:
        token = configure_environment(
            db_dir, with_model=args.with_model, max_proposals=args.max_proposals
        )
        judge = Judge(args.cache_dir) if args.judge else None
        report = run(
            args.benchmark,
            units,
            token=token,
            judge=judge,
            progress=lambda line: print(line, file=sys.stderr),
        )
    finally:
        shutil.rmtree(db_dir, ignore_errors=True)
    if args.json:
        args.json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if args.markdown:
        args.markdown.write_text(render_markdown(report), encoding="utf-8")
    print(
        json.dumps(
            {
                k: report[k]
                for k in ("benchmark", "config", "units", "ingest", "summary")
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
