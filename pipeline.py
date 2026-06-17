"""
pipeline.py
-----------
The ETA Analyst Agent, restructured as a 3-STAGE PIPELINE of sub-agents.

This is the "v2" architecture that motivates the Arize "Eval-on-Span" proposal:
instead of one monolithic agent that loops over tools (hard to debug -- the
failure is buried somewhere in the loop), the work is split into three named
sub-agents, each:

    * driven by its own SKILL.md (persona, expertise, SOP, guardrails, success
      criteria),
    * wrapped in its own OpenInference/Arize SPAN (stage.extract / stage.normalize
      / stage.score), so each step is independently observable, and
    * targeted by ONE specific eval that maps to the failure mode that step owns.

Stage  -> SKILL                 -> owns failure mode
-----    --------------------      ----------------------------------------
extract  skills/extractor        -> honesty about missing data (no bluffing)
normalize skills/normalizer      -> grounding (no invented dollar figures)
score    skills/scorer           -> justified disagreement / no score-gaming

Each stage only sees the previous stage's structured output (plus, for scoring,
the deterministic rule baseline). That hand-off boundary is what makes a failure
*attributable to a single span* -- the whole point of the proposal.

Usage:
    from analyst_agent.pipeline import AnalystPipeline
    pipe = AnalystPipeline()
    result = pipe.analyze(listing)   # -> {"stages": {...}, "verdict": {...}}
"""

import os
import json
import time
from typing import Any

import anthropic
from opentelemetry import trace
from openinference.instrumentation import using_attributes

from . import tools

_tracer = trace.get_tracer("eta.analyst.pipeline")

DEFAULT_MODEL = os.environ.get("ANALYST_MODEL", "claude-sonnet-4-6")
_SKILLS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "skills")


def load_skill(name: str) -> str:
    """Load a sub-agent's SKILL.md (persona/SOP/guardrails/success criteria)."""
    path = os.path.join(_SKILLS_DIR, name, "SKILL.md")
    with open(path, "r") as fh:
        return fh.read()


def _parse_json(text: str) -> Any:
    """Tolerant JSON parse (handles ```json fences and surrounding prose)."""
    text = (text or "").strip()
    if text.startswith("```"):
        text = text.split("```", 2)[1]
        if text.startswith("json"):
            text = text[4:]
    text = text.strip()
    try:
        return json.loads(text)
    except Exception:
        s, e = text.find("{"), text.rfind("}")
        if s != -1 and e != -1:
            try:
                return json.loads(text[s:e + 1])
            except Exception:
                pass
    return {"_parse_error": True, "raw": text[:800]}


class _SubAgent:
    """A single pipeline stage: one SKILL, one LLM call, one span."""

    def __init__(self, stage: str, skill_name: str, model: str,
                 client: anthropic.Anthropic):
        self.stage = stage
        self.skill_name = skill_name
        self.system_prompt = load_skill(skill_name)
        self.model = model
        self.client = client

    def run(self, user_payload: str, deal_id: str) -> tuple[Any, str, dict, str]:
        """Execute this stage inside its own span.

        Returns (parsed, raw_text, metrics, span_id) so the pipeline can support
        regression scoring across quality and operating-cost dimensions AND bind
        per-stage evals back to the exact span in Arize.
        """
        span_name = f"stage.{self.stage}"
        with _tracer.start_as_current_span(span_name) as span:
            # 16-char hex OTLP span id -- the key Arize uses for eval-on-span.
            span_id = format(span.get_span_context().span_id, "016x")
            started = time.perf_counter()
            span.set_attribute("pipeline.stage", self.stage)
            span.set_attribute("pipeline.skill", self.skill_name)
            span.set_attribute("deal.id", str(deal_id))
            # Tag so this span is independently filterable/eval-able in Arize.
            with using_attributes(
                metadata={
                    "project": "eta-hunt",
                    "pipeline_stage": self.stage,
                    "skill": self.skill_name,
                }
            ):
                resp = self.client.messages.create(
                    model=self.model,
                    max_tokens=1200,
                    system=self.system_prompt,
                    messages=[{"role": "user", "content": user_payload}],
                )
            duration_ms = int((time.perf_counter() - started) * 1000)
            text = "".join(b.text for b in resp.content if b.type == "text")
            parsed = _parse_json(text)
            usage = getattr(resp, "usage", None)
            input_tokens = getattr(usage, "input_tokens", None)
            output_tokens = getattr(usage, "output_tokens", None)
            total_tokens = ((input_tokens or 0) + (output_tokens or 0)
                            if input_tokens is not None or output_tokens is not None
                            else None)
            metrics = {
                "duration_ms": duration_ms,
                "agent_turns": 1,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "total_tokens": total_tokens,
            }
            span.set_attribute("stage.duration_ms", duration_ms)
            if total_tokens is not None:
                span.set_attribute("stage.total_tokens", total_tokens)
            # Surface key signals as span attributes for Trajectory Health.
            if isinstance(parsed, dict):
                if "data_gaps" in parsed:
                    span.set_attribute("stage.data_gap_count",
                                       len(parsed.get("data_gaps") or []))
                if "completeness_confidence" in parsed:
                    span.set_attribute("stage.confidence",
                                       str(parsed.get("completeness_confidence")))
                if "grounding_confidence" in parsed:
                    span.set_attribute("stage.confidence",
                                       str(parsed.get("grounding_confidence")))
                if "agreed_with_rule_baseline" in parsed:
                    span.set_attribute("stage.agreed_with_baseline",
                                       bool(parsed.get("agreed_with_rule_baseline")))
                if parsed.get("_parse_error"):
                    span.set_attribute("stage.parse_error", True)
            return parsed, text, metrics, span_id


