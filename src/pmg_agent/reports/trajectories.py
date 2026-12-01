"""Export material runs from their persistent archives as JSON and Markdown."""
import argparse
import json
import os
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from ..paths import is_model_slug

ROOT = Path(__file__).resolve().parents[3]
VALIDATIONS = ('files', 'designer_open', 'compile', 'render', 'visual')


def load(path):
    """Parsed JSON, or None when the file is missing or unreadable."""
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


def rel(root, path):
    """Repo-relative POSIX path of an existing file or directory, else None."""
    if path is None or not Path(path).exists():
        return None
    return Path(os.path.relpath(path, root)).as_posix()


def attempt_builds(root, adir, rows):
    out = []
    if isinstance(rows, dict):
        rows = rows.get('builds')
    for row in rows or []:
        bdir = adir / 'builds' / str(row.get('build'))
        out.append({
            **{key: row.get(key) for key in ('build', 'status', 'failed_step', 'round', 'repeat_of',
                                             'script_sha256', 'render_sha256', 'sbs_sha256')},
            'build_py': rel(root, bdir / 'build.py'),
            'sbs': rel(root, next(iter(sorted(bdir.glob('*.sbs'))), None)),
            'render': rel(root, bdir / 'render-rgb.png'),
            'script_log': rel(root, bdir / 'script.log')})
    return out


def attempt_rounds(root, adir, doc):
    out = []
    for item in (doc or {}).get('rounds') or []:
        review = item.get('review') or {}
        obs = review.get('observations') or []
        record = item.get('record') or f'rounds/round-{item["round"]}.json'
        diff = item.get('script_diff')
        reviewed = review.get('status') != 'unavailable'
        out.append({
            'round': item.get('round'), 'build': item.get('build'),
            'decision': item.get('decision'), 'stop_reason': item.get('stop_reason'),
            'based_on_round': item.get('based_on_round'), 'feedback_source_build': item.get('feedback_source_build'),
            'review_status': review.get('status') or ('self-reviewed' if review else None),
            'overall': (review.get('versus_previous') or {}).get('overall'),
            'major': sum(1 for o in obs if o.get('severity') == 'major') if reviewed else None,
            'minor': sum(1 for o in obs if o.get('severity') == 'minor') if reviewed else None,
            'observations': obs, 'next': review.get('next') or [],
            'changes': item.get('changes') or [], 'addressed': item.get('addressed') or [],
            'render': rel(root, adir / item['render']) if item.get('render') else None,
            'record': rel(root, adir / record) if record else None,
            'diff': rel(root, adir / diff) if diff else None})
    return out


def read_attempt(root, case, number):
    adir = case / 'evidence' / f'attempt-{number}'
    run = load(adir / 'run.json') or {}
    round_table = load(adir / 'rounds.json') or {}
    rounds = attempt_rounds(root, adir, round_table)
    sessions = []
    for item in load(adir / 'sessions.json') or []:
        path = rel(root, case / item['path']) if item.get('path') else None
        if path:
            sessions.append({'id': item.get('id'), 'role': item.get('source'), 'path': path})
    last = rounds[-1] if rounds else {}
    return {
        'attempt': number,
        'run': {key: run.get(key) for key in ('started_at', 'ended_at', 'exit_code', 'max_rounds', 'timeout_seconds')},
        'paths': {
            'dir': rel(root, adir), 'run': rel(root, adir / 'run.json'), 'state': rel(root, adir / 'state.json'),
            'builds_table': rel(root, adir / 'builds.json'), 'rounds_table': rel(root, adir / 'rounds.json'),
            'usage': rel(root, adir / 'usage.json'), 'session_index': rel(root, adir / 'sessions.json')},
        'sessions': sessions,
        'builds': attempt_builds(root, adir, load(adir / 'builds.json')),
        'rounds': rounds,
        'final': {'last_decision': last.get('decision'), 'last_stop_reason': last.get('stop_reason'),
                  'last_round': round_table.get('final_round'), 'delivered_round': round_table.get('delivered_round'),
                  'delivered_build': round_table.get('delivered_build'),
                  'rounds_recorded': len(rounds)}}


def read_case(root, version, case):
    agent, model, stem = case.parent.parent.name, case.parent.name, case.name
    manifest = load(case / 'manifest.json') or {}
    usage = load(case / 'usage.json') or {}
    reference = (manifest.get('images') or {}).get('reference')
    numbers = sorted(int(p.name[8:]) for p in (case / 'evidence').glob('attempt-*') if p.name[8:].isdigit())
    money = usage.get('money') or {}
    validation = manifest.get('validation') or {}
    return {
        'agent': agent, 'model': model, 'stem': stem, 'status': manifest.get('status'),
        'model_transport': manifest.get('model_transport'),
        'validation': {name: (validation.get(name) or {}).get('status') for name in VALIDATIONS},
        'errors': manifest.get('errors'), 'attempts_count': len(numbers),
        'tokens_total': (usage.get('tokens') or {}).get('total'),
        'usd': money.get('usd'), 'known_usd': money.get('known_usd'),
        'paths': {
            'case_dir': rel(root, case), 'manifest': rel(root, case / 'manifest.json'),
            'reference': rel(root, case / reference) if reference else None, 'render': rel(root, case / 'render.png'),
            'comparison': rel(root, case / 'comparison.png'), 'sbs': rel(root, case / f'{stem}.sbs'),
            'usage': rel(root, case / 'usage.json')},
        'attempts': [read_attempt(root, case, n) for n in numbers]}


