"""Call-scoped PMG tools for model sessions."""
import base64
from contextlib import redirect_stdout
import json
import os
from pathlib import Path
import re
import sys

# The CLIs start this trusted entry point with Python -I.
if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from pmg_agent import sbs_build

CREATOR_TOOLS = ('list_libraries', 'describe_library', 'query_pysbs_docs')


def query_pysbs_docs(query):
    """Return bounded API entries from the SAT documentation generated for this installation."""
    from pmg_agent.sbs import docs
    from pmg_agent.task.delivery import reject_links

    if not re.fullmatch(r'[A-Za-z_]\w*(?:[. ][A-Za-z_]\w*)*', query, flags=re.ASCII):
        raise ValueError('Use a PySBS symbol or a few words, such as SBSGraph.exposeAsInputParameter')
    allowed = {docs._page_file(member) for member in docs.PAGES}
    directory = docs.OUTPUT_DIR

    def lines(name):
        path = reject_links(directory / name)
        if not path.is_file():
            raise ValueError('Local SAT API documentation is missing. Generate it with python -m pmg_agent.sbs.docs')
        if path.stat().st_size > 2 * 1024 * 1024:
            raise ValueError('Local SAT API documentation exceeds the per-file size limit')
        return path.read_text(encoding='utf-8').splitlines()

    terms = re.sub(r'([a-z0-9])([A-Z])', r'\1 \2', query).lower().replace('.', ' ').split()
    needle = query.lower()
    matched = []
    for row in lines(docs.INDEX)[1:]:
        symbol, kind, location = row.split('\t')
        filename, _, lineno = location.rpartition(':')
        if filename not in allowed or not lineno.isascii() or not lineno.isdigit() or int(lineno) < 1:
            continue
        qualified = symbol.lower()
        name = qualified.rsplit('.', 1)[-1]
        if qualified == needle or name == needle:
            rank = 0
        elif qualified.endswith('.' + needle):
            rank = 1
        elif needle in name:
            rank = 2
        elif all(term in qualified for term in terms):
            rank = 3
        else:
            continue
        matched.append((rank, symbol, kind, filename, int(lineno)))
    if not matched:
        return f'No documented PySBS symbol matched {query!r}. Try a shorter method or class name.'
    entries, pages = [], {}
    for _, symbol, kind, filename, number in sorted(matched)[:5]:
        if filename not in pages:
            pages[filename] = lines(filename)
        page = pages[filename]
        entry = f'{symbol} ({kind}) — {filename}:{number}'
        # Some inventory rows have no dedicated heading. Their line-one fallback
        # identifies the module but does not establish a signature for the symbol.
        if number <= len(page) and page[number - 1] == f'#### `{symbol}`':
            excerpt = []
            for line in page[number:number + 18]:
                if line.startswith('#'):
                    break
                excerpt.append(line)
            entry += '\n' + '\n'.join(excerpt).strip()[:850]
        entries.append(entry)
    if len(matched) > len(entries):
        entries.append(f'Showing {len(entries)} of {len(matched)} symbols. Refine the query for more specific matches.')
    return '\n\n'.join(entries)


