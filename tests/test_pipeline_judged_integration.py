"""Judged pipeline with deterministic native replies and real or stubbed SAT commands."""
from contextlib import ExitStack
import json
from pathlib import Path
import re
import shutil
import sys
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image

from pmg_agent.__main__ import main
from pmg_agent.evaluator.config import OpenRubricConfig
from pmg_agent.paths import ROOT
from pmg_agent.pipeline import runner
from pmg_agent.pipeline.state import read
from pmg_agent.reports.pipeline_gallery import build as gallery
from pmg_agent.sbs import tools as sbs

if __package__:
    from .test_pipeline_integration import MATERIAL, real_toolchain, script_diff
    from .test_pipeline_stages import base_answer, card_answer
else:
    from test_pipeline_integration import MATERIAL, real_toolchain, script_diff
    from test_pipeline_stages import base_answer, card_answer


def grade(both_differ):
    checks = []
    for check_id in ['R01', 'R02']:
        check = {'check_id': check_id, 'status': 'match'}
        if check_id == 'R01' or both_differ:
            check.update(status='difference', candidate_evidence='Wide lines', comparison='Spacing too large',
                         inspection_scope='Whole tile', suggestion='Reduce spacing', related_check_ids=[],
                         evidence='sufficient', severity='major', severity_reason='The main spacing is changed')
        checks.append(check)
    summaries = dict.fromkeys(('structure', 'color', 'detail'), 'Repeating lines')
    return {**base_answer('evaluate_frozen'), 'evaluations': checks,
            'layer_summaries': summaries, 'render_analysis': summaries}


def native_response(out, session_id, answer):
    print(json.dumps({'type': 'thread.started', 'thread_id': session_id}), file=out)
    print(json.dumps({'type': 'turn.started'}), file=out)
    print(json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message',
                                                         'text': json.dumps(answer)}}), file=out)
    print(json.dumps({'type': 'turn.completed'}), file=out)
    return 0


