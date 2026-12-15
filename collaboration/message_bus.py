"""Async transport facade. SQLite is the authoritative inbox.
No background consumers; a future scheduler explicitly claims work.
Cancellation of an awaiting coroutine does not undo a committed DB operation.
"""
import asyncio
from dataclasses import dataclass
from .store import AgentStore

@dataclass(frozen=True)
class Delivery:
    task_id: str
    attempt: int
    message_id: str
    run_id: str
    workspace_id: str
    recipient: str
    sender: str | None
    content: str
    parent_message_id: str | None

    @classmethod
    def from_row(cls, row):
        return cls(**{k: row['id' if k == 'task_id' else k] for k in cls.__dataclass_fields__})

class PersistentMessageBus:
    def __init__(self, store: AgentStore, workspace, max_messages=32):
        if type(max_messages) is not int or max_messages < 1:
            raise ValueError('Invalid message budget')
        self.store, self.workspace, self.max_messages = store, workspace, max_messages

    async def initialize(self):
        await asyncio.to_thread(self.store.register_workspace,self.workspace)

    async def submit(self, request_id, recipient, content, contract=None):
        if not isinstance(recipient, str) or recipient.strip().lower() != 'auto':
            self.workspace.agent(recipient)
        return await asyncio.to_thread(self.store.submit,self.workspace.id,request_id,recipient,content,contract)

    async def inbox(self, recipient, limit=100):
        self.workspace.agent(recipient)
        return await asyncio.to_thread(self.store.inbox,self.workspace.id,recipient,limit)

    async def receive(self, recipient):
        self.workspace.agent(recipient)
        row = await asyncio.to_thread(self.store.claim_next,self.workspace.id,recipient)
        return Delivery.from_row(row) if row else None

    async def _check(self, delivery):
        if not isinstance(delivery,Delivery) or delivery.workspace_id != self.workspace.id:
            raise ValueError('Wrong workspace or delivery')
        row = await asyncio.to_thread(self.store.get_task,delivery.task_id)
        if not row or Delivery.from_row(row) != delivery:
            raise ValueError('Delivery identity mismatch')

    async def delegate(self, delivery, request_id, recipient, content):
        await self._check(delivery)
        self.workspace.agent(recipient)
        return await asyncio.to_thread(self.store.delegate_active,delivery.task_id,delivery.attempt,request_id,recipient,content,self.max_messages)

    async def delegate_dynamic(self, delivery, request_id, recipient, content, *, title=None, mode='auto', depends_on=(), role=None):
        await self._check(delivery)
        return await asyncio.to_thread(
            self.store.delegate_dynamic,
            delivery.task_id, delivery.attempt, request_id, recipient, content, self.max_messages,
            title=title, mode=mode, depends_on=depends_on, role=role,
        )

    async def plan_tasks(self, delivery, request_id, tasks):
        await self._check(delivery)
        return await asyncio.to_thread(
            self.store.plan_tasks_active,
            delivery.task_id, delivery.attempt, request_id, tasks, self.max_messages,
        )

    async def update_note(self, delivery, note):
        await self._check(delivery)
        return await asyncio.to_thread(self.store.update_task_note, delivery.task_id, delivery.attempt, note)

    async def dependency_results(self, delivery):
        await self._check(delivery)
        return await asyncio.to_thread(self.store.dependency_results, delivery.task_id)

    async def notify(self, delivery, request_id, recipient, content):
        await self._check(delivery)
        self.workspace.agent(recipient)
        return await asyncio.to_thread(self.store.delegate_active,delivery.task_id,delivery.attempt,request_id,recipient,content,self.max_messages,False)

    async def finish(self, delivery, status, result=None, fence_uncertain=False, unexpected=False):
        await self._check(delivery)
        return await asyncio.to_thread(self.store.finish,delivery.task_id,delivery.attempt,status,result,fence_uncertain,unexpected)