def tools_for(settings):
    def tool(name, description, key, schema):
        return {'name': name, 'description': description,
                'annotations': {'readOnlyHint': True, 'destructiveHint': False, 'openWorldHint': False}, 'inputSchema': {
            'type': 'object', 'properties': {key: schema}, 'required': [key], 'additionalProperties': False}}
    tools = []
    if settings.get('edit_build'):
        tools.append({'name': 'edit_build', 'description': 'Replace one unique literal in the current build.py. '
                      'Calls execute sequentially. On mismatch, retry with corrected context.',
                      'annotations': {'readOnlyHint': False, 'openWorldHint': False},
                      'inputSchema': {'type': 'object', 'additionalProperties': False,
                                      'required': ['old_text', 'new_text'], 'properties': {
                                          'old_text': {'type': 'string', 'minLength': 1},
                                          'new_text': {'type': 'string'}}}})
    if settings['images']:
        tools.append(tool('read_image', 'Read one explicitly attached task image.', 'name',
                          {'type': 'string', 'enum': list(settings['images'])}))
    if settings['catalog']:
        tools.extend([
            tool('list_libraries', 'List installed SAT library names matching a glob.', 'pattern', {'type': 'string'}),
            tool('describe_library', 'Describe an installed library graph, parameters and ports.', 'name', {'type': 'string'}),
            tool('query_pysbs_docs', 'Find local PySBS API symbols, signatures and a short usage excerpt.',
                 'query', {'type': 'string', 'maxLength': 200}),
        ])
    if settings.get('preview_package'):
        tools.append({'name': 'list_preview_nodes', 'description': 'List output IDs, types and connections of the supplied base graph.',
                      'annotations': {'readOnlyHint': True, 'openWorldHint': False},
                      'inputSchema': {'type': 'object', 'properties': {}, 'required': [], 'additionalProperties': False}})
        tools.append(tool('preview_node', 'Render and view an intermediate output of the current base graph.',
                          'output_id', {'type': 'string'}))
    if settings.get('trial_render') and settings.get('edit_build'):
        tools.append({'name': 'trial_render',
                      'description': 'Build and view the CURRENT edited build.py within the independent round trial budget. '
                                     'Failed attempts consume budget; identical scripts reuse archived results. '
                                     'This is a preview, not final acceptance.',
                      'annotations': {'readOnlyHint': False, 'openWorldHint': False},
                      'inputSchema': {'type': 'object', 'properties': {}, 'required': [],
                                      'additionalProperties': False}})
    return tools


def query(settings, name, args):
    tool = next((item for item in tools_for(settings) if name == item['name']), None)
    if not tool or set(args) != set(tool['inputSchema']['required']):
        raise ValueError('Unknown tool or arguments')
    if name == 'list_preview_nodes':
        from pmg_agent.pipeline.node_preview import ports
        return [{'type': 'text', 'text': json.dumps(ports(settings['preview_package']))}]
    if name == 'trial_render':
        from pmg_agent.pipeline.trial_render import render_trial
        trial = settings['trial_render']
        record = render_trial(settings['edit_build'], trial['directory'], trial['stem'], trial['limit'],
                              reference=trial.get('reference'), base_render=trial.get('base_render'),
                              base_build=trial.get('base_build'))
        content = [{'type': 'text', 'text': json.dumps(record, ensure_ascii=False)}]
        if record['status'] == 'passed':
            content.append({'type': 'image', 'mimeType': 'image/png',
                            'data': base64.b64encode(Path(record['image']).read_bytes()).decode('ascii')})
        return content
    if name == 'edit_build':
        old, new = args['old_text'], args['new_text']
        if not isinstance(old, str) or not old or not isinstance(new, str):
            raise ValueError('Expected nonempty old_text and string new_text')
        path = Path(settings['edit_build'])
        raw = path.read_bytes()
        source = raw.decode('utf-8-sig')
        pattern = re.compile(r'\r?\n'.join(re.escape(line) for line in old.replace('\r\n', '\n').split('\n')))
        match = pattern.search(source)
        if match is None:
            raise ValueError('No match. Check the current text and indentation.')
        if pattern.search(source, match.start() + 1):
            raise ValueError('Multiple matches. Include more surrounding context.')
        newline = re.search(r'\r?\n', match.group()) or re.search(r'\r?\n', source)
        replacement = new.replace('\r\n', '\n').replace('\n', newline.group() if newline else '\n')
        updated = source[:match.start()] + replacement + source[match.end():]
        staging = path.with_suffix('.tmp')
        staging.write_bytes(updated.encode('utf-8-sig' if raw.startswith(b'\xef\xbb\xbf') else 'utf-8'))
        staging.replace(path)
        return [{'type': 'text', 'text': 'Applied one replacement.'}]
    value = next(iter(args.values()))
    if not isinstance(value, str) or not value or len(value) > 200:
        raise ValueError('Expected a short string')
    if name == 'query_pysbs_docs':
        return [{'type': 'text', 'text': query_pysbs_docs(value)}]
    if name == 'preview_node':
        from pmg_agent.pipeline.node_preview import preview
        if not value.isascii() or not value.isdecimal():
            raise ValueError('Expected a numeric output ID')
        package = Path(settings['preview_package'])
        # Immutable build snapshots are scoped to one attempt; retries share its preview cache.
        destination = package.parents[2] / 'previews' / package.parent.name / value
        image = preview(package, value, destination)
        return [{'type': 'image', 'mimeType': 'image/png', 'data': base64.b64encode(image.read_bytes()).decode('ascii')}]
    if name == 'read_image':
        if value not in settings['images']:
            raise ValueError('Unknown image')
        path = Path(settings['images'][value])
        from PIL import Image
        with Image.open(path) as image:
            mime = Image.MIME[image.format]
        return [{'type': 'image', 'mimeType': mime, 'data': base64.b64encode(path.read_bytes()).decode('ascii')}]
    # This subprocess owns its environment. Each query is confined to the installed SAT packages.
    from pmg_agent.paths import ROOT
    from pmg_agent.settings import load_settings
    designer = load_settings(ROOT / 'config/designer.yaml', 'designer')
    packages = Path(designer['sat_dir']) / 'resources' / 'packages'
    if not packages.is_dir():
        raise ValueError('SAT library packages are unavailable')
    os.environ['PMG_SBS_PACKAGES'] = str(packages)
    if name == 'list_libraries':
        result = '\n'.join(sbs_build.list_libraries(value))
    else:
        if not re.fullmatch(r'[A-Za-z0-9_. -]+', value) or value not in sbs_build.list_libraries():
            raise ValueError('Unknown library name')
        result = sbs_build.describe_library(value)
    return [{'type': 'text', 'text': result}]


