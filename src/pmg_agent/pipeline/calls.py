"""Journaled creator turns in one native session, with separate visual review sessions."""
from datetime import datetime, timezone
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

from jsonschema import Draft202012Validator

from ..agents import cli
from ..agents.runtime import AGENT_SECTIONS, CODEX_ACCOUNT_FEATURES, resolve_cli
from ..evaluator.session import final_message, usage
from ..paths import ROOT
from ..prompt_templates import read_prompt, render_prompt
from ..usage.native import root_ids, sum_tokens, tokens
from .catalog import CREATOR_TOOLS
from .script_diff import apply_script_diff, workspace_diff


ACTIONS = ('draft', 'repair', 'revise', 'self-review')
REVIEW_FIELDS = ('observations', 'versus_previous', 'decision', 'stop_reason', 'next')


def _json(path, value):
    staging = path.with_suffix(path.suffix + '.tmp')
    staging.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
    staging.replace(path)


def launch_session(agent, config, prompt, images, directory, timeout, stdout, stderr, *, catalog=False, query_log=None):
    """Launch a fresh review or a resumable creator turn with call-scoped tools."""
    directory = Path(directory).resolve()
    attachments = {Path(image).name: str(Path(image).resolve(strict=True)) for image in images}
    if len(attachments) != len(images):
        raise ValueError('ambiguous image names')
    settings_path = directory / 'tool-inputs.json'
    server = str(Path(__file__).with_name('catalog.py').resolve())
    settings = {'images': attachments, 'catalog': catalog, 'query_log': str(query_log) if query_log else None,
                'python': sys.executable, 'server': server}
    if config.get('_preview_package') and catalog:
        settings['preview_package'] = config['_preview_package']
    if config.get('_workspace_edit') and catalog:
        settings['edit_build'] = str(directory / 'build.py')
        if config.get('_trial_render'):
            settings['trial_render'] = config['_trial_render']
    _json(settings_path, settings)
    server_config = {'command': sys.executable, 'args': ['-I', server, str(settings_path)]}
    kwargs = dict(cwd=directory, stdout=stdout, stderr=stderr)
    if agent == 'codex':
        executable = Path(resolve_cli('codex', config['openai'].get('cli'))[-1])
        if executable.suffix.lower() == '.exe':
            host = executable.with_name('codex-code-mode-host.exe' if os.name == 'nt' else 'codex-code-mode-host')
            if not host.is_file():
                raise ValueError(f'Codex tool runtime is incomplete: missing {host}. Install the complete matching CLI bundle.')
        arguments = []
        for feature in ('shell_tool', 'unified_exec', 'multi_agent', 'multi_agent_v2', 'view_image',
                        'code_mode', 'code_mode_only', *CODEX_ACCOUNT_FEATURES):
            arguments += ['--disable', feature]
        arguments += ['--enable', 'code_mode_host']
        arguments += ['-c', 'web_search="disabled"', '-c', 'project_doc_max_bytes=0']
        if catalog:
            for key, value in server_config.items():
                arguments += ['-c', f'mcp_servers.pmg.{key}={json.dumps(value)}']
            arguments += ['-c', 'mcp_servers.pmg.required=true']
            enabled = (*CREATOR_TOOLS, 'list_preview_nodes', 'preview_node') if settings.get('preview_package') else CREATOR_TOOLS
            if settings.get('edit_build'):
                enabled = (*enabled, 'edit_build')
            if settings.get('trial_render'):
                enabled = (*enabled, 'trial_render')
            arguments += ['-c', f'mcp_servers.pmg.enabled_tools={json.dumps(enabled)}']
            for name in enabled:
                arguments += ['-c', f'mcp_servers.pmg.tools.{name}.approval_mode="approve"']
        config = {**config, '_codex_arguments': arguments, '_codex_call_directory': directory,
                  'timeout_seconds': timeout}
        return cli.run_codex(config, prompt, images, 'read-only', None, json_events=True, **kwargs)
    config_path = directory / 'tools.json'
    mcp = {'mcpServers': {'pmg': server_config}}
    if agent == 'claude':
        _json(config_path, mcp)
        names = ['mcp__pmg__read_image']
        if catalog:
            names += [f'mcp__pmg__{name}' for name in CREATOR_TOOLS]
        return cli.run_claude(['--output-format', 'stream-json', '--verbose', '--tools', '',
                               '--permission-mode', 'dontAsk', '--allowedTools', ','.join(names)],
                              prompt=prompt, config=config, mcp_config=config_path, timeout=timeout, **kwargs)
    if agent == 'gemini':
        mcp['mcpServers']['pmg']['trust'] = True
        _json(config_path, {**mcp, 'tools': {'core': []}, 'context': {'fileName': 'PMG-NO-CONTEXT.md'}})
        policy = directory / 'tools-policy.toml'
        policy.write_text('[[rule]]\ntoolName = "*"\ndecision = "deny"\npriority = 10\n'
                          '[[rule]]\nmcpName = "pmg"\ndecision = "allow"\npriority = 900\n', encoding='utf-8')
        return cli.run_gemini(['--output-format', 'stream-json', '--approval-mode', 'default',
                               '--allowed-mcp-server-names', 'pmg', '--policy', str(policy)],
                              config=config, prompt=prompt, timeout=timeout, system_settings=config_path, **kwargs)
    if agent == 'dsh':
        return cli.run_dsh(['headless', '--json', '-'], config=config, prompt=prompt, timeout=timeout,
                           pipeline_tools=settings_path, **kwargs)
    raise ValueError(f'Unsupported model backend: {agent}')


