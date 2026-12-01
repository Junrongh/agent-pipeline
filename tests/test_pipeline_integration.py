"""Exercise the full material toolchain locally, without starting a paid model session."""
from importlib.util import find_spec
from difflib import unified_diff
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image

from pmg_agent.paths import ROOT
from pmg_agent.pipeline import runner
from pmg_agent.pipeline.stages import build_candidate, publish_delivery
from pmg_agent.reports.pipeline_gallery import build as gallery
from pmg_agent.sbs.tools import load_toolchain


MATERIAL = """from pysbs import sbsenum
from pmg_agent.sbs_build import new_document
ctx, document, graph = new_document()
pattern = graph.createCompInstanceNodeFromPath(document, 'sbs://pattern_checker_1.sbs/checker_1',
                                              aGUIPos=[0, 0, 0], aParameters={'Tiling': 3})
output = graph.createOutputNode(aIdentifier='basecolor', aGUIPos=[300, 0, 0], aUsages={
    sbsenum.UsageEnum.BASECOLOR: {sbsenum.UsageDataEnum.COMPONENTS: sbsenum.ComponentsEnum.RGBA}})
graph.connectNodes(aLeftNode=pattern, aRightNode=output)
document.writeDoc()
"""


def real_toolchain(test):
    if find_spec('pysbs') is None:
        test.skipTest('requires local SAT PySBS Python wheel')
    try:
        return load_toolchain()
    except FileNotFoundError as error:
        test.skipTest(str(error))


def script_diff(base, revised):
    return ''.join(unified_diff(base.splitlines(keepends=True), revised.splitlines(keepends=True),
                                fromfile='a/build.py', tofile='b/build.py'))


