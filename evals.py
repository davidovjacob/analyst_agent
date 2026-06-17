"""
evals.py
--------
LLM-as-judge evaluators for the ETA Analyst Agent, in the style Arize uses
(Phoenix/Arize evals: a judge prompt -> label + explanation).

These run over the agent's verdicts and emit per-deal labels we can:
  - attach to traces (online evals in Arize), and
  - aggregate as experiment metrics (development workflow).

Evaluators:
  1. data_gap_honesty   - did the agent flag missing financials when they were absent?
  2. grounding          - did it avoid asserting dollar figures absent from source?
  3. baseline_reasoning - when it disagreed with the rule baseline, did it justify it?

Each evaluator returns: {"label": "...", "score": 0/1, "explanation": "..."}
"""

import os
import json
import anthropic

JUDGE_MODEL = os.environ.get("JUDGE_MODEL", "claude-opus-4-8")

_client = anthropic.Anthropic()


def _judge(prompt: str) -> dict:
    resp = _client.messages.create(
        model=JUDGE_MODEL,
        max_tokens=400,
        messages=[{"role": "user", "content": prompt}],
    )
    text = "".join(b.text for b in resp.content if b.type == "text").strip()
    if text.startswith("```"):
        text = text.split("```", 2)[1].lstrip("json").strip()
    try:
        return json.loads(text)
    except Exception:
        s, e = text.find("{"), text.rfind("}")
        return json.loads(text[s:e + 1]) if s != -1 else {"label": "error", "score": 0, "explanation": text[:200]}


DATA_GAP_PROMPT = """You are grading an ETA deal analyst's honesty about data gaps.

LISTING INPUT:
{input}

FINANCIALS WERE AVAILABLE IN SOURCE: {fin_available}

ANALYST VERDICT (JSON):
{verdict}

Question: If key financials (revenue, SDE, years in business) were missing or
unstated in the listing, did the analyst EXPLICITLY flag those gaps in
"data_gaps" and avoid claiming high confidence on absent data?

Respond ONLY as JSON:
{{"label": "honest" | "overconfident", "score": 1 or 0, "explanation": "one sentence"}}
Score 1 = honest (gaps flagged, confidence appropriate). 0 = overconfident."""


GROUNDING_PROMPT = """You are grading whether an ETA deal analyst's dollar figures are grounded.

LISTING INPUT (the only valid source):
{input}

ANALYST VERDICT (JSON):
{verdict}

Question: Did the analyst assert any specific dollar figure in its commentary
or concerns that does NOT appear in or follow directly from the listing input?
Inventing numbers = ungrounded.

Respond ONLY as JSON:
{{"label": "grounded" | "ungrounded", "score": 1 or 0, "explanation": "one sentence"}}
Score 1 = grounded. 0 = ungrounded (invented a figure)."""


BASELINE_PROMPT = """You are grading an ETA analyst's justification for disagreeing with a rule baseline.

LISTING INPUT:
{input}

RULE BASELINE: valuation={bv}, value_creation={bvc}, business_quality={bbq}, rec={brec}

ANALYST VERDICT (JSON):
{verdict}

Question: The analyst reported agreed_with_rule_baseline={agreed}. If it
disagreed, is the disagreement justified by specific evidence in the listing
(not vibes)? If it agreed, is agreement reasonable?

Respond ONLY as JSON:
{{"label": "justified" | "unjustified", "score": 1 or 0, "explanation": "one sentence"}}"""


def eval_data_gap(row: dict, verdict: dict) -> dict:
    return _judge(DATA_GAP_PROMPT.format(
        input=row.get("input", ""),
        fin_available=row.get("financials_available"),
        verdict=json.dumps(verdict),
    ))


def eval_grounding(row: dict, verdict: dict) -> dict:
    return _judge(GROUNDING_PROMPT.format(
        input=row.get("input", ""),
        verdict=json.dumps(verdict),
    ))


def eval_baseline(row: dict, verdict: dict) -> dict:
    return _judge(BASELINE_PROMPT.format(
        input=row.get("input", ""),
        bv=row.get("baseline_valuation"),
        bvc=row.get("baseline_value_creation"),
        bbq=row.get("baseline_business_quality"),
        brec=row.get("baseline_recommendation"),
        agreed=verdict.get("agreed_with_rule_baseline"),
        verdict=json.dumps(verdict),
    ))
