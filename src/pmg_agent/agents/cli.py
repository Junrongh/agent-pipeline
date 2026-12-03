import argparse
import json
from pathlib import Path
import subprocess
import sys


from ..gateway.litellm import gateway_key
from ..gateway.openrouter_key import read_key
from ..paths import AGENTS, ROOT, is_identifier, is_model_slug
from ..processes import run_process
from .runtime import (AGENT_SECTIONS, codex_provider, load_runtime_environment, prepare_claude, prepare_codex,
                      prepare_dsh, prepare_gemini, resolve_cli, resolve_dsh)


def load_config(path):
    from ..settings import load_settings
    config = load_settings(path, 'llm')
    if not isinstance(config, dict):
        raise ValueError('config must be a mapping')
    if 'mode' in config or 'auth' in config:
        raise ValueError('Codex supports API only; remove mode and auth from the config')
    legacy = {'api': 'openai', 'codex': 'openai', 'claude': 'anthropic',
              'gemini': 'google', 'dsh': 'deepseek'}
    for old, new in legacy.items():
        if old in config:
            raise ValueError(f'legacy config section {old} was removed; move it to {new} (see config/llm.yaml)')
    if type(config.get('timeout_seconds')) is not int or config['timeout_seconds'] <= 0:
        raise ValueError('timeout_seconds must be a positive integer')
    if not isinstance(config.get('reasoning_effort'), str) or config['reasoning_effort'] not in {'none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra'}:
        raise ValueError('reasoning_effort is not supported')
    required = {
        'openai': ('provider', 'base_url', 'model', 'sandbox', 'approval_policy'),
        'anthropic': ('provider', 'api_key_env', 'cli', 'model', 'base_url'),
        'google': ('provider', 'api_key_env', 'cli', 'model', 'base_url', 'utility_model'),
        'deepseek': ('provider', 'api_key_env', 'preset', 'model', 'reference_model'),
    }
    if isinstance(config.get('anthropic'), dict) and config['anthropic'].get('provider') == 'subscription':
        # Local subscription: the CLI talks to Anthropic directly, so no base_url.
        required['anthropic'] = ('provider', 'api_key_env', 'cli', 'model')
    if isinstance(config.get('openai'), dict) and config['openai'].get('provider') == 'chatgpt':
        # Native ChatGPT login: Codex's built-in OpenAI provider, no base_url.
        required['openai'] = ('provider', 'model', 'sandbox', 'approval_policy')
    for section, fields in required.items():
        if not isinstance(config.get(section), dict):
            raise ValueError(f'{section} must be a mapping')
        if section == 'google':
            config[section].setdefault('utility_model', 'inherit')
        elif section == 'deepseek':
            config[section].setdefault('preset', 'standard')
        for field in fields:
            if not isinstance(config[section].get(field), str) or not config[section][field].strip():
                raise ValueError(f'{section}.{field} must be a non-empty string')
        if section == 'anthropic':
            if config[section]['provider'] not in ('openrouter', 'subscription'):
                raise ValueError('anthropic.provider must be openrouter or subscription')
        elif section != 'openai' and config[section]['provider'] != 'openrouter':
            raise ValueError(f'{section}.provider must be openrouter')
        if 'base_url' in fields and not config[section]['base_url'].startswith(('http://', 'https://')):
            raise ValueError(f'{section}.base_url must be an HTTP API URL')
    api = config['openai']
    if type(api.setdefault('fast', True)) is not bool:
        raise ValueError('openai.fast must be true or false')
    if api['provider'] not in ('openrouter', 'magpie', 'chatgpt'):
        raise ValueError('openai.provider must be openrouter, magpie or chatgpt')
    if api['provider'] == 'chatgpt' and ('base_url' in api or 'api_key_env' in api):
        raise ValueError('openai.provider chatgpt takes no base_url or api_key_env')
    if api['provider'] == 'openrouter' or 'api_key_env' in api:
        if not isinstance(api.get('api_key_env'), str) or not api['api_key_env'].strip():
            raise ValueError('openai.api_key_env must be a non-empty string')
    model = api['model']
    if (not model.startswith('openai/') or not model[7:]
            or '/' in model[7:] or any(char.isspace() for char in model)):
        raise ValueError('openai.model must be openai/<model>; the runtime converts it to the Magpie codex/ prefix')
    if api['sandbox'] not in {'read-only', 'workspace-write', 'danger-full-access'}:
        raise ValueError('openai.sandbox is not supported')
    if api['approval_policy'] not in {'on-request', 'never'}:
        raise ValueError('openai.approval_policy is not supported')
    if config['deepseek']['preset'] not in {'minimal', 'standard', 'ptc', 'cordis'}:
        raise ValueError('deepseek.preset must be minimal, standard, ptc or cordis (not a profile)')
    return config