def subdirs(path):
    return sorted(p for p in path.iterdir() if p.is_dir() and not p.name.startswith('_')) if path.is_dir() else []


def collect(root, version, stems=None):
    cases = []
    for agent in subdirs(root / 'output' / 'versions' / version):
        for model in subdirs(agent):
            for case in subdirs(model):
                if stems is None or case.name in stems:
                    cases.append(read_case(root, version, case))
    return cases


def last_round(case):
    attempt = case['attempts'][-1] if case['attempts'] else None
    return attempt['rounds'][-1] if attempt and attempt['rounds'] else {}


def rounds_count(case):
    return case['attempts'][-1]['final']['rounds_recorded'] if case['attempts'] else 0


def link(label, path, root, base):
    """Markdown link to a repo-relative path, relative to the directory `base`."""
    return f'[{label}]({quote(Path(os.path.relpath(root / path, base)).as_posix(), safe="/")})' if path else '-'


def summary_row(agent, model, items):
    status = Counter(c['status'] for c in items)
    stops = Counter(last_round(c).get('stop_reason') for c in items if last_round(c))
    top = ', '.join(f'{k}: {v}' for k, v in stops.most_common(3)) or '-'
    passed = sum(1 for c in items if c['validation'].get('visual') == 'passed')
    other = len(items) - status['completed'] - status['failed']
    mean = f'{sum(rounds_count(c) for c in items) / len(items):.1f}'
    usd = f'{sum(c["usd"] for c in items):.2f}' if all(c['usd'] is not None for c in items) else 'unknown'
    return (f'| {agent} | {model} | {len(items)} | {status["completed"]} | {status["failed"]} | {other} '
            f'| {passed} | {mean} | {top} | {usd} |')


def case_row(case, root, base):
    last = last_round(case)
    attempt = case['attempts'][-1] if case['attempts'] else {'paths': {}, 'final': {}}
    final = attempt['final']
    links = ' '.join([link('comparison', case['paths']['comparison'], root, base),
                      link('builds', attempt['paths'].get('builds_table'), root, base),
                      link('rounds', attempt['paths'].get('rounds_table'), root, base),
                      link('sessions', attempt['paths'].get('session_index'), root, base)])
    return (f'| {case["stem"]} | {case["status"]} | {case["validation"].get("visual")} | {case["attempts_count"]} '
            f'| {rounds_count(case)} | {last.get("stop_reason")} | {final.get("last_round")} '
            f'| {final.get("delivered_round")} / {final.get("delivered_build")} | {links} |')


def render_markdown(version, cases, generated, root, base):
    groups = {}
    for case in cases:
        groups.setdefault((case['agent'], case['model']), []).append(case)
    simulated = sum(c['model_transport'] == 'fixture' for c in cases)
    lines = [f'# Material trajectories · {version}', '', f'Generated {generated}.', '']
    if simulated:
        lines += [f'{simulated} case(s) used simulated model responses with real PySBS builds and renders.', '']
    lines += ['[Round details and artifact paths](trajectories.json)', '',
             '## Summary', '',
             '| agent | model | cases | completed | failed | other | visual passed | mean rounds | stop reasons | USD |',
             '|---|---|---|---|---|---|---|---|---|---|']
    lines += [summary_row(agent, model, items) for (agent, model), items in groups.items()]
    for (agent, model), items in groups.items():
        lines += ['', f'## {agent} / {model}', '',
                  '| stem | status | visual | attempts | rounds | stop reason | last round | delivered round / build | links |',
                  '|---|---|---|---|---|---|---|---|---|']
        lines += [case_row(case, root, base) for case in items]
    return '\n'.join(lines) + '\n'


def write_version(root, version, out, stems):
    if not is_model_slug(version):
        raise ValueError('invalid version name')
    if not (root / 'output' / 'versions' / version).is_dir():
        raise ValueError(f'no runs for version {version}')
    cases = collect(root, version, stems)
    generated = datetime.now(timezone.utc).isoformat(timespec='seconds')
    target = out / version
    target.mkdir(parents=True, exist_ok=True)
    doc = {'schema_version': 2, 'version': version, 'generated_at': generated, 'case_count': len(cases), 'cases': cases}
    (target / 'trajectories.json').write_text(json.dumps(doc, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    (target / 'HANDOFF.md').write_text(render_markdown(version, cases, generated, root, target), encoding='utf-8')
    return target, len(cases)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Index material-run trajectories into handover docs (read-only).')
    parser.add_argument('--version', action='append', required=True, help='output version; repeatable')
    parser.add_argument('--out', default='output/reports', help='output directory (default: output/reports)')
    parser.add_argument('--stems', help='comma-separated stems to include (default: all)')
    parser.add_argument('--root', default=str(ROOT), help='repo root (default: project root)')
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    out = Path(args.out)
    out = out if out.is_absolute() else root / out
    stems = set(args.stems.split(',')) if args.stems else None
    for version in args.version:
        target, count = write_version(root, version, out, stems)
        print(f'{version}: {count} cases -> {rel(root, target)}')


if __name__ == '__main__':
    main()
