"""Bundle one output version into a plain static page for a designer to review by image index.

Per reference image (stem) the page shows the reference, the delivered render of every agent/model
case in blind slots A, B, C..., a graph viewer and SBS download per case, and a text box for the
designer's answer. The bundle opens straight from disk (`index.html`, `data.js`, `graph/<id>.js`,
`sbsdata/<id>.js`, `img/`, `ref/`, `sbs/`) and is zipped next to its folder. `<folder>-key.csv` maps slots back to agents.
"""
import argparse
import base64
import csv
import hashlib
import json
from pathlib import Path
import shutil

from PIL import Image

from ..paths import ROOT, output_version, versions_root
from .rating_form import FORM, entry_id, graph_summary, tile

PAGE = Path(__file__).with_name('designer_pack.html')
REF_SIDE = 768


def _between(text, start, end):
    first = text.find(start)
    last = text.find(end, first)
    if first < 0 or last < 0:
        raise SystemExit(f'rating_form.html no longer has the {start!r} .. {end!r} block that designer_pack reuses')
    return text[first + len(start):last]


def _page():
    """designer_pack.html with the SBS graph viewer (CSS, strings, script) taken from the rating form."""
    form = FORM.read_text(encoding='utf-8')
    css = _between(form, '/* graph-css:start', '/* graph-css:end */').split('\n', 1)[1]
    english = _between(form, "en: {", "\nzh: {")
    strings = ''.join(line + '\n' for line in english.split('\n') if line.startswith("  'g."))
    script = _between(form, '/* ---------- SBS graph view ---------- */', '/* ---------- entry sheet ---------- */')
    # The reused loadGraph (fetch) goes unused: file:// pages cannot fetch, so the page loads graph/<id>.js scripts.
    return (PAGE.read_text(encoding='utf-8').replace('/*GRAPH_CSS*/', css).replace('/*GRAPH_STRINGS*/', strings)
            .replace('/*GRAPH_JS*/', script))


def _case(case, root):
    manifest = json.loads((case / 'manifest.json').read_text(encoding='utf-8-sig'))
    images = manifest.get('images') or {}
    render = case / images.get('render', 'render.png')
    sbs = case / ((manifest.get('pmg') or {}).get('path') or f'{case.name}.sbs')
    reference = case / images.get('reference', 'reference.jpg')
    if not reference.is_file():
        reference = root / manifest['input']['path']
    if not (render.is_file() and sbs.is_file()):
        return None
    return {'agent': case.parent.parent.name, 'model': case.parent.name, 'stem': case.name,
            'status': manifest.get('status', ''), 'render': render, 'sbs': sbs, 'reference': reference}


def _reference(path, target):
    with Image.open(path) as image:
        image = image.convert('RGB')
        scale = REF_SIDE / max(image.size)
        if scale < 1:
            image = image.resize((round(image.width * scale), round(image.height * scale)), Image.Resampling.LANCZOS)
        image.save(target, format='WEBP', quality=92, method=4)


def build(root, version=None, out=None, stems=None):
    version = version or output_version()
    base = versions_root(root) / version
    by_stem = {}
    for manifest in sorted(base.glob('*/*/*/manifest.json')):
        if any(part.startswith('_') for part in manifest.relative_to(base).parts):
            continue
        if stems and manifest.parent.name not in stems:
            continue
        case = _case(manifest.parent, root)
        if case:
            by_stem.setdefault(case['stem'], []).append(case)
    if not by_stem:
        raise SystemExit(f'no cases in output/versions/{version}' + (f' for stems {sorted(stems)}' if stems else ''))
    out = Path(out).resolve() if out else root / 'output' / 'visualization' / version / 'designer-pack'
    if out.exists():
        if not (out / 'data.js').is_file():
            raise SystemExit(f'{out} exists and is not a designer pack; refusing to replace it')
        shutil.rmtree(out)
    for folder in ('img', 'sbs', 'sbsdata', 'ref', 'graph'):
        (out / folder).mkdir(parents=True)
    entries, key = [], []
    for stem, cases in sorted(by_stem.items()):
        # Blind, stable slot order: no agent is always first.
        cases.sort(key=lambda c: hashlib.sha1(f"{version}/{stem}/{c['agent']}/{c['model']}".encode()).hexdigest())
        _reference(cases[0]['reference'], out / 'ref' / f'{stem}.webp')
        cands = []
        for index, case in enumerate(cases):
            label = chr(65 + index)
            cid = entry_id(version, case['agent'], case['model'], stem)
            (out / 'img' / stem).mkdir(exist_ok=True)
            tile(case['render']).save(out / 'img' / stem / f'{label}.webp', format='WEBP', quality=95, method=4)
            name = f'{stem}-{label}.sbs'
            shutil.copyfile(case['sbs'], out / 'sbs' / name)
            # file:// pages cannot fetch the .sbs and a plain link would show it as text, so the page rebuilds the download from this.
            encoded = base64.b64encode(case['sbs'].read_bytes()).decode()
            (out / 'sbsdata' / f'{cid}.js').write_text(f'(window.SBS ||= {{}})[{json.dumps(cid)}] = "{encoded}";\n', encoding='utf-8')
            try:
                graph = graph_summary(case['sbs'])
            except Exception as error:  # a broken SBS still gets a row; the viewer shows the error
                graph = {'error': f'{type(error).__name__}: {error}'}
            (out / 'graph' / f'{cid}.js').write_text(
                f"(window.GRAPHS ||= {{}})[{json.dumps(cid)}] = {json.dumps(graph, ensure_ascii=False, separators=(',', ':'))};\n",
                encoding='utf-8')
            cands.append({'label': label, 'id': cid, 'img': f'img/{stem}/{label}.webp', 'sbs': f'sbs/{name}', 'sbsName': name})
            key.append({'stem': stem, 'slot': label, 'agent': case['agent'], 'model': case['model'],
                        'case_status': case['status'], 'render': case['render'].relative_to(root).as_posix(),
                        'sbs': case['sbs'].relative_to(root).as_posix()})
        entries.append({'stem': stem, 'ref': f'ref/{stem}.webp', 'cands': cands})
    (out / 'data.js').write_text('window.PACK = ' + json.dumps({'version': version, 'entries': entries}, separators=(',', ':')) + ';\n',
                                 encoding='utf-8')
    (out / 'index.html').write_text(_page(), encoding='utf-8')
    key_path = out.parent / f'{out.name}-key.csv'
    with key_path.open('w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=list(key[0]))
        writer.writeheader()
        writer.writerows(key)
    archive = shutil.make_archive(str(out), 'zip', root_dir=out.parent, base_dir=out.name)
    return {'version': version, 'images': len(entries), 'cases': len(key), 'pack': str(out), 'zip': archive, 'key': str(key_path),
            'megabytes': round(Path(archive).stat().st_size / 2**20, 1)}


def main(argv=None):
    parser = argparse.ArgumentParser(description='Bundle an output version into a static designer review page')
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--version', help='output version to bundle (default: config/output.yaml)')
    parser.add_argument('--out', type=Path, help='pack folder (default: output/visualization/<version>/designer-pack)')
    parser.add_argument('--stems', help='comma-separated stems to include (default: all)')
    args = parser.parse_args(argv)
    stems = {stem.strip() for stem in args.stems.split(',') if stem.strip()} if args.stems else None
    print(json.dumps(build(args.root.resolve(), args.version, args.out, stems), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
