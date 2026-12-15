"""Single-host run ownership. Observers never own execution tasks."""
import asyncio
from dataclasses import dataclass
import os
from .message_bus import PersistentMessageBus
from .tool_bridge import ToolBridge
from .scheduler import AgentScheduler
from .store import ConflictError
from .execution_budget import seconds
from .maintenance_lock import MaintenanceLock
from .worktree import WorktreeError

@dataclass
class _Runtime:
    bus: object
    bridge: object
    team: object
    scheduler: object
    maintenance: object = None
    active: asyncio.Task | None = None
    run_id: str | None = None
    error: str | None = None

class RunService:
    def __init__(self, store, workspaces, bridge_factory=ToolBridge, permission_default="strict", run_timeout=None, max_parallel=None):
        self.store, self.workspaces, self.bridge_factory = store, workspaces, bridge_factory
        self.permission_default = permission_default
        self.run_timeout = seconds(run_timeout, 'AGENTHUB_RUN_TIMEOUT', 1800)
        self.max_parallel = max_parallel
        self._runtimes = {}
        self._lock = asyncio.Lock()
        self._closing = False

    def _parallel_limit(self, agent_count):
        if self.max_parallel is not None:
            return max(1, min(int(self.max_parallel), agent_count))
        raw = os.getenv('AGENTHUB_MAX_PARALLEL', '').strip()
        if raw:
            try:
                value = int(raw)
                if value >= 1:
                    return min(value, agent_count)
            except ValueError:
                pass
        return max(1, agent_count)

    async def _runtime(self, wid):
        if wid not in self._runtimes:
            ws = await asyncio.to_thread(self.workspaces.load, wid)
            lock = MaintenanceLock(ws)
            try:
                lock.acquire()
            except WorktreeError as exc:
                raise ConflictError(str(exc)) from exc
            bridge = None
            try:
                # Refuse new sessions while an interrupted integration needs reconciliation.
                from .integration import IntegrationManager
                if (ws.directory / 'integration.sqlite3').exists():
                    IntegrationManager(ws)._barrier()
                bus = PersistentMessageBus(self.store, ws)
                await bus.initialize()
                bridge = self.bridge_factory(bus)
                await asyncio.to_thread(self._ensure_mode, bridge.approvals)
                await bridge.start()
                team = bridge.make_team()
                runtime = _Runtime(bus, bridge, team, AgentScheduler(bus, bridge, team, max_parallel=self._parallel_limit(len(ws.agents)), persist_tools=True), maintenance=lock)
            except BaseException as exc:
                try:
                    if bridge is not None: await bridge.close()
                finally:
                    lock.release()
                if isinstance(exc, WorktreeError): raise ConflictError(str(exc)) from exc
                raise
            self._runtimes[wid] = runtime
        return self._runtimes[wid]

    def _ensure_mode(self, manager):
        manager.set_mode(manager.mode(self.permission_default))

    async def permission(self,wid,mode=None):
        from .approval import ApprovalManager
        async with self._lock:
            ws=await asyncio.to_thread(self.workspaces.load,wid)
            manager=await asyncio.to_thread(ApprovalManager,self.store,ws)
            if mode is None: return {'mode':await asyncio.to_thread(manager.mode,self.permission_default)}
            if await asyncio.to_thread(self.store.unresolved_runs,wid):
                raise ConflictError('Finish or recover the active run before changing permission mode')
            return {'mode':await asyncio.to_thread(manager.set_mode,mode)}

    async def submit(self, wid, request_id, recipient, content, contract=None):
        # Keep DB submission and scheduling together even if HTTP caller cancels.
        async def operation():
            async with self._lock:
                if self._closing: raise ConflictError('Service closing')
                runtime = await self._runtime(wid)
                existing = await asyncio.to_thread(self.store.lookup_request, wid, request_id)
                if existing:
                    # Revalidate payload, return original IDs; never implicitly replay.
                    return await runtime.bus.submit(request_id, recipient, content, contract)
                if runtime.active and not runtime.active.done():
                    raise ConflictError('Workspace already has an active run')
                if await asyncio.to_thread(self.store.unresolved_runs, wid):
                    raise ConflictError('Workspace requires recovery before new execution')
                # Reset only failed sessions before a NEW explicit run; no task replay.
                for agent in runtime.team.snapshot():
                    if agent['state']=='failed': await runtime.team.reset(agent['agent_id'])
                result = await runtime.bus.submit(request_id, recipient, content, contract)
                runtime.run_id, runtime.error = result['run_id'], None
                runtime.active = asyncio.create_task(self._execute(runtime, request_id, recipient, content, contract))
                return result
        op = asyncio.create_task(operation())
        try:
            return await asyncio.shield(op)
        except asyncio.CancelledError:
            await op
            raise

    async def _execute(self, rt, request_id, recipient, content, contract=None):
        worker = asyncio.create_task(rt.scheduler.run(request_id, recipient, content, contract))
        try:
            done, _ = await asyncio.wait({worker}, timeout=self.run_timeout)
            if done:
                await worker
                return
            # The same durable fence as an explicit stop, before cancelling
            # the scheduler. If normal settlement won the race, keep it.
            wid, rid = rt.bus.workspace.id, rt.run_id
            fenced = await asyncio.to_thread(self.store.request_stop,wid,rid,'run_wall_timeout')
            if not fenced:
                await worker
                return
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            await rt.team.close()
            await rt.bridge.close()
            await asyncio.to_thread(self.store.settle_run,wid,rid,True)
            if self._runtimes.get(wid) is rt:
                if rt.maintenance: rt.maintenance.release()
                self._runtimes.pop(wid,None)
        except asyncio.CancelledError:
            rt.error = 'Host stopped; recovery required'
            raise
        except Exception:
            # Never replay an ambiguous attempt. Do not disclose raw exception secrets.
            rt.error = 'Scheduler stopped unexpectedly; inspect ledger before recovery'
        finally:
            if not worker.done(): worker.cancel()
            await asyncio.gather(worker,return_exceptions=True)

    async def snapshot(self, wid, rid):
        info = await asyncio.to_thread(self.store.run_info, wid, rid)
        tasks = await asyncio.to_thread(self.store.run_snapshot, wid, rid)
        rt = self._runtimes.get(wid)
        owned = bool(rt and rt.run_id == rid and rt.active and not rt.active.done())
        status = info['terminal']['status'] if info['terminal'] else ('stop_requested' if owned and info['stop_requested'] else 'running' if owned else 'recovery_required')
        return {**info, 'status':status,'tasks':tasks,'agents':rt.team.snapshot() if rt else [],
                'error':rt.error if rt and rt.run_id==rid else None}

    async def events(self, wid, rid, cursor=0, limit=500):
        await asyncio.to_thread(self.store.run_info, wid, rid)
        return await asyncio.to_thread(self.store.events_after, rid, cursor, limit)

    async def pending(self, wid, rid):
        await asyncio.to_thread(self.store.run_info, wid, rid)
        rt = self._runtimes.get(wid)
        if not rt or rt.run_id != rid or not rt.active or rt.active.done(): return []
        return await asyncio.to_thread(rt.bridge.approvals.pending, rid)

    async def decide(self, wid, rid, approval_id, allow, allow_run_tests=False):
        # Scope authorization to the active run, not merely the workspace.
        pending = await self.pending(wid,rid)
        if not any(a['id']==approval_id for a in pending): return False
        return await asyncio.to_thread(self._runtimes[wid].bridge.approvals.decide, approval_id, allow, allow_run_tests) if allow_run_tests else await asyncio.to_thread(self._runtimes[wid].bridge.approvals.decide, approval_id, allow)

    async def stop(self,wid,rid):
        async def operation():
            async with self._lock:
                info=await asyncio.to_thread(self.store.run_info,wid,rid)
                if info['terminal']: return await self.snapshot(wid,rid)
                rt=self._runtimes.get(wid)
                if not rt or rt.run_id!=rid or not rt.active or rt.active.done():
                    raise ConflictError('No owned active run; use recovery after inspection')
                await asyncio.to_thread(self.store.request_stop,wid,rid)
                rt.active.cancel()
                await asyncio.gather(rt.active,return_exceptions=True)
                # Close all sessions before releasing this workspace for new runs.
                await rt.team.close()
                await rt.bridge.close()
                if rt.maintenance: rt.maintenance.release()
                self._runtimes.pop(wid,None)
                await asyncio.to_thread(self.store.settle_run,wid,rid,True)
                return await self.snapshot(wid,rid)
        op=asyncio.create_task(operation())
        try: return await asyncio.shield(op)
        except asyncio.CancelledError:
            await op
            raise

    async def recover(self,wid,rid,confirmed):
        """Abandon an uncertain run, never replay it. Operator must inspect
        old processes and side effects before confirming.
        """
        if confirmed is not True: raise ConflictError('Explicit inspection confirmation required')
        async with self._lock:
            info=await asyncio.to_thread(self.store.run_info,wid,rid)
            rt=self._runtimes.get(wid)
            if rt and rt.active and not rt.active.done(): raise ConflictError('Workspace has active execution')
            if info['terminal']: return await self.snapshot(wid,rid)
            if rt:
                await rt.team.close()
                await rt.bridge.close()
                if rt.maintenance: rt.maintenance.release()
                self._runtimes.pop(wid,None)
            await asyncio.to_thread(self.store.request_stop,wid,rid,'operator_abandon')
            await asyncio.to_thread(self.store.settle_run,wid,rid,True)
            return await self.snapshot(wid,rid)

    async def manage_history(self,wid,rid,title=None,delete=False):
        async with self._lock:
            rt=self._runtimes.get(wid)
            if rt and rt.run_id==rid and rt.active and not rt.active.done():
                raise ConflictError('Run is still executing')
            return await asyncio.to_thread(self.store.manage_history,wid,rid,title,delete)

    async def close(self):
        async with self._lock:
            self._closing = True
            for rt in self._runtimes.values():
                if rt.active and not rt.active.done(): rt.active.cancel()
            await asyncio.gather(*(rt.active for rt in self._runtimes.values() if rt.active),return_exceptions=True)
            for rt in self._runtimes.values():
                try: await rt.team.close()
                finally:
                    try: await rt.bridge.close()
                    finally:
                        if rt.maintenance: rt.maintenance.release()