class RealBuildIntegrationTest(unittest.TestCase):
    def test_exposed_blur_default_survives_library_widget(self):
        toolchain = real_toolchain(self)
        expose = """from pmg_agent.sbs_build import expose_parameter
blur = graph.createCompInstanceNodeFromPath(document, 'sbs://blur_hq.sbs/blur_hq_grayscale',
                                           aParameters={'Intensity': 0.12})
graph.connectNodes(aLeftNode=pattern, aRightNode=blur, aRightNodeInput='Source')
expose_parameter(document, graph, blur, 'Intensity', 0.12)
graph.connectNodes(aLeftNode=blur, aRightNode=output)"""
        source = MATERIAL.replace('graph.connectNodes(aLeftNode=pattern, aRightNode=output)', expose)
        with TemporaryDirectory() as tmp:
            script = Path(tmp) / 'candidate.py'
            script.write_text(source, encoding='utf-8')
            result = build_candidate(Path(tmp), '001', script, 'checker', toolchain)
            self.assertEqual(result['status'], 'passed', result.get('error'))
            self.assertEqual(result['steps']['parameters']['exposed_defaults'][0]['actual'], 0.12)
            drift = "graph.getInputParameter('Intensity').setDefaultValue(10)"
            script.write_text(source.replace('document.writeDoc()', drift + '\ndocument.writeDoc()'), encoding='utf-8')
            failed = build_candidate(Path(tmp), '002', script, 'checker', toolchain)
            self.assertEqual(failed['failed_step'], 'parameters')
            self.assertNotIn('compile', failed['steps'])

    def test_recover_build_and_certify_delivery(self):
        toolchain = real_toolchain(self)
        with TemporaryDirectory() as tmp:
            case = Path(tmp) / 'case'
            attempt = case / 'evidence/attempt-1'
            attempt.mkdir(parents=True)
            Image.new('RGB', (64, 64), 'white').save(case / 'reference.png')
            script = Path(tmp) / 'candidate.py'
            script.write_text("raise ValueError('diagnostic sample')\n", encoding='utf-8')
            failed = build_candidate(attempt, '001', script, 'checker', toolchain)
            self.assertEqual(failed['failed_step'], 'script')
            self.assertIsNone(failed['round'])
            script.write_text(MATERIAL, encoding='utf-8')
            ok = build_candidate(attempt, '002', script, 'checker', toolchain)
            self.assertEqual(ok['status'], 'passed', ok.get('error'))
            self.assertEqual(ok['round'], 0)
            self.assertEqual(build_candidate(attempt, '002', script, 'checker', toolchain), ok)
            self.assertEqual(build_candidate(attempt, '003', script, 'checker', toolchain)['repeat_of'], '002')
            certified = publish_delivery(case, attempt, 'checker', '002', toolchain)
            self.assertEqual(certified['status'], 'passed', certified)
            self.assertTrue((case / 'checker.sbs').is_file())
            with Image.open(case / 'render.png') as png:
                self.assertEqual((png.mode, png.size), ('RGB', (512, 512)))
            self.assertEqual(json.loads((attempt / 'material/render.json').read_text())['build'], '002')

    def test_codex_self_resumes_after_render_then_revises(self):
        self._exercise_revisions(disable_preview=False)

    def test_codex_self_can_disable_node_previews(self):
        self._exercise_revisions(disable_preview=True)

    def test_continuous_repairs_failed_build_and_revises_reviewed_build(self):
        self._exercise_revisions(disable_preview=False, continuous=True)

    def test_resume_historical_continuous_snapshot_keeps_unified_diff(self):
        self._exercise_revisions(disable_preview=True, continuous=True, historical=True)

    def _exercise_revisions(self, disable_preview, continuous=False, historical=False):
        real_toolchain(self)
        responses = []
        observed = []
        change = {'module': 'Pattern', 'kind': 'add_module', 'description': 'Create editable checks', 'suggestion': None}
        work = {'summary': 'Author a procedural checker pattern.', 'changes': [change], 'addressed': []}
        broken = 'raise RuntimeError("synthetic build failure")\n'
        responses.append({**work, 'script': broken})
        responses.append({**work, 'diff': script_diff(broken, MATERIAL)})
        review = {'observations': [{'id': 'r0-d0', 'aspect': 'structure', 'severity': 'major', 'where': 'board',
                                    'reference': 'eight cells', 'render': 'six cells'}], 'versus_previous': None,
                  'decision': 'continue', 'stop_reason': None, 'next': [{'id': 'r0-s0', 'targets': ['r0-d0'],
                    'action': 'tune_parameters', 'module': 'Pattern', 'change': 'Increase tiling',
                    'expected_effect': 'Smaller checks'}]}
        responses.append(review)
        responses.append({**work, 'diff': script_diff(MATERIAL, MATERIAL.replace("'Tiling': 3", "'Tiling': 4")),
                          'changes': [{**change, 'suggestion': 'r0-s0', 'kind': 'tune_parameters'}],
                          'addressed': [{'suggestion': 'r0-s0', 'status': 'done', 'note': 'Increase tiling'}]})
        responses.append({'observations': [], 'versus_previous': {'overall': 'better', 'improved': ['Cell size'],
                                                                   'regressions': []},
                          'decision': 'stop', 'stop_reason': 'matches', 'next': []})

        def model(agent, config, prompt, images, directory, timeout, stdout, stderr, **options):
            i = len(observed)
            observed.append(([p.name for p in images], directory, prompt))
            session = f'fake-session-{i}'
            if continuous and i in (1, 3):
                session = config['_resume_creator']
            if continuous and not historical and i in (1, 3):
                from pmg_agent.pipeline.catalog import query
                path = directory / 'build.py'
                old, new = (broken, MATERIAL) if i == 1 else ("'Tiling': 3", "'Tiling': 4")
                self.assertEqual(path.read_text(), broken if i == 1 else MATERIAL)
                query({'edit_build': str(path), 'images': {}, 'catalog': True}, 'edit_build',
                      {'old_text': old, 'new_text': new})
                responses[i].pop('diff')
            elif i in (2, 4):
                self.assertNotIn('_resume_creator', config)
                self.assertNotIn('_workspace_edit', config)
            for event in [{'type': 'thread.started', 'thread_id': session}, {'type': 'turn.started'},
                          {'type': 'item.completed', 'item': {'type': 'agent_message',
                                                              'text': json.dumps(responses[i])}},
                          {'type': 'turn.completed'}]:
                print(json.dumps(event), file=stdout)
            return 0

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            if continuous:
                shutil.copytree(ROOT / 'prompts', root / 'prompts')
            for name in ['config/llm.yaml', 'config/evaluator.yaml', 'config/designer.yaml', 'docs/PYSBS-GUIDE.md']:
                target = root / name
                target.parent.mkdir(exist_ok=True)
                shutil.copyfile(ROOT / name, target)
            (root / 'data').mkdir()
            reference = root / 'data/checker.png'
            Image.new('RGB', (64, 64), 'white').save(reference)
            args = SimpleNamespace(reference=reference, prompt='create checks', prompt_file=None, agent='codex',
                                   config=Path('config/llm.yaml'), output_version='smoke', attempt=1, evaluator=0,
                                   max_rounds=2, max_calls=8, max_repairs=2, call_retries=0, timeout_seconds=120,
                                   preview_prompt=False, resume=False, usage_pricing=ROOT / 'config/model-pricing.json')
            with patch.object(runner, 'ROOT', root), patch.object(runner, 'cli_version', return_value='test'), \
                    patch('pmg_agent.pipeline.calls.launch_session', side_effect=model):
                args.no_node_preview = disable_preview
                args.creator_experiment = 'continuous' if continuous else 'fresh-per-call'
                if historical:
                    with patch.object(runner.Attempt, 'creator', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                        runner.run_pipeline(args)
                    snapshot, = (root / 'output').rglob('config.snapshot.json')
                    old = json.loads(snapshot.read_text())
                    del old['edit_protocol']
                    old['assets'] = {k: v for k, v in old['assets'].items() if not k.endswith('.workspace.txt')}
                    snapshot.write_text(json.dumps(old))
                    args.resume = True
                with patch.object(runner.Attempt, 'review', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                    runner.run_pipeline(args)
                attempt, = (root / 'output/versions/smoke').glob('*/*/checker/evidence/attempt-1')
                state = json.loads((attempt / 'state.json').read_text())
                self.assertEqual((state['phase'], state['build']), ('review', '002'))
                self.assertEqual(len(observed), 2)
                args.resume = True
                args.creator_experiment = None  # Resume inherits the archived strategy, not today's default.
                args.no_node_preview = False  # Resume uses the attempt's saved preview setting.
                self.assertEqual(runner.run_pipeline(args), 0)
                self.assertEqual(runner.run_pipeline(args), 0)
            case = attempt.parent.parent
            self.assertEqual(len(observed), 5)
            self.assertEqual(len({directory for _, directory, _ in observed}), 5)
            self.assertEqual([len(imgs) for imgs, _, _ in observed], [1, 1, 2, 2, 3])
            self.assertEqual(observed[3][0], ['reference.png', 'current_render.png'])
            self.assertIn('synthetic build failure', observed[1][2])
            self.assertIn('r0-s0', observed[3][2])
            self.assertEqual(['Available output IDs, node types, and upstream output IDs by input socket:' in prompt for _, _, prompt in observed],
                             [False, False, False, not disable_preview, False])
            rounds = json.loads((attempt / 'rounds.json').read_text())
            self.assertEqual([row['build'] for row in rounds['rounds']], ['002', '003'])
            self.assertEqual((rounds['delivered_round'], rounds['final_round']), (1, 1))
            manifest = json.loads((case / 'manifest.json').read_text())
            self.assertEqual(manifest['validation']['visual']['status'], 'passed')
            self.assertEqual(len(manifest['sessions']), 5)
            self.assertTrue((case / 'checker.sbs').is_file() and (case / 'comparison.png').is_file())
            shutil.rmtree(root / '.runtime', ignore_errors=True)
            self.assertTrue(gallery(root, 'smoke').is_file())
