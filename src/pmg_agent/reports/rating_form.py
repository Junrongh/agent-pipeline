"""Bundle one output version into the designer rating form.

Every successful round build of every case becomes a blind entry (reference + SBS + render);
the case's delivered render marks its final entry. The bundle is a static site (`index.html`,
`entries.json`, `img/<id>.webp`, `sbs/<id>.sbs`, `graph/<id>.json` (the SBS structure for the in-page graph view), `ref/<stem>.<ext>`) that never names agents or
models: `<folder>-key.csv`, written next to it, maps each entry ID back to its case, attempt and
round. `merge` combines the JSON files raters export from the page into result CSVs joined with
that key.
"""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import shutil
import sys
import xml.etree.ElementTree as ET

from PIL import Image

from ..sbs import graph as sbs_graph
from ..paths import ROOT, output_version, versions_root

TILE = 512
FORM = Path(__file__).with_name('rating_form.html')
KEY_FIELDS = ('entry_id', 'stem', 'category', 'subtype', 'agent', 'model', 'attempt', 'round', 'build',
              'is_final', 'case_status', 'render', 'sbs')
JOINED = ('agent', 'model', 'attempt', 'round', 'build', 'is_final', 'case_status', 'category', 'subtype')
COMMON = ('startedAt', 'submittedAt', 'updatedAt', 'seconds')
ENTRY_COLUMNS = (['rater', 'docId', 'entryId', 'stem', 'final', 'repeatOf', 'skipped', 'skipReason', 'a1', 'a2', 'a3', 'a4',
                  'a5', 'tileNA', 't1', 't2', 'sbsOpens', 'b1', 'b2', 'b3', 'b4', 'b5', 'c1', 'c2', 'c3']
                 + [f'c4_{i}_{k}' for i in (1, 2, 3) for k in ('aspect', 'where', 'judgement', 'fix')]
                 + ['c5', *COMMON, 'inSampleAtRating', 'lang'])
REFERENCE_COLUMNS = ['rater', 'docId', 'stem', 'skipped', 'skipReason', 'r1', 'r2', 'r3', 'r3other', 'r4', *COMMON, 'lang']
RANKING_COLUMNS = ['rater', 'docId', 'stem', 'entryId', 'shownAs', 'rank', 'note', 'skipped', 'skipReason', *COMMON, 'lang']
RATER_COLUMNS = ['rater', 'years', 'domain', 'createdAt']


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def entry_id(*parts):
    return hashlib.sha1('/'.join(parts).encode('utf-8')).hexdigest()[:10]


def _categories(root):
    categories = {}
    for path in (root / 'data' / 'classification').glob('*.json'):
        items = json.loads(path.read_text(encoding='utf-8-sig'))
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict) and 'image_id' in item:
                    categories[item['image_id']] = (item.get('category') or '', item.get('subtype') or '')
    return categories


def _case_entries(root, version, case):
    """The round builds of one case in attempt and round order, with the delivered one marked final."""
    manifest = json.loads((case / 'manifest.json').read_text(encoding='utf-8-sig'))
    model, agent = case.parent.name, case.parent.parent.name
    stem = case.name
    entries = []
    for attempt in sorted((case / 'evidence').glob('attempt-*'), key=lambda p: int(p.name.split('-')[1])):
        rounds = attempt / 'rounds.json'
        if not rounds.is_file():
            continue
        for record in json.loads(rounds.read_text(encoding='utf-8-sig'))['rounds']:
            if not (record.get('render') and record.get('sbs')):
                continue
            render, sbs = attempt / record['render'], attempt / record['sbs']
            if render.is_file() and sbs.is_file():
                entries.append({'attempt': attempt.name, 'round': record['round'], 'build': record['build'],
                                'render': render, 'sbs': sbs, 'is_final': False})
    final_render = case / (manifest.get('images') or {}).get('render', 'render.png')
    final_sbs = case / ((manifest.get('pmg') or {}).get('path') or f'{stem}.sbs')
    if final_render.is_file() and final_sbs.is_file():
        digest = _sha(final_render)
        match = next((entry for entry in reversed(entries) if _sha(entry['render']) == digest), None)
        if match is None:
            entries.append({'attempt': '', 'round': '', 'build': 'final', 'render': final_render,
                            'sbs': final_sbs, 'is_final': True})
        else:
            match['is_final'] = True
    for entry in entries:
        entry.update(agent=agent, model=model, stem=stem, case_status=manifest.get('status', ''),
                     id=entry_id(version, agent, model, stem, entry['attempt'], entry['build']))
    return entries, root / manifest['input']['path']


