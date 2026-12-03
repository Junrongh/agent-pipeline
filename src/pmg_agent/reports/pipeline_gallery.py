"""Build a standalone local gallery from published pipeline archives."""
import argparse
import html
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote

from ..paths import ROOT, is_model_slug, output_version, versions_root


STYLE = """
:root{font-family:Inter,"Segoe UI",sans-serif;color:#23251e;background:#f5f4ee;font-size:16px}
*{box-sizing:border-box}body{max-width:85rem;margin:auto;padding:2rem clamp(1rem,4vw,4rem) 5rem}
h1{font-size:clamp(2rem,5vw,3.8rem);letter-spacing:-.045em;margin:.4em 0}h2{margin:1.5rem 0 .6rem}
p,li{line-height:1.55}a{color:#205441;text-underline-offset:.18em;overflow-wrap:anywhere}
header,section{border-bottom:1px solid #b9bcae;padding-bottom:1rem}figure{margin:0;min-width:0}
figcaption,dt,.meta{font-size:.85rem;color:#52574a}
.grid,.pair{display:grid;gap:1rem}.grid{grid-template-columns:repeat(auto-fit,minmax(min(100%,22rem),1fr))}
.pair{grid-template-columns:repeat(2,minmax(0,1fr))}img{width:100%;max-width:32rem;aspect-ratio:1;object-fit:contain;
background:#e6e7dc;display:block}.candidate{max-width:17rem}article{padding:1rem;border:1px solid #c4c8ba;
background:#fffef8;border-radius:.4rem}article h2{margin-top:0;font-size:1.2rem}.placeholder{padding:1rem}
dl{display:flex;flex-wrap:wrap;gap:.6rem 1.3rem}dd{margin:0;font-variant-numeric:tabular-nums}
.scroll{overflow:auto}table{width:100%;border-collapse:collapse}th,td{padding:.5rem;text-align:left;
border-bottom:1px solid #d6d8cb;font-variant-numeric:tabular-nums}summary{cursor:pointer}
pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:.86rem}h3{margin-bottom:.5rem}
"""


def read(path):
    try:
        obj = json.loads(path.read_text(encoding='utf-8-sig'))
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError):
        return {}


def escaped(value):
    return html.escape(str(value) if value is not None else '—')


def url(page, target):
    return quote(Path(os.path.relpath(target, page.parent)).as_posix(), safe='/')


def link(page, target, label):
    return f'<a href="{url(page, target)}">{escaped(label)}</a>'


def asset(directory, name):
    if not isinstance(name, str) or not name:
        return None
    file = (directory / name).resolve()
    if file.is_relative_to(directory.resolve()) and file.is_file():
        return file
    return None


def picture(page, path, caption):
    content = (f'<a href="{url(page, path)}"><img loading="lazy" src="{url(page, path)}" alt="{escaped(caption)}"></a>'
               if path else '<p class="placeholder">Unavailable</p>')
    return f'<figure>{content}<figcaption>{escaped(caption)}</figcaption></figure>'


def facts(pairs):
    return '<dl>' + ''.join(f'<div><dt>{escaped(k)}</dt><dd>{escaped(v)}</dd></div>' for k, v in pairs) + '</dl>'


