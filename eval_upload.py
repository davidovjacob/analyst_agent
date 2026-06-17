"""
eval_upload.py
--------------
Bind the per-stage eval results back onto their EXACT spans in Arize.

This is the missing half of the "Eval-on-Span" proof. The pipeline already:
  - runs each stage in its own span (stage.extract / stage.normalize / stage.score),
  - captures each stage span's 16-char hex span_id (res["span_ids"]),
  - computes one eval per stage (res["stage_evals"]).

What was missing: pushing those labels back to Arize so the **Evaluations**
sub-tab on each span actually shows pass/fail. Without this step the spans
upload but the Evals/Annotations panel is empty.

We build one dataframe keyed by `context.span_id`, with columns following
Arize's EVAL_COLUMN_PATTERN:
    eval.<NAME>.label / eval.<NAME>.score / eval.<NAME>.explanation
then call ArizeClient().spans.update_evaluations(space_id, project_name, df).

Eval name per stage span (one eval owns one failure mode):
    stage.extract    -> extract_honesty
    stage.normalize  -> normalize_grounding
    stage.score      -> score_justified
"""

import os

# Map pipeline stage -> the eval name that shows up on that span in Arize.
STAGE_EVAL_NAME = {
    "extract": "extract_honesty",
    "normalize": "normalize_grounding",
    "score": "score_justified",
}


def build_eval_dataframe(results: list[dict]):
    """Turn pipeline results into a span-keyed eval dataframe for Arize.

    One row per (deal, stage) span. Each row carries that stage's eval as
    eval.<name>.label / .score / .explanation, keyed by context.span_id.
    """
    import pandas as pd

    rows = []
    for res in results:
        span_ids = res.get("span_ids") or {}
        evals = res.get("stage_evals") or {}
        for stage, eval_name in STAGE_EVAL_NAME.items():
            span_id = span_ids.get(stage)
            ev = evals.get(stage)
            if not span_id or not isinstance(ev, dict):
                continue
            score = ev.get("score")
            # label: prefer explicit label, else derive pass/fail from score.
            label = ev.get("label")
            if not label:
                label = "pass" if score == 1 else "fail"
            row = {
                "context.span_id": span_id,
                f"eval.{eval_name}.label": str(label),
                f"eval.{eval_name}.explanation": str(ev.get("explanation", ""))[:1000],
            }
            if isinstance(score, (int, float)):
                row[f"eval.{eval_name}.score"] = float(score)
            rows.append(row)

    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    # Collapse rows so each span_id is one row (different stages -> different
    # span_ids anyway, but this is safe if anything overlaps).
    df = df.groupby("context.span_id", as_index=False).first()
    return df


def upload_evals(results: list[dict], project_name: str | None = None,
                 space_id: str | None = None) -> dict:
    """Push per-stage evals onto their spans in Arize. Returns a status dict."""
    space_id = space_id or os.environ.get("ARIZE_SPACE_ID")
    api_key = os.environ.get("ARIZE_API_KEY")
    project = project_name or os.environ.get("ARIZE_PROJECT", "eta-analyst-agent")

    if not (space_id and api_key):
        return {"uploaded": False, "reason": "ARIZE creds not set"}

    df = build_eval_dataframe(results)
    if df.empty:
        return {"uploaded": False, "reason": "no span_id/eval rows to upload",
                "rows": 0}

    from arize import ArizeClient

    client = ArizeClient(api_key=api_key)
    resp = client.spans.update_evaluations(
        space_id=space_id,
        project_name=project,
        dataframe=df,
    )
    return {
        "uploaded": True,
        "rows": len(df),
        "project": project,
        "response": str(resp)[:300],
    }


if __name__ == "__main__":
    # Standalone: re-upload evals from an existing results JSON without re-running.
    import sys
    import json

    path = sys.argv[1] if len(sys.argv) > 1 else "pipeline_eval_results.json"
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    full = path if os.path.isabs(path) else os.path.join(root, path)
    # load .env
    envp = os.path.join(root, ".env")
    if os.path.exists(envp):
        for line in open(envp):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())
    results = json.load(open(full))
    print(json.dumps(upload_evals(results), indent=2))