def run_codex(config, prompt, images, sandbox, approval_policy,
              json_events=False, stdout=None, stderr=None, *, cwd=None, extra_time=None):
    case_directory = existing_task_workspace('codex', cwd)
    executable = resolve_cli('codex', config['openai'].get('cli'))
    image_paths = []
    for image in images:
        image_path = (ROOT / image).resolve(strict=True)
        if not image_path.is_file():
            raise ValueError(f'image path must be a file: {image_path}')
        image_paths.append(str(image_path))
    environment = load_runtime_environment(config)
    environment.pop(config['openai'].get('api_key_env', 'OPENROUTER_API_KEY'), None)
    workspace = prepare_codex(config, environment)
    provider, api = codex_provider(config)
    if provider == 'openrouter':
        environment[api['api_key_env']] = read_key(api['api_key_env'])
    effective_approval = 'never' if prompt is not None else approval_policy or config['openai']['approval_policy']
    command = [*executable, '-c', f'model_provider={json.dumps(provider)}',
               '-c', 'service_tier="priority"' if api.get('fast', True) else 'service_tier="default"',
               '-c', f'approval_policy="{effective_approval}"',
               '-c', f'model_reasoning_effort="{config["reasoning_effort"]}"']
    if provider != 'openai':
        command += ['-c', f'model_providers.{provider}.base_url={json.dumps(api["base_url"])}',
                    '-c', f'model_providers.{provider}.wire_api="responses"',
                    '-c', f'model_providers.{provider}.requires_openai_auth=false']
    if provider == 'openrouter':
        command += ['-c', f'model_providers.{provider}.env_key={json.dumps(api["api_key_env"])}']
    if prompt is not None:
        command += ['exec', '--skip-git-repo-check', '--color', 'never']
        if json_events:
            command += ['--json']
    if config.get('_codex_call_directory') is not None:
        folder = Path(config['_codex_call_directory']).resolve()
        if folder != case_directory:
            raise ValueError('model call permission profile must match its dedicated working directory')
        # Avoid combining --sandbox (a legacy preset) with a named profile. A bare
        # read-only preset can read other attempts, login files and hidden renders.
        filesystem = '{ ":root" = "deny", ":minimal" = "read", ' + json.dumps(folder.as_posix()) + ' = "read" }'
        command += ['-c', 'default_permissions="pmg_call"', '-c', f'permissions.pmg_call.filesystem={filesystem}',
                    '-c', 'permissions.pmg_call.network.enabled=false']
    else:
        command += ['--sandbox', sandbox or config['openai']['sandbox']]
    command += ['--model', api['model']]
    command += config.get('_codex_arguments', [])
    if config.get('_resume_creator'):
        command += ['resume', config['_resume_creator']]
    for image_path in image_paths:
        command += ['--image', image_path]
    if prompt is not None:
        # --image accepts multiple values; terminate options before the stdin
        # prompt marker so it cannot be consumed as another image filename.
        command += ['--', '-']
    return run_process(command, input=prompt, cwd=case_directory if case_directory is not None else workspace, env=environment,
                       timeout=config['timeout_seconds'] if prompt is not None else None,
                       stdout=stdout, stderr=stderr, extra_time=extra_time)


