import importlib.util
import json
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import unquote

from pmg_agent.reports.pipeline_gallery import build
from pmg_agent.reports.trajectories import write_version


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.targets = []

    def handle_starttag(self, tag, attrs):
        self.targets.extend(v for k, v in attrs if k in {'href', 'src'})


def save(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj), encoding='utf-8')


class ArchiveGalleryTest(unittest.TestCase):
    def test_gallery_uses_archive_without_workspace_or_source_data(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            case = root / 'output/versions/v/codex/model/slate'
            archive = case / 'evidence/attempt-2'
            first, second = archive / 'builds/001', archive / 'builds/002'
            save(case / 'manifest.json', {'status': 'completed', 'images': {'reference': 'reference.png'},
                                         'run': {'attempts': 2}, 'validation': {'visual': {'status': 'failed'}}})
            save(archive / 'rounds.json',
                 {'delivered_build': '001', 'delivered_round': 0, 'final_round': 1,
                  'rounds': [{'round': 0, 'build': '001'},
                             {'round': 1, 'build': '002', 'based_on_round': 0, 'script_diff': 'rounds/round-1.diff',
                              'changes': [{'change': '<script>alert(2)</script>'}], 'stop_reason': 'round_limit'}]})
            for d in [first, second]:
                save(d / 'build.json', {'status': 'passed', 'build': d.name})
                (d / 'render-rgb.png').touch()
                (d / 'build.py').touch()
            save(archive / 'builds/003/build.json', {'status': 'failed', 'failed_step': 'compile', 'error': 'bad node'})
            save(archive / 'calls/001/call.json', {'id': '001', 'role': 'creator', 'action': 'draft', 'tokens': {'total': 99}})
            (archive / 'calls/001/secret.log').write_text('private-event', encoding='utf-8')
            save(archive / 'builds/001/evaluation/review.json', {'observations': [{'difference': '<unsafe>'}]})
            (archive / 'rounds').mkdir()
            (archive / 'rounds/round-1.diff').touch()
            for file in ['slate.sbs', 'reference.png', 'render.png']:
                (case / file).touch()
            index = build(root, 'v')
            detail = index.parent / 'cases/codex/model/slate.html'
            overview = index.read_text(encoding='utf-8')
            self.assertIn('Delivered round</dt><dd>0', overview)
            self.assertIn('Last round</dt><dd>1', overview)
            html = detail.read_text(encoding='utf-8')
            for value in ['round-1.diff', 'bad node', 'round_limit', '&lt;unsafe&gt;', '&lt;script&gt;', '>99</td>']:
                self.assertIn(value, html)
            for value in ['<script>', 'secret.log', 'private-event']:
                self.assertNotIn(value, html)
            for page in [detail, index]:
                links = Links()
                links.feed(page.read_text(encoding='utf-8'))
                for target in links.targets:
                    self.assertTrue((page.parent / unquote(target)).is_file(), target)
            with self.assertRaises(ValueError):
                build(root, '../outside')
            save(archive / 'builds.json', {'builds': [{'build': '001', 'status': 'passed'}]})
            save(archive / 'rounds.json', {'final_round': 1, 'delivered_round': 0, 'delivered_build': '001',
                                         'rounds': [{'round': 1, 'build': '002', 'review': {'status': 'unavailable'}}]})
            export, count = write_version(root, 'v', root / 'output/reports', None)
            self.assertEqual(count, 1)
            item, = json.loads((export / 'trajectories.json').read_text(encoding='utf8'))['cases']
            self.assertEqual(item['paths']['reference'], (case / 'reference.png').relative_to(root).as_posix())
            result, = item['attempts']
            self.assertEqual(result['builds'][0]['build'], '001')
            self.assertEqual(result['final']['delivered_build'], '001')
            self.assertIsNone(result['rounds'][0]['major'])

    def test_batch_rejects_duplicate_stems_and_numbers_attempts_from_evidence(self):
        script = Path(__file__).resolve().parents[1] / 'scripts/pipeline_batch.py'
        spec = importlib.util.spec_from_file_location('pipeline_batch', script)
        batch = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(batch)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / 'data'
            data.mkdir()
            (data / 'a.png').touch()
            (data / 'a.jpg').touch()
            (data / 'b.png').touch()
            with self.assertRaises(ValueError):
                batch.references(root, data, 'a', None)
            self.assertEqual(batch.references(root, data, 'b', None), [Path('data/b.png')])
            (root / 'case/evidence/attempt-2').mkdir(parents=True)
            self.assertEqual(batch.next_attempt(root / 'case'), 3)
