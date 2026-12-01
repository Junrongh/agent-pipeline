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


class RecoveryTests(unittest.TestCase):
    def test_attempt_fingerprint_tracks_only_active_prompt_families(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            paths = ['config/agents.yaml', 'config/evaluator.yaml', 'config/designer.yaml',
                     'docs/PYSBS-GUIDE.md', 'reference.png', 'prompts/creator/protocols/workspace-edit.md',
                     'prompts/shared/images.txt', 'prompts/review/self-review.md',
                     'prompts/visual-evaluator/common.md', 'prompts/category-evaluator/system.txt',
                     'prompts/tasks/material-brief.md']
            for name in paths:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(name)
            args = SimpleNamespace(config='config/agents.yaml', agent='codex', attempt=1, evaluator=False,
                                   max_rounds=2, max_calls=5, max_repairs=1, call_retries=0, timeout_seconds=60)
            config = {'openai': {'provider': 'test'}}
            with patch.object(runner, 'ROOT', root):
                fingerprint = lambda: runner._fingerprint(args, root / 'reference.png', 'brief', config, 'model', 'v')
                before = fingerprint()
                (root / 'prompts/category-evaluator/system.txt').write_text('unrelated change')
                self.assertEqual(before, fingerprint())
                (root / 'prompts/review/self-review.md').write_text('self review change')
                self.assertNotEqual(before, fingerprint())
                args.evaluator = True
                judged = fingerprint()
                self.assertNotIn('prompts/review/self-review.md', judged['assets'])
                self.assertIn('prompts/visual-evaluator/common.md', judged['assets'])
                self.assertIn('prompts/creator/protocols/workspace-edit.md', judged['assets'])
                self.assertNotIn('prompts/tasks/material-brief.md', judged['assets'])

    def test_creator_failure_does_not_wait_for_background_card(self):
        with TemporaryDirectory() as folder, ExitStack() as stack:
            root = Path(folder)
            reference = root / 'input.png'
            reference.write_bytes(b'image')
            case = root / 'case'
            args = SimpleNamespace(reference=reference, prompt='brief', prompt_file=None, config='agents.yaml',
                                   agent='codex', output_version='v', evaluator=True, preview_prompt=False,
                                   resume=False, attempt=1, usage_pricing=None)
            snapshot = {'input': {'path': 'input.png'}, 'agent': 'codex', 'judged': True, 'model': 'test'}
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
