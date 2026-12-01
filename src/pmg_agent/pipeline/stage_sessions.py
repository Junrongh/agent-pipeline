"""Attempt-owned evidence for every evaluator session, including invalid replies and retries."""
from pathlib import Path
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import time
import uuid

from ..evaluator import session as native
from ..task.delivery import digest
from ..usage.native import root_ids
from .calls import _redactor
from ..prompt_templates import read_prompt
from .state import now, read, write


def _session_id(agent, events):
    rows = []
    for line in events.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    ids = root_ids(agent, rows)
    return next(iter(ids)) if len(ids) == 1 else None


def _finished(agent, text):
    rows = [line for line in text.splitlines() if line.strip()]
    try:
        last = json.loads(rows[-1])
    except (ValueError, IndexError):
        return False
    if not isinstance(last, dict):
        return False
    if agent == 'codex':
        return last.get('type') == 'turn.completed'
    if agent == 'gemini':
        return last.get('type') == 'result' and last.get('status') == 'success'
    return last.get('type') == 'result' and last.get('subtype') == 'success' and last.get('is_error') is False


def _redact(text):
    # CLI transport diagnostics sometimes echo request headers or credential-bearing URLs.
    text = re.sub(r'(?i)(bearer\s+)[^\s",]+', r'\1[redacted]', text)
    text = re.sub(r'(?i)([?&](?:access_token|api_key|key|token)=)[^\s&"<>]+', r'\1[redacted]', text)
    return re.sub(r'\b(?:sk-(?:or-v1-)?[A-Za-z0-9_-]{16,}|AIza[A-Za-z0-9_-]{32,})', '[redacted]', text)