class JudgedLoop(unittest.TestCase):
    def test_dynamic_unavailable_keeps_feedback_source_and_delivers_latest_valid(self):
        self.run_fixture()

    def test_compare_case_writes_directly_to_physical_directory(self):
        self.run_fixture(compare_group='sol')

    def test_frozen_card_runs_in_parallel_and_delivers_best_round(self):
        self.run_fixture(card_selection='frozen', stub_sat=True)

    def test_dynamic_latest_valid_with_stubbed_sat(self):
        self.run_fixture(stub_sat=True)

    def stub_sat(self, patches, root):
        def run_script(toolchain, script, directory, package, *, environment):
            tiling = re.search(r"'Tiling': (\d+)", script.read_text(encoding='utf-8-sig'))[1]
            package.write_text(f'<package tiling="{tiling}"><content><graph><identifier v="checker"/>'
                               '<graphOutputs><graphoutput><identifier v="basecolor"/>'
                               '<usages><usage><name v="baseColor"/></usage></usages></graphoutput>'
                               '</graphOutputs></graph></content></package>', encoding='utf-8')
            return {'exit_code': 0}

        def render(toolchain, package, directory, graph, output):
            tiling = int(re.search(r'tiling="(\d+)"', package.read_text(encoding='utf-8'))[1])
            png = directory / 'render.png'
            Image.new('RGB', (512, 512), (tiling * 30, 0, 0)).save(png)
            return {'exit_code': 0}, png

        toolchain = sbs.Toolchain((str(root / 'cooker'),), ('render',), root, 5)
        patches.enter_context(patch.object(runner, 'load_toolchain', return_value=toolchain))
        patches.enter_context(patch.object(runner.importlib.util, 'find_spec', return_value=object()))
        patches.enter_context(patch.object(sbs, 'run_script', side_effect=run_script))
        patches.enter_context(patch.object(sbs, 'cook', side_effect=lambda tools, package, cwd: ({'exit_code': 0}, package)))
        patches.enter_context(patch.object(sbs, 'render', side_effect=render))

    def run_fixture(self, compare_group=None, *, card_selection=None, stub_sat=False):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copytree(ROOT / 'prompts', root / 'prompts')
            for name in ['config/llm.yaml', 'config/evaluator.yaml', 'config/designer.yaml', 'docs/PYSBS-GUIDE.md']:
                (root / name).parent.mkdir(exist_ok=True)
                shutil.copyfile(ROOT / name, root / name)
            (root / 'data').mkdir()
            reference = root / 'data/checker.png'
            Image.new('RGB', (512, 512), 'white').save(reference)
            self.verify_case(root, reference, 'smoke', compare_group=compare_group,
                             card_selection=card_selection, stub_sat=stub_sat)
            if compare_group:
                self.assertFalse((root / 'output/versions').exists())

    def verify_case(self, root, reference, version, compare_group=None, *, card_selection=None, stub_sat=False):
        if not stub_sat:
            real_toolchain(self)
        frozen = card_selection == 'frozen'
        case_glob = (f'output/compare/evaluator/agent-create-{compare_group}/{reference.stem}'
                     if compare_group else f'output/versions/{version}/*/*/{reference.stem}')
        requests = []
        grades = iter([grade(False), {}, grade(True)])
        card = card_answer()
        checks = card['reference_card']['checks']
        checks.append({**checks[0], 'check_id': 'R02', 'target': 'Check density'})
        card['reference_card']['groups']['S1']['check_ids'].append('R02')
        judge_sessions = []
        card_started, draft_started = Event(), Event()

        def judge(agent, config, prompt, images, cwd, timeout, stdout, stderr, **kwargs):
            judge_sessions.append((cwd, [path.name for path in images]))
            if len(images) == 1:
                self.assertTrue(frozen)
                card_started.set()
                self.assertTrue(draft_started.wait(5), 'draft did not start while preparing the card')
                return native_response(stdout, 'card-1', card)
            self.assertEqual(len(images), 2)
            from pmg_agent.evaluator import open_rubric
            answer = next(grades)
            if answer and not frozen:
                answer = {**card, **answer, 'phase': 'evaluate_dynamic', 'protocol_version': open_rubric.DYNAMIC_PROTOCOL}
            return native_response(stdout, f'judge-{len(judge_sessions)}', answer)

        def creator(agent, config, prompt, images, cwd, timeout, stdout, stderr, **kwargs):
            context = json.loads(prompt.split('Action inputs:\n', 1)[1].split('\n\n', 1)[0])
            requests.append(context)
            index = len(requests) - 1
            if frozen and index == 0:
                draft_started.set()
                self.assertTrue(card_started.wait(5), 'card preparation did not start during draft')
            names = ['reference.png', 'current_render.png'] if index else ['reference.png']
            if index >= 2:
                names.append('previous_render.png')
            self.assertEqual([image.name for image in images], names)
            self.assertEqual(images[0].read_bytes(), reference.read_bytes())
            if index:
                build, = root.glob(f'{case_glob}/evidence/attempt-1/builds/{context["base_build"]}')
                self.assertEqual(images[1].read_bytes(), (build / 'render-rgb.png').read_bytes())
                self.assertIn((build / 'build.py').read_bytes().decode('utf-8-sig'), prompt)
            if index >= 2:
                history = context['previous_revision']
                source, = root.glob(f'{case_glob}/evidence/attempt-1/builds/{history["source_build"]}')
                self.assertEqual(images[2].read_bytes(), (source / 'render-rgb.png').read_bytes())
                self.assertEqual(history['result_build'], context['base_build'])
                self.assertEqual(history['intent']['summary'], 'Adjust checker density')
                self.assertEqual(history['intent']['base_build'], history['source_build'])
            else:
                self.assertNotIn('previous_revision', context)
            suggestion = None if index == 0 else 'r0-e1'
            self.assertEqual([x['id'] for x in context['expected']], [suggestion] if suggestion else [], context)
            work = {'summary': 'Adjust checker density', 'script': MATERIAL.replace("'Tiling': 3", f"'Tiling': {index + 3}"),
                    'changes': [{'module': 'Pattern', 'kind': 'tune_parameters', 'description': f'Density {index+3}',
                                 'suggestion': suggestion}], 'addressed': []}
            if suggestion:
                from pmg_agent.pipeline.catalog import query
                self.assertEqual(config['_resume_creator'], 'creator-0')
                self.assertEqual(config['_preview_package'], str(next(build.glob('*.sbs')).resolve()))
                self.assertIn('preview_node(output_id)', prompt)
                query({'catalog': True, 'images': {}, 'edit_build': str(cwd / 'build.py')}, 'edit_build',
                      {'old_text': (build / 'build.py').read_text(), 'new_text': work.pop('script')})
                work['addressed'].append({'suggestion': suggestion, 'status': 'partial', 'note': 'Density adjusted'})
            return native_response(stdout, 'creator-0', work)

        with ExitStack() as patches:
            if stub_sat:
                self.stub_sat(patches, root)
            args = SimpleNamespace(reference=reference, prompt='create checks', prompt_file=None, agent='codex',
                                   config=Path('config/llm.yaml'), output_version=version, compare_group=compare_group,
                                   attempt=1, evaluator=1,
                                   max_rounds=2, max_calls=8, max_repairs=2, call_retries=0, timeout_seconds=120,
                                   preview_prompt=False, resume=False, usage_pricing=ROOT / 'config/model-pricing.json')
            patches.enter_context(patch.object(runner, 'ROOT', root))
            patches.enter_context(patch.object(runner, 'cli_version', return_value='fixture-transport'))
            original_manifest = runner.new_manifest
            def marked_manifest(*args):
                return {**original_manifest(*args), 'model_transport': 'fixture'}
            patches.enter_context(patch.object(runner, 'new_manifest', side_effect=marked_manifest))
            settings = OpenRubricConfig(max_retries=0, card_store=root / 'output/evaluator' / version / 'fixture-cards')
            patches.enter_context(patch.object(runner.evaluator_config, 'load',
                                               return_value=SimpleNamespace(open_rubric=settings)))
            patches.enter_context(patch('pmg_agent.pipeline.calls.launch_session', side_effect=creator))
            patches.enter_context(patch.object(runner, 'launch_session', side_effect=judge))
            if card_selection:
                command = ['pmg_agent', 'run', 'codex', '--reference', str(reference), '--prompt', args.prompt,
                           '--evaluator', '1', '--card-selection', card_selection, '--output-version', version,
                           '--config', str(args.config), '--max-rounds', '2', '--call-retries', '0']
                with patch.object(sys, 'argv', command):
                    self.assertEqual(main(), 1)
            else:
                self.assertEqual(runner.run_pipeline(args), 1)
            case, = root.glob(case_glob)
            attempt = case / 'evidence/attempt-1'
            manifest, rounds = read(case / 'manifest.json'), read(attempt / 'rounds.json')
            self.assertEqual(manifest['validation']['visual']['status'], 'failed')
            self.assertEqual(manifest['validation']['compile']['status'], 'passed')
            delivered_round, delivered_build = (0, '001') if frozen else (2, '003')
            self.assertEqual((rounds['final_round'], rounds['delivered_round'], rounds['delivered_build']),
                             (2, delivered_round, delivered_build))
            rendered = (case / 'render.png').read_bytes()
            self.assertEqual(rendered, (attempt / f'builds/{delivered_build}/render-rgb.png').read_bytes())
            self.assertNotEqual(rendered, (attempt / 'builds/002/render-rgb.png').read_bytes())
            self.assertEqual([r['review']['status'] for r in rounds['rounds']], ['ok', 'unavailable', 'ok'])
            self.assertEqual(rounds['rounds'][-1]['stop_reason'], 'round_limit')
            self.assertEqual(requests[-1]['base_build'], '002')
            self.assertEqual(requests[-1]['feedback']['source_build'], '001')
            self.assertEqual(requests[-1]['feedback']['review']['status'], 'unavailable')
            colour = requests[-1]['feedback']['color_metrics']
            self.assertNotIn('status', colour)
            self.assertNotIn('build', colour)
            self.assertNotIn('round', colour)
            self.assertEqual([r['sigma_px'] for r in colour['texture']['scales']], [1, 4, 16])
            self.assertEqual(colour['texture']['versus_previous']['build'], '001')
            self.assertEqual(colour['versus_previous']['build'], '001')
            archived_colour = read(attempt / 'builds/002/color-metrics.json')
            self.assertEqual(archived_colour['status'], 'ok')
            self.assertEqual(archived_colour['build'], '002')
            self.assertEqual(archived_colour, rounds['rounds'][1]['color_metrics'])
            for key in ('interpretation', 'version', 'reference_sha256', 'render_sha256'):
                self.assertIn(key, archived_colour)
                self.assertNotIn(key, colour)
            for key, value in archived_colour['values'].items():
                self.assertEqual(colour['values'][key], float(format(value, '.4g')))
            for key, value in archived_colour['versus_previous']['delta'].items():
                self.assertEqual(colour['versus_previous']['delta'][key], float(format(value, '.4g')))
            self.assertEqual([x['id'] for x in requests[-1]['expected']], ['r0-e1'])
            self.assertEqual(len(judge_sessions), 4 if frozen else 3)
            evaluator = manifest['run']['evaluator']
            self.assertEqual(evaluator['card_selection'], 'frozen' if frozen else 'dynamic')
            previous = rounds['rounds'][-1]['review']['versus_previous']
            if frozen:
                self.assertEqual(evaluator['delivery_selection'], 'fixed_card_rank')
                path = attempt / 'card.json'
                self.assertEqual(root / evaluator['card'], path)
                self.assertEqual(evaluator['rubric_sha256'], read(path)['frozen_sha256'])
                self.assertEqual((previous['against_round'], previous['overall'], previous['regressions']),
                                 (0, 'worse', ['R02']))
            else:
                self.assertEqual(evaluator['delivery_selection'], 'latest_valid')
                self.assertFalse((attempt / 'card.json').exists())
                self.assertTrue((attempt / 'builds/003/evaluation/card.json').is_file())
                self.assertIsNone(previous)
            self.assertEqual(len(set(cwd for cwd, _ in judge_sessions)), len(judge_sessions))
            self.assertEqual(len(manifest['sessions']), 7 if frozen else 6)
            self.assertEqual(manifest['model_transport'], 'fixture')
            if compare_group is None:
                index = gallery(root, version)
                detail, = (index.parent / 'cases').rglob(f'{case.name}.html')
                html = detail.read_text(encoding='utf-8')
                self.assertIn(f'Card selection</dt><dd>{evaluator["card_selection"]}', html)
                self.assertIn('Frozen reference card' if frozen else 'Round card', html)
                return index


if __name__ == '__main__':
    if sys.argv[1:] == ['--write-example']:
        print(JudgedLoop().verify_case(ROOT, ROOT / 'data/mini-test/0011.jpg', 'verification-fixture'))
    else:
        unittest.main()
