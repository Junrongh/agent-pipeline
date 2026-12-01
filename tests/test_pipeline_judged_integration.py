"""Judged pipeline with actual SAT builds and deterministic native CLI replies."""
from contextlib import ExitStack
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image

from pmg_agent.evaluator.config import OpenRubricConfig
from pmg_agent.paths import ROOT
from pmg_agent.pipeline import runner
from pmg_agent.pipeline.state import read
from pmg_agent.reports.pipeline_gallery import build as gallery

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
    def test_unavailable_keeps_feedback_source_and_selects_earlier_round(self):
        self.run_fixture()

    def test_compare_case_writes_directly_to_physical_directory(self):
        self.run_fixture(compare_group='sol')

    def run_fixture(self, compare_group=None):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copytree(ROOT / 'prompts', root / 'prompts')
            for name in ['config/llm.yaml', 'config/evaluator.yaml', 'config/designer.yaml', 'docs/PYSBS-GUIDE.md']:
                (root / name).parent.mkdir(exist_ok=True)
                shutil.copyfile(ROOT / name, root / name)
            (root / 'data').mkdir()
            reference = root / 'data/checker.png'
            Image.new('RGB', (512, 512), 'white').save(reference)
            self.verify_case(root, reference, 'smoke', compare_group=compare_group)
            if compare_group:
                self.assertFalse((root / 'output/versions').exists())

    def verify_case(self, root, reference, version, compare_group=None):
        real_toolchain(self)
        case_glob = (f'output/compare/evaluator/agent-create-{compare_group}/{reference.stem}'
                     if compare_group else f'output/versions/{version}/*/*/{reference.stem}')
        requests = []
        grades = iter([grade(False), {}, grade(True)])
        card = card_answer()
        checks = card['reference_card']['checks']
        checks.append({**checks[0], 'check_id': 'R02', 'target': 'Check density'})
        card['reference_card']['groups']['S1']['check_ids'].append('R02')
        judge_sessions = []

        def judge(agent, config, prompt, images, cwd, timeout, stdout, stderr, **kwargs):
            judge_sessions.append((cwd, [path.name for path in images]))
            self.assertEqual(len(images), 2)
            from pmg_agent.evaluator import open_rubric
            answer = next(grades)
            if answer:
                answer = {**card, **answer, 'phase': 'evaluate_dynamic', 'protocol_version': open_rubric.DYNAMIC_PROTOCOL}
            return native_response(stdout, f'judge-{len(judge_sessions)}', answer)

        def creator(agent, config, prompt, images, cwd, timeout, stdout, stderr, **kwargs):
            context = json.loads(prompt.split('Action inputs:\n', 1)[1].split('\n\n', 1)[0])
            requests.append(context)
            index = len(requests) - 1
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
            self.assertEqual(runner.run_pipeline(args), 1)
            case, = root.glob(case_glob)
            attempt = case / 'evidence/attempt-1'
            manifest, rounds = read(case / 'manifest.json'), read(attempt / 'rounds.json')
            self.assertEqual(manifest['validation']['visual']['status'], 'failed')
            self.assertEqual(manifest['validation']['compile']['status'], 'passed')
            self.assertEqual((rounds['final_round'], rounds['delivered_round'], rounds['delivered_build']), (2, 2, '003'))
            self.assertNotEqual((case / 'render.png').read_bytes(), (attempt / 'builds/001/render-rgb.png').read_bytes())
            self.assertEqual((case / 'render.png').read_bytes(), (attempt / 'builds/003/render-rgb.png').read_bytes())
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
            self.assertEqual(len(judge_sessions), 3)
            self.assertFalse((attempt / "card.json").exists())
            self.assertTrue((attempt / "builds/003/evaluation/card.json").is_file())
            self.assertIsNone(rounds["rounds"][-1]["review"]["versus_previous"])
            self.assertEqual(len(set(cwd for cwd, _ in judge_sessions)), len(judge_sessions))
            self.assertEqual(len(manifest['sessions']), 6)
            self.assertEqual(manifest['model_transport'], 'fixture')
            if compare_group is None:
                return gallery(root, version)


if __name__ == '__main__':
    import sys
    if sys.argv[1:] == ['--write-example']:
        print(JudgedLoop().verify_case(ROOT, ROOT / 'data/mini-test/0011.jpg', 'verification-fixture'))
    else:
        unittest.main()
