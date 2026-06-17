"""
run_demo.py
-----------
Run the ETA Analyst Agent on a few real listings and print verdicts.
If Arize creds are set, traces flow to Arize AX automatically.

Usage:
    # from Systems/eta-hunt/ with the venv active:
    python -m analyst_agent.run_demo            # 3 deals
    python -m analyst_agent.run_demo --n 5      # 5 deals
    python -m analyst_agent.run_demo --raw      # use raw_listings.json instead of scored deals.json
"""

import os
import sys
import json
import argparse

# Load .env (ANTHROPIC_API_KEY etc.) without extra deps.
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
    ap.add_argument("--n", type=int, default=3)
    ap.add_argument("--raw", action="store_true", help="use raw_listings.json")
    args = ap.parse_args()

    # Tracing first, so the Anthropic client is instrumented before use.
    if _ROOT not in sys.path:
        sys.path.insert(0, _ROOT)
    from analyst_agent.tracing import setup_tracing
    from analyst_agent.agent import AnalystAgent

    setup_tracing()

    src = "raw_listings.json" if args.raw else "deals.json"
    data = json.load(open(os.path.join(_ROOT, src)))
    listings = data[: args.n]

    agent = AnalystAgent()
    print(f"\n=== Running Analyst Agent on {len(listings)} deal(s) from {src} ===\n")

    for i, listing in enumerate(listings, 1):
        title = listing.get("title") or listing.get("basics", {}).get("title", "?")
        print(f"[{i}/{len(listings)}] {title[:70]}")
        result = agent.analyze(listing)
        v = result["verdict"]
        print(f"    tool_calls={result['tool_calls']}  model={result['model']}")
        if isinstance(v, dict) and not v.get("_parse_error"):
            print(f"    -> {v.get('recommendation')} | conf={v.get('confidence')} "
                  f"| V{v.get('valuation_score')}/VC{v.get('value_creation_score')}/"
                  f"BQ{v.get('business_quality_score')} | agreed_baseline={v.get('agreed_with_rule_baseline')}")
            if v.get("data_gaps"):
                print(f"    data_gaps: {', '.join(v['data_gaps'][:3])}")
            print(f"    {v.get('commentary','')[:160]}")
        else:
            print(f"    !! parse issue: {str(v)[:200]}")
        print()

    # Flush spans before exit so Arize receives them.
    try:
        from opentelemetry import trace
        trace.get_tracer_provider().force_flush()
    except Exception:
        pass


if __name__ == "__main__":
    main()
