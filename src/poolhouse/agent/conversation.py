"""Conversation execution through the Agents SDK with the chat's role rails: a configuration of `agent.sdk_runtime`."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from uuid import uuid4

from agents import ModelSettings
from agents.agent import ToolsToFinalOutputResult
from agents.exceptions import MaxTurnsExceeded, UserError

from poolhouse.agent import sdk_runtime
from poolhouse.workspace.localtools import TaskStopped


class Conversation:
    """The model turns and tool calls of one guarded conversation."""

    def __init__(self, chat: Any, schemas: list, run_by: dict, outcome: Any) -> None:
        self.chat, self.schemas, self.run_by, self.outcome = chat, schemas, run_by, outcome
        self.calls: dict[str, dict] = {}
        self.steps = 0
        self.lock = asyncio.Lock()

    async def turn(self, _input: Any) -> sdk_runtime.Turn:
        """Ask the model on the chat's own messages, which hold what the SDK's input would repeat."""
        await self.boundary()
        said, calls = await asyncio.to_thread(self.chat._say, self.schemas)
        self.steps += 1
        if not calls:
            self.chat.messages.append({'role': 'assistant', 'content': said})
            return sdk_runtime.Turn(said)
        self.outcome.rounds += 1
        made = []
        for call in calls:
            call['id'] = f"{call.get('id') or 'call'}_{uuid4().hex}"
            self.calls[call['id']] = call
            made.append((call['id'], call['function']['name'], call['function'].get('arguments') or '{}'))
        self.chat.messages.append({'role': 'assistant', 'content': said, 'tool_calls': calls})
        return sdk_runtime.Turn(said, made)

    async def boundary(self) -> None:
        callback = getattr(self.chat, 'message_boundary', None)
        if callback is not None:
            await asyncio.to_thread(callback)

    async def invoke(self, context: Any, arguments: str) -> str:
        async with self.lock:
            await self.boundary()
            if self.chat.person.finished or self.chat.person.left:
                return json.dumps({'stopped': True})
            await asyncio.to_thread(self.chat._answer, self.calls[context.tool_call_id],
                                    self.run_by, self.outcome)
            return self.chat.messages[-1]['content']

    async def finished(self, context: Any, results: Any) -> ToolsToFinalOutputResult:
        person = self.chat.person
        return ToolsToFinalOutputResult(is_final_output=person.finished or person.left,
                                       final_output=person.summary)


async def _execute(chat: Any, schemas: list, run_by: dict, out: Any, nudge: str) -> bool:

    conversation = Conversation(chat, schemas, run_by, out)
    model = sdk_runtime.Adapter(conversation.turn, conversation.invoke, run_by, 'poolhouse_unknown_tool')
    agent = model.agent('local-chat', schemas, model_settings=ModelSettings(parallel_tool_calls=False),
                        tool_use_behavior=conversation.finished)
    try:
        await sdk_runtime.run(agent, chat.messages, chat.rounds)
        if chat.task and not (chat.person.finished or chat.person.left):
            if chat.rounds is not None and conversation.steps >= chat.rounds:
                return True
            chat.messages.append({'role': 'user', 'content': nudge})
            await sdk_runtime.run(agent, chat.messages, None if chat.rounds is None else chat.rounds - conversation.steps)
        return False
    except MaxTurnsExceeded:
        return True
    except UserError as error:
        # The SDK wraps a tool's exception; a task stop must reach the loop unwrapped.
        if isinstance(error.__cause__, TaskStopped):
            raise error.__cause__
        raise


def execute(chat: Any, schemas: list, run_by: dict, out: Any, nudge: str) -> bool:
    """Run one chat turn and return whether its turn budget was exhausted."""
    return asyncio.run(_execute(chat, schemas, run_by, out, nudge))
