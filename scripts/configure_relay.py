"""Explicitly merge AgentHub relay provider entries into local Pi models.json."""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agent_runtime  # loads local .env
from collaboration.model_profile import relay_config


def merge_providers(data, providers):
    if not isinstance(data, dict) or not isinstance(data.get('providers', {}), dict):
        raise ValueError('Existing Pi models.json is not a provider object')
    return {**data, 'providers': {**data.get('providers', {}), **providers}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='write local Pi config; default validates only')
    args = parser.parse_args()
    try:
        providers = relay_config()
        directory = Path(os.environ.get('PI_CODING_AGENT_DIR') or Path.home() / '.pi' / 'agent')
        path = directory / 'models.json'
        existing = json.loads(path.read_text(encoding='utf-8-sig')) if path.exists() else {}
        merged = merge_providers(existing, providers)
        if args.apply:
            directory.mkdir(parents=True, exist_ok=True)
            # Only three reserved relay entries are replaced; all other settings preserved.
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=directory, delete=False) as tmp:
                temp = Path(tmp.name)
                json.dump(merged, tmp, ensure_ascii=False, indent=2)
                tmp.write('\n')
            try:
                temp.replace(path)
            finally:
                temp.unlink(missing_ok=True)
            print('Updated local Pi models.json (three relay entries; no literal new credentials).')
        else:
            print('Local relay configuration valid. No files changed. Use --apply to register providers.')
        return 0
    except (OSError, ValueError, TypeError) as exc:
        # JSON parsing errors and URLs can contain private content; do not echo it.
        print('Relay configuration failed. Check .env fields and local Pi models.json. ' + type(exc).__name__)
        return 1

if __name__ == '__main__':
    sys.exit(main())
