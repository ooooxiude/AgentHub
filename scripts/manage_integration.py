"""Offline integration queue; stop AgentHub and all agent processes first."""
import argparse
import json
from pathlib import Path
from collaboration.workspace import WorkspaceManager, DEFAULT_ROOT
from collaboration.maintenance_lock import MaintenanceLock
from collaboration.integration import IntegrationManager
from collaboration.worktree import WorktreeError


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('workspace_id')
    p.add_argument('action',choices=['reserve','enqueue','apply','status','cancel','recover'])
    p.add_argument('--agent'); p.add_argument('--label'); p.add_argument('--path',action='append',default=[])
    p.add_argument('--id'); p.add_argument('--root',type=Path,default=DEFAULT_ROOT)
    p.add_argument('--host-stopped',action='store_true')
    a=p.parse_args()
    if not a.host_stopped: p.error('Stop host and agents, then confirm --host-stopped')
    if a.action=='reserve' and not (a.agent and a.label and a.path): p.error('reserve needs --agent --label --path')
    if a.action in ('enqueue','cancel','recover') and not a.id: p.error('--id required')
    try:
        ws=WorkspaceManager(a.root).load(a.workspace_id)
        with MaintenanceLock(ws):
            m=IntegrationManager(ws)
            if a.action=='reserve': result=m.reserve(a.agent,a.label,a.path)
            elif a.action=='apply': result=m.apply_next()
            elif a.action=='status': result=m.rows()
            else: result=getattr(m,a.action)(a.id)
        print(json.dumps(result,ensure_ascii=False,indent=2))
    except (WorktreeError,ValueError,KeyError,OSError) as exc: p.exit(1,str(exc)+'\n')

if __name__=='__main__': main()
