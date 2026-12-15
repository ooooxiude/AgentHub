"""Real Pi smoke test: one host submission; no manual receive or delegate."""
import asyncio
import argparse
import tempfile
from pathlib import Path
from collaboration.workspace import WorkspaceManager
from collaboration.model_profile import configured_team
from collaboration.store import AgentStore
from collaboration.message_bus import PersistentMessageBus
from collaboration.tool_bridge import ToolBridge
from collaboration.scheduler import AgentScheduler

async def main(relay=False):
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)
        ws=WorkspaceManager(root/'ws', **({'team_factory': configured_team} if relay else {})).create('automatic collaboration')
        if relay and not all(a.provider.startswith('relay-') for a in ws.agents):
            raise ValueError('Set AGENTHUB_MODEL_PROFILE=relay before running --relay')
        store=AgentStore(root/'ledger.db')
        bus=PersistentMessageBus(store,ws,max_messages=8)
        async with ToolBridge(bus) as bridge:
            async with bridge.make_team() as team:
                scheduler=AgentScheduler(bus,bridge,team,max_parallel=1)
                # A controlled smoke test exercises all three real agents and a
                # feedback cycle. It does not measure free-form planning quality.
                reviewer='Call send_message once to architect with content VERIFIED. Then call complete_task with summary verified and respond briefly. Do not use shell or files.'
                developer='Call delegate_task once to reviewer with content '+repr(reviewer)+'. Then call complete_task with summary delegated and respond briefly. Do not use shell or files.'
                goal='Call delegate_task once to developer with content '+repr(developer)+'. Then call complete_task with summary delegated and respond briefly. When a later message VERIFIED arrives, call complete_task with summary verified and respond briefly; do not delegate again. Do not use shell or files.'
                result=await scheduler.run('live','architect',goal)
                for t in result['tasks']:
                    print(t['sender'] or 'user','->',t['recipient'],t['status'],t['attempt'])
                print('Run:',result['status'],result['counts'])
                print('Agents:',result['agents'])
                assert result['status']=='succeeded',result
                assert [t['recipient'] for t in result['tasks']]==['architect','developer','reviewer','architect'],result
                assert 'VERIFIED' in result['tasks'][-1]['content']
                agents={a['agent_id']:a for a in result['agents']}
                assert len({a['pid'] for a in agents.values()})==3 and all(a['pid'] for a in agents.values())
                assert agents['architect']['turns']==2 and agents['architect']['generation']==1
                again=await scheduler.run('live','architect',goal)
                assert again['run_id']==result['run_id'] and again['agents']==result['agents']
                print('PASS: automatic real Pi collaboration, feedback, session reuse, idempotent replay')

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--relay', action='store_true', help='exercise the explicitly configured relay team')
    asyncio.run(main(parser.parse_args().relay))
