"""
rubric.py
---------
Regression rubric for the 3-stage Eval-on-Span pipeline.

Scores are intentionally simple:
  3 = High
  2 = Mid
  1 = Low
  0 = No Score / failing / not instrumented

This is not meant to replace the per-stage evals. It is the change-management
layer above them: after each prompt/code/data change, compare the new aggregate
rubric against the previous run and avoid shipping regressions.
"""

from __future__ import annotations

import argparse
import ast
import glob
import json
import os
from collections import Counter
from statistics import mean
from typing import Any


LABELS = {3: "High", 2: "Mid", 1: "Low", 0: "No Score"}
STAGES = ("extract", "normalize", "score")
_PKG_DIR = os.path.dirname(os.path.abspath(__file__))


def _score_ratio(value: float, high: float, mid: float, low: float) -> int:
    if value >= high:
        return 3
    if value >= mid:
        return 2
    if value >= low:
        return 1
    return 0


def _eval_scores(results: list[dict[str, Any]]) -> list[int]:
    scores = []
    for result in results:
        for stage in STAGES:
            ev = result.get("stage_evals", {}).get(stage)
            if isinstance(ev, dict) and "score" in ev:
                scores.append(int(ev["score"]))
    return scores


def _has_required_stage_outputs(result: dict[str, Any]) -> bool:
    stages = result.get("stages", {})
    return all(isinstance(stages.get(stage), dict)
               and not stages[stage].get("_parse_error")
               for stage in STAGES)


def _maintainability_score(pkg_dir: str = _PKG_DIR) -> int:
    """Earn (not assert) a maintainability score from the source itself.

    Deterministic, code-eval style: measure module-docstring coverage and
    function return-type-hint coverage across the package. This keeps the
    rubric honest -- the score moves only if the code's readability actually
    moves.
    """
    files = [f for f in glob.glob(os.path.join(pkg_dir, "*.py"))
             if os.path.basename(f) != "__init__.py"]
    if not files:
        return 0
    module_doc = 0
    total_fn = 0
    typed_fn = 0
    for path in files:
        try:
            tree = ast.parse(open(path).read())
        except Exception:
            continue
        if ast.get_docstring(tree):
            module_doc += 1
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                total_fn += 1
                if node.returns is not None:
                    typed_fn += 1
    doc_ratio = module_doc / len(files)
    type_ratio = (typed_fn / total_fn) if total_fn else 0
    coverage = mean([doc_ratio, type_ratio])
    return _score_ratio(coverage, 0.90, 0.70, 0.40)


def _avg_metric(results: list[dict[str, Any]], field: str) -> float | None:
    vals = []
    for result in results:
        for metrics in (result.get("stage_metrics") or {}).values():
            val = metrics.get(field) if isinstance(metrics, dict) else None
            if isinstance(val, (int, float)):
                vals.append(val)
    return mean(vals) if vals else None