def tile(path):
    with Image.open(path) as image:
        image = image.convert('RGB')
        return image if image.size == (TILE, TILE) else image.resize((TILE, TILE), Image.Resampling.LANCZOS)


def _fxmap_nodes(element):
    # Best effort and untested: no current build uses an FX-map. Counts the node-like elements of its embedded graph.
    return sum(1 for item in element.iter() if item.tag.lower().endswith('node') and item.tag not in ('paramNode', 'compNode'))


def graph_summary(path):
    """sbs_graph.extract plus `steps` per node: function-graph nodes of its dynamic params (and FX-map nodes)."""
    summary = sbs_graph.extract(path)
    summary.pop('source', None)
    root = ET.fromstring(path.read_bytes())
    for graph, element in zip(summary['graphs'], root.iterfind('content//graph')):
        elements = {sbs_graph.attr(item, 'uid'): item for item in element.iterfind('compNodes/compNode')}
        for node in graph['nodes']:
            node['steps'] = sum(len(param.get('functions') or []) for param in node['params'] if param.get('dynamic'))
            if node['kind'] == 'filter' and node['name'] == 'fxmaps' and node['uid'] in elements:
                node['steps'] += _fxmap_nodes(elements[node['uid']])
    return summary


def build(root, version=None, out=None, stems=None):
    version = version or output_version()
    cases = sorted(path.parent for path in (versions_root(root) / version).glob('*/*/*/manifest.json')
                   if not any(part.startswith('_') for part in path.relative_to(versions_root(root) / version).parts)
                   and (not stems or path.parent.name in stems))
    if not cases:
        raise SystemExit(f'no cases in output/versions/{version}' + (f' for stems {sorted(stems)}' if stems else ''))
    out = Path(out).resolve() if out else root / 'output' / 'visualization' / version / 'rating'
    if out.exists():
        if not (out / 'entries.json').is_file():
            raise SystemExit(f'{out} exists and is not a rating bundle; refusing to replace it')
        shutil.rmtree(out)
    for folder in ('img', 'sbs', 'ref', 'graph'):
        (out / folder).mkdir(parents=True)
    categories = _categories(root)
    by_stem, references = {}, {}
    for case in cases:
        rows, reference = _case_entries(root, version, case)
        if rows:
            by_stem.setdefault(case.name, []).extend(rows)
            references.setdefault(case.name, reference)
    stems, entries, key = {}, [], []
    for stem, rows in sorted(by_stem.items()):
        category, subtype = categories.get(stem, ('', ''))
        for entry in rows:
            tile(entry['render']).save(out / 'img' / f"{entry['id']}.webp", format='WEBP', quality=95, method=4)
            shutil.copyfile(entry['sbs'], out / 'sbs' / f"{entry['id']}.sbs")
            try:
                graph = graph_summary(entry['sbs'])
            except Exception as error:  # a broken SBS still gets an entry; the page shows the error
                graph = {'error': f'{type(error).__name__}: {error}'}
            (out / 'graph' / f"{entry['id']}.json").write_text(json.dumps(graph, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
            entries.append({'id': entry['id'], 'stem': stem, 'final': entry['is_final']})
            key.append({'entry_id': entry['id'], 'stem': stem, 'category': category, 'subtype': subtype,
                        'agent': entry['agent'], 'model': entry['model'], 'attempt': entry['attempt'],
                        'round': entry['round'], 'build': entry['build'], 'is_final': entry['is_final'],
                        'case_status': entry['case_status'],
                        'render': entry['render'].relative_to(root).as_posix(),
                        'sbs': entry['sbs'].relative_to(root).as_posix()})
        reference = references[stem]
        shutil.copyfile(reference, out / 'ref' / f'{stem}{reference.suffix.lower()}')
        stems[stem] = {'ref': f'ref/{stem}{reference.suffix.lower()}'}
    bundle = {'version': version, 'stems': stems, 'entries': entries}
    (out / 'entries.json').write_text(json.dumps(bundle, separators=(',', ':')), encoding='utf-8')
    shutil.copyfile(FORM, out / 'index.html')
    key_path = out.parent / f'{out.name}-key.csv'
    with key_path.open('w', encoding='utf-8', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=KEY_FIELDS)
        writer.writeheader()
        writer.writerows(key)
    files = [path for path in out.rglob('*') if path.is_file()]
    return {'version': version, 'stems': len(stems), 'entries': len(entries),
            'finals': sum(entry['final'] for entry in entries), 'files': len(files),
            'megabytes': round(sum(path.stat().st_size for path in files) / 2**20, 1),
            'bundle': str(out), 'key': str(key_path)}


def _cell(value):
    if value is None:
        return ''
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, list):
        return ';'.join(str(item) for item in value)
    return value


def _write(path, columns, rows):
    with path.open('w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.writer(handle)
        writer.writerow(columns)
        writer.writerows([_cell(row.get(column)) for column in columns] for row in rows)


def merge(bundle, files, out=None):
    """Combine rater export files into result CSVs; the newer `updatedAt` wins per rater and document."""
    bundle = Path(bundle).resolve()
    version = json.loads((bundle / 'entries.json').read_text(encoding='utf-8'))['version']
    out = Path(out) if out else bundle.parent / f'{bundle.name}-results'
    key_path = bundle.parent / f'{bundle.name}-key.csv'
    key = {}
    if key_path.is_file():
        with key_path.open(encoding='utf-8', newline='') as handle:
            key = {row['entry_id']: row for row in csv.DictReader(handle)}
    docs, raters = {}, {}
    for file in files:
        data = json.loads(Path(file).read_text(encoding='utf-8-sig'))
        if data.get('version') != version:
            raise SystemExit(f'{file}: version {data.get("version")!r} is not {version!r}')
        rater = data['rater']
        raters.setdefault(rater, {'rater': rater, **(data.get('profile') or {})})
        for doc in data['ratings']:
            slot = (doc.get('rater', rater), doc['docId'])
            if slot not in docs or (doc.get('updatedAt') or '') > (docs[slot].get('updatedAt') or ''):
                docs[slot] = {**doc, 'rater': slot[0]}

    def joined(row, entry_id):
        return {**row, **{name: key.get(entry_id, {}).get(name, '') for name in JOINED}}

    entries, references, rankings = [], [], []
    for _, doc in sorted(docs.items()):
        if doc.get('kind') == 'entry':
            row = dict(doc)
            for index, diff in enumerate((doc.get('c4') or [])[:3], 1):
                for name in ('aspect', 'where', 'judgement', 'fix'):
                    row[f'c4_{index}_{name}'] = diff.get(name)
            entries.append(joined(row, doc.get('entryId')))
        elif doc.get('kind') == 'reference':
            references.append({**doc, 'r2': ' | '.join(doc.get('r2') or [])})
        elif doc.get('kind') == 'ranking':
            if not doc.get('order'):
                rankings.append(joined(doc, None))
            for position, entry_id in enumerate(doc.get('order') or []):
                rankings.append(joined({**doc, 'entryId': entry_id, 'shownAs': chr(65 + position),
                                        'rank': (doc.get('ranks') or {}).get(entry_id)}, entry_id))
    out.mkdir(parents=True, exist_ok=True)
    _write(out / 'entries.csv', [*ENTRY_COLUMNS, *JOINED], entries)
    _write(out / 'references.csv', REFERENCE_COLUMNS, references)
    _write(out / 'rankings.csv', [*RANKING_COLUMNS, *JOINED], rankings)
    _write(out / 'raters.csv', RATER_COLUMNS, [raters[name] for name in sorted(raters)])
    return {'version': version, 'raters': len(raters), 'entries': len(entries), 'references': len(references),
            'rankings': len(rankings), 'out': str(out)}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] not in {'build', 'merge', '-h', '--help'}:
        argv.insert(0, 'build')
    parser = argparse.ArgumentParser(description='Bundle an output version into the designer rating form')
    commands = parser.add_subparsers(dest='command', required=True)
    build_parser = commands.add_parser('build', help='bundle an output version (default command)')
    build_parser.add_argument('--root', type=Path, default=ROOT)
    build_parser.add_argument('--version', help='output version to bundle (default: config/output.yaml)')
    build_parser.add_argument('--out', type=Path, help='bundle folder (default: output/visualization/<version>/rating)')
    build_parser.add_argument('--stems', help='comma-separated stems to include (default: all)')
    merge_parser = commands.add_parser('merge', help='combine rater export files into result CSVs')
    merge_parser.add_argument('--bundle', type=Path, required=True)
    merge_parser.add_argument('--out', type=Path, help='default: <bundle parent>/<bundle name>-results')
    merge_parser.add_argument('files', nargs='+', type=Path)
    args = parser.parse_args(argv)
    if args.command == 'merge':
        result = merge(args.bundle, args.files, args.out)
    else:
        stems = {stem.strip() for stem in args.stems.split(',') if stem.strip()} if args.stems else None
        result = build(args.root.resolve(), args.version, args.out, stems)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
