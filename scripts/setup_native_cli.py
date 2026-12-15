"""Configure local .env for AgentHub (dynamic-pool, native-cli, deepseek, or relay) without overwriting secrets."""
import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from collaboration.preflight import run_preflight


def _parse_env(text: str) -> tuple[list[str], dict[str, int]]:
    lines = text.splitlines()
    index = {}
    for i, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith('#') or '=' not in stripped:
            continue
        key = stripped.split('=', 1)[0].strip()
        index[key] = i
    return lines, index


def update_env_file(path: Path, updates: dict[str, str], *, dry_run: bool = False) -> str:
    if path.exists():
        text = path.read_text(encoding='utf-8')
    else:
        example = ROOT / '.env.example'
        text = example.read_text(encoding='utf-8') if example.exists() else ''
    lines, index = _parse_env(text)
    for key, val in updates.items():
        entry = f'{key}={val}'
        if key in index:
            lines[index[key]] = entry
        else:
            lines.append(entry)
    rendered = '\n'.join(lines).rstrip('\n') + '\n'
    if not dry_run:
        path.write_text(rendered, encoding='utf-8')
    return rendered


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=('dynamic-pool', 'native-cli', 'deepseek', 'relay'), default='dynamic-pool')
    parser.add_argument('--claude-model', default='default', help='Claude Code model ID or "default"')
    parser.add_argument('--codex-model', default='default', help='Codex model ID or "default"')
    parser.add_argument('--max-parallel', type=int, default=3, help='Parallel agents (1-3)')
    parser.add_argument('--strict-text-only', action='store_true', help='Disable workspace read-only inspection for native CLIs')
    parser.add_argument('--dry-run', action='store_true', help='Preview without writing .env')
    args = parser.parse_args()

    parallel = max(1, min(args.max_parallel, 3))
    updates = {'AGENTHUB_MAX_PARALLEL': str(parallel)}
    if args.mode in ('dynamic-pool', 'native-cli'):
        updates.update({
            'AGENTHUB_MODEL_PROFILE': args.mode,
            'AGENTHUB_ENABLE_NATIVE_CLI': '1',
            'AGENTHUB_NATIVE_CLI_WORKSPACE': '0' if args.strict_text_only else '1',
            'AGENTHUB_CLAUDE_CODE_MODEL': args.claude_model,
            'AGENTHUB_CODEX_MODEL': args.codex_model,
            'AGENTHUB_COST_ROUTING_CONFIG': '',
        })
    elif args.mode == 'deepseek':
        updates.update({
            'AGENTHUB_MODEL_PROFILE': 'deepseek',
            'AGENTHUB_ENABLE_NATIVE_CLI': '0',
        })
    else:
        updates.update({
            'AGENTHUB_MODEL_PROFILE': 'relay',
            'AGENTHUB_ENABLE_NATIVE_CLI': '0',
        })

    env_path = ROOT / '.env'
    update_env_file(env_path, updates, dry_run=args.dry_run)
    print(f"{'[DRY RUN] Would update' if args.dry_run else 'Updated'} {env_path} for mode={args.mode} (max_parallel={parallel}).")

    if args.mode in ('dynamic-pool', 'native-cli'):
        print()
        print('Next steps to make Claude Code + Pi + Codex all run:')
        print('  1. Install CLIs (if not yet installed):')
        print('       npm install -g @anthropic-ai/claude-code @openai/codex')
        print('  2. Authenticate each CLI (choose EITHER official account login OR API key in .env):')
        print('       - Claude Code: run `claude` to sign in, OR add ANTHROPIC_API_KEY=... (and optional ANTHROPIC_BASE_URL=...) in .env')
        print('       - Codex:       run `codex login` to sign in, OR add OPENAI_API_KEY=... (and optional OPENAI_BASE_URL=...) in .env')
        print('       - Pi (Developer): already uses your local ~/.pi/agent/auth.json (DeepSeek)')
        print('  3. Verify readiness:')
        print('       python scripts/doctor.py --smoke')
        print('  4. Start AgentHub and create a NEW Workspace:')
        print('       python run_agenthub_progress.py')
    elif args.mode == 'deepseek':
        print('Run `python scripts/doctor.py --smoke` and then `python run_agenthub_progress.py`.')
    else:
        print('Fill AGENTHUB_{CLAUDE,GPT,DEEPSEEK}_{BASE_URL,MODEL,API_KEY} in .env, then run `python scripts/configure_relay.py --apply`.')

    report = run_preflight()
    if not report['all_ready']:
        print('\nCurrent preflight check found items needing setup (run `python scripts/doctor.py` for details).')
    return 0


if __name__ == '__main__':
    sys.exit(main())
