"""Audit real session IDs and preview-image delivery in archived pipeline attempts."""
import argparse
import base64
import hashlib
import json
from pathlib import Path


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def rows(path):
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()] if path.exists() else []


def audit(attempt):
    snapshot, state = read(attempt / 'config.snapshot.json'), read(attempt / 'state.json')
    calls, previews, errors = [], [], []
    for path in sorted((attempt / 'calls').glob('*/call.json')):
        call = read(path)
        if call.get('role') != 'creator':
            continue
        events = rows(path.parent / 'events.jsonl')
        ids = sorted({event['thread_id'] for event in events if event.get('type') == 'thread.started'})
        calls.append({'call': path.parent.name, 'action': call['action'], 'status': call['status'],
                      'session_ids': ids, 'recorded_session': call.get('session_id'),
                      'resumed_from': call.get('creator_session'), 'base_build': call.get('base_build'),
                      'node_preview': call.get('node_preview')})
        returned_images = set()
        for event in events:
            item = event.get('item', {})
            if item.get('type') == 'error':
                errors.append({'call': path.parent.name, 'message': item.get('message')})
            if (event.get('type') == 'item.completed' and item.get('type') == 'mcp_tool_call'
                    and item.get('tool') == 'preview_node'):
                for block in (item.get('result') or {}).get('content', []):
                    if block.get('type') == 'image':
                        returned_images.add(hashlib.sha256(base64.b64decode(block['data'])).hexdigest())
        for tool in rows(path.parent / 'tools.jsonl'):
            if tool['tool'] != 'preview_node':
                continue
            image = attempt / tool['image'] if tool.get('image') else None
            digest = hashlib.sha256(image.read_bytes()).hexdigest() if image and image.is_file() else None
            previews.append({'call': path.parent.name, **tool, 'image_sha256': digest,
                             'image_returned_in_native_event': bool(digest and digest in returned_images),
                             'current_base': tool.get('base_build') == call.get('base_build')})
    ids = sorted({sid for call in calls for sid in call['session_ids']})
    return {'case': attempt.parents[1].name, 'attempt': str(attempt), 'phase': state['phase'],
            'session_strategy': snapshot.get('creator_experiment'), 'node_preview': snapshot.get('node_preview'),
            'single_creator_session': len(ids) == 1 and bool(calls) and all(
                call['session_ids'] == ids and call['recorded_session'] == ids[0] for call in calls),
            'session_ids': ids, 'calls': calls, 'previews': previews, 'runtime_errors': errors,
            'delivered_build': read(attempt / 'rounds.json').get('delivered_build') if (attempt / 'rounds.json').exists() else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('version_directory', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = [audit(path.parent) for path in sorted(args.version_directory.rglob('state.json'))]
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    for case in result:
        verified = sum(p['image_returned_in_native_event'] and p['current_base'] for p in case['previews'])
        print(f"{case['case']}: phase={case['phase']}, single_session={case['single_creator_session']}, "
              f"creator_turns={len(case['calls'])}, verified_previews={verified}, runtime_errors={len(case['runtime_errors'])}")


if __name__ == '__main__':
    main()
