# ETA Analyst Agent (Arize take-home)

An LLM agent (Claude) that analyzes SMB acquisition listings with real analyst
judgment, grounded in the project's deterministic rule-scorer. Built to
demonstrate Arize AX observability + evaluation workflows on a real agent.

## What it does
For each listing it:
1. Calls `rule_score` (the existing deterministic v2 scorer) for a grounded baseline.
2. Applies LLM judgment — may agree with or adjust the baseline, with justification.
3. Self-checks dollar claims via `grounding_check` before asserting them.
4. Emits a JSON verdict: recommendation, confidence, 3 scores, data gaps,
   attractive points, concerns, commentary, and whether it agreed with the baseline.

## Files
- `agent.py`     — Claude tool-use loop; one trace per deal (`analyst.analyze_deal`).
- `tools.py`     — tools wrapping `scorer/score.py`; explicit spans per tool.
- `tracing.py`   — Arize AX OTel setup; degrades gracefully with no creds.
- `run_demo.py`  — runs the agent on N real deals from `deals.json`.

## Setup
```bash
cd Systems/eta-hunt
source .venv-arize/bin/activate          # deps preinstalled
# .env already provides ANTHROPIC_API_KEY
```

## Run (un-traced)
```bash
python -m analyst_agent.run_demo --n 3
```

## Run with Arize tracing
Add to `.env` (or export):
```
ARIZE_SPACE_ID=...
ARIZE_API_KEY=...
ARIZE_PROJECT=eta-analyst-agent
```
Then re-run — traces flow to Arize AX automatically.

## Why this shape
The deterministic scorer's output becomes the **eval baseline**; the LLM's
judgment is what we observe and evaluate. Natural eval targets:
- Grounding/faithfulness of financial claims
- Honest data-gap flagging
- Tool-selection correctness
- LLM judgment vs. rule baseline (agreement + justified disagreement)
