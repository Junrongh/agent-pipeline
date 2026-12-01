import argparse
import html
import json
from pathlib import Path
from urllib.parse import quote

from jsonschema import Draft202012Validator, FormatChecker

from ..task.delivery import CHECKS, SCHEMA_PATH, delivery_diagnostics, local_file, validate_manifest
from ..paths import ROOT, output_version, versions_root


AGENTS = ('codex', 'dsh', 'claude', 'gemini')
STEMS = ('0011', '0789', '3058', '3393')
LABELS = {'pending': 'Pending', 'running': 'In progress / awaiting review', 'failed': 'Failed', 'completed': 'Completed', 'not_checked': 'Not checked', 'passed': 'Passed'}


def escaped(value):
    return html.escape(str(value), quote=True)


# Pages sit in output/visualization/<version>/, two levels below output/.
CASES = '../../versions/{version}/{agent}/{model}/{stem}'


def case_url(version, agent, model, stem, path):
    return quote(f'{CASES.format(version=version, agent=agent, model=model, stem=stem)}/{path}', safe='/')


def artifact_link(version, agent, model, stem, path, label):
    url = case_url(version, agent, model, stem, path)
    return f'<a href="{url}">{escaped(label)}</a>'


def card(version, agent, model, stem, manifest):
    state = manifest['status'] if manifest else 'pending'
    title = escaped(agent.upper() + (f' · {model}' if model else ''))
    body = [f'<article data-agent="{agent}" data-model="{escaped(model or "")}" data-stem="{stem}" data-status="{state}">',
            f'<header><h3>{title}</h3><span class="badge {state}">{LABELS[state]}</span></header>']
    if not manifest:
        body.append('<div class="empty">Not yet created</div><p>Waiting for real artifacts and a case manifest.</p>')
    else:
        pictures = []
        for key, label in [('reference', 'Reference image'), ('render', 'Actual render')]:
            path = manifest['images'][key]
            if path:
                url = case_url(version, agent, model, stem, path)
                pictures.append(f'<figure><img loading="lazy" src="{url}" alt="{agent} {stem} {label}"><figcaption>{label}</figcaption></figure>')
            else:
                pictures.append(f'<figure><div class="empty">No {label.lower()} yet</div><figcaption>{label}</figcaption></figure>')
        body.append('<div class="pictures">' + ''.join(pictures) + '</div>')
        body.append('<dl>' + ''.join(f'<div><dt>{label}</dt><dd class="{manifest["validation"][key]["status"]}">{LABELS[manifest["validation"][key]["status"]]}</dd></div>' for key, label in CHECKS.items()) + '</dl>')
        run = manifest['run']
        body.append(f'<p class="meta">Model: {escaped(run["model"] or "Not recorded")}<br>CLI: {escaped(run["cli_version"] or "Not recorded")} · Mode: {escaped(run["mode"] or "Not recorded")}</p>')
        links = [artifact_link(version, agent, model, stem, 'manifest.json', 'Case manifest')]
        for path, label in [(manifest['pmg']['path'], 'Editable SBS'), (manifest['images']['comparison'], 'Comparison')]:
            if path:
                links.append(artifact_link(version, agent, model, stem, path, label))
        for index, session in enumerate(manifest['sessions'], 1):
            links.append(artifact_link(version, agent, model, stem, session['path'], f'Native session {index}'))
        body.append('<nav class="links">' + ''.join(links) + '</nav>')
        if manifest['errors']:
            body.append('<ul class="errors">' + ''.join(f'<li>{escaped(error)}</li>' for error in manifest['errors']) + '</ul>')
    return ''.join(body) + '</article>'


