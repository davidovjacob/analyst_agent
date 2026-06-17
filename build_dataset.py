"""
build_dataset.py
----------------
Build an evaluation dataset for Arize experiments from deals.json.

Produces a CSV/JSONL where each row is one listing with:
    - inputs the agent sees (title, financials summary, raw text)
    - the deterministic rule baseline (scores + recommendation) as reference
    - optionally the agent verdict if a results file is provided

This dataset is uploaded to Arize as the experiment dataset, and is also the
ground-truth reference for LLM-as-judge evals (grounding, data-gap honesty,
baseline-agreement).

Usage:
    python -m analyst_agent.build_dataset --n 50 --out eval_dataset.jsonl
"""

import os
import sys
import json
import argparse

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def listing_input_text(d: dict) -> str:
    """Flatten a scored v2 record into the text the agent reasons over."""
    b = d.get("basics", {})
    f = d.get("financials", {})
    raw = d.get("raw", {})
    parts = [
        f"TITLE: {b.get('title')}",
        f"INDUSTRY: {b.get('industry')} / {b.get('business_type')}",
        f"LOCATION: {b.get('location', {}).get('display')}",
        f"ASKING_PRICE: {f.get('asking_price')}",
        f"SDE_stated: {f.get('sde_stated')} | SDE_est: {f.get('sde_estimated')}",
        f"EBITDA_stated: {f.get('ebitda_stated')} | EBITDA_est: {f.get('ebitda_estimated')}",
        f"REVENUE_stated: {f.get('revenue_stated')}",
        f"DESCRIPTION: {raw.get('description_text') or raw.get('description') or ''}",
    ]
    return "\n".join(str(p) for p in parts)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=50)
    ap.add_argument("--out", default="eval_dataset.jsonl")
    args = ap.parse_args()

    data = json.load(open(os.path.join(_ROOT, "deals.json")))
    rows = []
    for d in data[: args.n]:
        scoring = d.get("scoring", {})
        rows.append({
            "deal_id": d.get("id"),
            "input": listing_input_text(d),
            "title": d.get("basics", {}).get("title"),
            # Reference baseline (deterministic) for eval comparison:
            "baseline_valuation": scoring.get("valuation_score"),
            "baseline_value_creation": scoring.get("value_creation_score"),
            "baseline_business_quality": scoring.get("business_quality_score"),
            "baseline_recommendation": scoring.get("recommendation"),
            "baseline_confidence": d.get("analysis", {}).get("confidence_level"),
            "financials_available": d.get("financials", {}).get("confidence") != "low",
        })

    out_path = os.path.join(_ROOT, args.out)
    with open(out_path, "w") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")

    # Also write CSV for easy Arize UI upload.
    import csv
    csv_path = out_path.rsplit(".", 1)[0] + ".csv"
    with open(csv_path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()), quoting=csv.QUOTE_ALL)
        w.writeheader()
        w.writerows(rows)

    print(f"Wrote {len(rows)} rows -> {out_path}")
    print(f"Wrote {len(rows)} rows -> {csv_path}")


if __name__ == "__main__":
    main()