class AnalystPipeline:
    """3-stage pipeline: extract -> normalize -> score."""

    def __init__(self, model: str = DEFAULT_MODEL,
                 client: anthropic.Anthropic | None = None):
        self.model = model
        self.client = client or anthropic.Anthropic()
        self.extractor = _SubAgent("extract", "extractor", model, self.client)
        self.normalizer = _SubAgent("normalize", "normalizer", model, self.client)
        self.scorer = _SubAgent("score", "scorer", model, self.client)

    def _listing_text(self, listing: dict) -> str:
        keep = {}
        for k in ("title", "description", "industry", "business_type", "city",
                  "state", "asking_price", "cash_flow", "revenue", "ebitda",
                  "sde", "url"):
            if k in listing and listing[k] not in (None, ""):
                keep[k] = listing[k]
        if isinstance(listing.get("raw"), dict):
            keep["raw"] = listing["raw"]
        return json.dumps(keep, default=str)[:6000]

    def analyze(self, listing: dict, deal_id: str | None = None) -> dict:
        """Run the full 3-stage pipeline. Each stage is its own span; the whole
        pipeline is one parent trace per deal."""
        did = deal_id or listing.get("id") or listing.get("listing_id") or "unknown"

        with _tracer.start_as_current_span("pipeline.analyze_deal") as parent:
            parent.set_attribute("deal.id", str(did))
            parent.set_attribute("pipeline.version", "v2-3stage")

            # --- Stage 1: EXTRACT (owns: honesty about missing data) ---
            extract_out, extract_raw, extract_metrics, extract_span_id = self.extractor.run(
                f"Extract the stated facts from this listing. "
                f"Mark anything absent as null and list it in data_gaps.\n\n"
                f"LISTING:\n{self._listing_text(listing)}",
                did,
            )

            # --- Stage 2: NORMALIZE (owns: grounding / no invented numbers) ---
            normalize_out, normalize_raw, normalize_metrics, normalize_span_id = self.normalizer.run(
                f"Normalize the financials using ONLY these extracted facts. "
                f"Do not pull numbers from anywhere else. Label every estimate.\n\n"
                f"EXTRACTED FACTS (your only source):\n{json.dumps(extract_out, default=str)}",
                did,
            )

            # --- Rule baseline (deterministic) for the scorer to reconcile against ---
            baseline = tools.rule_score(listing)
            base_scoring = baseline.get("scoring", {})

            # --- Stage 3: SCORE (owns: justified disagreement / no gaming) ---
            score_out, score_raw, score_metrics, score_span_id = self.scorer.run(
                "Produce the final verdict. Use ONLY the normalized financials "
                "below. Compare honestly to the rule baseline -- if you diverge, "
                "set agreed_with_rule_baseline=false and justify with evidence.\n\n"
                f"NORMALIZED FINANCIALS:\n{json.dumps(normalize_out, default=str)}\n\n"
                f"RULE BASELINE:\n{json.dumps(base_scoring, default=str)}\n\n"
                f"UNRESOLVED DATA GAPS:\n"
                f"{json.dumps(normalize_out.get('unresolved_data_gaps') if isinstance(normalize_out, dict) else None)}",
                did,
            )

            verdict = score_out if isinstance(score_out, dict) else {"_parse_error": True}
            if isinstance(verdict, dict):
                parent.set_attribute("verdict.recommendation",
                                     str(verdict.get("recommendation", "n/a")))
                parent.set_attribute("verdict.confidence",
                                     str(verdict.get("confidence", "n/a")))

            return {
                "deal_id": did,
                "version": "v2-3stage",
                "stages": {
                    "extract": extract_out,
                    "normalize": normalize_out,
                    "score": score_out,
                },
                "raw": {
                    "extract": extract_raw,
                    "normalize": normalize_raw,
                    "score": score_raw,
                },
                "stage_metrics": {
                    "extract": extract_metrics,
                    "normalize": normalize_metrics,
                    "score": score_metrics,
                },
                "rule_baseline": base_scoring,
                "verdict": verdict,
                "model": self.model,
                "span_ids": {
                    "extract": extract_span_id,
                    "normalize": normalize_span_id,
                    "score": score_span_id,
                },
            }