def _schema(action, *, legacy_script=False, workspace=False):
    # Reuse the underlying round schema's field definitions; Python supplies the build facts.
    source = json.loads((ROOT / 'src/pmg_agent/rounds/round.schema.json').read_text(encoding='utf-8'))
    if action == 'self-review':
        fields = {name: source['properties'][name] for name in REVIEW_FIELDS}
        fields['observations']['items']['properties']['aspect']['enum'].remove('graph')
        source['$defs'].pop('suggestion_ref')
    else:
        source['$defs'].pop('suggestion_id')
        text = {'type': 'string', 'minLength': 1}
        payload = 'diff' if action in ('repair', 'revise') and not legacy_script else 'script'
        fields = {payload: text, 'summary': text, **{k: source['properties'][k] for k in ('addressed', 'changes')}}
        if action == 'draft':
            fields['addressed'] = {**fields['addressed'], 'maxItems': 0}
        if action == 'revise' and payload == 'diff':
            fields['diff'] = {'type': 'string'}
        if workspace:
            del fields[payload]
            if action == 'revise':
                fields['changes'] = {**fields['changes'], 'minItems': 0}
    schema = {'type': 'object', '$defs': source['$defs'], 'properties': fields,
              'required': list(fields), 'additionalProperties': False}
    if action == 'self-review':
        # The round-dependent condition cannot apply to this response: round is an input.
        schema['allOf'] = [source['allOf'][0]]
    return schema


