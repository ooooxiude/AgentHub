"""AgentHub environment preflight doctor.

Checks Python, Node.js, Pi CLI, Claude Code CLI, Codex CLI, local .env profile,
and authentication readiness without printing any secret values.
"""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agent_runtime  # load local .env
from collaboration.preflight import run_preflight


def _probe_version(cmd: list[str]) -> str:
    try:
        res = subprocess.run(
            [*cmd, '--version'],
            capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=10, check=False,
        )
        out = (res.stdout or res.stderr or '').strip().splitlines()
        return out[0][:120] if out else f'exit {res.returncode}'
    except Exception as exc:
        return f'error: {type(exc).__name__}'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--json', action='store_true', help='print machine-readable JSON')
    parser.add_argument('--smoke', action='store_true', help='run --version probe on installed CLIs')
    args = parser.parse_args()

    report = run_preflight()
    report['environment'] = {
        'python': sys.version.split()[0],
        'node': shutil.which('node'),
        'npm': shutil.which('npm'),
        'env_file': (Path(__file__).resolve().parents[1] / '.env').is_file(),
    }
    if args.smoke:
        versions = {}
        for name, rt in report['runtimes'].items():
            if rt['installed'] and rt['command']:
                versions[name] = _probe_version(rt['command'])
        report['cli_versions'] = versions

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report['all_ready'] else 1

    print('=== AgentHub Preflight Doctor ===')
    print(f"Profile: {report['profile']} | Parallel limit: {report['max_parallel']} | Workspace CLI mode: {report['native_cli_workspace_mode']}")
    print(f"Python: {report['environment']['python']} | Node: {report['environment']['node'] or 'MISSING'} | .env: {'present' if report['environment']['env_file'] else 'not created'}")
    print()
    if report['team_error']:
        print(f"[ERROR] Team profile invalid: {report['team_error']}")
        print('Run: python scripts/setup_native_cli.py --mode native-cli   (or --mode deepseek)')
        return 1

    print('--- Configured 3-Agent Team ---')
    for a in report['agents']:
        status = 'READY' if a['ready'] else 'NOT READY'
        auth = ', '.join(a['auth_sources']) if a['auth_sources'] else 'none detected'
        print(f"  [{status:9}] {a['name']:10} ({a['id']}) -> runtime={a['runtime']}, model={a['model']}, auth={auth}")
        if a['hint']:
            print(f"             Next: {a['hint']}")
    print()
    print('--- Installed Runtimes ---')
    for name, rt in report['runtimes'].items():
        mark = 'OK' if rt['ready'] else ('INSTALLED (needs auth)' if rt['installed'] else 'MISSING')
        ver = f" | {report.get('cli_versions', {}).get(name, '')}" if args.smoke and rt['installed'] else ''
        print(f"  {name:12}: {mark}{ver}")
        if rt['command']:
            print(f"               cmd: {' '.join(rt['command'])}")
        elif rt['error']:
            print(f"               err: {rt['error']}")

    print()
    if report['all_ready']:
        print('ALL 3 AGENTS READY! Start with: python run_agenthub_progress.py')
        return 0
    print('Some agents are not ready yet. See Next steps above or docs/NATIVE_CLI_SETUP.md.')
    return 1


if __name__ == '__main__':
    sys.exit(main())
