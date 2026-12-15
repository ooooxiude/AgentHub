"""Long-lived logical agents. One serialized execution lane per agent.

Sessions survive successful turns, not host restarts. Failed sessions require
explicit reset; never silently discard context or replay a side-effecting turn.
"""
import asyncio
from dataclasses import dataclass, field
from typing import Any
import math
import os

from .workspace import Workspace



@dataclass
class _Slot:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    session: Any = None
    state: str = 'idle'
    turns: int = 0
    generation: int = 0
    selected_model: str | None = None


class TeamSessions:
    def __init__(self, workspace: Workspace, factory=None, timeout=None, agent_factory=None, registry=None):
        self.workspace = workspace
        from agent_runtime.registry import default_registry
        self._registry = registry or default_registry()
        self._factory = factory
        self._agent_factory = agent_factory
        self.timeout = float(timeout if timeout is not None else os.getenv('PI_TEAM_TIMEOUT', '300'))
        if not math.isfinite(self.timeout) or self.timeout <= 0:
            raise ValueError('timeout must be finite and positive')
        self._slots = {a.id: _Slot() for a in workspace.agents}
        self._closed = False
        self._close_lock = asyncio.Lock()

    def snapshot(self):
        return [{'agent_id': a.id, 'session_id': self.workspace.session_id(a.id),
                 'runtime': a.runtime, 'provider': a.provider, 'model': s.selected_model or a.model, 'state': s.state,
                 'pid': s.session.pid if s.session else None,
                 'remote_session_id': getattr(s.session, 'remote_session_id', None) if s.session else None,
                 'turns': s.turns, 'generation': s.generation}
                for a in self.workspace.agents for s in [self._slots[a.id]]]

    async def prompt(self, agent_id, message, on_event=None, external_budget=False, routed_model=None):
        agent = self.workspace.agent(agent_id)
        if not isinstance(message, str) or not message.strip():
            raise ValueError('message must not be empty')
        slot = self._slots[agent_id]
        async with slot.lock:
            if self._closed:
                raise RuntimeError('TeamSessions is closed')
            if slot.state == 'failed':
                raise RuntimeError('Session failed; explicit reset required')
            slot.state = 'running'
            try:
                # Routing mode uses fresh turns; only durable handoff context survives.
                if routed_model is not None:
                    if slot.session is not None:
                        await slot.session.close()
                        slot.session = None
                    slot.turns = 0
                slot.selected_model = routed_model or agent.model
                if slot.session is None:
                    from .worktree import WorktreeManager
                    cwd = (await asyncio.to_thread(self.workspace.agent_files, agent_id)
                           if WorktreeManager(self.workspace).enabled() else self.workspace.files)
                    kwargs = dict(workspace=cwd, provider=agent.provider, model=slot.selected_model)
                    slot.session = (self._agent_factory(agent, **kwargs) if self._agent_factory
                                    else self._factory(**kwargs) if self._factory is not None
                                    else self._registry.create(agent.runtime, **kwargs))
                    slot.generation += 1
                    await slot.session.start()
                # Role is supplied as an initial trusted host instruction in the
                # first prompt, not a provider-level system message.
                text = message
                if slot.turns == 0 or getattr(slot.session, 'fresh_turns', False) is True:
                    text = f'Agent identity: {agent.name} ({agent.id})\nRole: {agent.system_prompt}\n\nTask:\n{message}'
                result = await slot.session.prompt(text, timeout=None if external_budget else self.timeout, on_event=on_event)
                if not result.success:
                    slot.state = 'failed'
                    await slot.session.close()
                    slot.session = None
                    return result
                slot.turns += 1
                slot.state = 'idle'
                return result
            except BaseException:
                slot.state = 'failed'
                if slot.session is not None:
                    await slot.session.close()
                    slot.session = None
                raise

    async def reset(self, agent_id):
        """Explicitly discard in-memory context; never delete shared files."""
        slot = self._slots[agent_id]
        async with slot.lock:
            if self._closed:
                raise RuntimeError('TeamSessions is closed')
            if slot.session is not None:
                await slot.session.close()
                slot.session = None
            slot.turns = 0
            slot.selected_model = None
            slot.state = 'idle'

    async def close(self):
        """Graceful shutdown: finish active turns, reject queued/new turns."""
        async with self._close_lock:
            self._closed = True
            async def close_slot(slot):
                async with slot.lock:
                    if slot.session is not None:
                        await slot.session.close()
                        slot.session = None
                    slot.state = 'closed'
            results = await asyncio.gather(*(close_slot(s) for s in self._slots.values()), return_exceptions=True)
            for result in results:
                if isinstance(result, BaseException):
                    raise result

    async def __aenter__(self):
        if self._closed:
            raise RuntimeError('TeamSessions is closed')
        return self

    async def __aexit__(self, *args):
        await self.close()
