"""Host-side monotonic execution budgets; no automatic retries.

Approval pauses are granted only by the authenticated host approval gate,
not by model text or arbitrary RPC events. A hard wall limit always applies.
"""
import asyncio
import math
import os
import time


def seconds(value, env, default):
    value = float(os.getenv(env, str(default)) if value is None else value)
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f'{env} must be finite and positive')
    return value


class BudgetExceeded(TimeoutError):
    def __init__(self, reason, usage):
        super().__init__(reason)
        self.reason = reason
        self.usage = usage


class TurnBudget:
    def __init__(self, active, wall, tool, approval, clock=time.monotonic):
        self.active_limit, self.wall_limit, self.tool_limit, self.approval_limit = active, wall, tool, approval
        self.clock = clock
        self.started = self.last = clock()
        self.active = 0.0
        self.pauses = {}  # call id -> fixed monotonic expiry; polling cannot renew it
        self.seen = set()
        self.tools = {}  # observed execution start -> elapsed, excluding its own approval
        self.reason = None
        self.closed = False
        self._final_usage = None

    def _update(self):
        now = self.clock()
        # Charge only the interval not covered by a still-valid approval pause.
        until = max(self.pauses.values(), default=self.last)
        # A separately executing tool must never receive free time from
        # another tool's approval. Also charge the turn while any observed
        # tool can execute (Pi normally executes these calls serially).
        if self.tools:
            until = min(until, min(self.pauses.get(call, self.last) for call in self.tools))
        self.active += max(0.0, now - max(self.last, until))
        for call in self.tools:
            self.tools[call] += max(0.0, now - max(self.last, self.pauses.get(call, self.last)))
        self.last = now
        if self.reason is None:
            if now - self.started >= self.wall_limit:
                self.reason = 'turn_wall_timeout'
            elif self.active >= self.active_limit:
                self.reason = 'turn_active_timeout'
            elif any(elapsed >= self.tool_limit for elapsed in self.tools.values()):
                self.reason = 'tool_execution_timeout'
        return self.reason

    def expired(self):
        return self.closed or self._update() is not None

    def gate(self, call_id, decision, expires_at=None):
        self._update()
        if self.reason or self.closed:
            return
        if decision == 'pending':
            if call_id not in self.seen:
                self.seen.add(call_id)
                # The durable approval expiration is authoritative. Never grant
                # a longer pause than the configured per-approval limit.
                left = self.approval_limit if expires_at is None else min(self.approval_limit, max(0.0, expires_at - time.time()))
                self.pauses[call_id] = self.last + left
        else:
            self.pauses.pop(call_id, None)
            if decision != 'allow':
                self.tools.pop(call_id, None)

    def event(self, raw):
        from agent_runtime.tool_events import normalize_tool_event
        event = normalize_tool_event(raw)
        if event is None:
            return
        self._update()
        call = event['tool_call_id']
        if event['phase'] == 'start':
            self.tools.setdefault(call, 0.0)
        else:
            self.tools.pop(call, None)
            self.pauses.pop(call, None)

    def usage(self):
        if self._final_usage is not None: return dict(self._final_usage)
        self._update()
        wall = self.last - self.started
        return {'active_seconds': round(self.active, 3), 'approval_wait_seconds': round(max(0.0, wall-self.active), 3),
                'wall_seconds': round(wall, 3), 'reason': self.reason,
                'active_limit': self.active_limit, 'wall_limit': self.wall_limit, 'tool_limit': self.tool_limit, 'approval_limit': self.approval_limit}

    async def run(self, awaitable):
        """Own and join the turn task even on external cancellation."""
        task = asyncio.create_task(awaitable)
        try:
            while not task.done() and not self.expired():
                await asyncio.wait({task}, timeout=.05)
            if self._update():
                raise BudgetExceeded(self.reason, self.usage())
            return task.result()
        finally:
            # Fence bridge RPCs before asking the runtime to cancel/close.
            self._final_usage = self.usage()
            self.closed = True
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