def page_write(path, title, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile('w', dir=path.parent, encoding='utf-8', delete=False) as stream:
        pending = Path(stream.name)
        stream.write('<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" '
                     f'content="width=device-width,initial-scale=1"><title>{escaped(title)}</title><style>{STYLE}'
                     f'</style><body>{body}</body></html>')
    try:
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


def info_table(page, case, manifest, rounds):
    images = manifest.get('images') or {}
    reference = asset(case, images.get('reference')) or next((p for p in sorted(case.glob('reference.*'))
                                                              if asset(case, p.name)), None)
    render = asset(case, images.get('render') or 'render.png')
    pictures = '<div class="pair">' + picture(page, reference, 'Reference') + picture(page, render, 'Delivery') + '</div>'
    checks = manifest.get('validation') or {}
    details = [('Status', manifest.get('status'))]
    details += [(label, (checks.get(key) or {}).get('status')) for key, label in
                [('compile', 'Compile'), ('render', 'Render'), ('visual', 'Visual acceptance')]]
    details += [('Last round', rounds.get('final_round')), ('Delivered round', rounds.get('delivered_round')),
                ('Delivered build', rounds.get('delivered_build'))]
    return pictures + facts(details)


def json_details(title, value):
    if not value:
        return ''
    return f'<details><summary>{escaped(title)}</summary><pre>{escaped(json.dumps(value, ensure_ascii=False, indent=2))}</pre></details>'


def build_detail(page, build_dir, attempt, row):
    doc = read(build_dir / 'build.json')
    review = read(build_dir / 'evaluation' / 'review.json') or row.get('review') or {}
    if not isinstance(review, dict):
        review = {}
    feedback = read(build_dir / 'evaluation' / 'feedback.json')
    n = row.get('round', doc.get('round'))
    title = 'Build ' + escaped(build_dir.name) + (f' · Round {escaped(n)}' if n is not None else '')
    body = '<section><h3>' + title + '</h3>' + facts([
        ('Build status', doc.get('status')), ('Based on round', row.get('based_on_round')),
        ('Decision', row.get('decision') or review.get('decision')),
        ('Stop reason', row.get('stop_reason') or review.get('stop_reason'))])
    image = asset(build_dir, 'render-rgb.png')
    if image:
        body += '<div class="candidate">' + picture(page, image, 'Candidate render') + '</div>'
    if doc.get('failed_step') or doc.get('error'):
        body += f'<p>{escaped(doc.get("failed_step"))}</p><pre>{escaped(doc.get("error"))}</pre>'
    files = [('Script', asset(build_dir, 'build.py')), ('Diff', asset(attempt, row.get('script_diff'))),
             ('Build record', asset(build_dir, 'build.json')),
             ('Round card', asset(build_dir, 'evaluation/card.json')),
             ('Feedback', asset(build_dir, 'evaluation/feedback.json')),
             ('Review', asset(build_dir, 'evaluation/review.json'))]
    graph = next(iter(sorted(build_dir.glob('*.sbs'))), None)
    if graph:
        files.append(('SBS', asset(build_dir, graph.name)))
    body += '<p>' + ' · '.join(link(page, path, label) for label, path in files if path) + '</p>'
    body += json_details('Observations', review.get('observations') or feedback.get('criteria'))
    body += json_details('Suggested changes', review.get('next') or feedback.get('improvements'))
    body += json_details('Changes made', row.get('changes'))
    body += json_details('Response to feedback', row.get('addressed'))
    return body + '</section>'


def attempt_detail(page, attempt):
    state = read(attempt / 'state.json')
    rounds = read(attempt / 'rounds.json')
    snapshot = read(attempt / 'config.snapshot.json')
    rows = {str(r['build']): r for r in rounds.get('rounds', []) if isinstance(r, dict) and 'build' in r}
    body = f'<section><h2>{escaped(attempt.name)}</h2>' + facts([
        ('Phase', state.get('phase')), ('Final round', rounds.get('final_round')),
        ('Delivered round', rounds.get('delivered_round')), ('Delivered build', rounds.get('delivered_build'))])
    if snapshot.get('judged'):
        body += facts([('Card selection', snapshot.get('card_selection') or 'frozen')])
    card = asset(attempt, 'card.json')
    if card:
        body += '<p>' + link(page, card, 'Frozen reference card') + '</p>'
    for build_dir in sorted((attempt / 'builds').glob('*')):
        if build_dir.is_dir() and build_dir.name.isdigit():
            body += build_detail(page, build_dir, attempt, rows.get(build_dir.name, {}))
    records = [(path.parent.name, read(path)) for path in sorted((attempt / 'calls').glob('*/call.json'))]
    if records:
        usage = read(attempt / 'usage.json')
        roles = usage.get('roles') or {}
        if roles:
            body += '<h3>Usage</h3>'
        for role, group in sorted(roles.items()):
            durations = [c['duration_seconds'] for c in group.get('calls', []) if c.get('duration_seconds') is not None]
            money = group.get('money') or {}
            body += facts([('Role', role), ('Tokens', (group.get('tokens') or {}).get('total')),
                           ('USD', money.get('usd')), ('Known USD', money.get('known_usd')),
                           ('Recorded seconds', round(sum(durations), 2) if durations else None)])
        body += ('<h3>Model calls</h3><div class="scroll"><table><thead><tr>' +
                 ''.join('<th>' + h + '</th>' for h in ['Call', 'Role', 'Action', 'Status', 'Seconds', 'Tokens', 'USD']) +
                 '</tr></thead><tbody>')
        for call_id, rec in records:
            tokens = rec.get('tokens')
            if isinstance(tokens, dict):
                tokens = tokens.get('total')
            values = [call_id] + [rec.get(k) for k in ('role', 'action', 'status', 'duration_seconds')] + [tokens, rec.get('cost')]
            body += '<tr>' + ''.join(f'<td>{escaped(v)}</td>' for v in values) + '</tr>'
        body += '</tbody></table></div>'
    return body + '</section>'


def build(root, version):
    if not is_model_slug(version):
        raise ValueError('invalid version name')
    source = versions_root(root) / version
    if not source.is_dir():
        raise ValueError(f'no runs for version {version}')
    destination = root / 'output' / 'visualization' / version
    index = destination / 'index.html'
    cards = []
    for manifest_path in sorted(source.glob('*/*/*/manifest.json')):
        case = manifest_path.parent
        agent, model, stem = case.relative_to(source).parts
        manifest = read(manifest_path)
        page = destination / 'cases' / agent / model / f'{stem}.html'
        attempts = sorted((p for p in (case / 'evidence').glob('attempt-*') if p.name[8:].isdigit() and p.is_dir()),
                          key=lambda p: int(p.name[8:]))
        current = (manifest.get('run') or {}).get('attempts')
        summary_attempt = next((p for p in attempts if p.name == f'attempt-{current}'), attempts[-1] if attempts else None)
        rounds = read(summary_attempt / 'rounds.json') if summary_attempt else {}
        meta = f'<p class="meta">{escaped(agent)} · {escaped(model)}</p>'
        if manifest.get('model_transport') == 'fixture':
            meta += '<p><strong>Simulated model responses · Real PySBS builds and renders</strong></p>'
        cards.append('<article>' + meta + f'<h2>{link(index, page, stem)}</h2>' + info_table(index, case, manifest, rounds) + '</article>')
        body = f'<header>{link(page, index, version)}{meta}<h1>{escaped(stem)}</h1></header>'
        body += info_table(page, case, manifest, rounds)
        downloads = [('Manifest', manifest_path), ('Usage', asset(case, 'usage.json')),
                     ('SBS', asset(case, (manifest.get('pmg') or {}).get('path') or f'{stem}.sbs'))]
        body += '<p>' + ' · '.join(link(page, path, label) for label, path in downloads if path) + '</p>'
        body += ''.join(attempt_detail(page, attempt) for attempt in reversed(attempts))
        page_write(page, stem, body)
    body = '<header><h1>' + escaped(version) + '</h1><p>' + str(len(cards)) + ' cases</p></header>'
    page_write(index, version, body + '<main class="grid">' + ''.join(cards) + '</main>')
    return index


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', help='output version (defaults to config/output.yaml)')
    args = parser.parse_args(argv)
    try:
        print(build(ROOT, args.version or output_version()))
    except (OSError, ValueError) as error:
        parser.exit(1, f'{error}\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
