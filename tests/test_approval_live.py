"""Real Pi integration; simulated trusted human decisions, temporary workspace."""
import asyncio
from pathlib import Path
import tempfile
from collaboration.workspace import WorkspaceManager
from collaboration.store import AgentStore
from collaboration.message_bus import PersistentMessageBus
from collaboration.tool_bridge import ToolBridge

async def main():
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)
        ws=WorkspaceManager(root/'ws').create('live approval')
        store=AgentStore(root/'db.sqlite3'); bus=PersistentMessageBus(store,ws)
        await bus.initialize()
        await bus.submit('live','developer','Use the write tool exactly once to create allowed.txt containing ALLOWED, and exactly once to create denied.txt containing DENIED. Do not use any other file or shell tool. If denied, do not retry or bypass it. Call complete_task with a short summary and respond briefly.')
        d=await bus.receive('developer')
        async with ToolBridge(bus,approval_timeout=30) as bridge:
            async with bridge.make_team() as team:
                async def approve():
                    while True:
                        for row in await asyncio.to_thread(bridge.approvals.pending,d.run_id):
                            allowed=row['tool_name']=='write' and row['arguments'].get('path')=='allowed.txt'
                            # Also accept an absolute path to precisely the expected file.
                            if row['tool_name']=='write':
                                path=row['arguments'].get('path','')
                                allowed=(ws.files / path).resolve()==(ws.files/'allowed.txt').resolve()
                            print('Approval:',row['tool_name'],row['arguments'].get('path'), 'allow' if allowed else 'deny',flush=True)
                            await asyncio.to_thread(bridge.approvals.decide,row['id'],allowed)
                        await asyncio.sleep(.15)
                watcher=asyncio.create_task(approve())
                try:
                    turn=await bridge.run_turn(team,d)
                finally:
                    watcher.cancel(); await asyncio.gather(watcher,return_exceptions=True)
                if not turn.result.success: raise RuntimeError(turn.result.error)
                assert turn.completion, 'Missing completion proposal'
                assert (ws.files/'allowed.txt').read_text(encoding='utf-8').strip()=='ALLOWED', 'Approved write missing'
                assert not (ws.files/'denied.txt').exists(), 'Denied write executed'
                kinds=[e['kind'] for e in store.events_after(d.run_id)]
                assert 'approval_consumed' in kinds and 'approval_denied' in kinds, kinds
                assert await bus.finish(d,'succeeded',{'summary':turn.completion})
                print('PASS: real Pi pre-execution approval, approved file created, denied file absent')

if __name__=='__main__': asyncio.run(main())
