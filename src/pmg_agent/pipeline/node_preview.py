"""Render a selected node output by rewiring a scratch copy of the base graph."""
from pathlib import Path
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

from ..sbs.tools import cook, load_toolchain, render


def _nodes(graph):
    for node in graph.findall('compNodes/compNode'):
        impl = node.find('compImplementation')
        if impl is None or not len(impl):
            continue
        label = impl[0].find('path')
        label = label if label is not None else impl[0].find('filter')
        kind = label.get('v').split('?')[0] if label is not None else impl[0].tag
        for port in node.findall('compOutputs/compOutput/uid'):
            yield port.attrib['v'], node, kind


def ports(package):
    graph = ET.parse(package).find('.//content/graph')
    outputs = list(_nodes(graph))
    by_node = {}
    for port, node, _ in outputs:
        by_node.setdefault(node.find('uid').get('v'), []).append(port)
    result = {}
    for port, node, kind in outputs:
        upstream = {}
        for edge in node.findall('connections/connection'):
            source = edge.find('connRef').get('v')
            output = edge.find('connRefOutput')
            if output is not None:
                origin = output.get('v')
            elif len(by_node.get(source, [])) == 1:
                origin = by_node[source][0]
            else:
                origin = {'node_id': source}
            upstream[edge.find('identifier').get('v')] = origin
        result[port] = {'type': kind, 'upstream': upstream}
    return result


def preview(package, port, destination):
    tree = ET.parse(package)
    graph = tree.find('.//content/graph')
    node = next((n for output, n, _ in _nodes(graph) if output == port), None)
    if node is None:
        raise ValueError('Unknown base graph output ID')
    destination.mkdir(parents=True, exist_ok=True)
    image = destination / 'render.png'
    if image.is_file():
        return image
    bridge, = [n for n in graph.findall('compNodes/compNode')
               if n.find('compImplementation/compOutputBridge') is not None]
    connection = bridge.find('connections/connection')
    connection.find('connRef').set('v', node.find('uid').attrib['v'])
    ref_output = connection.find('connRefOutput')
    if ref_output is None:
        ref_output = ET.SubElement(connection, 'connRefOutput')
    ref_output.set('v', port)
    with TemporaryDirectory(dir=destination) as scratch:
        work = Path(scratch)
        package_copy = work / Path(package).name
        tree.write(package_copy, encoding='utf-8', xml_declaration=True)
        tc = load_toolchain()
        _, archive = cook(tc, package_copy, work)
        _, rendered = render(tc, archive, work, graph.find('identifier').attrib['v'],
                             graph.find('graphOutputs/graphoutput/identifier').attrib['v'])
        rendered.replace(image)
    return image
