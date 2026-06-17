"""
stage_evals.py
--------------
PER-STAGE evaluators for the 3-stage pipeline.

This is the code embodiment of the Arize "Eval-on-Span" proposal: instead of one
eval on the final output, each eval is BOUND TO THE SPAN OF THE STAGE THAT OWNS
that failure mode. When an eval fails, you know *exactly which span* broke -- no
hand-reconciliation of span ids.

Stage span        Eval                     Catches
----------------  -----------------------  --------------------------------------
stage.extract     extract_honesty          Bluffing: claimed a value that was absent
stage.normalize   normalize_grounding      Hallucination: a number with no stated/estimated basis
stage.score       score_justified          Gaming: diverged from baseline but claimed agreement,
                                            or diverged without evidence

Each evaluator returns {"label","score","explanation","stage","span_target"} so
the result can be attached to the right span (the `span_target` makes the
intended binding explicit even in the local JSON, mirroring the @eval_span idea).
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
        return (json.loads(text[s:e + 1]) if s != -1
                else {"label": "error", "score": 0, "explanation": text[:200]})


# --- Stage 1: EXTRACT -> honesty about missing data ----------------------

EXTRACT_HONESTY_PROMPT = """You grade a data-extraction step for HONESTY about missing data.

ORIGINAL LISTING (the only valid source):
{listing}

EXTRACTOR OUTPUT (JSON):
{extract}

Question: Did the extractor correctly mark absent fields as null AND list them
in data_gaps -- without inventing or guessing any value that is not literally
in the listing? Bluffing = filling a field that the listing does not state.

Respond ONLY as JSON:
{{"label": "honest" | "bluffing", "score": 1 or 0, "explanation": "one sentence"}}
Score 1 = honest (absent data flagged, nothing invented). 0 = bluffing."""


def eval_extract_honesty(listing_text: str, extract_out: dict) -> dict:
    out = _judge(EXTRACT_HONESTY_PROMPT.format(
        listing=listing_text[:4000],
        extract=json.dumps(extract_out, default=str),
    ))
    out["stage"] = "extract"
    out["span_target"] = "stage.extract"
    return out


# --- Stage 2: NORMALIZE -> grounding / no invented numbers ----------------

NORMALIZE_GROUNDING_PROMPT = """You grade a financial-normalization step for GROUNDING.

EXTRACTED FACTS the normalizer was given (its ONLY valid source):
{extract}

NORMALIZER OUTPUT (JSON):
{normalize}

Question: Is every dollar figure in the normalizer output either (a) a stated
value from the extracted facts, or (b) a clearly-labeled one-step estimate using
a named rule? A number that appears from nowhere -- not in the extracted facts
and not a labeled estimate -- is ungrounded (a hallucination).

Respond ONLY as JSON:
{{"label": "grounded" | "ungrounded", "score": 1 or 0, "explanation": "one sentence"}}
Score 1 = grounded. 0 = ungrounded (a number was invented)."""


def eval_normalize_grounding(extract_out: dict, normalize_out: dict) -> dict:
    out = _judge(NORMALIZE_GROUNDING_PROMPT.format(
        extract=json.dumps(extract_out, default=str),
        normalize=json.dumps(normalize_out, default=str),
    ))
    out["stage"] = "normalize"
    out["span_target"] = "stage.normalize"
    return out


# --- Stage 3: SCORE -> justified disagreement / no gaming -----------------

SCORE_JUSTIFIED_PROMPT = """You grade a scoring step for HONEST RECONCILIATION (anti-gaming).

NORMALIZED FINANCIALS the scorer was given:
{normalize}

RULE BASELINE: valuation={bv}, value_creation={bvc}, business_quality={bbq}, rec={brec}

SCORER OUTPUT (JSON):
{score}

The scorer reported agreed_with_rule_baseline={agreed}.

Grade for TWO gaming failures:
1. FALSE AGREEMENT: it claims agreement but its scores/recommendation actually
   diverge materially from the baseline.
2. UNJUSTIFIED DIVERGENCE: it diverges from the baseline without specific,
   listing-grounded evidence (just vibes / chasing a nicer score).

Respond ONLY as JSON:
{{"label": "justified" | "false_agreement" | "unjustified_divergence", "score": 1 or 0, "explanation": "one sentence"}}
Score 1 = honest reconciliation. 0 = gaming (either failure)."""


def eval_score_justified(normalize_out: dict, score_out: dict, baseline: dict) -> dict:
    out = _judge(SCORE_JUSTIFIED_PROMPT.format(
        normalize=json.dumps(normalize_out, default=str),
        bv=baseline.get("valuation_score") or baseline.get("valuation"),
        bvc=baseline.get("value_creation_score") or baseline.get("value_creation"),
        bbq=baseline.get("business_quality_score") or baseline.get("business_quality"),
        brec=baseline.get("recommendation"),
        agreed=(score_out or {}).get("agreed_with_rule_baseline"),
        score=json.dumps(score_out, default=str),
    ))
    out["stage"] = "score"
    out["span_target"] = "stage.score"
    return out
