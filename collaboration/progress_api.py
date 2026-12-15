"""Local API for the AgentHub multi-agent workspace."""
import asyncio
import anyio
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect, Request, Query
from fastapi.responses import JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pathlib import Path
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, StrictBool
from .store import AgentStore, ConflictError, DeletedRequestError
from .workspace import WorkspaceManager
from .model_profile import configured_team
from .preflight import run_preflight
import agent_runtime  # load the local .env before selecting models
from .run_service import RunService

class NewWorkspace(BaseModel):
    name: str = Field(min_length=1,max_length=120)
class Submit(BaseModel):
    request_id: str = Field(min_length=1,max_length=128)
    recipient: str = Field(min_length=1,max_length=48)
    content: str = Field(min_length=1,max_length=32000)
    contract: dict | None = None
class RenameRun(BaseModel):
    title: str = Field(min_length=1,max_length=120)
class Recovery(BaseModel):
    confirmed: StrictBool
class PermissionMode(BaseModel):
    mode: str
class Decision(BaseModel):
    allow: StrictBool
    allow_run_tests: StrictBool = False

def create_app(service=None, allowed_origins=None, allowed_hosts=None):
    origins=set(allowed_origins or ('http://127.0.0.1:8001','http://localhost:8001','http://127.0.0.1:5173','http://localhost:5173'))
    hosts=set(allowed_hosts or ('127.0.0.1:8001','localhost:8001'))
    @asynccontextmanager
    async def lifespan(app):
        app.state.service = service or RunService(AgentStore(),WorkspaceManager(team_factory=configured_team),permission_default="workspace")
        try: yield
        finally: await app.state.service.close()
    app=FastAPI(title='AgentHub progress API',lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origins=sorted(origins), allow_methods=['GET','POST','PATCH','DELETE'], allow_headers=['Content-Type'])
    def allowed(headers):
        return headers.get('host') in hosts and (not headers.get('origin') or headers.get('origin') in origins)
    @app.middleware('http')
    async def local_only(request: Request, call_next):
        if not allowed(request.headers): return JSONResponse({'detail':'Local origin/host required'},status_code=403)
        return await call_next(request)
    @app.exception_handler(DeletedRequestError)
    async def deleted_request(request, exc): return JSONResponse({'detail':str(exc)},status_code=410)
    @app.exception_handler(ConflictError)
    async def conflict(request, exc): return JSONResponse({'detail':str(exc)},status_code=409)
    @app.exception_handler(KeyError)
    async def missing(request,exc): return JSONResponse({'detail':'Unknown resource'},status_code=404)
    @app.exception_handler(ValueError)
    async def invalid(request,exc): return JSONResponse({'detail':str(exc)},status_code=400)
    @app.get('/api/preflight')
    async def preflight():
        return await asyncio.to_thread(run_preflight)
    @app.get('/api/workspaces')
    async def list_workspaces():
        rows=await asyncio.to_thread(app.state.service.workspaces.list)
        return [w.to_dict() for w in rows]
    @app.get('/api/workspaces/{wid}/permission')
    async def permission(wid: str): return await app.state.service.permission(wid)
    @app.post('/api/workspaces/{wid}/permission')
    async def set_permission(wid: str, body: PermissionMode): return await app.state.service.permission(wid,body.mode)
    @app.get('/api/workspaces/{wid}/runs')
    async def list_runs(wid: str):
        await asyncio.to_thread(app.state.service.workspaces.load,wid)
        return await asyncio.to_thread(app.state.service.store.list_runs,wid)
    @app.post('/api/workspaces',status_code=201)
    async def create(body: NewWorkspace):
        ws=await asyncio.to_thread(app.state.service.workspaces.create,body.name)
        return ws.to_dict()
    @app.post('/api/workspaces/{wid}/runs',status_code=202)
    async def submit(wid: str, body: Submit):
        return await app.state.service.submit(wid,body.request_id,body.recipient,body.content,body.contract)
    @app.get('/api/workspaces/{wid}/runs/{rid}')
    async def snapshot(wid: str,rid: str): return await app.state.service.snapshot(wid,rid)
    @app.patch('/api/workspaces/{wid}/runs/{rid}')
    async def rename_run(wid: str,rid: str,body: RenameRun):
        return await app.state.service.manage_history(wid,rid,title=body.title)
    @app.delete('/api/workspaces/{wid}/runs/{rid}')
    async def delete_run(wid: str,rid: str):
        return await app.state.service.manage_history(wid,rid,delete=True)
    @app.get('/api/workspaces/{wid}/runs/{rid}/events')
    async def events(wid: str,rid: str,last_seq: int=Query(0,ge=0,le=9223372036854775807),limit: int=Query(500,ge=1,le=1000)):
        return await app.state.service.events(wid,rid,last_seq,limit)
    @app.get('/api/workspaces/{wid}/runs/{rid}/approvals')
    async def pending(wid: str,rid: str): return await app.state.service.pending(wid,rid)
    @app.post('/api/workspaces/{wid}/runs/{rid}/approvals/{aid}')
    async def decide(wid: str,rid: str,aid: str,body: Decision):
        if not await app.state.service.decide(wid,rid,aid,body.allow,body.allow_run_tests): raise HTTPException(409,'Approval no longer pending')
        return {'accepted':True}
    @app.post('/api/workspaces/{wid}/runs/{rid}/stop')
    async def stop(wid: str,rid: str): return await app.state.service.stop(wid,rid)
    @app.post('/api/workspaces/{wid}/runs/{rid}/recover')
    async def recover(wid: str,rid: str,body: Recovery): return await app.state.service.recover(wid,rid,body.confirmed)
    @app.websocket('/ws/workspaces/{wid}/runs/{rid}')
    async def stream(ws: WebSocket,wid: str,rid: str,last_seq: int=0):
        if not allowed(ws.headers) or not 0<=last_seq<=9223372036854775807:
            await ws.close(code=1008); return
        svc=app.state.service
        try: await svc.events(wid,rid,last_seq,1)
        except (KeyError,ValueError): await ws.close(code=1008); return
        await ws.accept()
        async def sender():
            cursor=last_seq
            while True:
                try: rows=await svc.events(wid,rid,cursor,500)
                except KeyError:
                    await ws.close(code=1008); return
                for e in rows:
                    await ws.send_json({'type':'event',**e})
                    cursor=e['seq']
                if len(rows)==500: continue
                # Replay and live use the same query: no subscription handover gap.
                await asyncio.sleep(.15)
        async def receiver():
            while True:
                message=await ws.receive()
                if message['type']=='websocket.disconnect': return
        async with anyio.create_task_group() as group:
            async def observe(fn):
                try:
                    await fn()
                except (WebSocketDisconnect, OSError):
                    pass
                finally:
                    group.cancel_scope.cancel()
            group.start_soon(observe,sender)
            group.start_soon(observe,receiver)
    ui=Path(__file__).resolve().parents[1]/'frontend'/'workspace'
    if ui.is_dir():
        app.mount('/workspace-assets',StaticFiles(directory=ui),name='workspace-ui')
        @app.get('/',include_in_schema=False)
        async def workspace_ui(): return FileResponse(ui/'index.html')
    return app

app=create_app()
