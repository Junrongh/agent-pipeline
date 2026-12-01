"""Extract a Substance `.sbs` package into a JSON graph summary for static visualization.

Reads the XML directly (no pysbs, no Designer). The result is written next to the
source as `<name>.sbs.json`; it describes structure only and proves nothing about
whether the graph compiles or renders.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import xml.etree.ElementTree as ET


FORMAT = 'pmg-sbs-graph/1'
SUFFIX = '.json'  # 0011.sbs -> 0011.sbs.json
# Parameter/input type codes used by `<type v>` in SBS packages.
TYPES = {1: 'color', 2: 'grayscale', 4: 'bool', 8: 'int1', 16: 'int1', 32: 'int2', 64: 'int3', 128: 'int4',
         256: 'float1', 512: 'float2', 1024: 'float3', 2048: 'float4', 16384: 'string'}


def attr(element, path):
    found = element.find(path) if element is not None else None
    return None if found is None else found.get('v')


def as_int(text):
    try:
        return int(text)
    except (TypeError, ValueError):
        return text


def constant(element):
    """Decode `<constantValueFloat4 v="1 0 0 1"/>` and friends into JSON values."""
    tag, text = element.tag, element.get('v', '')
    if tag.startswith('constantValueString'):
        return text
    if tag.startswith('constantValueBool'):
        return text not in ('0', 'false', '')
    cast = float if 'Float' in tag else int
    try:
        values = [cast(part) for part in text.split()]
    except ValueError:
        return text
    if cast is float:
        values = [round(value, 6) for value in values]
    return values[0] if len(values) == 1 else values


def first_constant(element):
    if element is None:
        return None
    for child in element.iter():
        if child.tag.startswith('constantValue') and child.get('v') is not None:
            return constant(child)
    return None


def position(element):
    gpos = attr(element, 'GUILayout/gpos')
    if not gpos:
        return None
    try:
        x, y, *_ = (float(part) for part in gpos.split())
    except ValueError:
        return None
    return [x, y]


def parameter(element):
    name = attr(element, 'name')
    dynamic = element.find('paramValue/dynamicValue')
    if dynamic is None:
        return {'name': name, 'value': first_constant(element.find('paramValue'))}
    # Function graph: list its functions and the graph inputs it reads via get_*.
    functions, refs = [], []
    for node in dynamic.iter('paramNode'):
        function = attr(node, 'function')
        functions.append(function)
        if function and function.startswith('get_'):
            value = first_constant(node.find('funcDatas'))
            if isinstance(value, str):
                refs.append(value)
    return {'name': name, 'dynamic': True, 'functions': functions, 'refs': refs}


def graph_input(element):
    code = as_int(attr(element, 'type'))
    return {
        'identifier': attr(element, 'identifier'),
        'uid': attr(element, 'uid'),
        'label': attr(element, 'attributes/label'),
        'type': TYPES.get(code, code),
        'default': first_constant(element.find('defaultValue')),
        'widget': attr(element, 'defaultWidget/name') or None,
    }


def node(element, graph_outputs, graph_inputs):
    uid = attr(element, 'uid')
    implementation = element.find('compImplementation')
    child = implementation[0] if implementation is not None and len(implementation) else None
    kind, name, extra = 'unknown', child.tag if child is not None else '?', {}
    if child is not None and child.tag == 'compFilter':
        kind, name = 'filter', attr(child, 'filter')
    elif child is not None and child.tag == 'compInstance':
        path = attr(child, 'path') or ''
        kind, name = 'instance', path.split('?', 1)[0].rsplit('/', 1)[-1] or path
        extra['path'] = path
    elif child is not None and child.tag == 'compOutputBridge':
        kind = 'output'
        output = graph_outputs.get(attr(child, 'output'), {})
        name = output.get('identifier') or attr(child, 'output')
        extra['usage'] = output.get('usage')
    elif child is not None and child.tag == 'compInputBridge':
        kind = 'input'
        name = graph_inputs.get(attr(child, 'input'), {}).get('identifier') or attr(child, 'input')
    params = [parameter(item) for item in child.iterfind('parameters/parameter')] if child is not None else []
    outputs = [attr(item, 'uid') for item in element.iterfind('compOutputs/compOutput')]
    bridged = {} if child is None else {attr(item, 'uid'): attr(item, 'identifier')
                                        for item in child.iterfind('outputBridgings/outputBridging')}
    return {'uid': uid, 'kind': kind, 'name': name, 'position': position(element), 'params': params,
            'outputs': [{'uid': item, 'name': bridged.get(item)} for item in outputs], **extra}


def checks(nodes, edges, inputs):
    """Structural warnings a reviewer would otherwise hunt for in Designer."""
    by_uid = {item['uid']: item for item in nodes}
    warnings = []
    for edge in edges:
        if edge['from'] not in by_uid:
            warnings.append({'code': 'dangling_edge', 'node': edge['to'],
                             'message': f'Input {edge["to_input"]} references missing node {edge["from"]}'})
    outputs = [item['uid'] for item in nodes if item['kind'] == 'output']
    if not outputs:
        warnings.append({'code': 'no_output', 'message': 'Graph has no output node'})
    upstream = {}
    for edge in edges:
        upstream.setdefault(edge['to'], []).append(edge['from'])
    live, stack = set(), list(outputs)
    while stack:
        uid = stack.pop()
        if uid not in live:
            live.add(uid)
            stack.extend(upstream.get(uid, []))
    for item in nodes:
        if item['uid'] not in live:
            warnings.append({'code': 'dead_node', 'node': item['uid'],
                             'message': f'{item["name"]} does not feed any output'})
        if item['kind'] == 'output' and item['uid'] not in upstream:
            warnings.append({'code': 'unconnected_output', 'node': item['uid'],
                             'message': f'Output {item["name"]} is not connected'})
    used = {ref for item in nodes for param in item['params'] for ref in param.get('refs', [])}
    for item in inputs:
        if item['type'] not in ('color', 'grayscale') and item['identifier'] not in used:
            warnings.append({'code': 'unused_input', 'message': f'Exposed parameter {item["identifier"]} is not used by any node'})
    return warnings


def graph(element):
    inputs = [graph_input(item) for item in element.iterfind('paraminputs/paraminput')]
    inputs += [graph_input(item) for item in element.iterfind('graphinputs/graphinput')]
    outputs = []
    for item in element.iterfind('graphOutputs/graphoutput'):
        usage = item.find('usages/usage')
        outputs.append({'identifier': attr(item, 'identifier'), 'uid': attr(item, 'uid'),
                        'usage': attr(usage, 'name'), 'components': attr(usage, 'components'),
                        'colorspace': attr(usage, 'colorspace')})
    by_output = {item['uid']: item for item in outputs}
    by_input = {item['uid']: item for item in inputs}
    nodes, edges = [], []
    for item in element.iterfind('compNodes/compNode'):
        nodes.append(node(item, by_output, by_input))
        for connection in item.iterfind('connections/connection'):
            edges.append({'from': attr(connection, 'connRef'), 'from_output': attr(connection, 'connRefOutput'),
                          'to': nodes[-1]['uid'], 'to_input': attr(connection, 'identifier')})
    size = first_constant(next((item for item in element.iterfind('baseParameters/parameter')
                                if attr(item, 'name') == 'outputsize'), None))
    frames = [{'title': attr(item, 'title'), 'position': position(item), 'size': attr(item, 'GUILayout/size')}
              for item in element.iterfind('GUIObjects/GUIObject') if attr(item, 'type') == 'COMMENT']
    kinds = Counter(item['kind'] for item in nodes)
    return {
        'identifier': attr(element, 'identifier'),
        'uid': attr(element, 'uid'),
        # outputsize is log2 per axis: 9 9 -> 512x512.
        'output_size': [2 ** value for value in size] if isinstance(size, list) else None,
        'inputs': inputs,
        'outputs': outputs,
        'nodes': nodes,
        'edges': edges,
        'frames': frames,
        'stats': {
            'nodes': len(nodes),
            'edges': len(edges),
            'kinds': dict(kinds),
            'filters': dict(Counter(item['name'] for item in nodes if item['kind'] == 'filter').most_common()),
            'instances': dict(Counter(item['name'] for item in nodes if item['kind'] == 'instance').most_common()),
            'dynamic_params': sum(1 for item in nodes for param in item['params'] if param.get('dynamic')),
            'positioned': sum(1 for item in nodes if item['position'] is not None),
        },
        'warnings': checks(nodes, edges, inputs),
    }


def extract(path):
    path = Path(path)
    data = path.read_bytes()
    root = ET.fromstring(data)
    return {
        'format': FORMAT,
        'source': path.name,
        'sha256': hashlib.sha256(data).hexdigest(),
        'package': {
            'format_version': attr(root, 'formatVersion'),
            'dependencies': [attr(item, 'filename') for item in root.iterfind('dependencies/dependency')],
        },
        'graphs': [graph(item) for item in root.iterfind('content//graph')],
    }


def sidecar(path):
    path = Path(path)
    return path.with_name(path.name + SUFFIX)


def write(path):
    """Extract `path` and write `<name>.sbs.json` beside it; returns the sidecar path."""
    destination = sidecar(path)
    summary = extract(path)
    destination.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
    return destination


def is_current(path):
    """True when the sidecar exists and was extracted from the current file contents."""
    destination = sidecar(path)
    if not destination.is_file():
        return False
    try:
        summary = json.loads(destination.read_text(encoding='utf-8'))
    except ValueError:
        return False
    return (summary.get('format') == FORMAT
            and summary.get('sha256') == hashlib.sha256(Path(path).read_bytes()).hexdigest())


def main():
    parser = argparse.ArgumentParser(description='Extract each .sbs into <name>.sbs.json beside it for the static viewer')
    parser.add_argument('sbs', nargs='+', type=Path)
    args = parser.parse_args()
    for path in args.sbs:
        print(write(path))


if __name__ == '__main__':
    main()