def _compact_measurements(value):
    """Bound display precision without rounding small nonzero deltas to zero."""
    if isinstance(value, float):
        return float(format(value, '.4g'))
    if isinstance(value, dict):
        return {key: _compact_measurements(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_compact_measurements(item) for item in value]
    return value


def _prompt_context(context):
    """Remove identical context copies from model input, leaving archived state intact."""
    result = copy.deepcopy(context)
    if isinstance(context.get('feedback'), dict):
        feedback = result['feedback']
        metrics = feedback.get('color_metrics')
        if isinstance(metrics, dict):
            for key in ('interpretation', 'version', 'reference_sha256', 'render_sha256'):
                metrics.pop(key, None)
            if isinstance(metrics.get('texture'), dict):
                for key in ('interpretation', 'version'):
                    metrics['texture'].pop(key, None)
            if metrics.get('status') == 'ok':
                metrics.pop('status')
            if metrics.get('build') == context.get('base_build') and metrics.get('build') is not None:
                metrics.pop('build')
                metrics.pop('round', None)
            feedback['color_metrics'] = _compact_measurements(metrics)
        if 'expected' in context and feedback.get('pending') == context['expected']:
            feedback.pop('pending', None)
        if isinstance(feedback.get('review'), dict):
            review = feedback['review'] = dict(feedback['review'])
            for key in ('source', 'judge_agent', 'judge_model', 'rubric_version',
                        'library_version', 'protocol_version', 'feedback_sha256', 'severities',
                        'accept_minor_max'):
                review.pop(key, None)
            if isinstance(review.get('statuses'), dict) and isinstance(review.get('observations'), list):
                covered = {item.get('criterion') for item in review['observations'] if isinstance(item, dict)}
                remaining = {k: v for k, v in review['statuses'].items() if v != 'match' and k not in covered}
                if remaining:
                    review['statuses'] = remaining
                else:
                    review.pop('statuses')
            if review.get('status') == 'ok':
                review.pop('status')
                review.pop('judge_decision', None)
                if review.get('decision') == 'continue':
                    review.pop('decision')
                    if review.get('stop_reason') is None:
                        review.pop('stop_reason', None)
            if review.get('evidence_requests') == []:
                review.pop('evidence_requests')
            if review.get('build') == feedback.get('source_build') and review.get('build') is not None:
                review.pop('build')
                review.pop('round', None)
            if 'expected' in context and review.get('next') == context['expected']:
                review.pop('next', None)
    if isinstance(context.get('previous'), dict):
        previous = result['previous'] = dict(context['previous'])
        if 'expected' in context and previous.get('next') == context['expected']:
            previous.pop('next', None)
    if isinstance(context.get('previous_revision'), dict):
        revision = result['previous_revision'] = dict(context['previous_revision'])
        if isinstance(revision.get('intent'), dict):
            intent = revision['intent'] = dict(revision['intent'])
            shared = [key for key in ('changes', 'addressed')
                      if key in intent and key in revision and intent[key] == revision[key]]
            for key in shared:
                del intent[key]
            if shared:
                intent['same_as_result'] = shared
    if 'base_build' in context and context.get('failed_build') == context['base_build']:
        result.pop('failed_build', None)
    return result


def _prompt(action, agent, brief, names, context, base, *, workspace=False, incremental=False,
            preview_ports=None, first_revise=True, trial_budget=None):
    if incremental and (agent != 'codex' or action not in ('repair', 'revise')):
        raise ValueError('incremental prompts require a resumed Codex repair or revision')
    prompts = []
    if agent == 'dsh':
        prompts.append(read_prompt('shared/images-dsh.txt'))
    elif agent != 'codex':
        prompts.append(read_prompt('shared/images-tool.txt'))
    else:
        order = '; '.join(f'image {i}: {role}' for i, (role, _) in enumerate(names, 1))
        prompts.append(render_prompt('shared/images-attached.txt', order=order))
    if incremental:
        prompts.append(read_prompt('creator/common/continue-session.md'))
    elif action != 'self-review':
        prompts.extend([read_prompt('creator/common/execution-rules.md'),
                        (ROOT / 'docs/PYSBS-GUIDE.md').read_text(encoding='utf-8')])
        if agent == 'codex':
            prompts.append(read_prompt('creator/tools/discover-tools.md'))
    if not incremental and action in ('draft', 'revise'):
        prompts.append(read_prompt('shared/visual-terminology.md').strip())
        prompts.append(read_prompt('creator/common/construction-rules.md').strip())
    action_path = 'review/self-review.md' if action == 'self-review' else f'creator/{action}.md'
    prompts.append(read_prompt(action_path).strip())
    if action in ('revise', 'repair'):
        protocol = 'workspace-edit' if workspace else 'unified-diff'
        prompts.append(read_prompt(f'creator/protocols/{protocol}.md'))
        if action == 'revise' and not workspace:
            prompts.append(read_prompt('creator/protocols/unchanged-diff.md'))
    prompts.append(render_prompt('shared/output-schema.txt', schema=json.dumps(_schema(action, workspace=workspace), ensure_ascii=False)))
    if not incremental and action != 'self-review':
        prompts.append(f'Material brief:\n{brief}\n')
    prompts.extend(['Action inputs:\n' + json.dumps(_prompt_context(context), ensure_ascii=False) + '\n',
                    render_prompt('shared/image-attachments.txt', images=json.dumps(names))])
    if base is not None:
        prompts.append(f'Exact base build.py:\n{base}\n')
    if preview_ports is not None:
        prompts.append(read_prompt('creator/tools/node-preview.md'))
    if action == 'revise':
        # Refresh the current action's constraints after every large dynamic input.
        strategy = 'revision-refresh' if incremental and not first_revise else 'revision-strategy'
        prompts.append(read_prompt(f'creator/common/{strategy}.md').strip())
    if trial_budget is not None:
        prompts.append(render_prompt('creator/tools/trial-render.md',
                                     limit=trial_budget['limit'], used=trial_budget['used']))
    return '\n\n'.join(prompts)


def preview_draft(agent, brief, reference, context):
    """Both session strategies use the same task-scoped draft setup."""
    return _prompt('draft', agent, brief, [('reference', 'reference' + Path(reference).suffix.lower())], context, None)


def _parse(agent, events):
    text = (next((row.get('text') for row in reversed(events) if row.get('type') == 'final'), '')
            if agent == 'dsh' else final_message(agent, '\n'.join(json.dumps(row) for row in events)))
    text = (text or '').strip()
    if text.startswith('```') and text.endswith('```'):
        text = text.split('\n', 1)[-1][:-3].strip()
    return json.loads(text)


def _validate(action, result, context, *, legacy_script=False, workspace=False):
    error = next(Draft202012Validator(_schema(action, legacy_script=legacy_script, workspace=workspace)).iter_errors(result), None)
    if error:
        location = '.'.join(map(str, error.path)) or '<result>'
        raise ValueError(f'{action} result at {location} failed the {error.validator} rule')
    if action != 'self-review':
        expected = [item if isinstance(item, str) else item['id'] for item in context.get('expected', [])]
        ids = [item['suggestion'] for item in result['addressed']]
        if sorted(expected) != sorted(ids) or any(change['suggestion'] is not None and change['suggestion'] not in ids
                                                  for change in result['changes']):
            raise ValueError('changes/addresses do not match the supplied pending suggestions')
        return
    decision, reason, suggestions = result['decision'], result['stop_reason'], result['next']
    if ((decision == 'stop') != (reason is not None) or (decision == 'continue') != bool(suggestions)
            or (reason in ('matches', 'only_minor_differences') and any(
                item['severity'] == 'major' for item in result['observations']))):
        raise ValueError('self-review decision conflicts with its evidence or next suggestions')
    number = context['round']
    if (number == 0) != (result['versus_previous'] is None):
        raise ValueError('self-review previous-round comparison is inconsistent')
    observations = [item['id'] for item in result['observations']]
    suggestion_ids = [item['id'] for item in suggestions]
    if (len(set(observations)) != len(observations) or len(set(suggestion_ids)) != len(suggestion_ids)
            or any(not item.startswith(f'r{number}-d') for item in observations)
            or any(not item.startswith(f'r{number}-s') for item in suggestion_ids)
            or any(not set(item['targets']).issubset(observations) for item in suggestions)):
        raise ValueError('self-review contains invalid observation or suggestion references')


def _redactor(config):
    from dotenv import dotenv_values
    local = {}
    for name in ('.env', 'litellm.env'):
        path = ROOT / 'config' / name
        if path.is_file():
            local.update(dotenv_values(path))
    env_names = {section['api_key_env'] for section in config.values()
                 if isinstance(section, dict) and section.get('api_key_env')}
    values = {v for v in [*local.values(), *(os.environ.get(name) for name in env_names)] if v and len(v) > 5}
    auth = re.compile(r'(?i)(bearer\s+)[\w.~+/=-]{8,}')
    def clean(value):
        for secret in values:
            value = value.replace(secret, '[REDACTED]')
        return auth.sub(r'\1[REDACTED]', value)
    return clean


def _events(directory):
    rows = []
    stream = (directory / 'events.jsonl').read_text(encoding='utf-8', errors='replace')
    for line in stream.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return stream, rows


def _archive_workspace(action, result, metadata, directory, raw, clean):
    target = directory / 'build.py'
    source = Path(metadata['workspace_script'])
    if target.is_file():
        edited = target.read_bytes()
    elif source.is_file():
        edited = source.read_bytes()
    elif metadata.get('script_sha256'):
        patch = (directory / 'build.diff').read_bytes().decode('utf-8')
        edited = apply_script_diff(raw.decode('utf-8'), patch, preserve_cr=True).encode('utf-8') if patch else raw
    else:
        raise ValueError('missing edited workspace')
    checksum = hashlib.sha256(edited).hexdigest()
    if metadata.get('script_sha256', checksum) != checksum:
        raise ValueError('edited candidate differs from its archived digest')
    script = edited.decode('utf-8-sig')
    if not script.strip() or clean(script) != script or (action == 'repair' and edited == raw):
        raise ValueError('empty, credential-bearing or unrepaired workspace candidate')
    if edited != raw and not result['changes']:
        raise ValueError('edited workspace requires a change description')
    patch = workspace_diff(raw, edited)
    (directory / 'build.diff').write_bytes(patch.encode('utf-8'))
    staging = directory / 'build.py.tmp'
    staging.write_bytes(edited)
    staging.replace(target)
    metadata['script_sha256'] = checksum
    return {**result, 'diff': 'build.diff', 'script': 'build.py'}


def _native_result(action, agent, rows, context, metadata, directory, clean):
    for row in rows:
        item = row.get('item', {})
        if item.get('type') == 'error' and 'Code Mode is unavailable' in item.get('message', ''):
            raise ValueError('creator tool runtime unavailable: ' + item['message'])
    if not metadata.get('session_id'):
        raise ValueError('expected exactly one root session ID')
    if metadata.get('creator_session') and metadata['session_id'] != metadata['creator_session']:
        raise ValueError('creator resume returned an unexpected session id')
    workspace = metadata.get('script_format') == 'workspace_edit'
    if workspace:
        if metadata['session_id'] != metadata['creator_session'] or rows[-1].get('type') != 'turn.completed':
            raise ValueError('workspace edit requires its completed creator turn')
        starts = [i for i, row in enumerate(rows) if row.get('type') == 'turn.started']
        if not starts:
            raise ValueError('missing creator turn start')
        start = starts[-1]
        rows = rows[start + 1:]
    result = _parse(agent, rows)
    _validate(action, result, context, legacy_script='script_format' not in metadata, workspace=workspace)
    if clean(json.dumps(result, ensure_ascii=False)) != json.dumps(result, ensure_ascii=False):
        raise ValueError('model response contains a credential')
    if action != 'self-review':
        if workspace or 'diff' in result:
            raw = (directory / 'base.py').read_bytes()
            base_digest = hashlib.sha256(raw).hexdigest()
            if not any(a['role'] == 'base_script' and a['sha256'] == base_digest
                       for a in metadata['attachments']):
                raise ValueError('archived base.py does not match the supplied script')
            if workspace:
                return _archive_workspace(action, result, metadata, directory, raw, clean)
            patch = result['diff']
            (directory / 'build.diff').write_text(patch, encoding='utf-8', newline='')
            result['diff'] = 'build.diff'
            base = raw.decode('utf-8-sig').replace('\r\n', '\n').replace('\r', '\n')
            corrections = []
            result['script'] = apply_script_diff(base, patch, corrections) if patch else base
            if corrections:
                metadata['hunk_corrections'] = corrections
        if not result['script'].strip():
            raise ValueError('empty script in model output')
        target = directory / 'build.py'
        if 'diff' in result and not patch:
            target.write_bytes(raw)
        else:
            target.write_text(result['script'].replace('\r\n', '\n').replace('\r', '\n'),
                              encoding='utf-8', newline='\n')
        result['script'] = 'build.py'
    return result


def _session_info(agent, stream, rows):
    ids = root_ids(agent, rows)
    session = next(iter(ids)) if len(ids) == 1 else None
    if agent == 'dsh':
        requests = [row for row in rows if row.get('type') == 'pmg_request_usage']
        if requests:
            counters = [tokens(row['usage'], agent) for row in requests if isinstance(row.get('usage'), dict)]
            costs = [(row.get('usage') or {}).get('cost') for row in requests]
            complete = len(counters) == len(requests)
            return {'session_id': session, 'usage_complete': complete, 'tokens': sum_tokens(counters) if complete else None,
                    'cost': sum(costs) if all(isinstance(v, (int, float)) for v in costs) else None,
                    'requests': [{k: row.get(k) for k in ('sessionId', 'parentSession', 'model', 'usage')} for row in requests]}
    return {'session_id': session, **usage(agent, stream, session)}


def recover_agent_call(action, call_dir, context, config, *, replay_patch=False):
    """Recover a lost local commit only when the saved CLI stream confirms the full response."""
    directory = Path(call_dir)
    if not all((directory / name).is_file() for name in ('call.json', 'events.jsonl')):
        return None
    metadata = json.loads((directory / 'call.json').read_text(encoding='utf-8'))
    if metadata.get('action') != action:
        return None
    if replay_patch:
        # The CLI finished successfully and the original attempt already accounted for the call.
        error = metadata.get('replayed_error') or metadata.get('error', '')
        if (metadata.get('exit_code') != 0 or metadata.get('status') not in ('failed', 'ok')
                or not error.startswith('build.py hunk counts or context do not match the base at line ')):
            return None
    elif metadata.get('status') not in ('running', 'ok'):
        return None
    try:
        ended_at = (directory / 'events.jsonl').stat().st_mtime
        stream, rows = _events(directory)
        if not rows:
            return None
        agent, last = metadata['agent'], rows[-1]
        terminal = ((agent == 'codex' and last.get('type') == 'turn.completed') or
                    (agent == 'gemini' and last.get('type') == 'result' and last.get('status') == 'success') or
                    (agent == 'claude' and last.get('type') == 'result' and last.get('subtype') == 'success'
                     and last.get('is_error') is False))
        if metadata.get('exit_code') != 0 and (metadata.get('exit_code') is not None or not terminal):
            return None
        metadata.update(_session_info(agent, stream, rows))
        clean = _redactor(config)
        result = _native_result(action, agent, rows, context, metadata, directory, clean)
        for name in ('events.jsonl', 'stderr.log'):
            path = directory / name
            if path.is_file():
                raw = path.read_text(encoding='utf-8', errors='replace')
                if clean(raw) != raw:
                    path.write_text(clean(raw), encoding='utf-8')
    except (ValueError, TypeError, KeyError, OSError):
        return None
    end = datetime.fromtimestamp(ended_at, timezone.utc)
    elapsed = (end - datetime.fromisoformat(metadata['started_at'])).total_seconds()
    metadata.update(status='ok', recovered_from='events.jsonl')
    if replay_patch:
        metadata['replayed_error'] = error
        metadata.pop('error', None)
    else:
        metadata.update(duration_seconds=max(0, elapsed), ended_at=end.isoformat())
    _json(directory / 'call.json', metadata)
    _json(directory / 'result.json', result)
    if action != 'self-review':
        result['script'] = str(directory / 'build.py')
    return result


def run_agent_call(action, *, agent, config, reference, brief, work_dir, call_dir, timeout, context=None,
                   base_script=None, render=None, previous_render=None):
    """Run one action. The result commit marker is result.json; failures retain diagnostic evidence."""
    if action not in ACTIONS or agent not in AGENT_SECTIONS:
        raise ValueError('unknown action or model backend')
    if (action in ('repair', 'revise')) != (base_script is not None):
        raise ValueError('supply the exact base script for repair and revise')
    if (action in ('revise', 'self-review')) != (render is not None):
        raise ValueError('supply the current render for revise and self-review')
    if previous_render is not None and action not in ('revise', 'self-review'):
        raise ValueError('only revise and self-review receive the previous render')
    work_dir, call_dir = Path(work_dir), Path(call_dir)
    work_dir, call_dir = work_dir.resolve(), call_dir.resolve()
    if work_dir.is_relative_to(call_dir) or call_dir.is_relative_to(work_dir):
        raise ValueError('model work directory and runner evidence directory must be separate')
    work_dir.mkdir(parents=True, exist_ok=True)
    call_dir.mkdir(parents=True, exist_ok=True)
    if any(work_dir.iterdir()) or (call_dir / 'call.json').exists():
        raise ValueError('each invocation requires a new call ID and workspace')
    context = context or {}
    started = time.monotonic()
    metadata = {'id': call_dir.name, 'role': 'self-review' if action == 'self-review' else 'creator',
                'action': action, 'agent': agent, 'model': config[AGENT_SECTIONS[agent]]['model'],
                'base_build': context.get('base_build'), 'status': 'running', 'session_id': None,
                'tokens': None, 'cost': None, 'duration_seconds': 0, 'exit_code': None,
                'started_at': datetime.now(timezone.utc).isoformat(), 'attachments': []}
    if action in ('repair', 'revise'):
        metadata['script_format'] = config.get('_edit_protocol', 'unified_diff')
    workspace = metadata.get('script_format') == 'workspace_edit'
    _json(call_dir / 'call.json', metadata)
    events_path, stderr_path = call_dir / 'events.jsonl', call_dir / 'stderr.log'
    clean = _redactor(config)
    try:
        names, images = [], []
        for role, source in [('reference', reference), ('current_render', render), ('previous_render', previous_render)]:
            if source is None:
                continue
            target = work_dir / (role + Path(source).suffix.lower())
            shutil.copyfile(source, target)
            names.append((role, target.name))
            images.append(target)
            metadata['attachments'].append({'role': role, 'name': target.name, 'sha256': hashlib.sha256(target.read_bytes()).hexdigest()})
        base = None
        if base_script is not None:
            raw = Path(base_script).read_bytes()
            base = raw.decode('utf-8-sig').replace('\r\n', '\n').replace('\r', '\n')
            metadata['attachments'].append({'role': 'base_script', 'name': 'base.py', 'sha256': hashlib.sha256(raw).hexdigest()})
            (call_dir / 'base.py').write_bytes(raw)
            if workspace:
                editable = work_dir / 'build.py'
                editable.write_bytes(raw)
                metadata['workspace_script'] = str(editable)
                config = {**config, '_workspace_edit': True}
        experiment = config.get('_creator_experiment')
        continuous = experiment == 'continuous' and agent == 'codex' and action != 'self-review'
        incremental = False
        first_revise = True
        if continuous:
            # Include failed draft responses: retries belong to the same conversation too.
            prior = [json.loads(p.read_text(encoding='utf-8'))
                     for p in sorted(call_dir.parent.glob('*/call.json')) if p.parent != call_dir]
            sessions = {p['session_id'] for p in prior
                        if p.get('role', 'creator') == 'creator' and p.get('session_id')}
            if len(sessions) > 1:
                raise ValueError('continuous creator archive contains multiple session IDs')
            if sessions:
                config = {**config, '_resume_creator': sessions.pop()}
                first_revise = not any(
                    p.get('action') == 'revise' and p.get('status') == 'ok'
                    and p.get('session_id') == config['_resume_creator'] for p in prior)
                metadata['creator_session'] = config['_resume_creator']
                # Old archives lack this marker: send one complete setup before using deltas.
                incremental = action in ('repair', 'revise') and any(
                    p.get('role', 'creator') == 'creator' and p.get('session_id') == config['_resume_creator']
                    and p.get('prompt_mode') == 'full' for p in prior)
            elif action != 'draft':
                raise ValueError('continuous creator needs its draft session')
        metadata['prompt_mode'] = 'incremental' if incremental else 'full'
        available_ports = None
        trial_budget = None
        trial_limit = config.get('_max_trial_renders', 0)
        if action == 'revise' and agent == 'codex' and workspace and trial_limit > 0:
            number = context.get('round')
            if type(number) is not int or number < 1:
                raise ValueError('Trial renders require a positive revision round')
            trial_dir = call_dir.parent.parent / 'trials' / f'round-{number}'
            budget_file = trial_dir / 'budget.json'
            used = len(json.loads(budget_file.read_text(encoding='utf-8'))['trials']) if budget_file.exists() else 0
            config = {**config, '_trial_render': {'directory': str(trial_dir),
                                                 'stem': context['stem'], 'limit': trial_limit,
                                                 'reference': str(work_dir / names[0][1]),
                                                 'base_render': str(work_dir / ('current_render' + Path(render).suffix.lower())),
                                                 'base_build': context.get('base_build')}}
            trial_budget = {'limit': trial_limit, 'used': used}
            metadata['trial_render'] = {**config['_trial_render'], 'used_at_start': used}
        if config.get('_node_preview') and agent == 'codex' and action == 'revise':
            from .node_preview import ports
            package, = Path(base_script).parent.glob('*.sbs')
            config = {**config, '_preview_package': str(package.resolve())}
            available_ports = ports(package)
            metadata['node_preview'] = {'available': True, 'base_build': package.parent.name,
                                        'package_sha256': hashlib.sha256(package.read_bytes()).hexdigest(),
                                        'output_ids': list(available_ports)}
        prompt = _prompt(action, agent, brief, names, context, base, workspace=workspace,
                         incremental=incremental, preview_ports=available_ports, first_revise=first_revise,
                         trial_budget=trial_budget)
        (call_dir / 'prompt.txt').write_text(clean(prompt), encoding='utf-8', newline='\n')
        _json(call_dir / 'call.json', metadata)
        with events_path.open('w', encoding='utf-8') as out, stderr_path.open('w', encoding='utf-8') as err:
            metadata['exit_code'] = launch_session(agent, config, prompt, images, work_dir, timeout, out, err,
                                                   catalog=action != 'self-review', query_log=call_dir / 'tools.jsonl')
        _json(call_dir / 'call.json', metadata)
        stream, rows = _events(call_dir)
        metadata.update(_session_info(agent, stream, rows))
        if config.get('_resume_creator') and metadata.get('session_id') != config['_resume_creator']:
            raise ValueError('creator resume returned an unexpected session id')
        if metadata['exit_code'] != 0:
            raise RuntimeError(f'{agent} exited with code {metadata["exit_code"]}; see stderr.log')
        result = _native_result(action, agent, rows, context, metadata, call_dir, clean)
        if metadata.get('trial_render'):
            ledger = Path(metadata['trial_render']['directory']) / 'budget.json'
            trials = json.loads(ledger.read_text(encoding='utf-8'))['trials'] if ledger.exists() else []
            submitted_hash = hashlib.sha256((call_dir / 'build.py').read_bytes()).hexdigest()
            matched = next((t for t in reversed(trials)
                            if t['script_sha256'] == submitted_hash and t['status'] == 'passed'), None)
            metadata['trial_render'].update(used_at_end=len(trials), submitted_script_sha256=submitted_hash,
                                            matching_trial=matched['trial'] if matched else None)
        metadata['status'] = 'ok'
        return {**result, **({'script': str(call_dir / 'build.py')} if action != 'self-review' else {})}
    except BaseException as error:
        metadata['status'] = 'timeout' if isinstance(error, subprocess.TimeoutExpired) else 'failed'
        metadata['error'] = clean(str(error))[:2000]
        if events_path.exists() and not metadata.get('session_id'):
            stream, rows = _events(call_dir)
            metadata.update(_session_info(agent, stream, rows))
        raise
    finally:
        metadata.update(duration_seconds=time.monotonic() - started, ended_at=datetime.now(timezone.utc).isoformat())
        for path in (events_path, stderr_path):
            if path.exists():
                raw = path.read_text(encoding='utf-8', errors='replace')
                redacted = clean(raw)
                if raw != redacted:
                    path.write_text(redacted, encoding='utf-8')
        _json(call_dir / 'call.json', metadata)
        if metadata['status'] == 'ok':
            _json(call_dir / 'result.json', result)
