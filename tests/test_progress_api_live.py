"""Real Pi + actual HTTP/WebSocket connection, no manual scheduler calls."""
import asyncio
import json
from pathlib import Path
import socket
import sys
import tempfile

import httpx
import uvicorn
import websockets

from collaboration.store import AgentStore
from collaboration.workspace import WorkspaceManager
from collaboration.run_service import RunService
from collaboration.progress_api import create_app

async def wait_event(ws, kind):
    async with asyncio.timeout(240):
        while True:
            event = json.loads(await ws.recv())
            if event['kind'] == kind:
                return event

async def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        manager = WorkspaceManager(root/'ws')
        store = AgentStore(root/'ledger.db')
        service = RunService(store, manager)
        sock = socket.socket(socket.AF_INET,socket.SOCK_STREAM)
        sock.bind(('127.0.0.1',0)); sock.listen(128); sock.setblocking(False)
        port = sock.getsockname()[1]
        host = f'127.0.0.1:{port}'
        app = create_app(service,allowed_hosts=[host])
        server = uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=port,log_level='warning',lifespan='on'))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if task.done(): await task; raise RuntimeError('Test server stopped')
                    await asyncio.sleep(.05)
            async with httpx.AsyncClient(base_url='http://'+host,timeout=15,trust_env=False) as client:
                resp = await client.post('/api/workspaces',json={'name':'real progress reconnect test'})
                resp.raise_for_status(); wid=resp.json()['id']
                base=f'/api/workspaces/{wid}/runs'
                body={'request_id':'live-reconnect','recipient':'developer','content':'Use the write tool exactly once to create result.txt with content RECONNECTED. After the write succeeds, call complete_task with a brief summary and finish. Do not use any other file tool, shell or delegation.'}
                resp=await client.post(base,json=body); resp.raise_for_status(); rid=resp.json()['run_id']; base+='/'+rid
                url=f'ws://{host}/ws/workspaces/{wid}/runs/{rid}'
                async with websockets.connect(url) as ws:
                    event=await wait_event(ws,'approval_requested')
                    aid=event['payload']['approval_id']; cursor=event['seq']
                    assert event['payload']['tool_name']=='write',event
                    assert str(event['payload']['arguments'].get('path','')).replace('\\','/').endswith('result.txt'),event
                print('Disconnected after approval_requested, last_seq:',cursor)
                assert not (manager.load(wid).files/'result.txt').exists()
                r=await client.get(base); r.raise_for_status(); assert r.json()['status']=='running',r.text
                dup=await client.post(f'/api/workspaces/{wid}/runs',json=body); dup.raise_for_status()
                assert dup.json()['run_id']==rid and not dup.json()['created']
                pending=await client.get(base+'/approvals'); pending.raise_for_status(); assert any(a['id']==aid for a in pending.json())
                resp=await client.post(base+'/approvals/'+aid,json={'allow':True}); resp.raise_for_status()
                replay=[]
                async with websockets.connect(url+f'?last_seq={cursor}') as ws:
                    async with asyncio.timeout(240):
                        while True:
                            event=json.loads(await ws.recv()); replay.append(event)
                            if event['kind']=='run_settled': break
                seqs=[e['seq'] for e in replay]; assert seqs==sorted(set(seqs)) and min(seqs)>cursor
                assert 'approval_consumed' in [e['kind'] for e in replay]
                assert 'tool_event' in [e['kind'] for e in replay]
                assert replay[-1]['payload']['status']=='succeeded',replay[-1]
                assert (manager.load(wid).files/'result.txt').read_text(encoding='utf-8').strip()=='RECONNECTED'
                r=await client.get(base); r.raise_for_status(); snap=r.json()
                assert len(snap['tasks'])==1 and snap['tasks'][0]['attempt']==1
                assert next(a for a in snap['agents'] if a['agent_id']=='developer')['turns']==1
                dup=await client.post(f'/api/workspaces/{wid}/runs',json=body); dup.raise_for_status(); assert dup.json()['run_id']==rid and not dup.json()['created']
                print('Replayed events:',[(e['seq'],e['kind']) for e in replay])
                print('PASS: real Pi continues after WebSocket disconnect; approval, replay, one attempt, file verified')
        finally:
            server.should_exit=True
            try: await asyncio.wait_for(task,15)
            finally: sock.close()

if __name__=='__main__':
    if sys.platform=='win32':
        with asyncio.Runner(loop_factory=asyncio.ProactorEventLoop) as runner: runner.run(main())
    else: asyncio.run(main())
