"""
tools.py
--------
Tools the Analyst Agent can call. These wrap the EXISTING deterministic
ETA scoring engine (scorer/score.py) so the LLM agent grounds its judgment
in the same rule logic the project already trusts.

Each tool is a thin, well-typed function. The agent calls them via
Anthropic tool-use; OpenInference auto-captures the surrounding LLM spans,
and we add explicit spans for the tool bodies so tool latency/IO is visible
in Arize traces.

Tools exposed:
    rule_score(listing)          -> deterministic v2 scoring + analysis (the baseline)
    normalize_financials(listing)-> normalized financial block + availability flag
    grounding_check(listing, claim) -> does the listing text support a numeric claim?
"""

import os
import sys
import json
from typing import Any

from opentelemetry import trace

# Make the project root importable so we can reuse the real scorer.
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from scorer.score import score_listing, normalize_financials as _normalize_financials  # noqa: E402

_tracer = trace.get_tracer("eta.analyst.tools")


# --- Tool implementations -------------------------------------------------

def rule_score(listing: dict) -> dict:
    """Run the deterministic v2 scorer on a raw listing.

    Returns the canonical scored deal record (scoring + analysis blocks),
    which the agent uses as a grounded baseline before applying judgment.
    """
    with _tracer.start_as_current_span("tool.rule_score") as span:
        result = score_listing(listing)
        scoring = result.get("scoring", {})
        span.set_attribute("tool.name", "rule_score")
        span.set_attribute("rule.composite_score", scoring.get("composite_score", -1))
        span.set_attribute("rule.recommendation", scoring.get("recommendation", "unknown"))
        # Return only what the agent needs to reason (keep token cost sane).
        return {
            "scoring": scoring,
            "analysis": result.get("analysis", {}),
            "financials": result.get("financials", {}),
        }


def normalize_financials(listing: dict) -> dict:
    """Normalize a listing's financials (EBITDA/SDE/cash flow + multiples).

    Returns {"financials": {...}, "financials_available": bool}.
    """
    with _tracer.start_as_current_span("tool.normalize_financials") as span:
        financials, available = _normalize_financials(listing)
        span.set_attribute("tool.name", "normalize_financials")
        span.set_attribute("financials.available", bool(available))
        span.set_attribute("financials.confidence", financials.get("confidence", "low"))
        return {"financials": financials, "financials_available": bool(available)}


def grounding_check(listing: dict, claim: str) -> dict:
    """Cheap deterministic grounding helper.

    Checks whether the listing's raw text/financials plausibly support a
    numeric or factual claim the agent is about to make. This is a *tool*,
    not the eval -- it lets the agent self-check before asserting numbers.
    """
    with _tracer.start_as_current_span("tool.grounding_check") as span:
        span.set_attribute("tool.name", "grounding_check")
        span.set_attribute("grounding.claim", claim[:300])
        blob_parts = []
        for key in ("title", "description", "industry", "business_type"):
            val = listing.get(key)
            if val:
                blob_parts.append(str(val))
        raw = listing.get("raw")
        if isinstance(raw, dict):
            blob_parts.append(json.dumps(raw))
        blob = " ".join(blob_parts).lower()

        # Extract numbers from the claim and see if they appear in source.
        import re
        nums = re.findall(r"\$?\s?([\d,]{3,})", claim)
        supported_numbers = []
        for n in nums:
            clean = n.replace(",", "")
            if clean and clean in blob.replace(",", ""):
                supported_numbers.append(clean)

        result = {
            "claim": claim,
            "numbers_in_claim": nums,
            "numbers_supported_by_source": supported_numbers,
            "fully_grounded": len(supported_numbers) == len(nums) and len(nums) > 0,
        }
        span.set_attribute("grounding.fully_grounded", result["fully_grounded"])
        return result


# --- Anthropic tool schema (tool-use) -------------------------------------

TOOL_SCHEMA: list[dict[str, Any]] = [
    {
        "name": "rule_score",
        "description": (
            "Run the deterministic ETA rule-scorer on the current listing. "
            "Returns baseline valuation/value-creation/business-quality scores, "
            "a recommendation, and normalized financials. Call this FIRST to "
            "ground your judgment in the project's existing rule logic."
        ),
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "normalize_financials",
        "description": (
            "Return the normalized financial block for the current listing "
            "(stated + estimated EBITDA/SDE/cash flow and EV multiples) plus a "
            "boolean for whether real financials were available."
        ),
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "grounding_check",
        "description": (
            "Check whether a specific numeric/factual claim you are about to "
            "make is supported by the listing's source text. Use this before "
            "asserting any dollar figure you did not get from a tool."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "claim": {
                    "type": "string",
                    "description": "The exact claim to verify, e.g. 'SDE is $250,000'.",
                }
            },
            "required": ["claim"],
        },
    },
]


def dispatch(tool_name: str, tool_input: dict, listing: dict) -> dict:
    """Route a tool call from the agent to its implementation.

    `listing` is injected by the agent loop (it is the current deal under
    analysis); tool inputs only carry extra args like `claim`.
    """
    if tool_name == "rule_score":
        return rule_score(listing)
    if tool_name == "normalize_financials":
        return normalize_financials(listing)
    if tool_name == "grounding_check":
        return grounding_check(listing, tool_input.get("claim", ""))
    return {"error": f"unknown tool: {tool_name}"}