def codex_cli(arguments):
    parser = argparse.ArgumentParser(description='Run Codex through the OpenRouter, Magpie or native ChatGPT route selected in the config',
                                     allow_abbrev=False)
    parser.add_argument('--config', type=Path, default=ROOT / 'config' / 'llm.yaml')
    parser.add_argument('-p', '--prompt', help='one-shot prompt; use - to read from stdin')
    parser.add_argument('-i', '--image', action='append', type=Path, default=[],
                        help='image path, repeatable; relative to the project root')
    parser.add_argument('--sandbox', choices=['read-only', 'workspace-write', 'danger-full-access'],
                        help='override the API sandbox setting')
    parser.add_argument('--ask-for-approval', choices=['on-request', 'never'],
                        help='override the API approval policy')
    parser.add_argument('--json', action='store_true', help='print native JSON events for a one-shot run')
    args, native_arguments = parser.parse_known_args(arguments)
    for argument in native_arguments:
        if argument.split('=', 1)[0] in {'--mode', '--login'}:
            parser.error('--mode and --login were removed; select the route with openai.provider')
    config = load_config((ROOT / args.config).resolve())
    if (any(argument in {'login', 'logout'} for argument in native_arguments)
            and config['openai']['provider'] != 'chatgpt'):
        parser.error('native login, login status and logout require openai.provider: chatgpt')
    config['_codex_arguments'] = native_arguments
    prompt = sys.stdin.read() if args.prompt == '-' else args.prompt
    if prompt is not None and not prompt.strip():
        parser.error('prompt must not be empty')
    if prompt is not None and args.ask_for_approval == 'on-request':
        parser.error('one-shot Codex exec uses the never approval policy; for on-request use interactive mode without --prompt')
    if args.json and prompt is None:
        parser.error('--json requires --prompt')
    return run_codex(config, prompt, args.image, args.sandbox,
                     args.ask_for_approval, args.json)


def run_claude(arguments, *, prompt=None, timeout=None, stdout=None, stderr=None, cwd=None, extra_time=None,
               config=None, mcp_config=None):
    case_directory = existing_task_workspace('claude', cwd)
    config = config if config is not None else load_config(ROOT / 'config' / 'llm.yaml')
    executable = resolve_cli('claude', config['anthropic']['cli'])
    environment = load_runtime_environment(config)
    if config['anthropic']['provider'] == 'subscription':
        # Long-lived OAuth token from `claude setup-token`; the isolated config
        # directory keeps the user's own ~/.claude settings and login out.
        environment['CLAUDE_CODE_OAUTH_TOKEN'] = read_key(config['anthropic']['api_key_env'])
    else:
        environment['ANTHROPIC_BASE_URL'] = config['anthropic']['base_url']
        environment['ANTHROPIC_AUTH_TOKEN'] = read_key(config['anthropic']['api_key_env'])
        environment['ANTHROPIC_API_KEY'] = ''
    workspace = prepare_claude(config, environment)
    # --bare suppresses ANTHROPIC_AUTH_TOKEN in the installed CLI's auth resolver.
    # Disable instruction/memory discovery explicitly; empty setting sources also
    # suppress ancestor .claude agents/skills discovery. The strict, empty MCP
    # config keeps any user-scope MCP servers out of the run.
    environment['CLAUDE_CODE_DISABLE_CLAUDE_MDS'] = '1'
    environment['CLAUDE_CODE_DISABLE_AUTO_MEMORY'] = '1'
    command = [*executable, '--model', config['anthropic']['model'], '--setting-sources', '',
               '--strict-mcp-config', '--mcp-config', str(mcp_config or ROOT / 'agent-state/claude/mcp.json'),
               *(arguments or [])]
    if prompt is not None:
        command += ['--print']
    return run_process(command, input=prompt, cwd=case_directory if case_directory is not None else workspace, env=environment,
                       timeout=timeout, stdout=stdout, stderr=stderr, extra_time=extra_time)


