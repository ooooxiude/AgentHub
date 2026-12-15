"""Explicit opt-in, real DeepSeek-only communication smoke test; not unittest discovery."""
import argparse
import asyncio
import os
import tempfile
from dataclasses import replace
from pathlib import Path
from collaboration.agent_config import default_team
from collaboration.workspace import WorkspaceManager
from collaboration.store import AgentStore
from collaboration.message_bus import PersistentMessageBus
from collaboration.tool_bridge import ToolBridge
from collaboration.scheduler import AgentScheduler

async def main():
    if not os.getenv('DEEPSEEK_API_KEY'):
        raise ValueError('Set DEEPSEEK_API_KEY locally; no credential is printed')
    model = os.getenv('AGENTHUB_MANAGED_ACP_MODEL')
    if not model:
        raise ValueError('Set AGENTHUB_MANAGED_ACP_MODEL to the exact DeepSeek model ID of your endpoint')
    a, _, r = default_team()
    r = replace(r,runtime='acp-managed',model=model,system_prompt='Communication only; no file or test claims.')
    with tempfile.TemporaryDirectory() as d:
        root=Path(d); ws=WorkspaceManager(root/'ws').create('mixed runtime smoke',[a,r])
        store=AgentStore(root/'db'); bus=PersistentMessageBus(store,ws,max_messages=4)
        async with ToolBridge(bus) as bridge:
            async with bridge.make_team() as team:
                result=await AgentScheduler(bus,bridge,team,persist_tools=True).run('live','architect',
                    'Communication-only test. On first turn delegate exactly once to reviewer: send_message to architect with content ACP_RELAY_OK, then complete_task with summary relay complete. Then complete_task yourself and end the turn. On later ACP_RELAY_OK feedback only complete_task and end. Never use shell or files. Do not claim code review.')
                print('Run:',result['status'],result['counts'])
                for t in result['tasks']: print(t['sender'] or 'user','->',t['recipient'],t['status'])
                assert result['status']=='succeeded'
                assert [t['recipient'] for t in result['tasks']]==['architect','reviewer','architect']
                assert 'ACP_RELAY_OK' in result['tasks'][-1]['content']
                print('PASS: real DeepSeek Pi + managed ACP communication relay')

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__); parser.add_argument('--live',action='store_true'); args=parser.parse_args()
    if not args.live: parser.error('Explicit --live required; this spends DeepSeek API tokens')
    asyncio.run(main())
