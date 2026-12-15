"""Opt-in DeepSeek-only capability routing + usage smoke test; never discovered as a unittest."""
import argparse
import asyncio
import os
import tempfile
from dataclasses import replace
from pathlib import Path
from collaboration.agent_config import default_team
from collaboration.cost_routing import CostRouter
from collaboration.workspace import WorkspaceManager
from collaboration.store import AgentStore
from collaboration.message_bus import PersistentMessageBus
from collaboration.tool_bridge import ToolBridge
from collaboration.scheduler import AgentScheduler

async def main():
    router=CostRouter.from_env()
    if router is None or not router.deepseek_only or any(p.provider!='deepseek' for p in router.profiles):
        raise ValueError('Configure an explicitly DeepSeek-only routing JSON first')
    if not os.getenv('DEEPSEEK_API_KEY') or not os.getenv('AGENTHUB_MANAGED_ACP_MODEL'):
        raise ValueError('Set existing DeepSeek ACP credentials and exact model ID locally')
    a,_,r=default_team()
    r=replace(r,runtime='acp-managed',model=os.environ['AGENTHUB_MANAGED_ACP_MODEL'],system_prompt='Communication-only collaborator. Return received text; do not claim code review.')
    # Verify candidate availability before API requests. Capabilities/prices are local declarations.
    for agent in (a,r): router.candidates(agent,'communication smoke test')
    router.candidates(r,'communication smoke test',required_capability='communication')
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp); ws=WorkspaceManager(root/'ws').create('cost smoke',[a,r]); store=AgentStore(root/'db'); bus=PersistentMessageBus(store,ws,max_messages=2)
        async with ToolBridge(bus,cost_router=router) as bridge:
            async with bridge.make_team() as team:
                result=await AgentScheduler(bus,bridge,team,persist_tools=True).run('cost-live','architect','Communication-only test: call delegate_task exactly once with recipient capability:communication and content "Complete your local task with summary COST_ROUTING_OK. Do not delegate or use native tools." Then complete your own task and end. Do not use shell or files. No review claims.')
        print('Run:',result['status'],result['counts'])
        with store._connection() as db:
            rows=[dict(row) for row in db.execute('SELECT agent_id,profile,estimate,actual,state FROM cost_decisions ORDER BY rowid')]
            for row in rows: print(row)
            routed=db.execute("SELECT count(*) FROM events WHERE kind='agent_routed'").fetchone()[0]
        assert result['status']=='succeeded', 'Run did not succeed; inspect tasks and usage'
        assert [t['recipient'] for t in result['tasks']]==['architect','reviewer'] and routed==1
        assert len(rows)==2 and all(row['state']=='settled' and row['actual'] is not None for row in rows), 'Incomplete provider usage; no verified total'
        assert result['tasks'][-1]['result']['summary']=='COST_ROUTING_OK', 'Unexpected relay content'
        print('PASS: real DeepSeek capability delegation and usage settlement')

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__); parser.add_argument('--live',action='store_true'); args=parser.parse_args()
    if not args.live: parser.error('Explicit --live required; consumes DeepSeek API tokens')
    asyncio.run(main())
