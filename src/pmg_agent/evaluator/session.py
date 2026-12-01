"""Native judge sessions of the open-rubric evaluator: one fresh, read-only agent CLI run per attempt.

The judge is the same agent CLI and configured model as the creating agent, started in its own working
folder (see open_judge.py) with no MCP servers, no shell and no write tools. The final assistant message of the
event stream is the judge's JSON answer; usage comes from the same event stream, apart from the creator's.
"""
import json

from ..usage.native import parse_native, sum_tokens

# Agents that can judge: DSH reads images through a sub-agent, which is unverified for this use.
JUDGE_AGENTS = ('codex', 'claude', 'gemini')


def runner_for(agent, llm_config):
    """A callable (prompt, images, directory, timeout, stdout, stderr) -> exit code that starts one session.

    `llm_config` is the loaded config/llm.yaml mapping (only Codex needs it passed in). Raises
    subprocess.TimeoutExpired after `timeout` seconds, like the creating agent's run."""
    def run(prompt, images, directory, timeout, stdout, stderr):
        from ..agents import cli as agent_cli
        if agent == 'codex':
            config = dict(llm_config)
            config['timeout_seconds'] = timeout
            config['_codex_arguments'] = []
            return agent_cli.run_codex(config, prompt, images, 'read-only', None, json_events=True,
                                       stdout=stdout, stderr=stderr, cwd=directory)
        if agent == 'claude':
            # Only Read is approved; the others are named as well, since print mode denies what is not approved.
            return agent_cli.run_claude(['--output-format', 'stream-json', '--verbose', '--add-dir', str(directory),
                                         '--allowedTools', 'Read',
                                         '--disallowedTools', 'Bash,Write,Edit,NotebookEdit,WebFetch,WebSearch,Task'],
                                        prompt=prompt, cwd=directory, timeout=timeout, stdout=stdout, stderr=stderr)
        if agent == 'gemini':
            return agent_cli.run_gemini(['--output-format', 'stream-json', '--approval-mode', 'default',
                                         '--include-directories', str(directory), '--allowed-tools', 'read_file'],
                                        prompt=prompt, cwd=directory, timeout=timeout, stdout=stdout, stderr=stderr)
        raise ValueError(f'{agent} cannot run the open-rubric judge')
    return run


def _rows(text):
    rows = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def final_message(agent, text):
    """The final assistant message of a session's event stream ('' when there is none)."""
    rows = _rows(text)
    if agent == 'claude':
        return next((row.get('result') or '' for row in reversed(rows) if row.get('type') == 'result'), '')
    if agent == 'codex':
        messages = [(row.get('item') or {}).get('text') or '' for row in rows
                    if row.get('type') == 'item.completed' and (row.get('item') or {}).get('type') == 'agent_message']
        return messages[-1] if messages else ''
    if agent == 'gemini':
        # Assistant text streams in pieces; what counts is the text after the last tool call.
        parts = []
        for row in rows:
            if row.get('type') in ('tool_use', 'tool_result'):
                parts = []
            elif row.get('type') == 'message' and row.get('role') == 'assistant':
                parts.append(row.get('content') or '')
        return ''.join(parts)
    raise ValueError(f'{agent} cannot run the open-rubric judge')


def usage(agent, text, session_id):
    """{'tokens': counters or None, 'cost': reported USD or None} of one session; never raises."""
    try:
        rows = _rows(text)
        entries = parse_native(agent, rows, session_id)
        tokens = sum_tokens([entry['tokens'] for entry in entries]) if entries else None
        costs = [row['total_cost_usd'] for row in rows if row.get('type') == 'result'
                 and isinstance(row.get('total_cost_usd'), (int, float)) and not isinstance(row.get('total_cost_usd'), bool)]
        return {'tokens': tokens, 'cost': sum(costs) if costs else None}
    except Exception:
        return {'tokens': None, 'cost': None}
