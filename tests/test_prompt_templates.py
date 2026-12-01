import unittest
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from pmg_agent.prompt_templates import PROMPTS, render_prompt
from pmg_agent.evaluator import prepare
from pmg_agent.sbs import static_evaluator
from pmg_agent.pipeline.calls import _prompt, _prompt_context, _schema
from jsonschema import Draft202012Validator
from pmg_agent.evaluator import open_rubric


class PromptTemplateTests(unittest.TestCase):
    def test_english_rubric_preserves_all_rule_identifiers(self):
        sizes = {'S1': 5, 'S2': 6, 'S3': 4, 'C1': 3, 'C2': 3, 'C3': 3, 'T1': 3, 'T2': 3, 'T3': 4}
        expected = {f'{entry}.{chr(97 + i)}' for entry, size in sizes.items() for i in range(size)}
        self.assertEqual(set(open_rubric.rules()), expected)

    def test_evaluator_prompts_use_english_and_shared_terms(self):
        for phase in ('card', 'evaluate'):
            for agent in ('codex', 'claude', 'gemini'):
                with self.subTest(phase=phase, agent=agent):
                    prompt = open_rubric.prompt(phase, agent, [('reference', 'reference.png')], 'texture', {})
                    self.assertIn('Write all natural-language JSON values in English.', prompt)
                    self.assertIn('Cross-boundary continuity', prompt)
                    self.assertNotRegex(prompt, r'[\u3400-\u9fff]')
                    self.assertNotIn('{{', prompt)
        creator = _prompt('draft', 'codex', 'brief', [], {}, None)
        self.assertIn('## Shared visual terminology', creator)

    def test_judge_uses_frozen_contract_without_generic_rubric(self):
        card = open_rubric.prompt('card', 'codex', [], 'texture')
        package = {'reference_card': {'checks': [{'check_id': 'R01', 'rule_id': 'S1.b',
                    'required': 'Preserve the inset square', 'evidence_scope': 'whole image'}]}}
        candidate = open_rubric.prompt('evaluate', 'codex', [], 'texture', package)
        self.assertIn('## 6. Turning generic rules into reference checks', card)
        self.assertEqual(open_rubric.parse_rules(card), open_rubric.rules())
        self.assertNotIn('# Reference-conditioned visual rubric', candidate)
        self.assertNotIn('| S1.a |', candidate)
        self.assertIn(json.dumps(package, ensure_ascii=False, indent=2), candidate)
        self.assertIn('allowed_variation, evidence_scope and depends_on', candidate)
        self.assertIn('Seamless border continuity takes precedence', candidate)
        self.assertIn('do not silently repair it', candidate)
        self.assertNotIn('{{', candidate)

    def test_self_review_minimal_protocol_accepts_free_visual_suggestions(self):
        schema = _schema('self-review')
        validator = Draft202012Validator({**schema['properties']['next']['items'], '$defs': schema['$defs']})
        suggestion = dict(id='r0-s1', targets=['r0-d1'], change='Make cells smaller',
                          expected_effect='Match the reference scale')
        validator.validate(suggestion)
        validator.validate(dict(suggestion, action='adjust visible proportions'))
        validator.validate(dict(suggestion, action='tune_parameters', module='cells'))
        archived = json.loads((PROMPTS.parent / 'src/pmg_agent/rounds/round.schema.json').read_text(encoding='utf-8'))
        Draft202012Validator({**archived['properties']['next']['items'], '$defs': archived['$defs']}).validate(suggestion)
        brief = (PROMPTS / 'creator/material-brief.md').read_text(encoding='utf-8')
        prompt = _prompt('self-review', 'codex', brief, [], {}, None)
        self.assertNotIn('S1 primary unit morphology', prompt)
        self.assertNotIn('## Shared visual terminology', prompt)
        self.assertNotIn('Judge visible evidence only', prompt)
        self.assertNotIn('## Procedural construction', prompt)
        self.assertNotIn(brief, prompt)
        self.assertIn('remaining_rounds == 0', prompt)
        self.assertIn('versus_previous must be null', prompt)
        self.assertIn('Prioritize seamless border continuity', prompt)
        self.assertIn('otherwise use no tools or other files', prompt)
        self.assertIn('Write all natural-language fields in English', prompt)
        self.assertNotIn('suggestion_ref', schema['$defs'])
        Draft202012Validator.check_schema(schema)
        observation = dict(id='r0-d1', aspect='detail', severity='minor', where='surface',
                           reference='fine grain', render='coarse grain', criterion='grain character')
        observations = Draft202012Validator(schema['properties']['observations']['items'])
        observations.validate(observation)
        self.assertFalse(observations.is_valid(dict(observation, aspect='graph')))
        self.assertIn('graph', archived['properties']['observations']['items']['properties']['aspect']['enum'])
        self.assertIn('suggestion_ref', _schema('revise')['$defs'])
        for agent in ('claude', 'gemini', 'dsh'):
            other = _prompt('self-review', agent, brief, [], {}, None)
            self.assertIn('Follow the image-access instructions to open attachments', other)


    def test_terminology_changes_invalidate_reference_fingerprint(self):
        before = open_rubric.rubric_sha256()
        template_before = open_rubric.template_sha256('reference-card.md')
        original = open_rubric.read_shared_prompt
        with patch.object(open_rubric, 'read_shared_prompt', side_effect=lambda name: original(name) + '\nChanged term.'):
            self.assertNotEqual(open_rubric.rubric_sha256(), before)
            self.assertNotEqual(open_rubric.template_sha256('reference-card.md'), template_before)

    def test_context_deduplicates_only_identical_suggestions_without_mutating_input(self):
        expected = [{'id': 'r0-e1', 'target': 'smaller cells'}]
        context = {'expected': expected, 'feedback': {
            'pending': expected, 'review': {'next': expected, 'observations': ['visible evidence']}}}
        compact = _prompt_context(context)
        self.assertNotIn('pending', compact['feedback'])
        self.assertNotIn('next', compact['feedback']['review'])
        self.assertEqual(compact['feedback']['review']['observations'], ['visible evidence'])
        self.assertEqual(context['feedback']['pending'], expected)
        self.assertEqual(context['feedback']['review']['next'], expected)
        context['feedback']['pending'] = ['different carried feedback']
        self.assertEqual(_prompt_context(context)['feedback']['pending'], ['different carried feedback'])

    def test_context_compacts_history_but_preserves_repair_differences(self):
        context = {'expected': [{'id': 'r0-s1'}], 'previous': {'next': [{'id': 'r0-s1'}]},
                   'base_build': '003', 'failed_build': '003',
                   'previous_revision': {'source_build': '001', 'result_build': '002',
                       'intent': {'summary': 'smaller cells', 'changes': ['scale'], 'addressed': ['done']},
                       'changes': ['scale'], 'addressed': ['done']}}
        original = json.loads(json.dumps(context))
        compact = _prompt_context(context)
        self.assertEqual(context, original)
        self.assertNotIn('next', compact['previous'])
        self.assertNotIn('failed_build', compact)
        self.assertEqual(compact['previous_revision']['intent'],
                         {'summary': 'smaller cells', 'same_as_result': ['changes', 'addressed']})
        context['previous_revision']['changes'] = ['repaired scale']
        context['previous']['next'] = ['other suggestion']
        context['failed_build'] = '004'
        compact = _prompt_context(context)
        self.assertEqual(compact['previous_revision']['intent']['changes'], ['scale'])
        self.assertEqual(compact['previous_revision']['changes'], ['repaired scale'])
        self.assertEqual(compact['previous_revision']['intent']['same_as_result'], ['addressed'])
        self.assertEqual(compact['previous']['next'], ['other suggestion'])
        self.assertEqual(compact['failed_build'], '004')
        self.assertEqual(_prompt_context({'previous_revision': {'intent': None}}),
                         {'previous_revision': {'intent': None}})

    def test_revision_constraints_follow_large_inputs_in_both_session_modes(self):
        for incremental in (False, True):
            with self.subTest(incremental=incremental):
                script = '# current script\n' * 2000
                prompt = _prompt('revise', 'codex', 'brief', [], {}, script,
                                 incremental=incremental, preview_ports={'output-marker': {}})
                self.assertIn(script, prompt)
                self.assertEqual(prompt.count('## Visual revision strategy'), 1)
                self.assertGreater(prompt.index('## Visual revision strategy'), prompt.index('output-marker'))
                self.assertTrue(prompt.endswith('measurements alone do not establish visual success.'))

    def test_inserted_script_placeholders_are_not_reinterpreted(self):
        with patch('pmg_agent.prompt_templates.read_prompt', return_value='Script: {{script}}; {{name}}'):
            self.assertEqual(render_prompt('example.txt', script='print("{{name}}")', name='tile'),
                             'Script: print("{{name}}"); tile')

    def test_missing_template_input_fails(self):
        with patch('pmg_agent.prompt_templates.read_prompt', return_value='{{required}}'):
            with self.assertRaises(KeyError):
                render_prompt('example.txt')

    def test_category_generator_matches_shipped_prompts(self):
        for name, category in prepare.categories().items():
            with self.subTest(category=name):
                self.assertEqual(prepare.build_prompt(category),
                                 prepare.read_prompt(f'category-evaluator/{name}.txt'))

    def test_static_review_package_reads_centralized_assets(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / 'material.sbs'
            source.write_bytes(b'<package/>')
            evidence = {'source_sha256': static_evaluator.digest(source.read_bytes()),
                        'graph': {'identifier': 'material'}}
            with patch.object(static_evaluator, 'analyze', return_value=evidence):
                static_evaluator.prepare(source, root / 'review')
            for name in ('system.txt', 'rubric.json'):
                self.assertEqual((root / 'review' / name).read_bytes(),
                                 (PROMPTS / 'graph-evaluator' / name).read_bytes())
            self.assertEqual(source.read_bytes(), b'<package/>')
