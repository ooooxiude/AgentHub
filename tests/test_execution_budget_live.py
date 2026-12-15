"""Optional real Pi integration. Uses one isolated temporary workspace.

Hold a genuine approval for 65 seconds (more than the 60s active budget).
Requires a working Pi installation, model credentials, and successful model
compliance. Never retries automatically; no existing project files touched.
"""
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
        ws=WorkspaceManager(root/'ws').create('execution budget live test')
        store=AgentStore(root/'db')
        bus=PersistentMessageBus(store,ws)
        async with ToolBridge(bus,approval_timeout=120,turn_wall_timeout=180,tool_timeout=60) as bridge:
            async with bridge.make_team(timeout=60) as team:
                scheduler=AgentScheduler(bus,bridge,team,persist_tools=True)
                await bus.initialize()
                content=('This is a host execution-budget integration test. Use the write tool exactly once '
                         'to create budget-check.txt with content budget-ok in your workspace. The host will '
                         'handle the approval. After the tool succeeds, call complete_task with a concise '
                         'truthful summary, then end. No shell, delegation, or extra file operations.')
                submitted=await bus.submit('budget-live','developer',content)
                rid=submitted['run_id']
                run=asyncio.create_task(scheduler.run('budget-live','developer',content))
                try:
                    deadline=asyncio.get_running_loop().time()+55
                    while not run.done() and asyncio.get_running_loop().time()<deadline:
                        pending=await asyncio.to_thread(bridge.approvals.pending,rid)
                        if pending: break
                        await asyncio.sleep(.1)
                    else:
                        raise AssertionError('No genuine approval request before deadline')
                    assert pending[0]['tool_name']=='write', pending[0]['tool_name']
                    print('Approval pending; intentionally withholding approval for 65 seconds.',flush=True)
                    await asyncio.sleep(65)
                    assert not run.done(), 'Run ended before approval; inspect budget events'
                    assert not (ws.files/'budget-check.txt').exists()
                    assert await asyncio.to_thread(bridge.approvals.decide,pending[0]['id'],True)
                    result=await asyncio.wait_for(asyncio.shield(run),70)
                    print([(t['recipient'],t['status'],t['attempt']) for t in result['tasks']])
                    print('Budget:',[e['payload'] for e in store.events_after(rid) if e['kind']=='execution_budget'])
                    assert result['status']=='succeeded',result
                    assert len(result['tasks'])==1 and result['tasks'][0]['attempt']==1
                    assert (ws.files/'budget-check.txt').read_text().strip()=='budget-ok'
                    usage=next(e['payload'] for e in store.events_after(rid) if e['kind']=='execution_budget')
                    assert usage['approval_wait_seconds']>=60 and usage['active_seconds']<60 and usage['reason'] is None,usage
                    print('PASS: genuine approval exceeded active budget duration; one successful attempt; no replay')
                finally:
                    if not run.done(): run.cancel()
                    await asyncio.gather(run,return_exceptions=True)

if __name__=='__main__': asyncio.run(main())
