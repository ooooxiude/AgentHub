"""Host-owned ACP adapter. Only the bundled worker can receive bridge credentials."""
import sys
from pathlib import Path
from .acp_session import ACPSession

class ManagedACPSession(ACPSession):
    def __init__(self, workspace, provider, model, extensions=(), extra_env=None):
        if provider != 'deepseek':
            raise ValueError('Managed ACP currently supports DeepSeek only')
        super().__init__(workspace, provider, model, command=[sys.executable, '-I', '-X', 'utf8', str(Path(__file__).with_name('managed_acp_worker.py')), model])
        self.extra_env = dict(extra_env or {})
        self.managed = True
