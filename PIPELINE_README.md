# ETA Analyst — 3-Stage Pipeline (v2)

The Arize "Eval-on-Span" proof: the ETA analyst job split into three
observable, independently-evaluable sub-agents.

## Architecture

```
listing
  │
  ▼
┌────────────────────┐   span: stage.extract     eval: extract_honesty
│  Extractor          │   SKILL: skills/extractor  owns: bluffing / missing data
│  (facts only)       │
└─────────┬──────────┘
          │ extracted facts (json)
          ▼
┌────────────────────┐   span: stage.normalize   eval: normalize_grounding
│  Normalizer         │   SKILL: skills/normalizer owns: hallucinated $ figures
│  (one-step estimates)│
└─────────┬──────────┘
          │ normalized financials (json)         + rule_score() baseline
          ▼
┌────────────────────┐   span: stage.score       eval: score_justified
│  Scorer/Reconciler  │   SKILL: skills/scorer     owns: gaming / false agreement
│  (final verdict)    │
└─────────┬──────────┘
          ▼
     verdict + first_failing_stage
```

- **One trace per deal** (`pipeline.analyze_deal`), **one child span per stage**.
- Each stage loads its `SKILL.md` as the system prompt (persona, expertise, SOP,
  guardrails, success criteria).
- Each eval is **bound to the owning span** via `span_target` — the `@eval_span`
  contract from the proposal, demonstrated.

## Run it

```bash
# full batch + per-stage scorecard + Trajectory Health
python -m analyst_agent.run_pipeline --n 30

# the hero deal only
python -m analyst_agent.run_pipeline --deal bbs-7f141cf8
```

Tracing is optional and degrades gracefully (no Arize creds → runs un-traced).
Set `ARIZE_SPACE_ID`, `ARIZE_API_KEY`, `ARIZE_PROJECT`, `ANTHROPIC_API_KEY`
(via `.env`).

## Result (30 deals)

| Stage | Pass | 
|---|---|
| extract (honesty) | 36% (8/22) |
| normalize (grounding) | 100% (22/22) |
| score (justified) | 100% (21/21) |

14/30 deals fail first at `stage.extract`; 0 at normalize/score. The failure is
**concentrated in one span** — fix the Extractor, fix the system. See
`PROPOSAL_V2_PIPELINE.md`.

## Regression rubric

Run the 0-3 qualitative/quantitative rubric after each pipeline change:

```bash
python3 analyst_agent/rubric.py \
  --infile pipeline_eval_results.json \
  --out pipeline_rubric_scores.json
```

Scale: High = 3, Mid = 2, Low = 1, No Score = 0.

The rubric scores qualitative measures like completeness, accuracy, test-case
coverage, maintainability/readability, correct tool usage, and workflow metadata.
It also scores quantitative measures like time taken, agent turns, token count,
confidence, and false positives. The latest run records those operating metrics
in `stage_metrics`.

Maintainability is computed from the package source itself (module-docstring +
return-type-hint coverage), so it is earned by a code eval rather than asserted.
Latest composite: **2.55 / 3**.

## Files
- `pipeline.py` — the 3-stage pipeline + `_SubAgent`.
- `skills/{extractor,normalizer,scorer}/SKILL.md` — the sub-agent specs.
- `stage_evals.py` — per-stage evaluators (each declares `span_target`).
- `run_pipeline.py` — runner, scorecard, Trajectory Health.
- `rubric.py` — 0-3 regression rubric for qualitative + quantitative scoring.
