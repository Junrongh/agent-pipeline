"""Read-only SBS evidence preparation and review validation; never cooks or edits SBS.

prepare extracts facts, not semantic scores. report consumes an explicitly authored
review. No provider invocation or automatic claim of runtime equivalence is made.
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import xml.etree.ElementTree as ET

from . import graph as sbs_graph
from ..prompt_templates import PROMPTS

HERE = Path(__file__).with_name('static_evaluator_assets')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def dump(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def raw(element):
    """Lossless XML attribute/text tree, including unrecognized function settings."""
    if element is None:
        return None
    return {'tag': element.tag, 'attributes': dict(element.attrib),
            'text': (element.text or '').strip(), 'children': [raw(c) for c in element]}


def edges_of(node):
    a = sbs_graph.attr
    return [{'from': a(c, 'connRef'), 'to': a(node, 'uid'),
             'to_input': a(c, 'identifier'), 'from_output': a(c, 'connRefOutput')}
            for c in node.findall('connections/connection')]


def topology(nodes, edges, roots):
    ids = [n['uid'] for n in nodes]
    known = set(ids)
    upstream = defaultdict(list)
    for e in edges:
        upstream[e['to']].append(e['from'])
    live, stack = set(), list(roots)
    while stack:
        uid = stack.pop()
        if uid in known and uid not in live:
            live.add(uid)
            stack.extend(upstream[uid])
    # Iterative Kahn traversal does not overflow on long or malformed graphs.
    degree = {u: 0 for u in known}
    downstream = defaultdict(list)
    for e in edges:
        if e['from'] in known and e['to'] in known:
            downstream[e['from']].append(e['to'])
            degree[e['to']] += 1
    queue = sorted(u for u in known if not degree[u])
    order, depth = [], {u: 0 for u in queue}
    while queue:
        uid = queue.pop()
        order.append(uid)
        for dest in downstream[uid]:
            depth[dest] = max(depth.get(dest, 0), depth[uid] + 1)
            degree[dest] -= 1
            if degree[dest] == 0:
                queue.append(dest)
    return {'live': sorted(live), 'unreachable': sorted(known - live),
            'dangling_edges': [e for e in edges if e['from'] not in known or e['to'] not in known],
            'missing_roots': sorted(set(roots) - known),
            'duplicate_uids': [u for u, count in Counter(ids).items() if count > 1],
            'cycle_or_blocked_nodes': sorted(known - set(order)),
            'topological_order': order, 'depth': depth}


PURE = {'const_float1', 'const_float2', 'const_float3', 'const_float4', 'const_int1',
        'add', 'sub', 'mul', 'div', 'min', 'max', 'abs', 'floor', 'sin', 'cos', 'swizzle1'}


def duplicate_expressions(nodes, edges, topo):
    """Conservative identical expression fingerprints within one function scope.

    Unknown/read/sample operations are identity boundaries, not assumed pure.
    Groups overlap (a duplicate expression may contain duplicate leaves); counts
    must never be summed as a promised number of removable nodes.
    """
    by_id = {n['uid']: n for n in nodes}
    ins = defaultdict(list)
    for e in edges:
        ins[e['to']].append(e)
    fingerprints, groups = {}, defaultdict(list)
    for uid in topo['topological_order']:
        n = by_id[uid]
        if n['name'] not in PURE:
            fingerprints[uid] = 'identity:' + uid
            continue
        parts = sorted((str(e['to_input']), str(e['from_output']), fingerprints.get(e['from'], 'missing:' + str(e['from']))) for e in ins[uid])
        payload = [n['name'], n['type'], n['data'], parts, n['semantic_extras']]
        fp = digest(json.dumps(payload, sort_keys=True).encode())
        fingerprints[uid] = fp
        groups[fp].append(uid)
    return [{'nodes': ids, 'function': by_id[ids[0]]['name'],
             'kind': 'literal' if by_id[ids[0]]['name'].startswith('const_') else 'expression',
             'status': 'candidate_not_runtime_verified'}
            for ids in groups.values() if len(ids) > 1]


def function_graph(element, owner, parameter, index):
    a = sbs_graph.attr
    nodes, edges = [], []
    for n in element.findall('paramNodes/paramNode'):
        data = [{'name': a(d, 'name'), 'value': sbs_graph.first_constant(d.find('constantValue')),
                 'raw': raw(d)} for d in n.findall('funcDatas/funcData')]
        nodes.append({'uid': a(n, 'uid'), 'name': a(n, 'function'), 'type': a(n, 'type'),
                      'position': sbs_graph.position(n), 'data': data,
                      'label': a(n, 'label') or a(n, 'GUILayout/label'),
                      'semantic_extras': [raw(c) for c in n if c.tag not in
                                          {'uid', 'function', 'type', 'connections', 'funcDatas', 'GUILayout'}]})
        edges.extend(edges_of(n))
    root = a(element, 'rootnode')
    topo = topology(nodes, edges, [root] if root else [])
    return {'id': f'{owner}/{parameter}/{index}', 'owner': owner, 'parameter': parameter,
            'root': root, 'nodes': nodes, 'edges': edges, 'topology': topo,
            'gui_objects': [raw(x) for x in element.findall('GUIObjects/GUIObject')],
            'duplicate_candidates': duplicate_expressions(nodes, edges, topo)}


def analyze(path, graph_id=None):
    path = Path(path)
    data = path.read_bytes()
    root = ET.fromstring(data)
    a = sbs_graph.attr
    elements = root.findall('content//graph')
    if graph_id:
        elements = [g for g in elements if a(g, 'identifier') == graph_id]
    if len(elements) != 1:
        raise ValueError('Select exactly one graph with --graph; never silently choose an ambiguous graph')
    element = elements[0]
    g = sbs_graph.graph(element)
    # Preserve all raw semantics; legacy graph summaries round numeric values.
    g.pop('warnings', None)
    functions = []
    for n, x in zip(g['nodes'], element.findall('compNodes/compNode')):
        n['label'] = a(x, 'label') or a(x, 'GUILayout/label') or a(x, 'attributes/label')
        n['raw'] = raw(x)
        n['raw_xml'] = ET.tostring(x, encoding='unicode')
        n['parameter_arrays'] = [{'name': a(arr, 'name'), 'cells': [
            [sbs_graph.parameter(p) for p in cell.findall('parameters/parameter')]
            for cell in arr.findall('paramsArrayCells/paramsArrayCell')]}
            for arr in x.findall('.//paramsArrays/paramsArray')]
        for i, p in enumerate(x.findall('.//parameter')):
            dynamic = p.find('paramValue/dynamicValue')
            if dynamic is not None:
                functions.append(function_graph(dynamic, n['uid'], a(p, 'name'), i))
    g['function_graphs'] = functions
    g['raw_graph_settings'] = [raw(c) for c in element if c.tag != 'compNodes']
    g['gui_objects'] = []
    for x in element.findall('GUIObjects/GUIObject'):
        size = a(x, 'GUILayout/size')
        g['gui_objects'].append({'uid': a(x, 'uid'), 'type': a(x, 'type'), 'title': a(x, 'title'),
                                 'position': sbs_graph.position(x),
                                 'size': [float(v) for v in size.split()] if size else None,
                                 'raw': raw(x)})
    for inp, x in zip(g['inputs'], list(element.findall('paraminputs/paraminput')) + list(element.findall('graphinputs/graphinput'))):
        inp['group'] = a(x, 'group')
        inp['raw'] = raw(x)
        inp['references'] = [{'owner': f['owner'], 'scope': f['id'], 'uid': n['uid']}
                             for f in functions for n in f['nodes'] if n['name'].startswith('get_')
                             and any(d['value'] == inp['identifier'] for d in n['data'])]
    outputs = [n['uid'] for n in g['nodes'] if n['kind'] == 'output']
    g['topology'] = topology(g['nodes'], g['edges'], outputs)
    g['output_reachability'] = {u: topology(g['nodes'], g['edges'], [u])['live'] for u in outputs}
    g['invalid_source_ports'] = [e for e in g['edges'] if e['from'] in {n['uid'] for n in g['nodes']}
                               and e['from_output'] not in next({o['uid'] for o in n['outputs']} for n in g['nodes'] if n['uid'] == e['from'])]
    g['stats'].update(function_graphs=len(functions), function_nodes=sum(len(f['nodes']) for f in functions),
                      function_edges=sum(len(f['edges']) for f in functions),
                      function_unreachable=sum(len(f['topology']['unreachable']) for f in functions),
                      duplicate_literal_groups=sum(d['kind'] == 'literal' for f in functions for d in f['duplicate_candidates']),
                      duplicate_expression_groups=sum(d['kind'] == 'expression' for f in functions for d in f['duplicate_candidates']))
    # Library internals are deliberately not counted as if fully expanded.
    return {'format': 'pmg-sbs-evidence/1', 'source_path': str(path.resolve()),
            'source_sha256': digest(data), 'graph': g,
            'dependencies': [{'uid': a(d, 'uid'), 'filename': a(d, 'filename')}
                             for d in root.findall('dependencies/dependency')],
            'limits': ['静态拓扑不证明运行效果或可安全删除。',
                       '库实例内部未展开；只统计本文件所选图及其动态参数函数。',
                       '未显式保存的位置保持 null；页面展示为 (0,0) 推定位置并作标识。',
                       '参数引用列表只覆盖所提取函数中的 get_*，不能据此断言全包参数未使用。',
                       '重复检测限同一函数作用域的白名单纯运算，未知函数及读取/采样按独立边界处理。'],
            'runtime_validation': 'not_performed'}


def prepare(source, destination, graph_id=None):
    destination = Path(destination)
    if destination.exists() and any(destination.iterdir()):
        raise ValueError('Output directory must be new or empty')
    evidence = analyze(source, graph_id)
    destination.mkdir(parents=True, exist_ok=True)
    # Snapshot only inside the new evaluation folder; original SBS remains read-only.
    shutil.copyfile(source, destination / 'source.sbs')
    for name in ['system.txt', 'rubric.json', 'review.schema.json', 'viewer.html']:
        source_dir = PROMPTS / 'graph-evaluator' if name in ('system.txt', 'rubric.json') else HERE
        shutil.copyfile(source_dir / name, destination / name)
    dump(destination / 'evidence.json', evidence)
    request = {'format': 'pmg-sbs-review-request/1', 'source_sha256': evidence['source_sha256'],
               'graph_id': evidence['graph']['identifier'], 'system': 'system.txt',
               'rubric': 'rubric.json', 'evidence': 'evidence.json', 'schema': 'review.schema.json',
               'scope': 'static_only', 'model_invoked': False}
    dump(destination / 'request.json', request)
    frozen = ['source.sbs', 'evidence.json', 'request.json', 'system.txt', 'rubric.json', 'review.schema.json', 'viewer.html']
    dump(destination / 'manifest.json', {'created_at': datetime.now(timezone.utc).isoformat(),
          'source_path': str(Path(source).resolve()), 'source_sha256': evidence['source_sha256'],
          'files': {name: digest((destination / name).read_bytes()) for name in frozen}})
    return evidence


def validate(directory, review):
    import jsonschema
    directory = Path(directory)
    manifest = json.loads((directory / 'manifest.json').read_text(encoding='utf-8'))
    for name, expected in manifest['files'].items():
        if digest((directory / name).read_bytes()) != expected:
            raise ValueError(f'Frozen input changed: {name}')
    ev = json.loads((directory / 'evidence.json').read_text(encoding='utf-8'))
    try:
        jsonschema.validate(review, json.loads((directory / 'review.schema.json').read_text(encoding='utf-8')))
    except jsonschema.ValidationError as exc:
        raise ValueError(f'Review schema: {exc.message}') from exc
    if review['source_sha256'] != ev['source_sha256'] or review['graph_id'] != ev['graph']['identifier']:
        raise ValueError('Review does not identify this frozen source/graph')
    g = ev['graph']
    ids = {n['uid'] for n in g['nodes']}
    all_ids = ids | {n['uid'] for f in g['function_graphs'] for n in f['nodes']}
    all_ids |= {o['uid'] for o in g['gui_objects']} | {i['uid'] for i in g['inputs']}
    def refs(obj):
        if isinstance(obj, dict):
            for key, value in obj.items():
                if key == 'evidence_nodes' and (not value or not set(value) <= all_ids):
                    raise ValueError('Empty or unknown evidence node reference')
                refs(value)
        elif isinstance(obj, list):
            for value in obj:
                refs(value)
    refs(review)
    members = [u for m in review['modules'] for u in m['nodes']]
    if Counter(members) != Counter(ids):
        raise ValueError('Review modules must partition all top-level nodes exactly once')
    for key in ['modules', 'findings', 'scores']:
        values = [x['id'] for x in review[key]]
        if len(set(values)) != len(values):
            raise ValueError('Duplicate review IDs')
    expected = [x['id'] for x in json.loads((directory / 'rubric.json').read_text(encoding='utf-8'))['criteria']]
    if [s['id'] for s in review['scores']] != expected:
        raise ValueError('Scores must match the frozen rubric')
    for score in review['scores']:
        if (score['status'] == 'rated') != (score['score'] is not None):
            raise ValueError('Unrated criteria require null; rated criteria require a score')
    for finding in review['findings']:
        if finding['kind'] == 'redundancy' and finding['certainty'] == 'confirmed_static' and finding['removal_safe'] is not None:
            raise ValueError('Static findings cannot certify safe deletion')
    scores = review['scores']
    blockers = []
    for scope, topo in [('top', g['topology'])] + [(f['id'], f['topology']) for f in g['function_graphs']]:
        for key in ['dangling_edges', 'missing_roots', 'duplicate_uids', 'cycle_or_blocked_nodes']:
            if topo[key]:
                blockers.append({'scope': scope, 'code': key, 'evidence': topo[key]})
    if not g['outputs'] or not any(n['kind'] == 'output' for n in g['nodes']):
        blockers.append({'scope': 'top', 'code': 'no_output'})
    if g['invalid_source_ports']:
        blockers.append({'scope': 'top', 'code': 'invalid_source_ports', 'evidence': g['invalid_source_ports']})
    decision = ('needs_revision' if any(s['score'] is not None and s['score'] < 3 for s in scores)
                else 'needs_evidence' if blockers or any(s['status'] != 'rated' for s in scores)
                else 'provisional_static_accept')
    original = Path(manifest['source_path'])
    unchanged = digest(original.read_bytes()) == manifest['source_sha256'] if original.exists() else None
    if unchanged is False:
        raise ValueError('Original SBS hash differs from frozen input')
    return {'decision': decision, 'runtime_validation': 'not_performed', 'visual_evaluation': 'not_assessed',
            'original_unchanged': unchanged, 'inputs_integrity': 'passed', 'schema_and_references': 'passed',
            'semantic_accuracy': 'not_independently_validated', 'static_blockers': blockers, 'no_weighted_total': True}


def report(directory, review_path, html_path):
    directory, html_path = Path(directory), Path(html_path)
    review = json.loads(Path(review_path).read_text(encoding='utf-8'))
    summary = validate(directory, review)
    evidence = json.loads((directory / 'evidence.json').read_text(encoding='utf-8'))
    bundle = {'evidence': evidence, 'review': review, 'summary': summary,
              'rubric': json.loads((directory / 'rubric.json').read_text(encoding='utf-8'))}
    if (directory / 'context.json').exists():
        bundle['context'] = json.loads((directory / 'context.json').read_text(encoding='utf-8'))
    payload = json.dumps(bundle, ensure_ascii=False).replace('<', '\\u003c')
    html_path.parent.mkdir(parents=True, exist_ok=True)
    html_path.write_text((directory / 'viewer.html').read_text(encoding='utf-8').replace('__BUNDLE__', payload), encoding='utf-8')
    dump(directory / 'summary.json', summary)
    dump(directory / 'validation-report.json', {**summary, 'html_sha256': digest(html_path.read_bytes()),
          'review_sha256': digest(Path(review_path).read_bytes()), 'browser_acceptance': 'not_yet_checked'})
    return summary


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='command', required=True)
    prep = sub.add_parser('prepare')
    prep.add_argument('--sbs', required=True, type=Path)
    prep.add_argument('--out', required=True, type=Path)
    prep.add_argument('--graph')
    rep = sub.add_parser('report')
    rep.add_argument('--run', required=True, type=Path)
    rep.add_argument('--review', required=True, type=Path)
    rep.add_argument('--html', required=True, type=Path)
    args = p.parse_args()
    if args.command == 'prepare':
        result = prepare(args.sbs, args.out, args.graph)
        print(json.dumps(result['graph']['stats']))
    else:
        print(json.dumps(report(args.run, args.review, args.html)))


if __name__ == '__main__':
    main()
