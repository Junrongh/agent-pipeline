"""The open-rubric judge (`run --evaluator 1`): a fresh read-only session of the creating agent's own CLI and model.

Plain functions called by worker.EvaluationWorker, cards.py and rejudge.py; `session` is the callable from
session.runner_for. Stage 1 (the reference card, cards.py) and stage 2 (one round's evaluation, `judge` below) share
`call`: the same retry rules, usage bookkeeping and archive files, with a validator callback per stage.
"""
import shutil
import subprocess

from ..task.delivery import digest as file_digest, reject_links
from ..usage.native import sum_tokens
from . import files, open_rubric, session as native
from .common import add, dump, now, parse_json, short

def judge_folder(workspace, name):
    """A fresh .../<stem>/attempt-<n>.judge/build-<name>/ beside the creator's workspace, never inside it."""
    folder = workspace.parent / (workspace.name + '.judge') / f'build-{name}'
    reject_links(folder.parent)
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    return reject_links(folder)


def new_context():
    """The usage bookkeeping `run_sessions` fills: sessions started, their token counters and reported cost."""
    return {'cost': None, 'tokens': [], 'sessions': 0}


def session_usage(context):
    """{'sessions', 'tokens', 'cost'} of a context: counters summed over the sessions that reported any."""
    tokens = [value for value in context['tokens'] if value]
    return {'sessions': context['sessions'], 'tokens': sum_tokens(tokens) if tokens else None, 'cost': context['cost']}


def write_images(folder, reference_path, snapshot=None):
    """Copy the reference (and the render as candidate.png) into `folder`; return [(role, path)] in prompt order."""
    reference = folder / ('reference' + reference_path.suffix.lower())
    shutil.copyfile(reference_path, reference)
    images = [('reference', reference)]
    if snapshot is not None:
        shutil.copyfile(snapshot, folder / 'candidate.png')
        images.append(('render', folder / 'candidate.png'))
    return images


def run_sessions(session, agent, folder, prompt, images, validate, name, context, record, settings):
    """Run judge sessions until one answer passes `validate` (raises on a bad answer); return it, or None.

    `images` are the files handed to the session; `settings` has max_retries and session_timeout_seconds. A failed
    session (non-zero exit, invalid JSON, failed validation) is repeated; a timeout is not."""
    for attempt in range(1, settings.max_retries + 2):
        item = {'n': attempt, 'exit_code': None, 'error': None}
        record['attempts'].append(item)
        events, errors = folder / f'events-{attempt}.jsonl', folder / f'stderr-{attempt}.log'
        try:
            with events.open('w', encoding='utf-8') as out, errors.open('w', encoding='utf-8') as err:
                item['exit_code'] = session(prompt, images, folder, settings.session_timeout_seconds, out, err)
        except subprocess.TimeoutExpired:
            item['error'] = f'the judge session timed out after {settings.session_timeout_seconds} seconds'
            record['final_error'] = item['error']
            return None  # a timeout is not retried
        except Exception as error:
            item['error'] = short(error, 300)
        finally:
            text = events.read_text(encoding='utf-8', errors='replace') if events.is_file() else ''
            used = native.usage(agent, text, f'judge-{name}-{attempt}')
            item['usage'] = used
            context['sessions'] += 1
            context['tokens'].append(used['tokens'])
            context['cost'] = add(context['cost'], used['cost'])
        if item['error']:
            continue
        if item['exit_code']:
            item['error'] = f'the judge session exited with code {item["exit_code"]}'
            continue
        try:
            data = parse_json(native.final_message(agent, text))
            validate(data)
            return data
        except Exception as error:  # JSON and validation failures all retry identically
            item['error'] = short(error, 300)
    return None


def call(session, agent, settings, folder, prompt, images, validate, name, context, out):
    """One judge call in `folder`: write prompt.txt, run the sessions, archive prompt, logs and call-record.json to `out`.

    Returns the validated answer; raises RuntimeError when no session produced one."""
    (folder / 'prompt.txt').write_text(prompt, encoding='utf-8', newline='\n')
    record = {'agent': agent, 'library_version': open_rubric.VERSION, 'started_at': now(), 'attempts': [],
              'accepted': False, 'final_error': None}
    out.mkdir(exist_ok=True)
    try:
        data = run_sessions(session, agent, folder, prompt, images, validate, name, context, record, settings)
        record['accepted'] = data is not None
        if data is None and record['final_error'] is None:
            record['final_error'] = record['attempts'][-1]['error']
    finally:
        record['ended_at'] = now()
        record['usage'] = session_usage(context)
        for source in [folder / 'prompt.txt', *sorted(folder.glob('events-*.jsonl')), *sorted(folder.glob('stderr-*.log'))]:
            shutil.copyfile(source, out / source.name)
        dump(out / 'call-record.json', record)
    if data is None:
        raise RuntimeError('the judge session failed: ' + str(record['final_error'])[:200])
    return data


