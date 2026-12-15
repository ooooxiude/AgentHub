"""Explicit live tool smoke test, not automatic orchestration. Uses real tokens."""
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
        ws=WorkspaceManager(root/'ws').create('live tools')
        store=AgentStore(root/'ledger.db'); bus=PersistentMessageBus(store,ws,max_messages=4)
        await bus.initialize()
        async with ToolBridge(bus) as bridge:
            async with bridge.make_team() as team:
                await bus.submit('live','architect','Call list_agents, then call delegate_task exactly once with recipient developer and content "Call send_message exactly once to architect with content VERIFIED, then call complete_task with a short summary." Then call complete_task with summary delegated and respond briefly. Do not use shell or files.')
                a=await bus.receive('architect')
                seen=[]
                async def observe(event):
                    if event.get('type') in ('tool_execution_start','tool_execution_end'):
                        name=event.get('toolName') or event.get('tool_name')
                        if name: seen.append(name); print(event['type'],name)
                ar=await bridge.run_turn(team,a,on_event=observe)
                if not ar.result.success: raise RuntimeError(ar.result.error)
                assert ar.completion, 'Architect did not call complete_task'
                assert len(await bus.inbox('developer'))==1, 'Expected exactly one persisted delegation'
                assert await bus.finish(a,'succeeded',{'output':ar.result.output,'summary':ar.completion})
                d=await bus.receive('developer'); assert d.sender=='architect'
                dr=await bridge.run_turn(team,d,on_event=observe)
                if not dr.result.success: raise RuntimeError(dr.result.error)
                assert dr.completion, 'Developer did not call complete_task'
                assert await bus.finish(d,'succeeded',{'output':dr.result.output,'summary':dr.completion})
                reply=await bus.inbox('architect'); assert len(reply)==1 and 'VERIFIED' in reply[0]['content'] and reply[0]['sender']=='developer', reply
                print('PASS: real Pi tools -> durable delegation -> independent Pi -> feedback')
                print('PASS: Architect feedback remains queued; no automatic scheduler yet')
                print('PIDs:',team.snapshot())

if __name__=='__main__': asyncio.run(main())
