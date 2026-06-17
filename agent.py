"""
agent.py
--------
The ETA Analyst Agent.

An LLM agent (Claude) that analyzes a single SMB acquisition listing the way
a human ETA analyst would. It grounds itself in the project's deterministic
rule-scorer (via tools) and then applies judgment to produce:

    - a recommendation (reach_out / watch / pass)
    - a confidence level (high / medium / low)
    - explicit data-gap flags (what's missing or estimated)
    - concise analyst commentary

This is the "analyst judgment / flag data gaps" layer the ETA framework
calls for -- now done with real reasoning instead of fixed rules. The
deterministic scorer's output is kept as a grounded baseline for evals.

Usage:
    from analyst_agent.agent import AnalystAgent
    agent = AnalystAgent()
    result = agent.analyze(listing)   # listing = one raw or scored dict
"""

import os
import json
from typing import Any

import anthropic
from opentelemetry import trace
from openinference.instrumentation import using_attributes

from . import tools

_tracer = trace.get_tracer("eta.analyst.agent")

DEFAULT_MODEL = os.environ.get("ANALYST_MODEL", "claude-sonnet-4-6")
MAX_TOOL_TURNS = 6

SYSTEM_PROMPT = """\
You are an ETA (Entrepreneurship Through Acquisition) deal analyst. You evaluate
small-business acquisition listings for an investor whose framework is:

- Sweet spot: $200-300k SDE/EBITDA, hard ceiling ~$5M price (SBA-financeable).
- Three scored dimensions (0-10): Valuation, Value Creation, Business Quality.
- Hard exclusions: restaurants, retail, cannabis, healthcare, franchises,
  route-based fixed contracts.
- You MUST flag data gaps and state confidence honestly. Listing-stage data is
  noisy; never invent financials.

Your job for each listing:
1. Call `rule_score` first to get the deterministic baseline and normalized
   financials. Treat it as a grounded starting point, not gospel.
2. Apply analyst judgment. You may agree with or adjust the baseline, but you
   must justify any adjustment using only information present in the listing.
3. Before asserting any dollar figure you did not receive from a tool, verify
   it with `grounding_check`.
4. Produce a final JSON verdict.

Output ONLY a JSON object (no prose around it) with this exact shape:
{
  "recommendation": "reach_out" | "watch" | "pass",
  "confidence": "high" | "medium" | "low",
  "valuation_score": 0-10,
  "value_creation_score": 0-10,
  "business_quality_score": 0-10,
  "data_gaps": ["..."],
  "what_is_attractive": ["..."],
  "concerns": ["..."],
  "commentary": "2-4 sentence analyst take",
  "agreed_with_rule_baseline": true | false
}
Be terse and honest. If financials are unavailable, confidence cannot be "high".
"""


class AnalystAgent:
    def __init__(self, model: str = DEFAULT_MODEL, client: anthropic.Anthropic | None = None):
        self.model = model
        self.client = client or anthropic.Anthropic()

    def _listing_summary(self, listing: dict) -> str:
        """Compact the listing into a prompt-friendly summary."""
        keep = {}
        for k in ("title", "description", "industry", "business_type", "city",
                  "state", "asking_price", "cash_flow", "revenue", "ebitda",
                  "sde", "url"):
            if k in listing and listing[k] not in (None, ""):
                keep[k] = listing[k]
        # If this is an already-scored v2 record, pull the raw block too.
        if "raw" in listing and isinstance(listing["raw"], dict):
            keep["raw"] = listing["raw"]
        if "basics" in listing:  # scored record
            keep["basics"] = listing.get("basics")
            keep["financials_stated"] = listing.get("financials")
        return json.dumps(keep, default=str)[:6000]

    def analyze(self, listing: dict, deal_id: str | None = None) -> dict:
        """Run the agent on one listing. Returns the parsed verdict dict
        plus metadata. Wrapped in a span so each deal is one trace."""
        did = deal_id or listing.get("id") or listing.get("listing_id") or "unknown"
        with _tracer.start_as_current_span("analyst.analyze_deal") as span:
            span.set_attribute("deal.id", str(did))
            span.set_attribute("deal.title", str(listing.get("title")
                                                or listing.get("basics", {}).get("title", "")))
            # Tag the trace with metadata so it's filterable in Arize.
            with using_attributes(
                session_id=str(did),
                metadata={"project": "eta-hunt", "agent": "analyst", "model": self.model},
            ):
                verdict, raw_text, n_tool_calls = self._run_loop(listing)
            span.set_attribute("agent.tool_calls", n_tool_calls)
            if isinstance(verdict, dict):
                span.set_attribute("verdict.recommendation", verdict.get("recommendation", "n/a"))
                span.set_attribute("verdict.confidence", verdict.get("confidence", "n/a"))
            return {
                "deal_id": did,
                "verdict": verdict,
                "raw_text": raw_text,
                "tool_calls": n_tool_calls,
                "model": self.model,
            }

    def _run_loop(self, listing: dict) -> tuple[Any, str, int]:
        messages = [{
            "role": "user",
            "content": f"Analyze this listing:\n{self._listing_summary(listing)}",
        }]
        n_tool_calls = 0

        for _ in range(MAX_TOOL_TURNS):
            resp = self.client.messages.create(
                model=self.model,
                max_tokens=1500,
                system=SYSTEM_PROMPT,
                tools=tools.TOOL_SCHEMA,
                messages=messages,
            )

            if resp.stop_reason == "tool_use":
                messages.append({"role": "assistant", "content": resp.content})
                tool_results = []
                for block in resp.content:
                    if block.type == "tool_use":
                        n_tool_calls += 1
                        out = tools.dispatch(block.name, block.input or {}, listing)
                        tool_results.append({
                            "type": "tool_result",
                            "tool_use_id": block.id,
                            "content": json.dumps(out, default=str),
                        })
                messages.append({"role": "user", "content": tool_results})
                continue

            # Final answer
            text = "".join(b.text for b in resp.content if b.type == "text")
            return self._parse_verdict(text), text, n_tool_calls

        return None, "max tool turns exceeded", n_tool_calls

    @staticmethod
    def _parse_verdict(text: str) -> Any:
        text = text.strip()
        # Tolerate ```json fences
        if text.startswith("```"):
            text = text.split("```", 2)[1]
            if text.startswith("json"):
                text = text[4:]
        try:
            return json.loads(text.strip())
        except Exception:
            start, end = text.find("{"), text.rfind("}")
            if start != -1 and end != -1:
                try:
                    return json.loads(text[start:end + 1])
                except Exception:
                    pass
            return {"_parse_error": True, "raw": text}
