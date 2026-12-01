"""Static viewer for delivered `.sbs` graphs, built from the `<name>.sbs.json` sidecars.

Each delivered case `output/versions/<version>/<agent>/<model>/<stem>/<stem>.sbs` is (re)extracted
when its sidecar is missing or stale, then all graphs are embedded in one HTML page under
output/visualization/<version>/.
"""
import argparse
import json
from pathlib import Path
from urllib.parse import quote

from ..sbs import graph as sbs_graph
from ..paths import ROOT, output_version, versions_root


DESTINATION = 'sbs-visualization'
PAGE = Path(__file__).with_name('graph_viewer.html')
COMPARE = Path(__file__).with_name('graph_viewer_compare.html')
# Pages sit in output/visualization/<version>/<name>/, three levels below output/.
CASES = '../../../versions/{version}/{agent}/{model}/{stem}'


def cases(root, version):
    # Delivered cases only; evidence/ build history and `_batch`-style folders are skipped.
    for path in sorted((versions_root(root) / version).glob('*/*/*/*.sbs')):
        if path.stem == path.parent.name and not any(part.startswith('_') for part in path.parts[-4:-1]):
            yield path


def image(case, manifest, key, fallback):
    relative = (manifest.get('images') or {}).get(key) if manifest else None
    relative = relative or (fallback if (case / fallback).is_file() else None)
    if not relative:
        return None
    version, agent, model, stem = case.parts[-4:]
    return quote(f'{CASES.format(version=version, agent=agent, model=model, stem=stem)}/{relative}', safe='/')


def usage(case):
    """Totals and per-model rows from the case's usage.json; None when the case has none.

    Token semantics follow usage.json: input includes cache read/write, null means unavailable.
    """
    path = case / 'usage.json'
    if not path.is_file():
        return None
    report = json.loads(path.read_text(encoding='utf-8-sig'))
    return {
        'tokens': report.get('tokens') or {},
        'money': report.get('money') or {},
        'completeness': report.get('completeness'),
        'attempts': len(report.get('attempts') or []),
        'models': [{'model': row.get('model'), 'tokens': row.get('tokens') or {}, 'money': row.get('money') or {}}
                   for row in report.get('models') or []],
        'generated_at': report.get('generated_at'),
    }


def collect(root, version, extract=True, models=None):
    entries, skipped = [], []
    for path in cases(root, version):
        if models and '/'.join(path.parts[-4:-2]) not in models:
            continue
        if not sbs_graph.is_current(path):
            if not extract:
                skipped.append(str(path.relative_to(root)))
                continue
            sbs_graph.write(path)
        summary = json.loads(sbs_graph.sidecar(path).read_text(encoding='utf-8'))
        case = path.parent
        manifest_path = case / 'manifest.json'
        manifest = json.loads(manifest_path.read_text(encoding='utf-8-sig')) if manifest_path.is_file() else None
        agent, model, stem = case.parts[-3:]
        entries.append({
            'id': f'{agent}/{model}/{stem}',
            'agent': agent,
            'model': model,
            'stem': stem,
            'status': manifest.get('status') if manifest else None,
            'reference': image(case, manifest, 'reference', 'reference.jpg'),
            'render': image(case, manifest, 'render', 'render.png'),
            'sbs': quote(f'{CASES.format(version=version, agent=agent, model=model, stem=stem)}/{path.name}', safe='/'),
            'summary': summary,
            'usage': usage(case),
        })
    return entries, skipped


def build(root, extract=True, models=None, name=None, version=None):
    version = version if version is not None else output_version()
    entries, skipped = collect(root, version, extract, models)
    # Pages stay three levels below output/ so the relative image/.sbs links resolve.
    destination = root / 'output' / 'visualization' / version / (name or DESTINATION)
    destination.mkdir(parents=True, exist_ok=True)
    data = json.dumps(entries, ensure_ascii=False, separators=(',', ':')).replace('</', '<\\/')
    (destination / 'index.html').write_text(PAGE.read_text(encoding='utf-8').replace('__DATA__', data), encoding='utf-8', newline='\n')
    result = {'version': version, 'cases': len(entries), 'skipped_stale': skipped, 'path': str(destination / 'index.html')}
    if models:
        # Stem-by-model grid; columns follow the --model order, cells link into index.html.
        grid = json.dumps({'models': list(models), 'cases': [
            {key: entry[key] for key in ('id', 'agent', 'model', 'stem', 'reference', 'render', 'usage')} for entry in entries
        ]}, ensure_ascii=False, separators=(',', ':')).replace('</', '<\\/')
        (destination / 'compare.html').write_text(COMPARE.read_text(encoding='utf-8').replace('__DATA__', grid), encoding='utf-8', newline='\n')
        result['compare'] = str(destination / 'compare.html')
    return result


def main():
    parser = argparse.ArgumentParser(description='Build a static viewer for the .sbs graphs of all delivered cases')
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--no-extract', action='store_true', help='Only read existing .sbs.json files; skip cases whose sidecar is missing or stale')
    parser.add_argument('--model', action='append', metavar='AGENT/MODEL', help='Only include these model folders (repeatable), e.g. codex/gpt-6-astra')
    parser.add_argument('--name', help='Write to output/visualization/<version>/<name>/ instead of sbs-visualization/')
    parser.add_argument('--version', help='output version to show (default: config/output.yaml)')
    args = parser.parse_args()
    print(json.dumps(build(args.root.resolve(), not args.no_extract, list(dict.fromkeys(args.model or ())), args.name,
                           args.version), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
