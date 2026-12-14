"""The AK00 demo tool: a plan proposal.

Bound only when ``ASSISTANT_DEMO_TOOLS`` is on (development), so the dev
pages can show the plan card before AK07 brings real action plans. The demo
figures tool was retired in AK04: answers now show real lookups.
"""

from langchain_core.tools import tool


@tool
def propose_plan(title: str, steps: list[str]) -> str:
    """Propose a plan of changes for the user to approve before anything runs."""

    # Never runs: the review_plan node handles this call with an interrupt.
    raise NotImplementedError


DEMO_TOOLS = {propose_plan.name: propose_plan}