def run_gemini(arguments, *, prompt=None, timeout=None, stdout=None, stderr=None, cwd=None, debug_log=None,
               extra_time=None, config=None, system_settings=None):
    case_directory = existing_task_workspace('gemini', cwd)
    config = config if config is not None else load_config(ROOT / 'config' / 'llm.yaml')
    executable = resolve_cli('gemini', config['google']['cli'])
    environment = load_runtime_environment(config)
    environment['GEMINI_API_KEY'] = gateway_key()
    if debug_log is not None:
        # Gemini CLI appends its debug logger output, including PolicyEngine decisions, here.
        environment['GEMINI_DEBUG_LOG_FILE'] = str(Path(debug_log).resolve())
    workspace = prepare_gemini(config, environment)
    if system_settings is not None:
        environment['GEMINI_CLI_SYSTEM_SETTINGS_PATH'] = str(system_settings)
    command = [*executable, '--skip-trust', '--model', config['google']['model'], *(arguments or [])]
    if prompt is not None:
        command += ['--prompt', 'Process the task on stdin.' if system_settings is not None else prompt]
    return run_process(command, input=prompt if system_settings is not None else None,
                       cwd=case_directory if case_directory is not None else workspace, env=environment, timeout=timeout,
                       stdout=stdout, stderr=stderr, extra_time=extra_time)


