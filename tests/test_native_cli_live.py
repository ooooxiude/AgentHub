"""Optional paid Stage 13 smoke test. NOT run in delivery; no fabricated results."""
import argparse
import asyncio
import os
import tempfile
from pathlib import Path
from collaboration.model_profile import configured_team
from collaboration.workspace import WorkspaceManager
from collaboration.store import AgentStore
from collaboration.message_bus import PersistentMessageBus
from collaboration.tool_bridge import ToolBridge
from collaboration.scheduler import AgentScheduler

async def main():
    if os.getenv('AGENTHUB_MODEL_PROFILE')!='native-cli' or os.getenv('AGENTHUB_ENABLE_NATIVE_CLI')!='1':
        raise ValueError('Explicit native-cli profile and paid-use opt-in required')
    if os.getenv('AGENTHUB_COST_ROUTING_CONFIG','').strip():
        raise ValueError('Mixed native CLI cost settlement is unverified; disable Stage 12 routing')
    agents=configured_team()
    # Check executable resolution before starting the run. No inference requests here.
    from agent_runtime.pi_session import PiSession
    PiSession('.',agents[1].provider,agents[1].model)
    from agent_runtime.native_cli import ClaudeCodeSession,CodexSession
    for cls,a in ((ClaudeCodeSession,agents[0]),(CodexSession,agents[2])):
        s=cls('.',a.provider,a.model,host_call=lambda *_:None)
        try: await s.start()
        finally: await s.close()
    with tempfile.TemporaryDirectory(prefix='agenthub-live13-') as tmp:
        root=Path(tmp); ws=WorkspaceManager(root/'ws').create('native smoke',agents); store=AgentStore(root/'db'); bus=PersistentMessageBus(store,ws,max_messages=3)
        async with ToolBridge(bus) as bridge:
            # In this disposable workspace only, ordinary Pi source-file writes are allowed. Shell stays Ask.
            bridge.approvals.set_mode('workspace')
            async with bridge.make_team() as team:
                result=await AgentScheduler(bus,bridge,team,persist_tools=True).run('native-live','architect',
                    'One-pass smoke test. Create an inline design.md artifact for developer, specifying a function add(a,b). Delegate exactly once to developer with instructions to read design, implement solution.py with native Pi file tools, publish solution.py as a file artifact to reviewer, and delegate once to reviewer for STATIC review of that artifact. Reviewer must publish review.md findings to architect, complete without further delegation; no test or pass claim. Architect and developer complete locally. Do not use shell or run tests. Do not retry.',
                    {'required_agents':['architect','developer','reviewer'],'required_artifacts':['solution.py']})
        print('Observed run:',result['run_id'],result['status'],result['counts'])
        assert result['status']=='succeeded', 'Run failed or acceptance incomplete'
        assert [t['recipient'] for t in result['tasks']]==['architect','developer','reviewer'], 'Unexpected task chain'
        with store._connection() as db:
            rows=db.execute('SELECT producer,name FROM artifact_versions').fetchall()
            assert {tuple(r) for r in rows} >= {('architect','design.md'),('developer','solution.py'),('reviewer','review.md')}, 'Missing artifact'
            assert db.execute("SELECT count(*) FROM events WHERE kind='artifact_read'").fetchone()[0]>=2, 'Missing artifact reads'
        assert not result['tasks'][-1]['result'].get('review'), 'Unexpected formal review attestation'
        print('PASS: observed native CLI collaboration and artifact handoff only; no formal review or cost result')

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live',action='store_true'); parser.add_argument('--accept-provider-charges',action='store_true')
    args=parser.parse_args()
    if not(args.live and args.accept_provider_charges): parser.error('Requires --live AND --accept-provider-charges; no API call made')
    asyncio.run(main())
