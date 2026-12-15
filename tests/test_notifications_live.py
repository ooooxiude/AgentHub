"""Real Pi smoke test: a passive notification must not schedule a turn."""
import asyncio
from pathlib import Path
import tempfile
from collaboration.workspace import WorkspaceManager
from collaboration.store import AgentStore
from collaboration.message_bus import PersistentMessageBus
from collaboration.tool_bridge import ToolBridge
from collaboration.scheduler import AgentScheduler

async def main():
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)
        ws=WorkspaceManager(root/'ws').create('passive notification smoke test')
        store=AgentStore(root/'ledger.db')
        bus=PersistentMessageBus(store,ws,max_messages=8)
        async with ToolBridge(bus) as bridge:
            async with bridge.make_team() as team:
                scheduler=AgentScheduler(bus,bridge,team,max_parallel=1)
                reviewer='This is a communication-only test, not code review. Read your own passive notifications context. Report the marker you actually received in complete_task; if absent, report missing, never fabricate. Do not delegate or use files or shell.'
                developer='This is an explicit communication-only relay test. The notification belongs to reviewer, not you; your inbox should be empty. Do not inspect or invent a marker. Call delegate_task exactly once to reviewer with content '+repr(reviewer)+'. Then call complete_task and end your turn. Do not use files or shell.'
                goal='This is a communication smoke test, not a coding task. Call notify exactly once to reviewer with content FYI_MARKER_7349. Then call delegate_task exactly once to developer with content '+repr(developer)+'. Call complete_task and end your turn. Do not use files or shell.'
                result=await scheduler.run('live-notify','architect',goal,{'required_agents':['architect','developer','reviewer']})
                tasks=result['tasks']; print([(t['recipient'],t['status'],t['attempt']) for t in tasks])
                assert result['status']=='succeeded',result
                assert [t['recipient'] for t in tasks]==['architect','developer','reviewer'],result
                assert len(store.notifications(ws.id,result['run_id'],'reviewer'))==1
                import json
                assert 'FYI_MARKER_7349' in json.dumps(tasks[-1]['result'],ensure_ascii=False),tasks[-1]
                notices=[e for e in store.events_after(result['run_id']) if e['kind']=='notification_sent']
                assert len(notices)==1,notices
                print('PASS: passive notice persisted; no extra turn; later reviewer received context')

if __name__=='__main__': asyncio.run(main())
