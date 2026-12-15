"""Opt-in DeepSeek-only cross-runtime, cross-worktree artifact smoke test."""
import argparse
import asyncio
import os
import tempfile
from dataclasses import replace
from pathlib import Path
from uuid import uuid4
from collaboration.agent_config import default_team
from collaboration.workspace import WorkspaceManager
from collaboration.worktree import WorktreeManager
from collaboration.store import AgentStore
from collaboration.message_bus import PersistentMessageBus
from collaboration.tool_bridge import ToolBridge
from collaboration.scheduler import AgentScheduler

async def main():
    if not os.getenv('DEEPSEEK_API_KEY') or not os.getenv('AGENTHUB_MANAGED_ACP_MODEL'):
        raise ValueError('Set DEEPSEEK_API_KEY and AGENTHUB_MANAGED_ACP_MODEL locally')
    a,_,r=default_team(); r=replace(r,runtime='acp-managed',model=os.environ['AGENTHUB_MANAGED_ACP_MODEL'],system_prompt='Communication-only artifact reader. Do not claim native file or code review.')
    with tempfile.TemporaryDirectory() as d:
        root=Path(d); ws=WorkspaceManager(root/'ws').create('artifact smoke',[a,r]); m=WorktreeManager(ws)
        m._git('init','-b','integration'); m._git('config','user.name','AgentHub Test'); m._git('config','user.email','test@example.invalid'); m._git('commit','--allow-empty','-m','base'); m.enable()
        marker='ARTIFACT_'+uuid4().hex
        (ws.agent_files('architect')/'design.md').write_text(marker,encoding='utf-8')
        assert not (ws.agent_files('reviewer')/'design.md').exists()
        store=AgentStore(root/'db'); bus=PersistentMessageBus(store,ws,max_messages=4)
        async with ToolBridge(bus) as bridge:
            async with bridge.make_team() as team:
                result=await AgentScheduler(bus,bridge,team,persist_tools=True).run('live','architect',
                  'Artifact communication-only smoke test. First turn: publish_artifact with name design.md, path design.md, recipients [reviewer], parents []; do not read the file yourself. Delegate once to reviewer, including only the returned artifact ID and instructions to call read_artifact with offset 0, then complete_task with exactly the returned text as summary. Complete your own task and end. Do not use shell, write files, send extra messages or claim review.')
        print('Run:',result['status'],result['counts'])
        assert result['status']=='succeeded', 'Run did not succeed'
        assert [t['recipient'] for t in result['tasks']]==['architect','reviewer'], 'Unexpected task chain'
        with store._connection() as db:
            pubs=db.execute('SELECT id,source,producer,recipients FROM artifact_versions').fetchall()
            assert len(pubs)==1 and pubs[0]['source']=='design.md' and pubs[0]['producer']=='architect'
            reads=db.execute("SELECT payload FROM events WHERE kind='artifact_read'").fetchall()
            import json
            assert any(json.loads(row[0])['agent']=='reviewer' and json.loads(row[0])['id']==pubs[0]['id'] for row in reads)
        # 新增调试信息
        print("Expected marker:", repr(marker))
        print("Actual summary:", repr(
            result['tasks'][-1]['result']['summary']
        ))

        for task in result['tasks']:
            print("Task recipient:", task['recipient'])
            print("Task result:", task['result'])
        assert result['tasks'][-1]['result']['summary']==marker, 'Reviewer did not return actual artifact contents'
        print('PASS: real DeepSeek Pi file snapshot -> Managed ACP artifact read across worktrees')

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__); parser.add_argument('--live',action='store_true'); args=parser.parse_args()
    if not args.live: parser.error('Explicit --live required; consumes DeepSeek API tokens')
    asyncio.run(main())