def build_rubric(results: list[dict[str, Any]]) -> dict[str, Any]:
    total_runs = len(results)
    judged_runs = sum(
        1 for r in results
        if all(isinstance(r.get("stage_evals", {}).get(s), dict)
               and "score" in r["stage_evals"][s]
               for s in STAGES)
    )
    stage_scores = _eval_scores(results)
    stage_pass_rate = (sum(stage_scores) / len(stage_scores)) if stage_scores else 0
    first_fail = Counter(r.get("first_failing_stage") or "none" for r in results)
    complete_outputs = sum(1 for r in results if _has_required_stage_outputs(r))
    complete_ratio = complete_outputs / total_runs if total_runs else 0
    judged_ratio = judged_runs / total_runs if total_runs else 0

    false_positive_count = sum(
        1 for r in results
        if r.get("first_failing_stage") is None
        and any(r.get("stage_evals", {}).get(s, {}).get("score") == 0
                for s in STAGES)
    )
    false_positive_rate = false_positive_count / total_runs if total_runs else 0
    confidence_checks = []
    for result in results:
        confidence = (result.get("verdict") or {}).get("confidence")
        if confidence not in ("high", "medium", "low"):
            continue
        failed = result.get("first_failing_stage") is not None
        # Accept the labels the model actually emits (low/medium/high; some
        # runs emit only low/high). A failing run should read low confidence;
        # a passing run should read medium/high.
        if failed:
            confidence_checks.append(1 if confidence == "low" else
                                     0.5 if confidence == "medium" else 0)
        else:
            confidence_checks.append(1 if confidence in ("high", "medium") else 0.5)
    confidence_calibration = mean(confidence_checks) if confidence_checks else None
    span_targets = []
    for result in results:
        for stage in STAGES:
            ev = result.get("stage_evals", {}).get(stage)
            if isinstance(ev, dict) and "score" in ev:
                span_targets.append(ev.get("span_target") == f"stage.{stage}")
    metadata_ratio = (sum(span_targets) / len(span_targets)) if span_targets else 0

    avg_duration_ms = _avg_metric(results, "duration_ms")
    avg_agent_turns = _avg_metric(results, "agent_turns")
    avg_tokens = _avg_metric(results, "total_tokens")

    qualitative = {
        "completeness": _score_ratio(complete_ratio, 0.95, 0.80, 0.50),
        "accuracy": _score_ratio(stage_pass_rate, 0.95, 0.80, 0.50),
        "test_case_comprehensiveness": (
            3 if total_runs >= 30 and judged_ratio >= 0.75 else
            2 if total_runs >= 20 and judged_ratio >= 0.60 else
            1 if total_runs > 0 else 0
        ),
        "maintainability_readability": _maintainability_score(),
        "correct_tool_usage": 3 if all(r.get("rule_baseline") for r in results) else 1,
        "metadata_comprehensiveness_workflow_only": _score_ratio(
            metadata_ratio, 0.95, 0.80, 0.50),
    }

    quantitative = {
        "time_taken": (
            3 if avg_duration_ms is not None and avg_duration_ms <= 15000 else
            2 if avg_duration_ms is not None and avg_duration_ms <= 30000 else
            1 if avg_duration_ms is not None else 0
        ),
        "agent_turns": (
            3 if avg_agent_turns is not None and avg_agent_turns <= 1 else
            2 if avg_agent_turns is not None and avg_agent_turns <= 2 else
            1 if avg_agent_turns is not None else 0
        ),
        "token_count": (
            3 if avg_tokens is not None and avg_tokens <= 2500 else
            2 if avg_tokens is not None and avg_tokens <= 5000 else
            1 if avg_tokens is not None else 0
        ),
        "confidence": (
            _score_ratio(confidence_calibration, 0.85, 0.65, 0.45)
            if confidence_calibration is not None else 0
        ),
        "false_positives": (
            3 if false_positive_rate == 0 else
            2 if false_positive_rate <= 0.05 else
            1 if false_positive_rate <= 0.15 else 0
        ),
    }

    all_scores = list(qualitative.values()) + list(quantitative.values())
    return {
        "scale": LABELS,
        "summary": {
            "runs": total_runs,
            "fully_judged_runs": judged_runs,
            "stage_eval_pass_rate": round(stage_pass_rate, 4),
            "first_failing_stage": dict(first_fail),
            "avg_duration_ms": avg_duration_ms,
            "avg_agent_turns": avg_agent_turns,
            "avg_tokens": avg_tokens,
            "confidence_calibration": confidence_calibration,
        },
        "qualitative_subjective": {
            k: {"score": v, "label": LABELS[v]} for k, v in qualitative.items()
        },
        "quantitative_objective": {
            k: {"score": v, "label": LABELS[v]} for k, v in quantitative.items()
        },
        "composite_score": round(mean(all_scores), 2) if all_scores else 0,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--infile", default="pipeline_eval_results.json")
    ap.add_argument("--out", default="pipeline_rubric_scores.json")
    args = ap.parse_args()

    results = json.load(open(args.infile))
    rubric = build_rubric(results)
    with open(args.out, "w") as fh:
        json.dump(rubric, fh, indent=2)
    print(json.dumps(rubric["summary"], indent=2))
    print(f"Wrote rubric -> {args.out}")


if __name__ == "__main__":
    main()
