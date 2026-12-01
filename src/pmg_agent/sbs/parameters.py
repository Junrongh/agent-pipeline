"""Validate serialized instance overrides against the installed Designer graph definitions."""
import json
import math
from pathlib import Path
from urllib.parse import parse_qs
from xml.etree import ElementTree as ET

from .graph import attr


# Built-in instance parameters are serialized alongside the graph's exposed inputs.
BASE_TYPES = {'format': 'Int1', 'outputsize': 'Int2', 'pixelsize': 'Float2', 'pixelratio': 'Int1',
              'quality': 'Int1', 'randomseed': 'Int1', 'tiling': 'Int1'}


def dropdown(options):
    # SBS stores a leading widget field followed by explicit integer/label pairs.
    fields = options.get('parameters', '').split(';')[1:]
    if fields and len(fields) % 2 == 0:
        return {int(key): label for key, label in zip(fields[::2], fields[1::2])}
    raise ValueError('unrecognized dropdown definition')


def check_value(definition, value, name):
    """Return a diagnostic for an invalid constant, or None for a valid constant."""
    default = definition.find('defaultValue/*') if definition is not None else None
    if default is not None:
        expected = default.tag
    elif definition is None and name in BASE_TYPES:
        expected = 'constantValue' + BASE_TYPES[name]
    else:
        raise LookupError('no static default type')
    aliases = {'constantValueInt32': 'constantValueInt1'}
    kind = aliases.get(value.tag, value.tag)
    if kind != aliases.get(expected, expected):
        return f'expected {expected}, got {value.tag}'
    raw = value.get('v')
    if raw is None:
        return 'constant is missing its value'
    if kind == 'constantValueBool':
        return None if raw in ('0', '1', 'true', 'false') else 'expected a boolean'
    if kind == 'constantValueString':
        return None
    numeric = kind.removeprefix('constantValue')
    if numeric not in ('Int1', 'Int2', 'Int3', 'Int4', 'Float1', 'Float2', 'Float3', 'Float4'):
        raise LookupError(f'unsupported constant type {kind}')
    if '_' in raw or not raw.isascii():
        return f'invalid {numeric} literal'
    try:
        numbers = [(int if numeric.startswith('Int') else float)(part) for part in raw.split()]
    except ValueError:
        return f'invalid {numeric} literal'
    if numeric.startswith('Int') and any(n < -(2**31) or n >= 2**31 for n in numbers):
        return 'integer outside signed 32-bit range'
    if len(numbers) != int(numeric[-1]) or not all(math.isfinite(n) for n in numbers):
        return f'expected {numeric[-1]} finite component(s)'
    if definition is None:
        return None
    options = {attr(o, 'name'): attr(o, 'value') for o in definition.findall('defaultWidget/options/option')}
    widget = attr(definition, 'defaultWidget/name')
    if widget == 'dropdownlist':
        choices = dropdown(options)
        if numbers[0] not in choices:
            return 'allowed: ' + ', '.join(f'{k}={v}' for k, v in choices.items())
    if widget == 'slider' and options.get('clamp') == '1':
        for side in ('min', 'max'):
            if side not in options:
                continue
            bounds = [float(n) for n in options[side].split(';')]
            if len(bounds) == 1:
                bounds *= len(numbers)
            if len(bounds) != len(numbers):
                raise LookupError('unrecognized slider bounds')
            if any(n < b if side == 'min' else n > b for n, b in zip(numbers, bounds)):
                return f'clamped slider {side} is {options[side]}'
    return None


def _saved_default(element):
    raw = element.get('v')
    if raw is None:
        raise ValueError('missing value')
    tag = element.tag
    if tag == 'constantValueString':
        return raw
    if tag == 'constantValueBool':
        return {'true': True, 'false': False, '0': False, '1': True}[raw.lower()]
    if tag.startswith('constantValueFloat'):
        values = [float(part) for part in raw.split()]
    elif tag.startswith('constantValueInt'):
        values = [int(part) for part in raw.split()]
    else:
        raise ValueError(f'unsupported value type {tag}')
    return values[0] if len(values) == 1 else values


def _matches_default(actual, expected):
    if isinstance(actual, list) and isinstance(expected, list):
        return len(actual) == len(expected) and all(_matches_default(a, e) for a, e in zip(actual, expected))
    if type(actual) is float and type(expected) in (int, float):
        return math.isclose(actual, expected, rel_tol=1e-7, abs_tol=0)
    return type(actual) is type(expected) and actual == expected


