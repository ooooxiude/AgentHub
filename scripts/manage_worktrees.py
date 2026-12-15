"""Run only with AgentHub stopped. No model calls."""
import argparse
import json
from pathlib import Path
from collaboration.workspace import WorkspaceManager, DEFAULT_ROOT
from collaboration.maintenance_lock import MaintenanceLock
from collaboration.worktree import WorktreeManager, WorktreeError


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('workspace_id')
    p.add_argument('action', choices=['enable', 'status', 'merge', 'sync', 'remove', 'disable'])
    p.add_argument('--agent')
    p.add_argument('--root', type=Path, default=DEFAULT_ROOT)
    p.add_argument('--host-stopped', action='store_true', help='Confirm all host/agent processes are stopped')
    a = p.parse_args()
    if a.action != 'status' and not a.host_stopped:
        p.error('Stop the host and all agents; pass --host-stopped only after inspection')
    if a.action in ('merge', 'sync', 'remove') and not a.agent:
        p.error('--agent is required')
    try:
        m = WorktreeManager(WorkspaceManager(a.root).load(a.workspace_id))
        with MaintenanceLock(m.workspace):
            if (m.workspace.directory / 'integration.sqlite3').exists() and a.action != 'status':
                from collaboration.integration import IntegrationManager
                journal = IntegrationManager(m.workspace)
                journal._barrier()
                if any(r['state'] in ('reserved','queued') for r in journal.rows()):
                    raise WorktreeError('Active integration plan: use manage_integration or cancel outstanding reservations first')
            result = getattr(m, a.action)(a.agent) if a.action in ('merge', 'sync', 'remove') else getattr(m, a.action)()
        print(json.dumps(result, indent=2, ensure_ascii=False))
    except (WorktreeError, ValueError, KeyError, OSError) as exc:
        p.exit(1, str(exc) + '\n')


if __name__ == '__main__':
    main()
