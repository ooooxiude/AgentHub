"""Process-scoped exclusive lease shared by RunService and maintenance CLIs.
Never unlink the lock file: all participants must lock the same inode.
"""
import os
from .worktree import WorktreeError, WorktreeManager


class MaintenanceLock:
    def __init__(self, workspace):
        self.path = workspace.directory / 'maintenance.lock'
        self.file = None

    def acquire(self):
        if self.file is not None:
            raise WorktreeError('Lock already held')
        WorktreeManager._safe(self.path)
        f = self.path.open('a+b')
        try:
            if os.name == 'nt':
                import msvcrt
                # Windows can lock a byte beyond EOF, so no initialization write.
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            f.close()
            raise WorktreeError('Workspace busy: close host and other maintenance commands') from exc
        self.file = f
        return self

    def release(self):
        if self.file is not None:
            # Closing descriptor releases OS lock, including on process exit.
            self.file.close()
            self.file = None

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *args):
        self.release()
