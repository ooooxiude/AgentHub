"""Non-destructive runtime & auth preflight checks for AgentHub.

Never reads or prints secret values; only checks executable resolution and presence
of auth files or non-empty environment variable names.
"""
import os
import shutil
from pathlib import Path

from agent_runtime.native_cli import probe_native_runtime
from .model_profile import configured_team, RELAY_KEYS


def probe_pi_runtime(env=None) -> dict:
    env = os.environ if env is None else env
    node_path = shutil.which('node')
    pi_dir = Path(env.get('PI_CODING_AGENT_DIR') or (Path.home() / '.pi' / 'agent'))
    pi_cli = (
        pi_dir / 'install' / 'releases' / '1.2.0'
        / 'node_modules' / '@earendil-works' / 'pi-coding-agent' / 'dist' / 'cli.js'
    )
    installed = bool(node_path and pi_cli.is_file())
    auth_sources = []
    if (pi_dir / 'auth.json').is_file():
        auth_sources.append(f'pi_auth:{pi_dir / "auth.json"}')
    if (pi_dir / 'models.json').is_file():
        auth_sources.append(f'pi_models:{pi_dir / "models.json"}')
    if env.get('DEEPSEEK_API_KEY', '').strip():
        auth_sources.append('env:DEEPSEEK_API_KEY')
    for key in RELAY_KEYS.values():
        if env.get(key, '').strip():
            auth_sources.append(f'env:{key}')
    error = None
    if not node_path:
        error = 'Node.js not found in PATH'
    elif not pi_cli.is_file():
        error = f'Pi CLI 1.2.0 not found at {pi_cli}'
    return {
        'runtime': 'pi',
        'executable': 'pi',
        'installed': installed,
        'command': [node_path, str(pi_cli)] if installed else None,
        'auth_ready': bool(auth_sources),
        'auth_sources': auth_sources,
        'ready': bool(installed and auth_sources),
        'error': error,
    }


def run_preflight(env=None) -> dict:
    env = os.environ if env is None else env
    profile = env.get('AGENTHUB_MODEL_PROFILE', 'deepseek').strip().lower() or 'deepseek'
    raw_parallel = env.get('AGENTHUB_MAX_PARALLEL', '').strip()
    try:
        max_parallel = int(raw_parallel) if raw_parallel else 3
    except ValueError:
        max_parallel = 3
    max_parallel = max(1, min(max_parallel, 8))

    runtimes = {
        'pi': probe_pi_runtime(env),
        'claude-code': probe_native_runtime('claude-code', env),
        'codex': probe_native_runtime('codex', env),
    }

    team_error = None
    agents = []
    try:
        team = configured_team(env)
        for a in team:
            rt = runtimes.get(a.runtime)
            if rt is None:
                ready = False
                hint = f'Unsupported or unprobed runtime: {a.runtime}'
                auth_sources = []
                installed = False
            else:
                installed = rt['installed']
                auth_sources = list(rt['auth_sources'])
                # For relay profile, require the specific role API key in env.
                if a.provider in RELAY_KEYS:
                    key_name = RELAY_KEYS[a.provider]
                    has_key = bool(env.get(key_name, '').strip())
                    ready = bool(installed and has_key)
                    hint = None if ready else (rt['error'] or f'Set {key_name} in .env and run scripts/configure_relay.py --apply')
                else:
                    ready = bool(rt['ready'])
                    if not installed:
                        if a.runtime == 'claude-code':
                            hint = 'Install Claude Code CLI: npm install -g @anthropic-ai/claude-code'
                        elif a.runtime == 'codex':
                            hint = 'Install Codex CLI: npm install -g @openai/codex'
                        else:
                            hint = rt['error'] or f'Install runtime {a.runtime}'
                    elif not rt['auth_ready']:
                        if a.runtime == 'claude-code':
                            hint = 'Run `claude` in terminal to sign in, OR set ANTHROPIC_API_KEY in .env'
                        elif a.runtime == 'codex':
                            hint = 'Run `codex login` in terminal to sign in, OR set OPENAI_API_KEY in .env'
                        else:
                            hint = 'Authenticate Pi (`pi`) or configure API key in .env'
                    else:
                        hint = None
            agents.append({
                'id': a.id,
                'name': a.name,
                'role': a.role,
                'runtime': a.runtime,
                'provider': a.provider,
                'model': a.model,
                'installed': installed,
                'auth_ready': bool(auth_sources),
                'auth_sources': auth_sources,
                'ready': ready,
                'hint': hint,
            })
    except Exception as exc:
        team_error = str(exc)

    all_ready = bool(agents) and not team_error and all(a['ready'] for a in agents)
    return {
        'profile': profile,
        'max_parallel': min(max_parallel, len(agents) or max_parallel),
        'native_cli_enabled': env.get('AGENTHUB_ENABLE_NATIVE_CLI') == '1',
        'native_cli_workspace_mode': env.get('AGENTHUB_NATIVE_CLI_WORKSPACE') == '1',
        'all_ready': all_ready,
        'team_error': team_error,
        'agents': agents,
        'runtimes': runtimes,
    }
