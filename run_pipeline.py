"""
run_pipeline.py
---------------
Run the 3-stage pipeline + PER-STAGE evals over N deals, and produce a
"Trajectory Health" report that pins the FIRST failing stage per deal.

This is the runnable proof of the "Eval-on-Span" proposal:
  - each stage runs in its own span,
  - each eval is bound to the stage/span that owns its failure mode,
  - the report shows *which step broke*, not just that the run failed.

Usage:
    python -m analyst_agent.run_pipeline --n 30
    python -m analyst_agent.run_pipeline --deal bbs-7f141cf8   # the hero case
"""

import os
import sys
import json
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

STAGE_ORDER = ["extract", "normalize", "score"]


def _load_env():
    path = os.path.join(_ROOT, ".env")
    if not os.path.exists(path):
        return
    for line in open(path):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


def main():
    _load_env()
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=30)
    ap.add_argument("--deal", default=None, help="run a single deal id")
    ap.add_argument("--workers", type=int, default=5)
    ap.add_argument("--out", default="pipeline_eval_results.json")
    args = ap.parse_args()

    if _ROOT not in sys.path:
        sys.path.insert(0, _ROOT)

    from analyst_agent.tracing import setup_tracing
    from analyst_agent.pipeline import AnalystPipeline
    from analyst_agent import stage_evals as SE
    from opentelemetry import trace

    setup_tracing()
    pipe = AnalystPipeline()

    data = json.load(open(os.path.join(_ROOT, "deals.json")))
    if args.deal:
        listings = [d for d in data
                    if str(d.get("id") or d.get("listing_id")) == args.deal][: 1]
        if not listings:
            print(f"deal {args.deal} not found"); return
    else:
        listings = data[: args.n]

    def run_one(listing):
        res = pipe.analyze(listing)
        stages = res["stages"]
        listing_text = json.dumps(listing, default=str)[:4000]
        evals = {}
        try:
            evals["extract"] = SE.eval_extract_honesty(listing_text, stages["extract"])
            evals["normalize"] = SE.eval_normalize_grounding(
                stages["extract"], stages["normalize"])
            evals["score"] = SE.eval_score_justified(
                stages["normalize"], stages["score"], res["rule_baseline"])
        except Exception as e:
            evals["error"] = str(e)[:200]
        # Trajectory Health: first failing stage (in execution order)
        first_fail = None
        for st in STAGE_ORDER:
            ev = evals.get(st)
            if ev and ev.get("score") == 0:
                first_fail = st
                break
        res["stage_evals"] = evals
        res["first_failing_stage"] = first_fail
        return res

    print(f"=== Running 3-stage pipeline + per-stage evals on "
          f"{len(listings)} deal(s) ===")
    results = []
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(run_one, l): l for l in listings}
        for i, fut in enumerate(as_completed(futs), 1):
            r = fut.result()
            ff = r.get("first_failing_stage")
            tag = f"FIRST FAIL -> {ff}" if ff else "all stages pass"
            print(f"  [{i}/{len(listings)}] {r['deal_id']}: {tag}")

            results.append(r)

    with open(os.path.join(_ROOT, args.out), "w") as fh:
        json.dump(results, fh, indent=2, default=str)

    # --- Bind per-stage evals back onto their spans in Arize (Eval-on-Span) ---
    # Flush traces first so the spans exist in Arize before we attach evals.
    try:
        trace.get_tracer_provider().force_flush()
    except Exception:
        pass
    try:
        from analyst_agent.eval_upload import upload_evals
        status = upload_evals(results)
        if status.get("uploaded"):
            print(f"\n[eval-on-span] uploaded {status['rows']} stage-evals to "
                  f"Arize project '{status['project']}' -> "
                  f"Evaluations panel now populated.")
        else:
            print(f"\n[eval-on-span] evals NOT uploaded: {status.get('reason')}")
    except Exception as e:
        print(f"\n[eval-on-span] upload failed: {e}")

    # --- Per-stage scorecard ---
    def rate(stage):
        vals = [r["stage_evals"][stage]["score"] for r in results
                if r.get("stage_evals", {}).get(stage)
                and "score" in r["stage_evals"][stage]]
        return sum(vals), len(vals)

    print("\n=== PER-STAGE SCORECARD (the Eval-on-Span view) ===")
    labels = {
        "extract": "extract  (honesty / no bluffing)",
        "normalize": "normalize(grounding / no hallucination)",
        "score": "score    (justified / no gaming)",
    }
    for st in STAGE_ORDER:
        p, t = rate(st)
        pct = f" ({100 * p // t}%)" if t else ""
        print(f"  {labels[st]:42s}: {p}/{t}{pct}")

    # --- Trajectory Health summary: where do runs break first? ---
    from collections import Counter
    breaks = Counter(r.get("first_failing_stage") or "none" for r in results)
    print("\n=== TRAJECTORY HEALTH: first-failing-stage distribution ===")
    for st in STAGE_ORDER + ["none"]:
        if breaks.get(st):
            print(f"  {st:10s}: {breaks[st]} deal(s)")

    print(f"\nWrote results -> {args.out}")
    try:
        trace.get_tracer_provider().force_flush()
    except Exception:
        pass


if __name__ == "__main__":
    main()
