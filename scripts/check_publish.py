"""Check the Git index before committing. Never prints secret contents."""
import re
import subprocess
import sys
from pathlib import PurePosixPath

PATTERNS = {
    'API/token signature': rb'\b(?:sk-(?:proj-)?[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9_]{25,}|github_pat_[A-Za-z0-9_]{25,}|AKIA[A-Z0-9]{16}|AIza[A-Za-z0-9_-]{35})\b',
    'private key': rb'-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----',
    'literal credential assignment': rb'(?im)\b(?:[A-Z0-9_]*API_KEY|[A-Z0-9_]*ACCESS_TOKEN|[A-Z0-9_]*SECRET_KEY|[A-Z0-9_]*PASSWORD)\s*[=:]\s*[\x22\x27][A-Za-z0-9_./+=-]{12,}[\x22\x27]',
}


def git(*args):
    return subprocess.check_output(['git', *args])


def forbidden(name):
    p = PurePosixPath(name.lower())
    if any(x in {'workdatabase', '.pi', '.ssh', 'node_modules', '__pycache__', '.venv', 'venv'} for x in p.parts):
        return True
    n = p.name
    return ((n.startswith('.env') and n != '.env.example') or
            n in {'auth.json', 'credentials.json', 'secrets.json', 'id_rsa', 'id_ed25519', 'cost-routing.local.json'} or
            n.endswith(('.pem', '.key', '.p12', '.pfx', '.db', '.sqlite', '.sqlite3', '.log', '.zip', '.bak')) or
            bool(re.search(r'\.(?:db|sqlite3?)-(?:wal|shm|journal)$', n)))


def main():
    try:
        paths = git('ls-files', '-z', '--cached').decode('utf-8').split('\0')
        paths = sorted(set(filter(None, paths)))
        if not paths:
            print('No staged/tracked files; run git add first.')
            return 2
        failures = []
        for name in paths:
            if forbidden(name):
                failures.append((name, 'private/local file'))
                continue
            content = git('show', ':' + name)
            if len(content) > 5 * 1024 * 1024 or b'\0' in content:
                failures.append((name, 'large or binary file: manual review required'))
                continue
            for label, pattern in PATTERNS.items():
                if re.search(pattern, content):
                    failures.append((name, label))
        for name, reason in failures:
            print(f'BLOCK: {name}: {reason}')
        print(f'Checked {len(paths)} index paths; {len(failures)} findings.')
        return 1 if failures else 0
    except (OSError, subprocess.CalledProcessError, UnicodeError) as exc:
        print(f'Cannot inspect Git index ({type(exc).__name__}).')
        return 2


if __name__ == '__main__':
    sys.exit(main())
