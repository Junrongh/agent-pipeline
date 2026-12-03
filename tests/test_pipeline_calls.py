import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image
from pmg_agent.pipeline import calls, catalog
from pmg_agent.sbs import docs


class ModelCallTests(unittest.TestCase):
    def test_workspace_revision_trials_are_scoped_and_final_edits_are_not_misreported(self):
        base = self.root / 'base.py'
        base.write_text('before\n')
        self.result.pop('script')
        self.args['config'].update(_edit_protocol='workspace_edit', _max_trial_renders=2,
                                   _creator_experiment='continuous')
        self.args['context'].update(round=1, stem='tile')
        self.args['call_dir'] = self.root / 'attempt/calls/0001-revise'
        from pmg_agent.pipeline.state import write
        write(self.root / 'attempt/calls/0000-draft/call.json', {
            'role': 'creator', 'action': 'draft', 'status': 'ok', 'session_id': 'test-1', 'prompt_mode': 'full'})

        def launch(agent, config, prompt, images, directory, timeout, out, err, **options):
            self.assertEqual(config['_trial_render']['directory'], str(self.root / 'attempt/trials/round-1'))
            self.assertIn('0 of 2 trial slots', prompt)
            from pmg_agent.pipeline.state import write
            trial_dir = Path(config['_trial_render']['directory'])
            script = directory / 'build.py'
            write(trial_dir / 'budget.json', {'limit': 2, 'trials': [
                {'trial': '001', 'status': 'passed', 'script_sha256': hashlib.sha256(script.read_bytes()).hexdigest()}]})
            # An edit after the trial must invalidate a claim that the final script was rendered.
            catalog.query({'catalog': True, 'images': {}, 'edit_build': str(script)},
                          'edit_build', {'old_text': 'before', 'new_text': 'after'})
            return self.mock_cli(agent, config, prompt, images, directory, timeout, out, err, **options)

        with patch.object(calls, 'launch_session', launch):
            calls.run_agent_call('revise', base_script=base, render=self.reference, **self.args)
        meta = json.loads((self.args['call_dir'] / 'call.json').read_text())['trial_render']
        self.assertEqual(meta['used_at_end'], 1)
        self.assertIsNone(meta['matching_trial'])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.reference = self.root / 'porcelain.png'
        Image.new('RGB', (3, 3), 'ivory').save(self.reference)
        self.args = dict(agent='codex', config={'openai': {'model': 'test'}}, reference=self.reference,
                         brief='Build a ceramic tile.', timeout=19, work_dir=self.root / 'scratch',
                         call_dir=self.root / 'archive', context={'round': 0, 'max_rounds': 6})
        self.result = {'script': 'print("material")\n', 'summary': 'A tile.', 'addressed': [], 'changes': [
            {'module': 'grout', 'kind': 'add_module', 'description': 'Shape grout.', 'suggestion': None}]}

    def mock_cli(self, agent, config, prompt, images, directory, timeout, out, err, **options):
        self.images = [p.name for p in images]
        self.prompt = prompt
        values = [{'type': 'thread.started', 'thread_id': 'test-1'},
                  {'type': 'turn.started'},
                  {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': json.dumps(self.result)}},
                  {'type': 'turn.completed', 'usage': {'input_tokens': 12, 'output_tokens': 40}}]
        for value in values:
            out.write(json.dumps(value) + '\n')
        return 0

    def test_draft_matches_preview_and_archives(self):
        with patch.object(calls, 'launch_session', self.mock_cli):
            result = calls.run_agent_call('draft', **self.args)
        archive = self.args['call_dir']
        self.assertEqual(self.prompt, calls.preview_draft('codex', self.args['brief'], self.reference, self.args['context']))
        self.assertEqual(self.images, ['reference.png'])
        self.assertEqual(Path(result['script']).read_text(), self.result['script'])
        record = json.loads((archive / 'call.json').read_text())
        self.assertEqual((record['status'], record['session_id'], record['exit_code']), ('ok', 'test-1', 0))
        self.assertEqual(record['attachments'][0]['sha256'], hashlib.sha256(self.reference.read_bytes()).hexdigest())
        self.assertEqual(record['tokens']['output'], 40)
        self.assertEqual(json.loads((archive / 'result.json').read_text())['script'], 'build.py')
        with self.assertRaises(ValueError):
            calls.run_agent_call('draft', **self.args)

    def test_previous_render_only_for_review_or_revision_and_requires_current_render(self):
        for action, attachments in [('draft', {'render': self.reference}),
                                    ('revise', {'base_script': self.reference}),
                                    ('repair', {'base_script': self.reference, 'previous_render': self.reference}),
                                    ('repair', {}), ('self-review', {})]:
            with self.subTest(action=action), self.assertRaises(ValueError):
                calls.run_agent_call(action, **attachments, **self.args)

    def test_repair_uses_exact_script_and_diagnostics(self):
        script = self.root / 'failed.py'
        script.write_bytes(b'# exact\r\npass\r\n')
        self.result.pop('script')
        self.result['diff'] = '--- a/build.py\n+++ b/build.py\n@@ -1,2 +1,2 @@\n # exact\n-pass\n+print(1)\n'
        self.args['context']['diagnostic'] = {'failed_step': 'compile', 'error': 'unknown node'}
        with patch.object(calls, 'launch_session', self.mock_cli):
            calls.run_agent_call('repair', base_script=script, **self.args)
        self.assertEqual((self.args['call_dir'] / 'base.py').read_bytes(), script.read_bytes())
        self.assertIn('unknown node', self.prompt)
        self.assertIn('# exact\npass\n', self.prompt)
        self.assertNotIn('\r', self.prompt)
        self.assertNotIn(b'\r', (self.args['call_dir'] / 'prompt.txt').read_bytes())
        self.assertEqual((self.args['call_dir'] / 'build.py').read_bytes(), b'# exact\nprint(1)\n')
        self.assertLess(self.prompt.index('# pysbs quick reference'), self.prompt.index('Return one JSON object matching this schema'))
        self.assertLess(self.prompt.index('Return one JSON object matching this schema'), self.prompt.index('Action inputs:'))
        self.assertLess(self.prompt.index('Image attachments (role, name)'), self.prompt.index('Exact base build.py:'))
        self.assertEqual(self.images, ['reference.png'])
        archive = self.args['call_dir']
        self.assertEqual((archive / 'build.diff').read_text(), self.result['diff'])
        (archive / 'build.py').unlink()
        (archive / 'result.json').unlink()
        recovered = calls.recover_agent_call('repair', archive, self.args['context'], self.args['config'])
        self.assertEqual(Path(recovered['script']).read_text(), '# exact\nprint(1)\n')

    def test_revision_archives_previous_render_with_distinct_role(self):
        base = self.root / 'base.py'
        base.write_text('pass\n')
        previous = self.root / 'previous.png'
        Image.new('RGB', (3, 3), 'black').save(previous)
        self.result.pop('script')
        self.result['diff'] = ''
        with patch.object(calls, 'launch_session', self.mock_cli):
            calls.run_agent_call('revise', base_script=base, render=self.reference,
                                 previous_render=previous, **self.args)
        self.assertEqual(self.images, ['reference.png', 'current_render.png', 'previous_render.png'])
        record = json.loads((self.args['call_dir'] / 'call.json').read_text())
        attachment = next(row for row in record['attachments'] if row['role'] == 'previous_render')
        self.assertEqual(attachment['sha256'], hashlib.sha256(previous.read_bytes()).hexdigest())

    def test_repair_can_retract_unsupported_edit_and_update_work_record(self):
        base = self.root / 'failed.py'
        base.write_text('expose_parameter()\n')
        self.args['context'].update(
            expected=[{'id': 'r0-e1'}],
            diagnostic={'failed_step': 'script', 'error': 'NotImplementedError'},
            work={'addressed': [{'suggestion': 'r0-e1', 'status': 'done', 'note': 'Exposed control.'}]})
        self.result = {
            'diff': '--- a/build.py\n+++ b/build.py\n@@ -1 +1 @@\n-expose_parameter()\n+pass\n',
            'summary': 'Removed unsupported exposure; control is unavailable.',
            'changes': [{'module': 'control', 'kind': 'revert',
                         'description': 'Removed the unsupported parameter exposure.', 'suggestion': 'r0-e1'}],
            'addressed': [{'suggestion': 'r0-e1', 'status': 'skipped',
                          'note': 'Exposure withdrawn because this node does not support it.'}]}
        with patch.object(calls, 'launch_session', self.mock_cli):
            result = calls.run_agent_call('repair', base_script=base, **self.args)
        self.assertEqual(Path(result['script']).read_text(), 'pass\n')
        archived = json.loads((self.args['call_dir'] / 'result.json').read_text())
        self.assertEqual(archived['addressed'][0]['status'], 'skipped')
        self.assertEqual(archived['changes'][0]['kind'], 'revert')
        self.assertEqual(self.args['context']['work']['addressed'][0]['status'], 'done')

    def test_bad_patch_does_not_commit_a_partial_build(self):
        script = self.root / 'candidate.py'
        script.write_text('a\nb\nc\n')
        self.result.pop('script')
        self.result['diff'] = ('--- a/build.py\n+++ b/build.py\n@@ -1 +1 @@\n-a\n+A\n'
                               '@@ -3 +3 @@\n-wrong\n+C\n')
        with patch.object(calls, 'launch_session', self.mock_cli), self.assertRaisesRegex(ValueError, 'context'):
            calls.run_agent_call('revise', base_script=script, render=self.reference, **self.args)
        self.assertEqual(script.read_text(), 'a\nb\nc\n')
        self.assertFalse((self.args['call_dir'] / 'build.py').exists())
        self.assertFalse((self.args['call_dir'] / 'result.json').exists())

    def use_continuous_creator(self):
        draft = self.root / '0001-draft'
        draft.mkdir()
        (draft / 'result.json').write_text('{}')
        (draft / 'call.json').write_text('{"session_id":"test-1","prompt_mode":"full"}')
        self.args['config'].update(_creator_experiment='continuous', _edit_protocol='workspace_edit')

    def test_workspace_edit_retry_recovery_and_byte_replay(self):
        base = self.root / 'candidate.py'
        original = b'\xef\xbb\xbf# exact\r\nx=1\r\nx=1\r\npass'
        base.write_bytes(original)
        self.use_continuous_creator()
        self.result.pop('script')
        def launch(agent, config, prompt, images, directory, timeout, out, err, **options):
            path = directory / 'build.py'
            settings = {'catalog': True, 'images': {}, 'edit_build': str(path)}
            self.assertEqual(path.read_bytes(), original)
            for old in ('missing', 'x=1'):
                with self.assertRaises(ValueError):
                    catalog.query(settings, 'edit_build', {'old_text': old, 'new_text': ''})
                self.assertEqual(path.read_bytes(), original)
            for old, new in [('x=1\npass', 'x=2\npass'), ('x=2', 'x=3')]:
                catalog.query(settings, 'edit_build', {'old_text': old, 'new_text': new})
            return self.mock_cli(agent, config, prompt, images, directory, timeout, out, err)
        for attempt in (1, 2):
            archive = self.root / f'archive-{attempt}'
            self.args.update(call_dir=archive, work_dir=self.root / f'scratch-{attempt}')
            if attempt == 1:
                self.result['diff'] = 'invalid'
                with patch.object(calls, 'launch_session', launch), self.assertRaises(ValueError):
                    calls.run_agent_call('revise', base_script=base, render=self.reference, **self.args)
                self.result.pop('diff')
                self.assertFalse((archive / 'build.py').exists())
                continue
            with patch.object(calls, 'launch_session', launch):
                calls.run_agent_call('revise', base_script=base, render=self.reference, **self.args)
            target = original.replace(b'x=1\r\npass', b'x=3\r\npass')
            self.assertEqual((archive / 'build.py').read_bytes(), target)
            patch_text = (archive / 'build.diff').read_bytes().decode()
            self.assertEqual(calls.apply_script_diff(original.decode(), patch_text, preserve_cr=True).encode(), target)
            (archive / 'build.py').unlink()
            (archive / 'result.json').unlink()
            events = archive / 'events.jsonl'
            complete = events.read_text()
            events.write_text('\n'.join(complete.splitlines()[:-1]))
            self.assertIsNone(calls.recover_agent_call('revise', archive, self.args['context'], self.args['config']))
            events.write_text(complete)
            recovered = calls.recover_agent_call('revise', archive, self.args['context'], self.args['config'])
            self.assertEqual(Path(recovered['script']).read_bytes(), target)
            Path(recovered['script']).unlink()
            (self.args['work_dir'] / 'build.py').unlink()
            replay = calls.recover_agent_call('revise', archive, self.args['context'], self.args['config'])
            self.assertEqual(Path(replay['script']).read_bytes(), target)

    def test_workspace_noop_keeps_original_and_requires_feedback_accounting(self):
        base = self.root / 'candidate.py'
        base.write_bytes(b'\xef\xbb\xbf# stable\r\npass')
        self.use_continuous_creator()
        self.args['context']['expected'] = ['r0-s0']
        self.result = {'summary': 'Keep the existing pattern.', 'changes': [], 'addressed': []}
        with patch.object(calls, 'launch_session', self.mock_cli):
            with self.assertRaisesRegex(ValueError, 'pending suggestions'):
                calls.run_agent_call('revise', base_script=base, render=self.reference, **self.args)
            self.args.update(work_dir=self.root / 'retry', call_dir=self.root / 'retry-archive')
            self.result['addressed'] = [{'suggestion': 'r0-s0', 'status': 'skipped', 'note': 'Already matches.'}]
            result = calls.run_agent_call('revise', base_script=base, render=self.reference, **self.args)
        self.assertEqual(Path(result['script']).read_bytes(), base.read_bytes())
        self.assertEqual((self.args['call_dir'] / 'build.diff').read_bytes(), b'')

    def test_continuous_retry_resumes_failed_draft_session(self):
        self.args['config']['_creator_experiment'] = 'continuous'
        self.result.pop('changes')
        with patch.object(calls, 'launch_session', self.mock_cli), self.assertRaises(ValueError):
            calls.run_agent_call('draft', **self.args)
        self.result['changes'] = [{'module': 'tile', 'kind': 'add_module',
                                  'description': 'Build a tile', 'suggestion': None}]
        self.args.update(call_dir=self.root / 'retry-archive', work_dir=self.root / 'retry-work')
        def retry(agent, config, *args, **kwargs):
            self.assertEqual(config['_resume_creator'], 'test-1')
            return self.mock_cli(agent, config, *args, **kwargs)
        with patch.object(calls, 'launch_session', retry):
            calls.run_agent_call('draft', **self.args)
        self.assertIn('# pysbs quick reference', self.prompt)
        self.assertEqual(json.loads((self.args['call_dir'] / 'call.json').read_text())['prompt_mode'], 'full')

    def test_continuous_incremental_requests_keep_current_inputs_and_protocol(self):
        self.args['config'].update(_creator_experiment='continuous', _edit_protocol='workspace_edit')
        with patch.object(calls, 'launch_session', self.mock_cli):
            result = calls.run_agent_call('draft', **self.args)
        self.assertEqual(self.prompt, calls.preview_draft(
            'codex', self.args['brief'], self.reference, self.args['context']))
        self.assertNotIn('## Visual revision strategy', self.prompt)
        draft_prompt = self.prompt
        base = Path(result['script'])
        self.args.update(call_dir=self.root / 'repair-archive', work_dir=self.root / 'repair-work',
                         context={'round': 0, 'base_build': '001', 'expected': [],
                                  'diagnostic': {'failed_step': 'compile', 'error': 'node unavailable'}})
        self.result.pop('script')

        def repair(agent, config, prompt, images, directory, timeout, out, err, **kwargs):
            self.assertEqual(config['_resume_creator'], 'test-1')
            catalog.query({'catalog': True, 'images': {}, 'edit_build': str(directory / 'build.py')},
                          'edit_build', {'old_text': 'material', 'new_text': 'repaired'})
            return self.mock_cli(agent, config, prompt, images, directory, timeout, out, err)

        with patch.object(calls, 'launch_session', repair):
            result = calls.run_agent_call('repair', base_script=base, **self.args)
        repair_prompt = self.prompt
        self.assertIn('node unavailable', repair_prompt)
        self.assertIn(base.read_bytes().decode('utf-8-sig'), repair_prompt)
        self.assertEqual(self.images, ['reference.png'])
        base = Path(result['script'])
        (base.parent / 'material.sbs').write_text('<package/>')
        self.args.update(call_dir=self.root / 'revise-archive', work_dir=self.root / 'revise-work',
                         context={'round': 1, 'base_build': '002', 'expected': ['r0-e1'],
                                  'feedback': {'source_build': '002', 'pending': ['preserve the gaps']}})
        self.args['config']['_node_preview'] = True
        self.result = {'summary': 'Keep gaps', 'changes': [], 'addressed': [
            {'suggestion': 'r0-e1', 'status': 'skipped', 'note': 'Already correct'}]}
        with patch.object(calls, 'launch_session', self.mock_cli), \
                patch('pmg_agent.pipeline.node_preview.ports', return_value={'current-output': {'type': 'blend'}}):
            calls.run_agent_call('revise', base_script=base, render=self.reference, **self.args)
        self.assertEqual(self.images, ['reference.png', 'current_render.png'])
        self.assertIn(base.read_bytes().decode('utf-8-sig'), self.prompt)
        self.assertIn('preserve the gaps', self.prompt)
        self.assertIn('preview_node(output_id)', self.prompt)
        self.assertNotIn('current-output', self.prompt)
        self.assertIn('list_preview_nodes()', self.prompt)
        for prompt in (repair_prompt, self.prompt):
            for repeated in ('# pysbs quick reference', '## Procedural construction',
                             'Material brief:', self.args['brief']):
                self.assertNotIn(repeated, prompt)
            self.assertIn('Return one JSON object matching this schema', prompt)
            self.assertIn('pmg edit_build(old_text, new_text)', prompt)
            self.assertIn('Exact base build.py:', prompt)
            self.assertLess(len(prompt), len(draft_prompt))
        self.assertNotIn('## Visual revision strategy', repair_prompt)
        self.assertEqual(self.prompt.count('## Visual revision strategy'), 1)
        self.assertGreater(self.prompt.index('## Visual revision strategy'), self.prompt.index('list_preview_nodes()'))
        self.assertIn('keep unrelated structure, random seeds', self.prompt)
        self.assertIn('Do not flatten texture', self.prompt)
        archive = self.args['call_dir']
        self.assertEqual((archive / 'prompt.txt').read_bytes(), self.prompt.encode('utf-8'))
        self.assertEqual(json.loads((archive / 'call.json').read_text())['prompt_mode'], 'incremental')
        (archive / 'result.json').unlink()
        recovered = calls.recover_agent_call('revise', archive, self.args['context'], self.args['config'])
        self.assertEqual(Path(recovered['script']).read_bytes(), base.read_bytes())
        self.assertEqual(json.loads((archive / 'call.json').read_text())['prompt_mode'], 'incremental')

    def test_independent_revision_keeps_full_prompt_even_with_prior_session(self):
        self.use_continuous_creator()
        self.args['config'].update(_creator_experiment='fresh-per-call', _edit_protocol='unified_diff')
        base = self.root / 'base.py'
        base.write_text('pass\n')
        self.result.pop('script')
        self.result['diff'] = '--- a/build.py\n+++ b/build.py\n@@ -1 +1 @@\n-pass\n+print(1)\n'
        with patch.object(calls, 'launch_session', self.mock_cli):
            calls.run_agent_call('revise', base_script=base, render=self.reference, **self.args)
        for text in ('# pysbs quick reference', '## Procedural construction', '## Visual revision strategy',
                     'Material brief:', 'Put a single unified diff', self.args['brief']):
            self.assertIn(text, self.prompt)
        self.assertEqual(json.loads((self.args['call_dir'] / 'call.json').read_text())['prompt_mode'], 'full')

    def test_legacy_continuous_session_receives_setup_before_deltas(self):
        self.use_continuous_creator()
        (self.root / '0001-draft/call.json').write_text('{"session_id":"test-1"}')
        base = self.root / 'base.py'
        base.write_text('pass\n')
        self.result = {'summary': 'Keep', 'changes': [], 'addressed': []}
        with patch.object(calls, 'launch_session', self.mock_cli):
            calls.run_agent_call('revise', base_script=base, render=self.reference, **self.args)
        self.assertIn('# pysbs quick reference', self.prompt)
        self.assertIn('## Visual revision strategy', self.prompt)
        self.assertEqual(json.loads((self.args['call_dir'] / 'call.json').read_text())['prompt_mode'], 'full')
        self.args.update(call_dir=self.root / 'next-archive', work_dir=self.root / 'next-work')
        with patch.object(calls, 'launch_session', self.mock_cli):
            calls.run_agent_call('revise', base_script=base, render=self.reference, **self.args)
        self.assertNotIn('# pysbs quick reference', self.prompt)
        self.assertNotIn('## Visual revision strategy', self.prompt)
        self.assertIn('Revision reminders (established strategy applies)', self.prompt)
        self.assertEqual(json.loads((self.args['call_dir'] / 'call.json').read_text())['prompt_mode'], 'incremental')

    def test_continuous_revision_requires_existing_session(self):
        self.args['config'].update(_creator_experiment='continuous', _edit_protocol='unified_diff')
        base = self.root / 'base.py'
        base.write_text('pass\n')
        with patch.object(calls, 'launch_session') as launch, self.assertRaisesRegex(ValueError, 'draft session'):
            calls.run_agent_call('revise', base_script=base, render=self.reference, **self.args)
        launch.assert_not_called()

    def test_tool_runtime_failure_is_not_accepted_as_success(self):
        def launch(agent, config, prompt, images, directory, timeout, out, err, **options):
            out.write(json.dumps({'type': 'item.completed', 'item': {'type': 'error',
                                 'message': 'Code Mode is unavailable: missing host'}}) + '\n')
            return self.mock_cli(agent, config, prompt, images, directory, timeout, out, err)
        with patch.object(calls, 'launch_session', launch), self.assertRaisesRegex(ValueError, 'tool runtime unavailable'):
            calls.run_agent_call('draft', **self.args)
        self.assertFalse((self.args['call_dir'] / 'result.json').exists())

    def test_incomplete_native_cli_is_rejected_before_model_request(self):
        import io
        executable = self.root / 'codex.exe'
        executable.write_bytes(b'fixture')
        with patch.object(calls, 'resolve_cli', return_value=[str(executable)]), \
                patch.object(calls.cli, 'run_codex') as launch, \
                self.assertRaisesRegex(ValueError, 'runtime is incomplete'):
            calls.launch_session('codex', {'openai': {}}, 'test', [], self.root, 1,
                                 io.StringIO(), io.StringIO())
        launch.assert_not_called()

    def test_resumed_creator_cannot_silently_fork(self):
        base = self.root / 'candidate.py'
        base.write_text('pass\n')
        self.use_continuous_creator()
        self.result.pop('script')
        def launch(agent, config, prompt, images, directory, timeout, out, err, **options):
            import io
            stream = io.StringIO()
            self.mock_cli(agent, config, prompt, images, directory, timeout, stream, err)
            out.write(stream.getvalue().replace('test-1', 'unexpected-new-session'))
            return 0
        with patch.object(calls, 'launch_session', launch), self.assertRaisesRegex(ValueError, 'unexpected session'):
            calls.run_agent_call('revise', base_script=base, render=self.reference, **self.args)
        self.assertFalse((self.args['call_dir'] / 'result.json').exists())

    def test_unchanged_revision_keeps_original_bytes(self):
        script = self.root / 'candidate.py'
        script.write_bytes(b'\xef\xbb\xbf# exact\r\npass')
        self.result.pop('script')
        self.result['diff'] = ''
        with patch.object(calls, 'launch_session', self.mock_cli):
            result = calls.run_agent_call('revise', base_script=script, render=self.reference, **self.args)
        self.assertEqual(Path(result['script']).read_bytes(), script.read_bytes())

    def test_multiple_hunks_including_insertion_and_unterminated_last_line(self):
        diff = ('--- a/build.py\n+++ b/build.py\n@@ -0,0 +1 @@\n+prefix\n'
                '@@ -3 +4 @@\n-c\n\\ No newline at end of file\n+C\n')
        self.assertEqual(calls.apply_script_diff('a\nb\nc', diff), 'prefix\na\nb\nC\n')

    def test_invalid_model_answer_is_archived_and_retryable(self):
        self.result.pop('changes')
        with patch.object(calls, 'launch_session', self.mock_cli), self.assertRaises(ValueError):
            calls.run_agent_call('draft', **self.args)
        self.assertFalse((self.args['call_dir'] / 'result.json').exists())
        self.assertTrue((self.args['call_dir'] / 'events.jsonl').is_file())
        self.assertEqual(json.loads((self.args['call_dir'] / 'call.json').read_text())['status'], 'failed')

    def test_recount_and_relocate_only_exact_context(self):
        diff = '--- a/build.py\n+++ b/build.py\n@@ -2,3 +2,5 @@\n anchor\n-old\n+new\n'
        corrections = []
        self.assertEqual(calls.apply_script_diff('anchor\nold\nend\n', diff, corrections), 'anchor\nnew\nend\n')
        self.assertEqual(corrections, [{'declared': [2, 3, 2, 5], 'applied': [1, 2, 1, 2]}])
        for base in ('anchor\nold\nanchor\nold\n', 'anchor\nchanged\n'):
            with self.assertRaisesRegex(ValueError, 'context'):
                calls.apply_script_diff(base, diff)

    def test_self_review_receives_named_images(self):
        self.args['context']['round'] = 1
        self.result = {'observations': [], 'versus_previous': {'overall': 'better', 'improved': ['grout'],
                       'regressions': []}, 'decision': 'stop', 'stop_reason': 'matches', 'next': []}
        with patch.object(calls, 'launch_session', self.mock_cli):
            result = calls.run_agent_call('self-review', render=self.reference,
                                         previous_render=self.reference, **self.args)
        self.assertEqual(self.images, ['reference.png', 'current_render.png', 'previous_render.png'])
        self.assertEqual(result, self.result)

    def test_query_tool_only_reads_attached_image(self):
        settings = {'images': {'reference.png': str(self.reference)}, 'catalog': False}
        self.assertEqual(catalog.query(settings, 'read_image', {'name': 'reference.png'})[0]['mimeType'], 'image/png')
        for name, args in [('read_image', {'name': '../porcelain.png'}), ('list_libraries', {'pattern': '*'})]:
            with self.assertRaises(ValueError):
                catalog.query(settings, name, args)

    def test_docs_search_restricted_to_creator_and_indexed_pages(self):
        name = 'graph.graph.SBSGraph.exposeAsInputParameter'
        page = 'graph.graph.md'
        (self.root / 'INDEX.tsv').write_text(
            f'symbol\tkind\tlocation\n{name}\tmethod\t{page}:1\n'
            'graph.Escape\tmethod\t../private.md:1\n', encoding='utf-8')
        (self.root / page).write_text(f'#### `{name}`\n`exposeAsInputParameter(aDoc, aNode, aIdentifier, useIfExist=True)`\n'
                                      + 'Excerpt ' * 200 + '\n#### `nextMethod`\nOther entries', encoding='utf-8')
        settings = {'images': {}, 'catalog': True}
        with patch.object(docs, 'OUTPUT_DIR', self.root):
            for query in ('exposeAsInputParameter', 'exposeParameter', 'expose parameter'):
                text = catalog.query(settings, 'query_pysbs_docs', {'query': query})[0]['text']
                self.assertIn('exposeAsInputParameter(aDoc, aNode, aIdentifier, useIfExist=True)', text)
                self.assertNotIn('Other entries', text)
                self.assertLess(len(text), 1000)
            self.assertIn('No documented', catalog.query_pysbs_docs('Escape'))
            with self.assertRaises(ValueError):
                catalog.query(settings, 'query_pysbs_docs', {'query': '../private.md'})
        self.assertNotIn('query_pysbs_docs', [item['name'] for item in catalog.tools_for({'images': {}, 'catalog': False})])
        with self.assertRaises(ValueError):
            catalog.query({'images': {}, 'catalog': False}, 'query_pysbs_docs', {'query': 'SBSGraph'})

    def test_recover_confirmed_cli_stream_without_reissuing_request(self):
        with patch.object(calls, 'launch_session', self.mock_cli):
            calls.run_agent_call('draft', **self.args)
        archive = self.args['call_dir']
        (archive / 'result.json').unlink()
        (archive / 'build.py').unlink()
        record = json.loads((archive / 'call.json').read_text())
        record.update(status='running', exit_code=None)
        (archive / 'call.json').write_text(json.dumps(record))
        full = (archive / 'events.jsonl').read_text()
        (archive / 'events.jsonl').write_text('\n'.join(full.splitlines()[:-1]))
        self.assertIsNone(calls.recover_agent_call('draft', archive, self.args['context'], self.args['config']))
        (archive / 'events.jsonl').write_text(full)
        recovered = calls.recover_agent_call('draft', archive, self.args['context'], self.args['config'])
        self.assertEqual(Path(recovered['script']).read_text(), self.result['script'])
        self.assertEqual(json.loads((archive / 'call.json').read_text())['recovered_from'], 'events.jsonl')

    def test_clis_receive_only_restricted_tools(self):
        import io
        kwargs = dict(prompt='Test', images=[self.reference], directory=self.root, timeout=1,
                      stdout=io.StringIO(), stderr=io.StringIO())
        for agent in ('codex', 'claude', 'gemini', 'dsh'):
            with self.subTest(agent=agent), patch.object(calls.cli, 'run_' + agent, return_value=0) as launch, \
                    patch.object(calls, 'resolve_cli', return_value=['test-cli.js']):
                self.assertEqual(calls.launch_session(agent, {'openai': {}}, **kwargs), 0)
                a, kw = launch.call_args
                if agent == 'codex':
                    self.assertIn('shell_tool', a[0]['_codex_arguments'])
                    self.assertIn('view_image', a[0]['_codex_arguments'])
                    self.assertEqual(a[3], 'read-only')
                if agent == 'claude':
                    self.assertIn('dontAsk', a[0])
                    self.assertEqual(a[0][a[0].index('--tools') + 1], '')
                if agent == 'gemini':
                    self.assertIn('--policy', a[0])
                if agent == 'dsh':
                    self.assertIn('pipeline_tools', kw)

    def test_dsh_usage_includes_the_image_assistant(self):
        rows = [{'type': 'session', 'sessionId': 'root'}]
        for sid, parent in [('root', None), ('child', 'root')]:
            rows.append({'type': 'pmg_request_usage', 'sessionId': sid, 'parentSession': parent, 'usage': {
                'inputTokens': 2, 'outputTokens': 3, 'totalTokens': 5, 'cost': 0.02}})
        record = calls._session_info('dsh', '', rows)
        self.assertEqual(record['tokens']['total'], 10)
        self.assertEqual(record['cost'], 0.04)
        self.assertEqual(record['requests'][1]['sessionId'], 'child')
