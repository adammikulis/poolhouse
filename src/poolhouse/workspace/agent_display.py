"""Readable agent presentation, independent of capability and routing identity."""

from poolhouse import modelid


def describe(agent) -> dict:
    """The presentation of an agent the node lists: its name, whether it is a main session or a subagent, and who spawned it."""
    return {'display_name': agent.name, 'session_kind': 'provisional' if agent.provisional else 'subagent' if agent.parent else 'main', 'spawned_by': agent.parent}


def spoken(shown: dict) -> str:
    """How a person reads an agent: its unique name, and who spawned it when a subagent."""
    return f"{shown['display_name']} (spawned by {shown['spawned_by']})" if shown.get('spawned_by') else shown['display_name']


def label(agent) -> str:
    """Show the recorded model and harness without interpreting a historical routing name as a model."""
    if agent.person:
        return f"Person ({agent.name})"
    model = modelid.safe(agent.model) or "model unknown"
    harness = agent.harness if modelid.HARNESS.fullmatch(agent.harness) else "harness unknown"
    return f"{model} ? {harness} ({agent.name})"
