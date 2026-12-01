"""Real native CLI checks; success must come from the model's final answer."""
from datetime import datetime, timezone
import json

from ..paths import AGENTS, ROOT
from ..prompt_templates import render_prompt

EXPECTED = 'SUCCESS'


def answer(agent, text):
    rows = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
            if isinstance(row, dict):
                rows.append(row)
        except json.JSONDecodeError:
            pass
    if agent == 'claude':
        return next((r.get('result', '') for r in reversed(rows) if r.get('type') == 'result'), '')
    if agent == 'codex':
        return '\n'.join(r['item'].get('text', '') for r in rows if r.get('type') == 'item.completed' and r.get('item', {}).get('type') == 'agent_message')
    if agent == 'gemini':
        return ''.join(r.get('content', '') for r in rows if r.get('type') == 'message' and r.get('role') == 'assistant')
    # DSH plain output is used for this check; original transcript stays in DSH_HOME.
    return text.strip()


def run_smoke(selected, timeout):
    from .cli import load_config, run_codex, run_claude, run_gemini, run_dsh
    agents = list(AGENTS) if selected == 'all' else [selected]
    prompt = render_prompt('diagnostics/smoke.txt', expected=EXPECTED)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    results = []
    for agent in agents:
        directory = ROOT / 'output/agents' / agent / '_smoke' / stamp
        directory.mkdir(parents=True)
        result = {'agent': agent, 'passed': False, 'exit_code': None, 'answer': '', 'error': None}
        print(f'{agent}: running real CLI check, timeout {timeout}s', flush=True)
        try:
            with (directory / 'stdout.log').open('w', encoding='utf-8') as out, (directory / 'stderr.log').open('w', encoding='utf-8') as err:
                if agent == 'codex':
                    config = load_config(ROOT / 'config/llm.yaml')
                    config['timeout_seconds'] = timeout
                    code = run_codex(config, prompt, [], None, None, json_events=True, stdout=out, stderr=err)
                elif agent == 'claude':
                    code = run_claude(['-p', '--output-format', 'stream-json', '--verbose'], prompt=prompt, timeout=timeout, stdout=out, stderr=err)
                elif agent == 'gemini':
                    code = run_gemini(['-p', prompt, '--output-format', 'stream-json'], timeout=timeout, stdout=out, stderr=err)
                else:
                    code = run_dsh(['headless', prompt], timeout=timeout, stdout=out, stderr=err)
            result['exit_code'] = code
            result['answer'] = answer(agent, (directory / 'stdout.log').read_text(encoding='utf-8'))
            result['passed'] = code == 0 and result['answer'].strip() == EXPECTED
        except (Exception, KeyboardInterrupt) as error:
            result['error'] = f'{type(error).__name__}: {error}'
            if isinstance(error, KeyboardInterrupt):
                raise
        (directory / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print(f'{agent}: {"passed" if result["passed"] else "failed"}; evidence {directory.relative_to(ROOT)}', flush=True)
        results.append(result)
    return 0 if all(r['passed'] for r in results) else 1
