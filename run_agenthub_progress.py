"""AgentHub multi-agent workspace, local only (port 8001)."""
import asyncio
import sys
import uvicorn

if __name__=='__main__':
    config=uvicorn.Config('collaboration.progress_api:app',host='127.0.0.1',port=8001,workers=1,reload=False)
    if sys.platform=='win32':
        with asyncio.Runner(loop_factory=asyncio.ProactorEventLoop) as runner:
            runner.run(uvicorn.Server(config).serve())
    else:
        asyncio.run(uvicorn.Server(config).serve())