def logged_query(settings, name, args):
    entry = {'tool': name, 'arguments': args}
    try:
        # Some PySBS versions announce their SAT paths on stdout. Keep stdio MCP
        # and the DSH JSON callback exclusively for protocol messages.
        with redirect_stdout(sys.stderr):
            result = query(settings, name, args)
        entry['status'] = 'ok'
        if name == 'trial_render':
            entry['trial_render'] = json.loads(result[0]['text'])
            if entry['trial_render']['status'] != 'passed':
                entry['status'] = 'failed'
                return {'content': result, 'isError': True}
        if name == 'preview_node':
            build = Path(settings['preview_package']).parent.name
            entry['image'] = f'previews/{build}/{args["output_id"]}/render.png'
        return {'content': result}
    except (ValueError, TypeError, KeyError, OSError, ImportError) as error:
        entry.update(status='failed', error=str(error))
        return {'content': [{'type': 'text', 'text': str(error)}], 'isError': True}
    finally:
        if name == 'preview_node' and settings.get('preview_package'):
            entry['base_build'] = Path(settings['preview_package']).parent.name
        if settings.get('query_log'):
            with Path(settings['query_log']).open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(entry, ensure_ascii=False) + '\n')


def main():
    settings = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
    if len(sys.argv) == 4:  # DSH native tool callback
        result = logged_query(settings, sys.argv[2], json.loads(sys.argv[3]))
        print(json.dumps(result))
        return
    for line in sys.stdin:
        msg = json.loads(line)
        if 'id' not in msg:
            continue
        method, params = msg['method'], msg.get('params', {})
        response = {'jsonrpc': '2.0', 'id': msg['id']}
        if method == 'initialize':
            response['result'] = {'protocolVersion': params['protocolVersion'], 'capabilities': {'tools': {}},
                                  'serverInfo': {'name': 'pmg', 'version': '1'}}
        elif method == 'tools/list':
            response['result'] = {'tools': tools_for(settings)}
        elif method == 'tools/call':
            response['result'] = logged_query(settings, params.get('name'), params.get('arguments', {}))
        elif method == 'ping':
            response['result'] = {}
        else:
            response['error'] = {'code': -32601, 'message': 'Method not found'}
        print(json.dumps(response), flush=True)


if __name__ == '__main__':
    main()
