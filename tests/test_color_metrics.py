import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image

from pmg_agent import color_metrics as color



class ColorFeedbackTests(unittest.TestCase):
    def test_measurements_and_previous_round_feedback(self):
        with TemporaryDirectory() as tmp:
            ref, render = [Path(tmp) / name for name in ('reference.png', 'render.png')]
            rng = np.random.default_rng(123)
            a = rng.integers(0, 256, (32, 32, 3), dtype=np.uint8)
            b = np.clip(a.astype(int) + [15, -8, 4], 0, 255).astype(np.uint8)
            Image.fromarray(a).save(ref)
            Image.fromarray(b).save(render)
            measured = color.measure(ref, render)
            self.assertTrue(all(measured['values'][key] > 0 for key in color.KEYS))
            same = color.measure(ref, ref)
            self.assertTrue(all(same['values'][key] == 0 for key in color.KEYS))
            previous = {'round': 0, 'build': '001', 'color_metrics': color.measure(ref, ref)}
            result = color.feedback(measured, [previous])
            self.assertEqual(result['versus_previous']['delta'], measured['values'])
            self.assertEqual(result['best_previous']['palette_lab_emd']['round'], 0)
            self.assertEqual(result['texture']['versus_previous']['build'], '001')
            self.assertEqual([r['sigma_px'] for r in result['texture']['scales']], [1, 4, 16])
            self.assertNotIn('versus_previous', color.feedback(measured, [previous, {'round': 1}]))
            self.assertEqual(color.feedback({'status': 'unavailable'}, [])['status'], 'unavailable')

    def test_multiscale_contrast_gain_and_flat_reference(self):
        light = np.random.default_rng(19).normal(50, 2, (64, 64))
        same = color.texture_metrics(light, light)
        amplified = color.texture_metrics(light, 50 + 2*(light-50))
        for a, b in zip(same['scales'], amplified['scales']):
            self.assertAlmostEqual(a['ratio_to_reference'], 1)
            self.assertAlmostEqual(b['ratio_to_reference'], 2)
        flat = color.texture_metrics(np.full((64, 64), 50.), light)
        self.assertTrue(all(r['ratio_to_reference'] is None for r in flat['scales']))
        json.dumps(flat, allow_nan=False)

    def test_invalid_images_are_not_silently_resized_or_composited(self):
        with TemporaryDirectory() as tmp:
            ref, render = Path(tmp) / 'ref.png', Path(tmp) / 'render.png'
            Image.new('RGB', (16, 16), 'white').save(ref)
            Image.new('RGB', (32, 32), 'white').save(render)
            with self.assertRaisesRegex(ValueError, 'equal image dimensions'):
                color.measure(ref, render)
            Image.new('RGBA', (16, 16), (255, 255, 255, 0)).save(render)
            with self.assertRaisesRegex(ValueError, 'transparency'):
                color.measure(ref, render)

    def test_revision_prompt_includes_calibration_strategy(self):
        from pmg_agent.pipeline.calls import _prompt
        prompt = _prompt('revise', 'codex', 'paper', [], {}, 'base script')
        self.assertIn('## Colour calibration and diagnostics', prompt)
        self.assertIn('feedback.color_metrics', prompt)



if __name__ == '__main__':
    unittest.main()