def judge(session, agent, settings, run_evaluator, card, workspace, reference_path, build, name, number, temporary,
          context):
    """One build's feedback, without the rounds-so-far trajectory; raises when the judge cannot answer.

    `card` is the loaded card.json; its frozen hash must still be the one the task froze in run.evaluator."""
    dynamic = card is None
    if not dynamic and card['frozen_sha256'] != run_evaluator.get('rubric_sha256'):
        raise RuntimeError('the reference card changed since the task started')
    render = build / files.RENDER
    if render.is_symlink() or not render.is_file():
        raise RuntimeError('render-rgb.png is missing')
    snapshot = temporary / files.RENDER
    shutil.copyfile(render, snapshot)
    folder = judge_folder(workspace, name)
    images = write_images(folder, reference_path, snapshot)
    access_mode = getattr(session, 'image_access_mode', 'files')
    prompt = open_rubric.prompt('dynamic' if dynamic else 'evaluate', agent,
                                [(role, path.as_posix()) for role, path in images],
                                settings.match_mode if dynamic else card['match_mode'],
                                None if dynamic else open_rubric.judge_package(card['package']),
                                image_access_mode=access_mode)
    out = temporary / 'judge'
    out.mkdir()
    validate = (lambda answer: open_rubric.dynamic_errors(answer, settings.match_mode)) if dynamic else (
        lambda answer: open_rubric.evaluation_errors(answer, card['package']['reference_card']))
    data = call(session, agent, settings, folder, prompt, [path for _, path in images],
                lambda answer: open_rubric.raise_for(validate(answer)), name, context, out)
    if dynamic:
        package = {key: data[key] for key in ('observation_scope', 'assumptions', 'evidence_limitations', 'reference_card')}
        card = {'protocol_version': open_rubric.DYNAMIC_PROTOCOL, 'rubric_version': open_rubric.RUBRIC_VERSION,
                'kind': 'round_card', 'selection_mode': 'dynamic', 'round': number, 'build': name,
                'reference_sha256': file_digest(reference_path), 'render_sha256': file_digest(snapshot),
                'rubric_sha256': open_rubric.rubric_sha256(), 'match_mode': settings.match_mode,
                'judge': {'agent': agent, 'model': run_evaluator.get('judge_model')},
                'candidate_visible_during_card_creation': True,
                'frozen_sha256': open_rubric.sha256(open_rubric.canonical(package)), 'package': package}
        dump(temporary / 'card.json', card)
    reference_card = card['package']['reference_card']
    dump(out / 'result.json', data)
    by_check = {item['check_id']: item for item in data['evaluations']}
    # a match evaluation may be compact (id and status only): its text fields become None, its related list []
    criteria = [{'id': check['check_id'], 'rule_id': check['rule_id'], 'name': check['target'],
                 'status': by_check[check['check_id']]['status'],
                 'candidate_observation': by_check[check['check_id']].get('candidate_evidence'),
                 'difference': by_check[check['check_id']].get('comparison'),
                 'suggestion': by_check[check['check_id']].get('suggestion'),
                 **open_rubric.assessment(by_check[check['check_id']]),
                 'related_check_ids': by_check[check['check_id']].get('related_check_ids') or []}
                for check in reference_card['checks']]
    criteria = open_rubric.classify_uncertainty(criteria, reference_card['checks'])
    count = open_rubric.counts(criteria)
    return {
        'selection_mode': 'dynamic' if dynamic else 'frozen',
        'build': name, 'round': number, 'status': 'ok', 'decision': open_rubric.decision(count),
        'protocol_version': data['protocol_version'],
        'judge_agent': agent, 'judge_model': run_evaluator.get('judge_model'),
        'library_version': open_rubric.VERSION, 'rubric_version': card['rubric_version'],
        'targets_sha256': card['frozen_sha256'], 'render_sha256': file_digest(snapshot),
        'counts': count, 'criteria': criteria,
        'improvements': open_rubric.improvements(number, [check['check_id'] for check in reference_card['checks']], criteria, reference_card['checks']),
        'frozen_targets': {check['check_id']: check['required'] for check in reference_card['checks']},
        'layer_summaries': data['layer_summaries'], 'cost': context['cost'], 'call_record': 'judge/call-record.json'}


def _cell(value):
    return ' '.join(str(value if value is not None else '-').split()).replace('|', '/')


def markdown(feedback):
    """UTF-8 Markdown for the agent: one row per check, the counts, the improvements, the decision and the requirements."""
    number, build = feedback['round'], feedback['build']
    count = feedback['counts']
    lines = [f'# Evaluator feedback for round {number} (build {build})', '',
             f'Decision: {feedback["decision"]}', '',
             'Note: the judge only saw the reference and this round\'s render, not your script, notes or earlier rounds. '
             'Every check has exactly one status: match, difference or uncertain. There are no scores.', '',
             f'Counts: match {count["match"]}, difference {count["difference"]}, uncertain {count["uncertain"]} '
             f'(blocked {count.get("blocked", 0)}, external evidence uncertainty {count.get("evidence_uncertain", count["uncertain"])}; information only).', '', '## Checks', '',
             '| id | rule | target | status | severity | evidence | severity reason | comparison | suggestion |',
             '|---|---|---|---|---|---|---|---|---|']
    for item in feedback['criteria']:
        display_status = 'blocked' if item.get('uncertain_cause') == 'dependency_blocked' else item['status']
        lines.append(f'| {_cell(item["id"])} | {_cell(item["rule_id"])} | {_cell(item["name"])} | {_cell(display_status)} | '
                     f'{_cell(open_rubric.assessment(item)["severity"])} | '
                     f'{_cell(open_rubric.assessment(item)["evidence"])} | '
                     f'{_cell(item.get("severity_reason"))} | {_cell(item["difference"])} | {_cell(item["suggestion"])} |')
    lines += ['', '## Improvements (address each one in the next round\'s addressed list)', '']
    if feedback['improvements']:
        lines += [f'- {item["id"]} [{", ".join(item["criterion_ids"])}]: {_cell(item["target"])}'
                  for item in feedback['improvements']]
    else:
        lines.append('- none')
    lines += ['', '## Reference requirements for this round', '']
    lines += [f'- {key}: {_cell(value)}' for key, value in feedback['frozen_targets'].items()]
    return '\n'.join(lines) + '\n'
