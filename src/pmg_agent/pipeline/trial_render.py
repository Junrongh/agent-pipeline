"""Budgeted renders of an editable script, isolated from official round/build state."""
import hashlib
from pathlib import Path

from .state import case_lock, read, write
from .stages import build_candidate
from ..sbs.tools import load_toolchain
from ..task.delivery import reject_links


def render_trial(script, directory, stem, limit):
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
            return {**entry, 'cached': cached, 'used': len(state['trials']),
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
