"""Budgeted renders of an editable script, isolated from official round/build state."""
import hashlib
from pathlib import Path

from .state import case_lock, read, write
from .stages import build_candidate
from ..sbs.tools import load_toolchain
from ..task.delivery import reject_links


def trial_metrics(reference, image, base_render, base_build):
    """Diagnostics against this call's base, never against the preceding trial."""
    try:
        from ..color_metrics import measure
        current = measure(Path(reference), Path(image))
        base = measure(Path(reference), Path(base_render)) if base_render else None
        values = {key: round(value, 3) for key, value in current['values'].items()}
        scales = []
        before = {r['sigma_px']: r['ratio_to_reference'] for r in base['texture']['scales']} if base else {}
        for row in current['texture']['scales']:
            ratio, prior = row['ratio_to_reference'], before.get(row['sigma_px'])
            scales.append({'sigma_px': row['sigma_px'],
                           'ratio_to_reference': round(ratio, 3) if ratio is not None else None,
                           'delta': round(ratio - prior, 3) if ratio is not None and prior is not None else None})
        return {'status': 'ok', 'base_build': base_build, 'values': values,
                'delta': {k: round(v - base['values'][k], 3) for k, v in current['values'].items()} if base else None,
                'texture_scales': scales, 'reference_sha256': current['reference_sha256'],
                'render_sha256': current['render_sha256'],
                'base_render_sha256': base['render_sha256'] if base else None}
    except Exception as error:
        return {'status': 'unavailable', 'error': f'{type(error).__name__}: {error}'}


def render_trial(script, directory, stem, limit, *, reference=None, base_render=None, base_build=None):
    if type(limit) is not int or limit < 1:
        raise ValueError('Trial rendering is disabled')
    directory = reject_links(Path(directory))
    original = reject_links(Path(script)).read_bytes()
    digest = hashlib.sha256(original).hexdigest()
    with case_lock(directory):
        ledger = directory / 'budget.json'
        state = read(ledger) if ledger.exists() else {'limit': limit, 'trials': []}
        if state['limit'] != limit:
            raise ValueError('Trial render budget differs from its persisted limit')

        def result(entry, cached=False):
            metrics = ({'color_metrics': trial_metrics(reference, entry['image'], base_render, base_build)}
                       if reference and entry['status'] == 'passed' else {})
            return {**entry, **metrics, 'cached': cached, 'used': len(state['trials']),
                    'limit': limit, 'remaining': max(0, limit - len(state['trials']))}

        for entry in reversed(state['trials']):
            if entry['script_sha256'] == digest and entry['status'] in ('passed', 'failed'):
                if entry['status'] == 'passed':
                    image = reject_links(Path(entry['image']))
                    if hashlib.sha256(image.read_bytes()).hexdigest() != entry['render_sha256']:
                        raise ValueError('Cached trial image digest mismatch')
                return result(entry, cached=True)
        if len(state['trials']) >= limit:
            raise ValueError(f'Trial render budget exhausted ({limit}/{limit}); submit or revert edits')
        number = f'{len(state["trials"]) + 1:03}'
        entry = {'trial': number, 'script_sha256': digest, 'status': 'running'}
        state['trials'].append(entry)
        # Reserve durably before executing: crashes and failed scripts consume a slot.
        write(ledger, state)
        source = directory / 'scripts' / f'{number}.py'
        source.parent.mkdir(exist_ok=True)
        source.write_bytes(original)
        try:
            built = build_candidate(directory, number, source, stem, load_toolchain())
            entry.update(status=built['status'], evidence=str(directory / 'builds' / number / 'build.json'))
            if built['status'] == 'passed':
                entry.update(image=str(directory / 'builds' / number / 'render-rgb.png'),
                             render_sha256=built['render_sha256'])
            else:
                entry.update(error=built.get('error'), failed_step=built.get('failed_step'))
        except Exception as error:
            entry.update(status='failed', error=f'{type(error).__name__}: {error}')
        write(ledger, state)
        return result(entry)