class RecordedSession:
    """Adapt the existing open-judge callback, isolating each retry's cwd and journaling before dispatch."""

    def __init__(self, session, attempt, action, agent, model, root, inputs, *, deadline=None, config=None):
        self.session = session
        self.attempt = attempt
        self.action = action
        self.agent = agent
        self.model = model
        self.work = Path(root) / '.runtime' / 'work'
        self.inputs = inputs
        self.call_ids = []
        self.deadline = deadline
        self.clean_credentials = _redactor(config or {})

    def _clean(self, value):
        return self.clean_credentials(_redact(value))

    def _entry(self):
        call_id = f'{self.action}-{uuid.uuid4().hex}'
        directory = self.attempt / 'calls' / call_id
        directory.mkdir(parents=True)
        self.call_ids.append(call_id)
        record = {'call_id': call_id, 'role': self.action, 'action': self.action, 'agent': self.agent,
                  'model': self.model, 'started_at': now(), 'status': 'running', 'inputs': self.inputs,
                  'tokens': None, 'cost': None, 'duration_seconds': None, 'session_id': None,
                  'exit_code': None}
        return directory, record

    def reuse(self, frozen_sha256):
        for path in (self.attempt / 'calls').glob('card-*/call.json'):
            record = read(path)
            if record.get('status') == 'reused' and record.get('frozen_sha256') == frozen_sha256:
                self.call_ids.append(path.parent.name)
                return
        directory, record = self._entry()
        record.update(status='reused', frozen_sha256=frozen_sha256, cost=0, duration_seconds=0, ended_at=now())
        write(directory / 'call.json', record)

    def recover_card_creation(self, cached):
        """Recover ownership if the shared card was published before the attempt committed its snapshot."""
        local = list((self.attempt / 'calls').glob('card-*/events.jsonl'))
        if not local or not (cached / 'call-record.json').is_file():
            return None
        attempts = read(cached / 'call-record.json')
        if not attempts['accepted']:
            return None
        by_digest = {digest(path): path.parent.name for path in local}
        ids = [by_digest.get(digest(cached / f'events-{row["n"]}.jsonl')) for row in attempts['attempts']]
        if not ids or not all(ids):
            return None
        self.call_ids = ids
        self.validation_results(cached / 'call-record.json')
        return attempts['usage']

    def validation_results(self, record_path):
        if not record_path.is_file():
            return
        report = read(record_path)
        for call_id, result in zip(self.call_ids, report['attempts']):
            path = self.attempt / 'calls' / call_id / 'call.json'
            record = read(path)
            record['status'] = 'failed' if result.get('error') else 'ok'
            record['error'] = self._clean(result['error']) if result.get('error') else None
            write(path, record)

    def _recover(self, fingerprint, stdout, stderr):
        for path in sorted((self.attempt / 'calls').glob(f'{self.action}-*/call.json')):
            record = read(path)
            if (record.get('request_sha256') != fingerprint or path.parent.name in self.call_ids
                    or record.get('status') not in ('running', 'received', 'ok')):
                continue
            events, errors = path.parent / 'events.jsonl', path.parent / 'stderr.log'
            text = self._clean(events.read_text(encoding='utf-8', errors='replace')) if events.exists() else ''
            sid = _session_id(self.agent, text)
            if (not sid or not native.final_message(self.agent, text)
                    or (record.get('exit_code') != 0 and not _finished(self.agent, text))):
                record.update(status='indeterminate', possible_duplicate_usage=True)
                write(path, record)
                continue
            diagnostics = self._clean(errors.read_text(encoding='utf-8', errors='replace')) if errors.exists() else ''
            events.write_text(text, encoding='utf-8')
            errors.write_text(diagnostics, encoding='utf-8')
            stdout.write(text)
            stderr.write(diagnostics)
            self.call_ids.append(path.parent.name)
            record.update(status='received', recovered_from_events=True, session_id=sid)
            record.update(native.usage(self.agent, text, record['session_id'] or path.parent.name))
            write(path, record)
            return True
        return False

    def __call__(self, prompt, images, folder, timeout, stdout, stderr):
        if self.agent != 'codex':
            names = ', '.join(Path(image).name for image in images)
            prompt += read_prompt('shared/judge-image-tool.txt') + ' ' + names
        stable_prompt = prompt
        for image in images:
            stable_prompt = stable_prompt.replace(Path(image).as_posix(), Path(image).name)
        request = [self.agent, self.model, self.inputs, stable_prompt, [digest(Path(image)) for image in images]]
        fingerprint = hashlib.sha256(json.dumps(request, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        if self._recover(fingerprint, stdout, stderr):
            return 0
        if self.deadline is not None:
            timeout = min(timeout, self.deadline - time.monotonic())
            if timeout <= 0:
                raise TimeoutError('visual evaluation budget exhausted')
        directory, record = self._entry()
        record['request_sha256'] = fingerprint
        write(directory / 'call.json', record)
        self.work.mkdir(parents=True, exist_ok=True)
        started = time.monotonic()
        with tempfile.TemporaryDirectory(dir=self.work, prefix=self.attempt.name + '-') as scratch:
            cwd = Path(scratch) / directory.name
            cwd.mkdir()
            staged = []
            for source in images:
                source = Path(source)
                dest = cwd / source.name
                shutil.copyfile(source, dest)
                staged.append(dest)
                prompt = prompt.replace(source.as_posix(), dest.as_posix())
            attachments = [{'name': path.name, 'sha256': digest(path)} for path in staged]
            (directory / 'prompt.txt').write_text(prompt, encoding='utf-8')
            write(directory / 'attachments.json', attachments)
            record['prompt_sha256'] = digest(directory / 'prompt.txt')
            record['timeout_seconds'] = timeout
            write(directory / 'call.json', record)
            # Write directly into the durable call folder, so interrupted sessions can be recovered.
            events = directory / 'events.jsonl'
            errors = directory / 'stderr.log'
            try:
                with events.open('w', encoding='utf-8') as out, errors.open('w', encoding='utf-8') as err:
                    record['exit_code'] = self.session(prompt, staged, cwd, timeout, out, err)
                record['status'] = 'received' if record['exit_code'] == 0 else 'failed'
                return record['exit_code']
            except subprocess.TimeoutExpired:
                record.update(status='failed', exit_code=124, timed_out=True, error='session timeout')
                return 124
            except Exception as error:
                record.update(status='failed', error=self._clean(str(error)))
                raise
            finally:
                text = self._clean(events.read_text(encoding='utf-8', errors='replace'))
                diagnostics = self._clean(errors.read_text(encoding='utf-8', errors='replace'))
                events.write_text(text, encoding='utf-8')
                errors.write_text(diagnostics, encoding='utf-8')
                stdout.write(text)
                stderr.write(diagnostics)
                record['session_id'] = _session_id(self.agent, text)
                record.update(native.usage(self.agent, text, record['session_id'] or directory.name))
                record.update(ended_at=now(), duration_seconds=round(time.monotonic() - started, 3))
                write(directory / 'call.json', record)
                if record.get('exit_code') == 0 and not record['session_id']:
                    raise ValueError('judge event stream must identify one native session')
