"""Shared test helpers for agent tests."""

import asyncio


def collect_events(agent, task):
    """Run an agent and collect all events into a list."""
    async def go() -> list:
        return [event async for event in agent.run(task)]

    return asyncio.run(go())