def build(root, version=None):
    version = version if version is not None else output_version()
    schema = json.loads(SCHEMA_PATH.read_text(encoding='utf-8'))
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    manifests = {}
    # output/versions/<version>/<agent>/<model>/<stem>/manifest.json; `_batch` is not a case.
    for path in sorted((versions_root(root) / version).glob('*/*/*/manifest.json')):
        if path.parent.parent.name.startswith('_'):
            continue
        manifest = json.loads(path.read_text(encoding='utf-8-sig'))
        try:
            validate_manifest(root, path.parent, manifest, validator)
        except Exception as error:
            raise ValueError(f'{path}: {error}') from error
        manifests[(manifest['agent'], path.parent.parent.name, manifest['stem'])] = manifest
    stems = sorted(set(STEMS) | {stem for _, _, stem in manifests})
    counts = {status: 0 for status in ('pending', 'running', 'failed', 'completed')}
    sections = []
    for stem in stems:
        cards = []
        for agent in AGENTS:
            # One card per model that has a case; a pending card when the agent has none.
            models = sorted(model for owner, model, case in manifests if owner == agent and case == stem) or [None]
            for model in models:
                manifest = manifests.get((agent, model, stem))
                counts[manifest['status'] if manifest else 'pending'] += 1
                cards.append(card(version, agent, model, stem, manifest))
        sections.append(f'<section data-stem="{stem}"><h2>Reference texture {stem}</h2><div class="grid">' + ''.join(cards) + '</div></section>')
    summary = ''.join(f'<div><strong>{count}</strong><span>{LABELS[status]}</span></div>' for status, count in counts.items())
    page = '''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>PMG · Material creation log</title><style>
:root{color-scheme:dark;--bg:#10151d;--panel:#19222e;--muted:#a7b5c7;--line:#344254;--accent:#9adbcf}*{box-sizing:border-box}body{margin:0;background:var(--bg);color:#eaf0f7;font:15px/1.6 system-ui,"Microsoft YaHei",sans-serif}main{max-width:1720px;margin:auto;padding:42px 28px}h1{font-size:clamp(28px,4vw,44px);line-height:1.2;margin:8px 0 16px}h2{font-size:22px;margin:32px 0 14px}h3{margin:0;font-size:17px;letter-spacing:.08em}p{color:var(--muted)}.eyebrow{color:var(--accent);letter-spacing:.14em}.intro{max-width:860px}.summary{display:flex;gap:16px;flex-wrap:wrap;margin:24px 0}.summary>div{padding:12px 20px;border:1px solid var(--line);border-radius:10px;min-width:140px}.summary strong{font-size:26px;display:block}.summary span{color:var(--muted)}.filters{display:flex;gap:10px;align-items:center;flex-wrap:wrap}button{font:inherit;color:inherit;border:1px solid var(--line);background:var(--panel);border-radius:7px;padding:7px 13px;cursor:pointer}button[aria-pressed=true]{border-color:var(--accent);color:var(--accent)}.grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:16px}article{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:16px;min-width:0}article header{display:flex;justify-content:space-between;gap:8px;align-items:center;margin-bottom:16px}.badge{font-size:12px;padding:3px 8px;border-radius:99px;background:#2b3747}.completed,.passed{color:#9adbcf}.failed,.errors{color:#ffb7ab}.running{color:#ffe1a1}.pictures{display:grid;grid-template-columns:1fr 1fr;gap:8px}figure{margin:0;min-width:0}img{width:100%;aspect-ratio:1;object-fit:contain;display:block;background:#0b1017;border-radius:6px}figcaption{font-size:12px;color:var(--muted);margin-top:5px}.empty{min-height:130px;display:grid;place-items:center;background:#111923;border:1px dashed var(--line);border-radius:6px;color:var(--muted);text-align:center;padding:12px}dl{font-size:13px;margin:18px 0}dl>div{display:flex;justify-content:space-between;gap:8px;border-bottom:1px solid var(--line);padding:4px 0}dd{margin:0}.meta{font-size:12px;overflow-wrap:anywhere}.links{display:flex;gap:8px;flex-wrap:wrap}a{color:var(--accent);text-underline-offset:3px}.links a{font-size:12px}.errors{font-size:12px;padding-left:18px;overflow-wrap:anywhere}footer{margin-top:32px;color:var(--muted);font-size:13px}[hidden]{display:none!important}@media(max-width:1200px){.grid{grid-template-columns:repeat(2,minmax(0,1fr))}}@media(max-width:640px){main{padding:24px 14px}.grid{grid-template-columns:1fr}.summary{gap:8px}.summary>div{min-width:calc(50% - 4px)}}
</style></head><body><main><div class="eyebrow">PROCEDURAL MATERIAL GRAPH</div><h1>Material creation log</h1><p class="intro">Material tasks by Codex, DSH, Claude and Gemini. Each result links the editable material, the actual render and the native sessions; each validation is shown separately.</p><div class="summary">SUMMARY</div><nav class="filters" aria-label="Filter by reference texture"><span>Reference texture</span><button aria-pressed="true" data-filter="all">All</button>FILTERS</nav>SECTIONS<footer>Generated from case manifest.json files. In progress / awaiting review includes cases whose technical artifacts exist but whose visual review has not run. Missing data never produces fabricated results.</footer></main><script>
for(const button of document.querySelectorAll('[data-filter]'))button.addEventListener('click',()=>{for(const other of document.querySelectorAll('[data-filter]'))other.setAttribute('aria-pressed',String(other===button));for(const section of document.querySelectorAll('section[data-stem]'))section.hidden=button.dataset.filter!=='all'&&section.dataset.stem!==button.dataset.filter;});
</script></body></html>
'''
    page = page.replace('SUMMARY', summary).replace('FILTERS', ''.join(f'<button aria-pressed="false" data-filter="{stem}">{stem}</button>' for stem in stems)).replace('SECTIONS', ''.join(sections))
    destination = root / 'output' / 'visualization' / version / 'index.html'
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(page, encoding='utf-8', newline='\n')
    return {'version': version, 'cases': len(manifests), 'counts': counts, 'path': str(destination)}


def main():
    parser = argparse.ArgumentParser(description='Validate PMG cases and build the static gallery page')
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--version', help='output version to show (default: config/output.yaml)')
    parser.add_argument('--check-delivery', type=Path, help='read-only check of a case or staging manifest; builds no gallery and calls no services')
    args = parser.parse_args()
    if args.check_delivery is not None:
        case = args.check_delivery.absolute()
        manifest = json.loads(local_file(case, 'manifest.json').read_text(encoding='utf-8-sig'))
        report = delivery_diagnostics(case, manifest)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        raise SystemExit(1 if report['errors'] else 0)
    print(json.dumps(build(args.root.resolve(), args.version), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
