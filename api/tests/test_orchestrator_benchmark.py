"""Phase 3 exit gate: the pipeline beats the single-agent baseline on held-out tasks."""

import importlib.util
from pathlib import Path

BENCHMARK = Path(__file__).resolve().parents[2] / "benchmarks/run_orchestrator_benchmark.py"


def test_pipeline_beats_single_agent_baseline_on_held_out_tasks(client):
    spec = importlib.util.spec_from_file_location("run_orchestrator_benchmark", BENCHMARK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    result = module.run_benchmark()
    assert result["tasks"] == 10
    assert result["pipeline_passed"] > result["baseline_passed"]
    # The pipeline never does worse than the baseline on any single task.
    assert all(row["pipeline"] or not row["baseline"] for row in result["rows"])