def cli_version(agent, config):
    """Version of the agent CLI the runner would launch; None when it cannot be determined."""
    if agent == 'dsh':
        executable = resolve_dsh()
    else:
        executable = resolve_cli(agent, config[AGENT_SECTIONS[agent]].get('cli'))
    entry = Path(executable[-1])
    # npm installs: the nearest package.json inside node_modules names the version without launching it.
    for parent in entry.parents:
        if 'node_modules' not in parent.parts:
            break
        manifest = parent / 'package.json'
        if manifest.is_file():
            version = json.loads(manifest.read_text(encoding='utf-8')).get('version')
            if isinstance(version, str) and version:
                return version
            break
    if not entry.is_file():
        return None
    try:
        completed = subprocess.run([*executable, '--version'], capture_output=True, text=True,
                                   encoding='utf-8', errors='replace', timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    words = completed.stdout.split() if completed.returncode == 0 else []
    return next((word for word in words if word[:1].isdigit()), words[0] if words else None)


def validate_task_workspace(agent, path, root=None):
    if agent not in AGENTS:
        raise ValueError(f'unsupported CLI: {agent}')
    root = (root if root is not None else ROOT).resolve()
    workspace_root = root / 'agent-state' / agent / 'workspace'
    directory = root / Path(path)
    # Reject links before resolving, including in-workspace aliases and junctions.
    for part in (directory, *directory.parents):
        if part.is_symlink() or (hasattr(part, 'is_junction') and part.is_junction()):
            raise ValueError(f'{agent} cwd contains a link: {part}')
    directory = directory.resolve()
    pipeline_root = root / '.runtime' / 'work'
    if directory.is_relative_to(pipeline_root):
        parts = directory.relative_to(pipeline_root).parts
        if len(parts) >= 2 and all(is_model_slug(part) for part in parts):
            return directory
        raise ValueError('pipeline cwd requires an attempt directory and a dedicated call directory')
    if not directory.is_relative_to(workspace_root):
        raise ValueError(f'{agent} cwd must be ROOT/agent-state/{agent}/workspace/<version>/<model>/<stem>/attempt-<n>')
    parts = directory.relative_to(workspace_root).parts
    if len(parts) not in (4, 5) or not is_model_slug(parts[0]) or not is_model_slug(parts[1]) or not is_identifier(parts[2]):
        raise ValueError(f'{agent} cwd must be an attempt-<n> directory of a valid version, model and case')
    if len(parts) == 4 and not _is_attempt(parts[3]):
        raise ValueError(f'{agent} cwd must be an attempt-<n> directory of a valid version, model and case')
    # The open-rubric evaluator's judge folder, beside (never inside) the attempt: attempt-<n>.judge/build-<b>.
    if len(parts) == 5 and not (parts[3].endswith('.judge') and _is_attempt(parts[3][:-len('.judge')])
                                and _is_judge_build(parts[4])):
        raise ValueError(f'{agent} cwd must be an attempt-<n> directory of a valid version, model and case')
    return directory


def _is_judge_build(name):
    """build-<b> with b a decimal build number (the builds/<n> folder names)."""
    number = name.removeprefix('build-')
    return name != number and number.isascii() and number.isdigit()


def _is_attempt(name):
    """attempt-<n> with n a positive decimal integer without leading zeros."""
    number = name.removeprefix('attempt-')
    return name != number and number.isascii() and number.isdigit() and not number.startswith('0')


def task_workspace(agent, stem, attempt=1, root=None, *, model, version):
    """agent-state/<agent>/workspace/<version>/<model>/<stem>/attempt-<n>, mirroring the case folder."""
    root = root if root is not None else ROOT
    if (not is_model_slug(version) or not is_model_slug(model) or not is_identifier(stem)
            or type(attempt) is not int or attempt < 1):
        raise ValueError(f'{agent} workspace requires a valid version, model directory, case stem and a positive attempt')
    return validate_task_workspace(
        agent, root / 'agent-state' / agent / 'workspace' / version / model / stem / f'attempt-{attempt}', root)


def existing_task_workspace(agent, cwd):
    if cwd is None:
        return None
    directory = validate_task_workspace(agent, cwd)
    if not directory.is_dir():
        raise ValueError(f'{agent} cwd must be an existing directory: {directory}')
    return directory


def run_dsh(arguments, *, prompt=None, timeout=None, stdout=None, stderr=None, cwd=None, extra_time=None,
            config=None, pipeline_tools=None):
    case_directory = existing_task_workspace('dsh', cwd)
    config = config if config is not None else load_config(ROOT / 'config' / 'llm.yaml')
    executable = resolve_dsh()
    environment = load_runtime_environment(config)
    environment[config['deepseek']['api_key_env']] = read_key(config['deepseek']['api_key_env'])
    workspace = prepare_dsh(config, environment)
    environment.pop('PMG_DSH_PIPELINE_TOOLS', None)
    if pipeline_tools is not None:
        environment['PMG_DSH_PIPELINE_TOOLS'] = str(pipeline_tools)
    working_directory = case_directory if case_directory is not None else workspace
    arguments = list(arguments or (['headless', '-'] if prompt is not None else ['web']))
    headless = arguments[0] == 'headless'
    if arguments[:2] == ['--profile', 'headless']:
        headless = True
        arguments = ['headless', *arguments[2:]]
    elif arguments[0] == '--profile=headless':
        headless = True
        arguments = ['headless', *arguments[1:]]
    if not headless and any(arg in {'headless', '--profile=headless', 'legacyheadless'}
                            for arg in arguments):
        raise ValueError('for DSH headless use headless or --profile headless directly; launch overrides that bypass the preset are not supported')
    if headless and not any(arg in {'--help', '-h'} for arg in arguments[1:]):
        command = [executable[0], str(ROOT / 'src/pmg_agent/agents/dsh_driver.mjs'),
                   config['deepseek']['preset'], str(ROOT / 'agent-state/dsh/cordis.patch.yml'),
                   *arguments[1:]]
        timeout = timeout if timeout is not None else config['timeout_seconds']
    else:
        if prompt is not None:
            raise ValueError('a one-shot DSH prompt must use headless so the configured preset is loaded')
        command = [*executable, *arguments]
        if arguments[0] == 'web':
            print('DSH web server listens on 127.0.0.1:3080 by default and runs until Ctrl+C.', flush=True)
    return run_process(command, input=prompt, cwd=working_directory,
                       env=environment, timeout=timeout, stdout=stdout, stderr=stderr, extra_time=extra_time)
