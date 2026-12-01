"""User-started Gemini protocol gateway backed by OpenRouter."""
import argparse
import os
import secrets
import tempfile
from pathlib import Path
import yaml
from .protection import load_gateway_config, GatewayProtection, install_gateway_protection
from dotenv import dotenv_values
from ..paths import ROOT
from .openrouter_key import read_key


def gateway_key():
    path = ROOT / 'config' / 'litellm.env'
    if not path.exists():
        with path.open('x', encoding='utf-8') as stream:
            stream.write('GEMINI_API_KEY=sk-pmg-' + secrets.token_hex(24) + '\n')
    key = dotenv_values(path).get('GEMINI_API_KEY')
    if not key or any(c.isspace() for c in key):
        raise ValueError('GEMINI_API_KEY in config/litellm.env must not be empty or contain whitespace')
    return key


def main():
    parser = argparse.ArgumentParser(description='User-managed Gemini → OpenRouter LiteLLM gateway')
    parser.add_argument('--check', action='store_true', help='only check configuration and dependencies; do not start the server')
    args = parser.parse_args()
    # Import lazily: agent_cli also uses gateway_key for the local CLI token.
    from ..agents.cli import load_config
    google = load_config(ROOT / 'config/llm.yaml')['google']
    # LiteLLM routes reference this target variable; the source belongs to Google.
    os.environ['LITELLM_API_KEY'] = read_key(google['api_key_env'])
    os.environ['LITELLM_MASTER_KEY'] = gateway_key()
    os.environ['LITELLM_LOG'] = 'ERROR'
    from ..agents.gemini_adapter import install_gemini_adapter
    install_gemini_adapter()
    from litellm.proxy.proxy_cli import run_server
    config = ROOT / 'config' / 'litellm.yaml'
    if not config.is_file():
        raise FileNotFoundError(config)
    litellm_config, policy = load_gateway_config(config)
    if args.check:
        print('LiteLLM configuration, key and dependency checks passed (server not started)')
        return
    install_gateway_protection(GatewayProtection(policy, ROOT / 'output/agents/gemini/_gateway'))
    print('LiteLLM: http://127.0.0.1:4000, running in the foreground; press Ctrl+C to stop.', flush=True)
    # Keep environment references intact; never persist resolved credentials.
    with tempfile.TemporaryDirectory(prefix='pmg-litellm-') as directory:
        runtime_config = Path(directory) / 'litellm.yaml'
        runtime_config.write_text(yaml.safe_dump(litellm_config, sort_keys=False), encoding='utf-8')
        run_server(args=['--config', str(runtime_config), '--host', '127.0.0.1', '--port', '4000'])


if __name__ == '__main__':
    main()
