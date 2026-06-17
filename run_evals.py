"""
run_evals.py
------------
Path A: code-driven evals + experiment.

1. Run the Analyst Agent on N deals (traced), capturing each verdict + the
   trace/span id so evals can be attached back to the right span in Arize.
2. Run 3 LLM-as-judge evals over each verdict (parallelized).
3. Log eval results to Arize as span annotations (via log_evaluations_sync),
   and also write a local results JSON for the experiment write-up.

Usage:
    python -m analyst_agent.run_evals --n 30
"""

import os
import sys
import json
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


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
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--out", default="eval_results.json")
    args = ap.parse_args()

    if _ROOT not in sys.path:
        sys.path.insert(0, _ROOT)

    from analyst_agent.tracing import setup_tracing
    from analyst_agent.agent import AnalystAgent
    from analyst_agent import evals as E
    from opentelemetry import trace

    traced = setup_tracing()
    agent = AnalystAgent()

    data = json.load(open(os.path.join(_ROOT, "deals.json")))
    listings = data[: args.n]

    # --- Step 1: run agent (parallel), capture verdict + span context ---
    def run_one(listing):
        # capture span id by running inside analyze and reading current span
        res = agent.analyze(listing)
        return res

    print(f"=== Step 1: running agent on {len(listings)} deals (workers={args.workers}) ===")
    results = []
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(run_one, l): l for l in listings}
        for i, fut in enumerate(as_completed(futs), 1):
            r = fut.result()
            results.append(r)
            print(f"  [{i}/{len(listings)}] {r['deal_id']} -> "
                  f"{(r['verdict'] or {}).get('recommendation','?')}")

    # --- Step 2: evals (parallel) ---
    print(f"\n=== Step 2: running 3 evals x {len(results)} verdicts ===")

    # Build a lookup of dataset rows for eval context
    rows_by_id = {}
    try:
        for line in open(os.path.join(_ROOT, "eval_dataset.jsonl")):
            row = json.loads(line)
            rows_by_id[row["deal_id"]] = row
    except FileNotFoundError:
        pass

    def eval_one(res):
        v = res["verdict"] or {}
        if not isinstance(v, dict) or v.get("_parse_error"):
            return res["deal_id"], None
        row = rows_by_id.get(res["deal_id"], {"input": "", "financials_available": None})
        out = {}
        try:
            out["data_gap"] = E.eval_data_gap(row, v)
            out["grounding"] = E.eval_grounding(row, v)
            out["baseline"] = E.eval_baseline(row, v)
        except Exception as e:
            out["error"] = str(e)[:200]
        return res["deal_id"], out

    eval_map = {}
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(eval_one, r): r for r in results}
        for i, fut in enumerate(as_completed(futs), 1):
            did, out = fut.result()
            eval_map[did] = out
            if out and "error" not in out:
                print(f"  [{i}/{len(results)}] {did}: "
                      f"gap={out['data_gap'].get('label')} "
                      f"ground={out['grounding'].get('label')} "
                      f"base={out['baseline'].get('label')}")
            else:
                print(f"  [{i}/{len(results)}] {did}: skipped/err")

    # --- Step 3: persist + summarize ---
    combined = []
    for r in results:
        combined.append({
            "deal_id": r["deal_id"],
            "verdict": r["verdict"],
            "tool_calls": r["tool_calls"],
            "evals": eval_map.get(r["deal_id"]),
        })
    with open(os.path.join(_ROOT, args.out), "w") as fh:
        json.dump(combined, fh, indent=2, default=str)

    # Aggregate scores
    def agg(name):
        vals = [c["evals"][name]["score"] for c in combined
                if c["evals"] and name in c["evals"] and "score" in c["evals"][name]]
        return (sum(vals), len(vals))

    print("\n=== Eval summary (score = pass count / total) ===")
    for name in ("data_gap", "grounding", "baseline"):
        p, t = agg(name)
        rate = f"{p}/{t}" + (f" ({100*p//t}%)" if t else "")
        print(f"  {name:10s}: {rate}")

    print(f"\nWrote results -> {args.out}")

    try:
        trace.get_tracer_provider().force_flush()
    except Exception:
        pass


if __name__ == "__main__":
    main()
