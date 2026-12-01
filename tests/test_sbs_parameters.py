import io
import json
from contextlib import redirect_stderr
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

from pmg_agent.sbs.parameters import check_value, inspect_parameters, main


class ParameterChecks(unittest.TestCase):
    def test_cli_rejects_malformed_build_record(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'build.json'
            for script in (None, {'exposed_defaults': 'invalid'}):
                path.write_text(json.dumps({'steps': {'script': script}}), encoding='utf-8')
                with patch('sys.argv', ['parameters', 'unused.sbs', '--build-record', str(path)]), \
                        redirect_stderr(io.StringIO()) as diagnostic, self.assertRaises(SystemExit) as exit_status:
                    main()
                self.assertEqual(exit_status.exception.code, 2)
                self.assertIn('build record', diagnostic.getvalue())

    def test_saved_exposed_default_matches_creator_declaration(self):
        declarations = [{'graph': 'material', 'parameter': 'Intensity', 'expected': 0.12},
                        {'graph': 'material', 'parameter': 'range', 'expected': 0.04}]
        with tempfile.TemporaryDirectory() as tmp:
            package = Path(tmp) / 'test.sbs'
            template = '''<package><graph><identifier v="material"/><paraminputs>
                <paraminput><identifier v="Intensity"/><defaultValue><constantValueFloat1 v="{}"/>
                </defaultValue></paraminput><paraminput><identifier v="range"/>
                <defaultValue><constantValueFloat1 v="{}"/></defaultValue></paraminput>
                </paraminputs></graph></package>'''
            for values, count in [((10, 0.5), 2), ((0.12, 0.04), 0)]:
                package.write_text(template.format(*values), encoding='utf-8')
                result = inspect_parameters(package, tmp, declarations)
                self.assertEqual(len(result['errors']), count)
                self.assertEqual([d['actual'] for d in result['exposed_defaults']], list(values))

    def test_library_enum_uses_stored_keys_and_builtin_seed(self):
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            (directory / 'patterns.sbs').write_text('''<package><graph><identifier v="tile"/>
                <paraminputs><paraminput><identifier v="pattern"/>
                <defaultValue><constantValueInt1 v="9"/></defaultValue>
                <defaultWidget><name v="dropdownlist"/><options><option><name v="parameters"/>
                <value v="8;1;Image input;9;Brick"/></option></options></defaultWidget>
                </paraminput></paraminputs></graph></package>''', encoding='utf-8')
            source = '''<package><dependencies><dependency><uid v="42"/><filename v="sbs://patterns.sbs"/>
                </dependency></dependencies><graph><identifier v="material"/><compNodes><compNode>
                <uid v="7"/><compImplementation><compInstance><path v="pkg:///tile?dependency=42"/>
                <parameters><parameter><name v="pattern"/><paramValue><constantValueInt32 v="VALUE"/>
                </paramValue></parameter><parameter><name v="randomseed"/><paramValue>
                <constantValueInt32 v="0"/></paramValue></parameter></parameters></compInstance>
                </compImplementation></compNode></compNodes></graph></package>'''
            package = directory / 'material.sbs'
            for value in ('0', '1'):
                package.write_text(source.replace('VALUE', value), encoding='utf-8')
                result = inspect_parameters(package, directory)
                self.assertEqual(result['checked'], 2)
                self.assertEqual(len(result['errors']), int(value == '0'))
                if result['errors']:
                    self.assertIn('tile (node 7).pattern=0: allowed: 1=Image input', result['errors'][0])

    def test_vector_type_and_editor_bounds(self):
        schema = ET.fromstring('''<paraminput><defaultValue><constantValueFloat2 v="1 1"/></defaultValue>
            <defaultWidget><name v="slider"/><options><option><name v="clamp"/><value v="0"/></option>
            <option><name v="max"/><value v="1"/></option></options></defaultWidget></paraminput>''')
        value = ET.fromstring('<constantValueFloat2 v="1 3.33"/>')
        self.assertIsNone(check_value(schema, value, 'size'))
        schema.find('.//option/value').set('v', '1')
        self.assertIn('max', check_value(schema, value, 'size'))
        for bad in ('1', '1 nan'):
            value.set('v', bad)
            self.assertIn('finite', check_value(schema, value, 'size'))
        for bad in ('0.2_5 1', '０ 1'):
            value.set('v', bad)
            self.assertIn('invalid', check_value(schema, value, 'size'))
