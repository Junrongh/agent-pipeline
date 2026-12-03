from pathlib import Path
from contextlib import ExitStack
from types import SimpleNamespace
import json
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pmg_agent.pipeline import runner
from pmg_agent.pipeline import calls
from pmg_agent.pipeline.state import read, write
from pmg_agent.task.delivery import digest


class RecoveryTests(unittest.TestCase):
    def test_attempt_fingerprint_tracks_only_active_prompt_families(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            paths = ['config/agents.yaml', 'config/evaluator.yaml', 'config/designer.yaml',
                     'docs/PYSBS-GUIDE.md', 'reference.png', 'prompts/creator/protocols/workspace-edit.md',
                     'prompts/shared/images.txt', 'prompts/review/self-review.md',
                     'prompts/visual-evaluator/common.md', 'prompts/category-evaluator/system.txt',
                     'prompts/tasks/material-brief.md']
            paths += [f'prompts/visual-evaluator/{name}' for name in
                      ('rubric.md', 'reference-card.md', 'evaluate-candidate.md', 'evaluate-dynamic.md')]
            for name in paths:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(name)
            (root / 'config/evaluator.yaml').write_text('open_rubric: {}\n')
            args = SimpleNamespace(config='config/agents.yaml', agent='codex', attempt=1, evaluator=False,
                                   max_rounds=2, max_calls=5, max_repairs=1, call_retries=0, timeout_seconds=60)
            config = {'openai': {'provider': 'test'}}
            with patch.object(runner, 'ROOT', root):
                def fingerprint(mode=None):
                    return runner._fingerprint(args, root / 'reference.png', 'brief', config, 'model', 'v',
                                               card_selection=mode)
                before = fingerprint()
                (root / 'prompts/category-evaluator/system.txt').write_text('unrelated change')
                self.assertEqual(before, fingerprint())
                (root / 'prompts/review/self-review.md').write_text('self review change')
                self.assertNotEqual(before, fingerprint())
                args.evaluator = True
                judged = fingerprint('dynamic')
                self.assertNotIn('prompts/review/self-review.md', judged['assets'])
                self.assertIn('prompts/visual-evaluator/common.md', judged['assets'])
                self.assertIn('prompts/creator/protocols/workspace-edit.md', judged['assets'])
                self.assertNotIn('prompts/tasks/material-brief.md', judged['assets'])
                for mode, templates, unused in [
                    ('dynamic', {'evaluate-dynamic.md'}, 'reference-card.md'),
                    ('frozen', {'reference-card.md', 'evaluate-candidate.md'}, 'evaluate-dynamic.md'),
                ]:
                    with self.subTest(mode=mode):
                        before = fingerprint(mode)
                        active = {Path(name).name for name in before['assets'] if name.startswith('prompts/visual-evaluator/')}
                        self.assertEqual(active, {'common.md', 'rubric.md'} | templates)
                        (root / 'prompts/visual-evaluator' / unused).write_text(f'unused by {mode}')
                        self.assertEqual(before, fingerprint(mode))
                        (root / 'prompts/visual-evaluator/common.md').write_text(f'used by {mode}')
                        self.assertNotEqual(before, fingerprint(mode))

    def exercise_resume(self, mode, *, legacy_key=None, old_assets=False, explicit=None, change_active=False):
        with TemporaryDirectory() as folder, ExitStack() as stack:
            root = Path(folder)
            reference = root / 'input.png'
            reference.write_bytes(b'image')
            case = root / 'output/versions/v/codex/model/input'
            attempt = case / 'evidence/attempt-1'
            args = SimpleNamespace(reference=reference, prompt='brief', prompt_file=None, config='agents.yaml',
                                   agent='codex', output_version='v', evaluator=1, preview_prompt=False,
                                   resume=True, attempt=1, usage_pricing=None, card_selection=explicit,
                                   max_rounds=2, max_calls=5, max_repairs=1, call_retries=0, timeout_seconds=60)
            config = {'openai': {'provider': 'fixture', 'model': 'model'}}
            yaml_path = root / 'config/evaluator.yaml'
            for name in ('agents.yaml', 'docs/PYSBS-GUIDE.md', 'config/designer.yaml',
                         'prompts/visual-evaluator/common.md', 'prompts/visual-evaluator/rubric.md',
                         'prompts/visual-evaluator/evaluate-dynamic.md', 'prompts/visual-evaluator/reference-card.md',
                         'prompts/visual-evaluator/evaluate-candidate.md'):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(name, encoding='utf-8')
            yaml_path.write_text('open_rubric:\n  match_mode: texture\n', encoding='utf-8')
            stack.enter_context(patch.object(runner, 'ROOT', root))
            snapshot = runner._fingerprint(args, reference, 'brief', config, 'model', 'v', card_selection=mode)
            snapshot.update(cli_version=None, node_preview=True)
            if legacy_key == 'missing':
                snapshot.pop('card_selection')
            elif legacy_key == 'null':
                snapshot['card_selection'] = None
            if old_assets:
                snapshot['assets']['config/evaluator.yaml'] = digest(yaml_path)
                for path in (root / 'prompts/visual-evaluator').glob('*.md'):
                    snapshot['assets'][path.relative_to(root).as_posix()] = digest(path)
            write(attempt / 'config.snapshot.json', snapshot)
            write(attempt / 'state.json', {'phase': 'delivery', 'started_at': runner.now()})
            default = 'dynamic' if mode == 'frozen' else 'frozen'
            with yaml_path.open('a', encoding='utf-8') as stream:
                stream.write(f'  card_selection: {default}\n')
            edited = 'common.md' if change_active else ('evaluate-dynamic.md' if mode == 'frozen' else 'reference-card.md')
            (root / 'prompts/visual-evaluator' / edited).write_text('changed', encoding='utf-8')
            for name, value in {'read_input': (reference, 'brief'), 'load_config': config, 'case_directory': case,
                                'load_toolchain': None, 'summarize_calls': [], 'clean_calls': None}.items():
                stack.enter_context(patch.object(runner, name, return_value=value))
            stack.enter_context(patch.object(runner.evaluator_config, 'load',
                                             return_value=SimpleNamespace(open_rubric=SimpleNamespace(card_selection=default))))
            stack.enter_context(patch.object(runner.importlib.util, 'find_spec', return_value=object()))
            prepare = stack.enter_context(patch.object(runner, 'prepare_card', return_value={'fixture': True}))

            def deliver(task, manifest):
                self.assertEqual(task.snap['card_selection'], mode)
                if mode == 'frozen':
                    self.assertEqual(task.card_future.result(), {'fixture': True})
                manifest.update(status='failed', delivered_build='001')

            stack.enter_context(patch.object(runner.Attempt, 'deliver', autospec=True, side_effect=deliver))
            if explicit is not None and explicit != mode:
                with self.assertRaisesRegex(ValueError, f'--card-selection {explicit} conflicts with saved mode'):
                    runner.run_pipeline(args)
            elif change_active:
                with self.assertRaisesRegex(ValueError, 'templates changed'):
                    runner.run_pipeline(args)
            else:
                self.assertEqual(runner.run_pipeline(args), 1)
                self.assertEqual(read(attempt / 'state.json')['phase'], 'done')
                self.assertEqual(prepare.call_count, int(mode == 'frozen'))
                self.assertEqual(read(attempt / 'config.snapshot.json'), snapshot)

    def test_resume_legacy_judged_snapshot_as_frozen(self):
        for key in ('missing', 'null'):
            with self.subTest(key=key):
                self.exercise_resume('frozen', legacy_key=key, old_assets=True)

    def test_resume_inherits_mode_despite_config_default(self):
        for mode in ('dynamic', 'frozen'):
            with self.subTest(mode=mode):
                self.exercise_resume(mode)

    def test_resume_inherits_old_dynamic_snapshot_mode(self):
        self.exercise_resume('dynamic', old_assets=True)

    def test_resume_rejects_conflicting_mode(self):
        self.exercise_resume('frozen', legacy_key='missing', old_assets=True, explicit='dynamic')

    def test_resume_rejects_changed_active_template(self):
        self.exercise_resume('frozen', legacy_key='missing', old_assets=True, change_active=True)

    def test_creator_failure_does_not_wait_for_background_card(self):
        with TemporaryDirectory() as folder, ExitStack() as stack:
            root = Path(folder)
            reference = root / 'input.png'
            reference.write_bytes(b'image')
            case = root / 'case'
            args = SimpleNamespace(reference=reference, prompt='brief', prompt_file=None, config='agents.yaml',
                                   agent='codex', output_version='v', evaluator=True, preview_prompt=False,
                                   resume=False, attempt=1, usage_pricing=None, card_selection='frozen')
            snapshot = {'input': {'path': 'input.png'}, 'agent': 'codex', 'judged': True, 'model': 'test',
                        'card_selection': 'frozen'}
            replacements = {'ROOT': root, 'read_input': (reference, 'brief'),
                            'load_config': {'openai': {'model': 'test'}}, 'case_directory': case,
                            '_fingerprint': snapshot, '_provenance': {}, 'load_toolchain': None,
                            'new_manifest': {'images': {'reference': 'reference.png'}, 'run': {}},
                            'summarize_calls': []}
            for name, value in replacements.items():
                stack.enter_context(patch.object(runner, name, value) if name == 'ROOT'
                                    else patch.object(runner, name, return_value=value))
            stack.enter_context(patch.object(runner.importlib.util, 'find_spec', return_value=object()))
            stack.enter_context(patch.object(runner, 'Draft202012Validator'))
            stack.enter_context(patch.object(runner, 'read', return_value={}))
            attempt = stack.enter_context(patch.object(runner, 'Attempt')).return_value
            attempt.creator.side_effect = RuntimeError('creator failed')
            pool = stack.enter_context(patch.object(runner, 'ThreadPoolExecutor')).return_value
            with self.assertRaisesRegex(RuntimeError, 'creator failed'):
                runner.run_pipeline(args)
            pool.submit.assert_called_once()
            pool.shutdown.assert_called_once_with(wait=False, cancel_futures=True)

    def test_self_delivery_uses_history_on_regression_or_nonacceptance(self):
        task = runner.Attempt.__new__(runner.Attempt)
        task.snap = {'judged': False}
        first = {'round': 0, 'build': '001', 'stop_reason': None,
                 'review': {'observations': [{'severity': 'minor'}], 'versus_previous': None}}
        last = {'round': 1, 'build': '002', 'stop_reason': 'round_limit',
                'review': {'observations': [{'severity': 'major'}], 'versus_previous': {'overall': 'worse'}}}
        task.s = {'rounds': [first, last]}
        self.assertEqual(task.delivery_candidates(), [first])
        last['stop_reason'] = 'only_minor_differences'
        last['review']['observations'] = [{'severity': 'minor'}] * 2
        self.assertEqual(task.delivery_candidates(), [last])
        with TemporaryDirectory() as folder:
            task.case = Path(folder)
            task.toolchain = None
            task.directory = task.case / 'evidence/attempt-1'
            task.snap['max_rounds'] = 1
            write(task.directory / 'builds/002/build.json', {'graph': 'example'})
            manifest = {'images': {}, 'pmg': {}, 'validation': {}}
            with patch.object(runner, 'publish_delivery', return_value={'status': 'passed'}), \
                    patch.object(runner, 'delivery_diagnostics', return_value={'errors': []}):
                task.deliver(manifest)
            self.assertEqual(manifest['delivered_build'], '002')
            self.assertEqual(manifest['validation']['visual']['status'], 'passed')
            self.assertEqual(manifest['status'], 'completed')
        task.s['fallback'] = {'reason': 'repair_budget_exhausted'}
        self.assertEqual(task.delivery_candidates(), [last, first])
        del task.s['fallback']
        last['review']['versus_previous']['overall'] = 'better'
        self.assertEqual(task.delivery_candidates(), [last])
        task.s['rounds'] = []
        self.assertEqual(task.delivery_candidates(), [])

    def test_revision_receives_source_image_and_intent_survives_repair(self):
        with TemporaryDirectory() as folder:
            directory = Path(folder)
            task = runner.Attempt.__new__(runner.Attempt)
            task.directory, task.case = directory, directory / 'material'
            task.snap = {'input': {'path': 'material.png'}, 'max_rounds': 6}
            change = {'module': 'pattern', 'kind': 'tune_parameters',
                      'description': 'Increase repeat count.', 'suggestion': None}
            prior_intent = {'summary': 'Smaller cells should match the reference.'}
            rows = [{'round': i, 'build': f'{i + 1:03}', 'render': f'builds/{i + 1:03}/render.png',
                     'based_on_round': None if i == 0 else 0, 'changes': [change],
                     'addressed': [], 'review': {}, 'revision_intent': prior_intent} for i in range(3)]
            task.s = {'rounds': rows, 'action': 'revise', 'expected': [], 'build': '003'}
            script = directory / 'calls/0004-revise/build.py'
            script.parent.mkdir(parents=True)
            script.write_text('pass\n')
            base_script = directory / 'builds/003/build.py'
            base_script.parent.mkdir(parents=True)
            base_script.write_text('print("old")\n')
            result = {'script': str(script), 'summary': 'Lower contrast should preserve the cell pattern.',
                      'changes': [change], 'addressed': []}

            def model(action, context, **attachments):
                task.s['pending'] = '0004-revise'
                return result

            with patch.object(task, 'model_call', side_effect=model) as call:
                task.creator()
            context = call.call_args.args[1]
            self.assertEqual(call.call_args.kwargs['previous_render'], directory / rows[0]['render'])
            self.assertEqual(call.call_args.kwargs['render'], directory / rows[2]['render'])
            self.assertEqual(context['previous_revision']['source_build'], '001')
            self.assertEqual(context['previous_revision']['result_build'], '003')
            self.assertEqual(context['previous_revision']['intent'], prior_intent)
            intent = task.s['revision_intent']
            self.assertEqual(intent['summary'], result['summary'])
            self.assertEqual(intent['base_build'], '003')

            # Repair the failed result without overwriting the visual experiment's intent.
            task.s['action'] = 'repair'
            write(directory / 'builds/004/build.json', {'failed_step': 'script', 'error': 'bad API'})
            result = {**result, 'summary': 'Corrected the API name.'}
            with patch.object(task, 'model_call', side_effect=model) as repair_call:
                task.creator()
            self.assertNotIn('feedback', repair_call.call_args.args[1])
            self.assertEqual(task.s['revision_intent'], intent)

    def test_resume_replays_count_error_after_budget_exhaustion(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            case = root / "output/versions/v/codex/model/example"
            directory = case / "evidence/attempt-1"
            directory.mkdir(parents=True)
            reference = case / "reference.png"
            reference.write_bytes(b"image")
            base = directory / "base.py"
            base.write_text("old\n")
            config = {"openai": {"model": "test"}}
            snap = {"agent": "codex", "input": {}, "model": "test", "brief": "example",
                    "call_retries": 0, "timeout_seconds": 120, "max_calls": 1}
            state = {"call_count": 0, "creator_seconds": 0}
            response = {"summary": "Updated.", "changes": [{"module": "test", "kind": "tune_parameters",
                        "description": "Change value.", "suggestion": None}], "addressed": [],
                        "diff": "--- a/build.py\n+++ b/build.py\n@@ -1,2 +1,2 @@\n-old\n+new\n"}
            def launch(*args, **kwargs):
                out = args[6]
                for event in ({"type": "thread.started", "thread_id": "test"},
                              {"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(response)}},
                              {"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}}):
                    out.write(json.dumps(event) + "\n")
                return 0
            with patch.object(runner, "ROOT", root):
                task = runner.Attempt(case, directory, state, snap, config, reference, None, None)
            context = {"round": 1, "max_rounds": 6, "expected": []}
            error = "build.py hunk counts or context do not match the base at line 1"
            with patch.object(calls, "launch_session", launch), patch.object(calls, "apply_script_diff", side_effect=ValueError(error)), \
                    self.assertRaisesRegex(ValueError, "failed after 1"):
                task.model_call("revise", context, base_script=base, render=reference)
            before = read(directory / "state.json")
            for _ in range(2):  # Also handle a crash between replay and the build checkpoint.
                task.s = before.copy()
                with patch.object(calls, "launch_session", side_effect=AssertionError("duplicate launch")):
                    result = task.model_call("revise", context, base_script=base, render=reference)
                self.assertEqual(Path(result["script"]).read_text(), "new\n")
                self.assertEqual(task.s["creator_seconds"], before["creator_seconds"])
                self.assertEqual(task.s["pending"], "0001-revise")

    def test_repair_exhaustion_only_falls_back_after_a_reviewed_build(self):
        with TemporaryDirectory() as folder, patch.object(runner, "build_candidate", return_value={
                "status": "failed", "error": "bad script"}):
            root = Path(folder)
            case = root / "output/versions/v/codex/model/example"
            directory = case / "evidence/attempt-1"
            directory.mkdir(parents=True)
            state = {"rounds": [], "candidate": "draft.py", "build": "006", "repairs": 2}
            with patch.object(runner, "ROOT", root):
                task = runner.Attempt(case, directory, state, {"agent": "codex", "max_repairs": 2, "judged": False},
                                      {}, case / "reference.png", None, None)
            with self.assertRaisesRegex(ValueError, "repair budget exhausted"):
                task.build()
            for i, (trend, majors) in enumerate([(None, 3), ("better", 2), ("worse", 1),
                                                   ("same", 1), ("worse", 1)]):
                state["rounds"].append({"round": i, "build": f"{i+1:03}", "stop_reason": None, "review": {
                    "versus_previous": {"overall": trend} if trend else None,
                    "observations": [{"severity": "major"}] * majors}})
            task.build()
            saved = read(directory / "state.json")
            self.assertEqual((saved["phase"], saved["fallback"]["failed_build"]), ("delivery", "006"))
            ranked = task.delivery_candidates()
            self.assertEqual(ranked[0]["build"], "002")
            second = ranked[1]["build"]
            write(directory / "builds" / second / "build.json", {"graph": "example"})
            task.snap["max_rounds"] = 6
            manifest = {"images": {}, "pmg": {}, "validation": {}}
            with patch.object(runner, "publish_delivery", side_effect=[{"status": "failed"}, {"status": "passed"}]), \
                    patch.object(runner, "delivery_diagnostics", return_value={"errors": []}):
                task.deliver(manifest)
            self.assertEqual(manifest["delivered_build"], second)
            self.assertEqual(manifest["fallback"]["verification_failures"], ["002: failed"])
            self.assertEqual(manifest["validation"]["visual"]["status"], "failed")
            self.assertEqual(read(directory / "rounds.json")["delivered_build"], second)

    def test_dynamic_fallback_without_evaluation_has_no_invented_card(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            case = root / 'output/versions/v/codex/model/example'
            directory = case / 'evidence/attempt-1'
            row = {'round': 0, 'build': '001', 'stop_reason': None,
                   'review': {'status': 'unavailable'}}
            state = {'rounds': [row], 'fallback': {'reason': 'repair budget'}}
            write(directory / 'builds/001/build.json', {'graph': 'example'})
            snap = {'agent': 'codex', 'model': 'model', 'judged': True,
                    'card_selection': 'dynamic', 'max_rounds': 6}
            manifest = {'images': {}, 'pmg': {}, 'validation': {}, 'run': {'evaluator': {}}}
            with patch.object(runner, 'ROOT', root):
                task = runner.Attempt(case, directory, state, snap, {}, case / 'reference.png',
                                      None, SimpleNamespace(accept_minor_max=3))
                with patch.object(runner, 'publish_delivery', return_value={'status': 'passed'}), \
                        patch.object(runner, 'delivery_diagnostics', return_value={'errors': []}):
                    task.deliver(manifest)
            self.assertEqual(manifest['validation']['visual']['status'], 'not_checked')
            self.assertNotIn('card', manifest['run']['evaluator'])
            self.assertEqual(manifest['delivered_build'], '001')

    def test_judged_ranking_includes_evidence_gaps_and_preserves_later_tie_break(self):
        def row(number, difference, uncertain):
            return {"round": number, "build": str(number), "decision": "differences_observed",
                    "difference": difference, "uncertain": uncertain}
        candidates = [row(0, 4, 1), row(1, 2, 16), row(2, 3, 2), row(3, 3, 2)]
        self.assertEqual(runner.open_rubric.best_round(candidates)["round"], 3)
        self.assertEqual(runner.open_rubric.best_round(candidates[2:])["round"], 3)

    def test_cooker_location_is_attached_to_repair_request(self):
        with TemporaryDirectory() as folder:
            build = Path(folder)
            (build / "material.sbs").write_text("<?xml version='1.0'?>\n" + "x" * 800 + "<dynamicValue/>",
                                                encoding="utf-8")
            result = runner._build_diagnostic(build, "material", {
                "failed_step": "compile", "error": "invalid member dynamicValue (line=2, column=801)"})
            self.assertEqual(result["sbs_excerpt"]["column"], 801)
            self.assertIn("<dynamicValue/>", result["sbs_excerpt"]["xml"])
            self.assertLessEqual(len(result["sbs_excerpt"]["xml"]), 480)

    def test_unlaunched_reservation_does_not_spend_creator_budget(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            case = root / "output/versions/v/codex/model/example"
            directory = case / "evidence/attempt-1"
            directory.mkdir(parents=True)
            snapshot = {"agent": "codex", "input": {}, "model": "model", "brief": "example",
                        "call_retries": 0, "timeout_seconds": 120, "max_calls": 1}
            state = {"call_count": 0, "creator_seconds": 0}
            with patch.object(runner, "ROOT", root):
                task = runner.Attempt(case, directory, state, snapshot, {}, root / "reference.png", None, None)
                with patch.object(runner, "run_agent_call", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                    task.model_call("draft", {})
                task.save(launched_at="2000-01-01T00:00:00+00:00")
                with patch.object(runner, "run_agent_call", return_value={"summary": "ok"}) as launched:
                    result = task.model_call("draft", {})
                self.assertEqual(result["summary"], "ok")
                self.assertEqual(launched.call_args.kwargs["timeout"], 120)
                self.assertEqual(read(directory / "calls/0001-draft/call.json")["status"], "not_dispatched")
                self.assertEqual(task.s["pending"], "0002-draft")
