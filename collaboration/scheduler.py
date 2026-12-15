"""Single-owner, run-scoped scheduler. One active run per instance.
No automatic retry of uncertain side effects. Parallel tools are not sandboxed.
"""
import asyncio
from .message_bus import Delivery
from .execution_budget import BudgetExceeded
from agent_runtime.tool_events import normalize_tool_event

class AgentScheduler:
    def __init__(self, bus, bridge, team, max_parallel=1, persist_tools=False):
        if type(max_parallel) is not int or not 1 <= max_parallel <= len(bus.workspace.agents):
            raise ValueError('Invalid parallel limit')
        self.bus, self.bridge, self.team = bus, bridge, team
        self.max_parallel = max_parallel
        self.persist_tools = persist_tools
        self._lock = asyncio.Lock()

    async def _db(self, method, *args):
        # A cancelled await cannot roll back a committed transaction. Wait for
        # this operation before propagating cancellation to the caller.
        op = asyncio.create_task(asyncio.to_thread(method,*args))
        try:
            return await asyncio.shield(op)
        except asyncio.CancelledError:
            await op
            raise

    async def _execute(self, delivery):
        unexpected = False
        try:
            if self.persist_tools:
                async def on_event(raw):
                    detail = normalize_tool_event(raw)
                    if detail is not None:
                        await self._db(self.bus.store.record_tool_event, delivery.task_id, delivery.attempt, detail)
                turn = await self.bridge.run_turn(self.team, delivery, on_event=on_event)
            else:
                turn = await self.bridge.run_turn(self.team, delivery)
            result = turn.result
            status = 'succeeded' if result.success and turn.completion else 'failed'
            payload = {'output':result.output,'summary':turn.completion,
                       'error':None if status=='succeeded' else (result.error or 'Missing completion proposal')}
            if getattr(turn,'review',None) is not None: payload['review']=turn.review
        except asyncio.CancelledError:
            await self.bus.finish(delivery,'interrupted',{'error':'Scheduler interrupted; inspect side effects'})
            raise
        except BudgetExceeded as exc:
            status, payload = 'interrupted', {'error':f'Execution budget exceeded: {exc.reason}; inspect side effects', 'budget':exc.usage}
        except Exception as exc:
            unexpected = True
            status, payload = 'failed', {'error':f'{type(exc).__name__}: unexpected execution error; inspect ledger'}
        if not await self.bus.finish(delivery,status,payload,True,unexpected):
            raise RuntimeError('Execution attempt lost ownership')
        if status!='succeeded' and (await self._db(self.bus.store.run_info,delivery.workspace_id,delivery.run_id))['stop_requested']:
            raise RuntimeError('Uncertain execution failure; recovery required')

    async def run(self, request_id, recipient, content, contract=None):
        async with self._lock:
            await self.bus.initialize()
            submitted = await self.bus.submit(request_id,recipient,content,contract)
            return await self._drain(submitted['run_id'])

    async def _drain(self, run_id):
        from .worktree import WorktreeManager
        store, wid = self.bus.store, self.bus.workspace.id
        worktree_isolated = await self._db(WorktreeManager(self.bus.workspace).enabled)
        active = {}
        active_modes = {}
        claimed = []
        try:
            while True:
                rows = await self._db(store.run_snapshot,wid,run_id)
                # A pre-existing running row is not ours. Never steal or replay it.
                owned = {d.task_id for d in active.values()}
                if any(r['status']=='running' and r['id'] not in owned for r in rows):
                    raise RuntimeError('Run has an unresolved running attempt; recovery required')
                if any(r['status'] in ('failed','interrupted','cancelled') for r in rows):
                    await self._db(store.isolate_failed_tasks,wid,run_id)
                busy = {d.recipient for d in active.values()}
                for agent in self.bus.workspace.agents:
                    if len(active)>=self.max_parallel: break
                    if agent.id in busy: continue
                    # In shared-directory mode, serialize tasks marked mode='write' while allowing
                    # concurrent read/planning/auto tasks. With Git worktrees, write tasks can run in parallel.
                    allow_write = worktree_isolated or ('write' not in active_modes.values())
                    # Shield claim + retain ownership even on cancellation.
                    op = asyncio.create_task(asyncio.to_thread(store.claim_for_run,wid,run_id,agent.id,allow_write))
                    try:
                        row = await asyncio.shield(op)
                    except asyncio.CancelledError:
                        row = await op
                        if row: claimed.append(Delivery.from_row(row))
                        raise
                    if row:
                        d = Delivery.from_row(row)
                        claimed.append(d)
                        task = asyncio.create_task(self._execute(d))
                        active[task] = d
                        active_modes[task] = row.get('mode', 'auto')
                if active:
                    done,_ = await asyncio.wait(active,return_when=asyncio.FIRST_COMPLETED)
                    for task in done:
                        await task
                        active.pop(task)
                        active_modes.pop(task, None)
                    continue
                settled = await self._db(store.settle_run,wid,run_id)
                if settled:
                    return {**settled,'tasks':await self._db(store.run_snapshot,wid,run_id),'agents':self.team.snapshot()}
                # Queued work blocked by another run, cyclic/unmet dependency, or an unresolved attempt.
                raise RuntimeError('Run cannot make progress; check agent ownership or task dependencies')
        except BaseException:
            for task in active: task.cancel()
            await asyncio.gather(*active,return_exceptions=True)
            # Includes claims cancelled before a worker coroutine started.
            for delivery in claimed:
                await self.bus.finish(delivery,'interrupted',{'error':'Scheduler stopped; inspect side effects'})
            # Do not cancel foreign/unresolved attempts; no implicit recovery.
            raise
