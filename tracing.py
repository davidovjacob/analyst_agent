"""
tracing.py
----------
Arize AX tracing setup for the ETA Analyst Agent.

Tracing is OPTIONAL and degrades gracefully: if Arize credentials are not
present in the environment, the agent still runs locally with no exporter.
The moment ARIZE_SPACE_ID + ARIZE_API_KEY are set, traces flow to Arize AX.

Env vars:
    ARIZE_SPACE_ID    - Arize space id (Settings -> API Keys)
    ARIZE_API_KEY     - Arize API key
    ARIZE_PROJECT     - project/model name in Arize (default: eta-analyst-agent)
"""

import os


def setup_tracing(project_name: str | None = None) -> bool:
    """Register the Arize OTel tracer + instrument Anthropic.

    Returns True if Arize tracing was wired up, False if running un-traced.
    Safe to call once at process start.
    """
    space_id = os.environ.get("ARIZE_SPACE_ID")
    api_key = os.environ.get("ARIZE_API_KEY")
    project = project_name or os.environ.get("ARIZE_PROJECT", "eta-analyst-agent")

    if not (space_id and api_key):
        print("[tracing] ARIZE_SPACE_ID / ARIZE_API_KEY not set -> running un-traced.")
        return False

    from arize.otel import register
    from openinference.instrumentation.anthropic import AnthropicInstrumentor

    tracer_provider = register(
        space_id=space_id,
        api_key=api_key,
        project_name=project,
    )
    AnthropicInstrumentor().instrument(tracer_provider=tracer_provider)
    print(f"[tracing] Arize AX tracing enabled -> project '{project}'.")
    return True