def inspect_parameters(path, packages, defaults=()):
    root = ET.parse(path).getroot()
    packages = Path(packages).resolve()
    dependencies = {attr(d, 'uid'): attr(d, 'filename') for d in root.iter('dependency')}
    libraries = {}
    report = {'checked': 0, 'dynamic': 0, 'atomic_nodes': 0, 'unchecked': [], 'errors': []}
    saved = {(attr(g, 'identifier'), attr(p, 'identifier')): p.find('defaultValue/*')
             for g in root.iter('graph') for p in g.iterfind('paraminputs/paraminput')}
    report['exposed_defaults'] = []
    for declaration in defaults:
        if (not isinstance(declaration, dict) or 'expected' not in declaration
                or not all(isinstance(declaration.get(k), str) for k in ('graph', 'parameter'))):
            report['errors'].append('malformed exposed-default declaration')
            continue
        key = declaration['graph'], declaration['parameter']
        element = saved.get(key)
        try:
            actual = _saved_default(element) if element is not None else None
        except (KeyError, ValueError):
            actual = None
        expected = declaration['expected']
        report['exposed_defaults'].append({**declaration, 'actual': actual})
        if actual is None or not _matches_default(actual, expected):
            report['errors'].append(f'{key[0]}.{key[1]}: expected exposed default {expected!r}, saved {actual!r}')
    for graph in root.iter('graph'):
        for node in graph.iterfind('compNodes/compNode'):
            instance = node.find('compImplementation/compInstance')
            if instance is None:
                report['atomic_nodes'] += int(node.find('compImplementation/compFilter') is not None)
                continue
            uri = attr(instance, 'path') or ''
            resource, _, query = uri.partition('?')
            graph_name = resource.removeprefix('pkg:///')
            location = f'{attr(graph, "identifier")}/{graph_name} (node {attr(node, "uid")})'
            dep = parse_qs(query).get('dependency', [None])[0]
            filename = dependencies.get(dep)
            if dep is None or filename == '?himself':
                library = root
            elif filename and filename.startswith('sbs://'):
                package = (packages / filename[6:]).resolve()
                if not package.is_relative_to(packages) or package.suffix.lower() != '.sbs' or not package.is_file():
                    report['errors'].append(f'{location}: unavailable library {filename}')
                    continue
                if package not in libraries:
                    libraries[package] = ET.parse(package).getroot()
                library = libraries[package]
            else:
                report['errors'].append(f'{location}: unresolved dependency {dep}')
                continue
            target = next((g for g in library.iter('graph') if attr(g, 'identifier') == graph_name), None)
            if target is None:
                report['errors'].append(f'{location}: graph missing in {filename or "current package"}')
                continue
            inputs = {attr(p, 'identifier'): p for p in target.iterfind('paraminputs/paraminput')}
            for param in instance.iterfind('parameters/parameter'):
                name = attr(param, 'name')
                field = f'{location}.{name}'
                value = param.find('paramValue/*')
                if name not in inputs and name not in BASE_TYPES:
                    report['errors'].append(f'{field}: unknown parameter')
                elif value is None:
                    report['errors'].append(f'{field}: missing parameter value')
                elif value.tag == 'dynamicValue':
                    report['dynamic'] += 1
                else:
                    try:
                        error = check_value(inputs.get(name), value, name)
                    except (LookupError, ValueError) as exc:
                        report['unchecked'].append(f'{field}: {exc}')
                        continue
                    report['checked'] += 1
                    if error:
                        report['errors'].append(f'{field}={value.get("v")}: {error}')
    return report


def main():
    import argparse
    from ..paths import ROOT
    from ..settings import load_settings
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sbs', type=Path)
    parser.add_argument('--build-record', type=Path, help='build.json containing declared graph input defaults')
    args = parser.parse_args()
    settings = load_settings(ROOT / 'config/designer.yaml', 'designer')
    try:
        defaults = []
        if args.build_record:
            record = json.loads(args.build_record.read_text(encoding='utf-8-sig'))
            script = record['steps']['script']
            if not isinstance(script, dict):
                raise ValueError('build record steps.script must be an object')
            defaults = script.get('exposed_defaults', [])
            if not isinstance(defaults, list):
                raise ValueError('build record exposed_defaults must be a list')
        report = inspect_parameters(args.sbs, Path(settings['designer_dir']) / 'resources/packages', defaults)
    except (OSError, ET.ParseError, KeyError, TypeError, ValueError) as exc:
        parser.exit(2, f'{exc}\n')
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(bool(report['errors']))


if __name__ == '__main__':
    raise SystemExit(main())
