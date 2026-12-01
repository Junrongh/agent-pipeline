import io
import json
import shutil

import zstandard

from ..task.delivery import SESSION_PATHS, digest
from ..paths import is_identifier


def records(path):
    if path.name.endswith('.zstd'):
        with path.open('rb') as source:
            with zstandard.ZstdDecompressor().stream_reader(source, read_across_frames=True) as reader:
                with io.TextIOWrapper(reader, encoding='utf-8') as stream:
                    return [json.loads(line) for line in stream if line.strip()]
    with path.open(encoding='utf-8') as stream:
        return [json.loads(line) for line in stream if line.strip()]


def archive_sessions(root, agent, case, events_path):
    events = records(events_path)
    if agent == 'codex':
        ids = {row['thread_id'] for row in events if row.get('type') == 'thread.started'}
    elif agent == 'dsh':
        ids = {row['sessionId'] for row in events if row.get('type') == 'session'}
    elif agent == 'claude':
        ids = {row['session_id'] for row in events if row.get('session_id')}
    elif agent == 'gemini':
        ids = {row['session_id'] for row in events if row.get('type') == 'init' and row.get('session_id')}
    else:
        raise ValueError(f'unsupported agent: {agent}')
    if not ids:
        raise ValueError('CLI log is missing the native session ID')
    if not all(is_identifier(session_id) for session_id in ids):
        raise ValueError('invalid native session ID')
    directory = root / 'agent-state' / agent / SESSION_PATHS[agent]
    selected = []
    if agent in ('codex', 'claude'):
        for session_id in sorted(ids):
            pattern = f'*{session_id}.jsonl' if agent == 'codex' else f'{session_id}.jsonl'
            candidates = list(directory.rglob(pattern))
            if len(candidates) != 1:
                raise ValueError(f'unexpected native session count: {session_id}')
            selected.append((candidates[0], session_id, None))
    elif agent == 'gemini':
        available = []
        # Gemini 0.64 writes JSONL with session metadata on the first line;
        # older versions write a single JSON conversation. Match the full ID
        # inside the file, never the truncated ID in the filename.
        sources = sorted([*directory.glob('**/chats/session-*.json'),
                          *directory.glob('**/chats/session-*.jsonl')])
        for source in sources:
            try:
                if source.suffix == '.jsonl':
                    with source.open(encoding='utf-8') as stream:
                        metadata = json.loads(next(stream))
                else:
                    metadata = json.loads(source.read_text(encoding='utf-8'))
                session_id = metadata['sessionId']
            except (OSError, ValueError, KeyError, TypeError, StopIteration) as error:
                raise ValueError(f'cannot read Gemini session metadata: {source.relative_to(root).as_posix()}: '
                                 f'{type(error).__name__}: {error}') from error
            if session_id in ids:
                available.append((source, session_id, None))
        for session_id in sorted(ids):
            candidates = [item for item in available if item[1] == session_id]
            if len(candidates) != 1:
                paths = [item[0].relative_to(root).as_posix() for item in candidates]
                raise ValueError(f'unexpected native session count: {session_id}; '
                                 f'searched={directory.relative_to(root).as_posix()}; '
                                 f'candidate_count={len(candidates)}; candidates={paths}')
            selected.append(candidates[0])
    else:
        available = []
        for source in directory.rglob('session.v4.jsonl.zstd'):
            header = next(row for row in records(source) if row.get('type') == 'session')
            available.append((source, header['id'], header.get('parentSession')))
        related = set(ids)
        while True:
            children = {sid for _, sid, parent in available if parent in related}
            if children <= related:
                break
            related.update(children)
        selected = [item for item in available if item[1] in related]
        if not ids <= {item[1] for item in selected}:
            raise ValueError('creation session not found')
    if agent == 'codex':
        # Spawned Codex threads explicitly identify their parent in session_meta.
        available = []
        for source in directory.rglob('*.jsonl'):
            try:
                with source.open(encoding='utf-8') as stream:
                    header = json.loads(next(stream))
            except (OSError, ValueError, StopIteration):
                continue
            if not isinstance(header, dict) or header.get('type') != 'session_meta':
                continue
            data = header.get('payload', {})
            origin = data.get('source', {})
            sub = origin.get('subagent', {}) if isinstance(origin, dict) else {}
            spawn = sub.get('thread_spawn', {}) if isinstance(sub, dict) else {}
            parent = spawn.get('parent_thread_id') if isinstance(spawn, dict) else None
            available.append((source, data.get('id'), parent))
        related = set(ids)
        while True:
            children = {sid for _, sid, parent in available if parent in related and sid}
            if children <= related:
                break
            related.update(children)
        selected.extend(item for item in available if item[1] in related - ids)
    elif agent == 'claude':
        # Claude stores tool-launched subagents beneath the parent session directory.
        for source, session_id, _ in list(selected):
            for child in sorted((source.parent / session_id / 'subagents').glob('agent-*.jsonl')):
                selected.append((child, child.stem, session_id))
    result = []
    for source, session_id, parent in selected:
        destination = case / 'sessions' / session_id / source.name
        destination.parent.mkdir(parents=True, exist_ok=True)
        before = digest(source)
        shutil.copyfile(source, destination)
        if digest(source) != before or digest(destination) != before:
            raise ValueError(f'session changed while copying: {session_id}')
        result.append({'id': session_id, 'source': source.relative_to(root).as_posix(),
                       'path': destination.relative_to(case).as_posix(), 'sha256': before,
                       'parent_session': parent})
    return result
