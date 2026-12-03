"""Run material cases through the same Python entry point as an individual task."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from pmg_agent.paths import AGENTS, is_identifier, is_model_slug, model_slug, output_version


def references(root, directory, stems, limit):
    directory = (root / directory).resolve()
    if not directory.is_relative_to((root / 'data').resolve()) or not directory.is_dir():
        raise ValueError('reference directory must be an existing directory within data/')
    images = sorted(p for p in directory.iterdir()
                    if p.is_file() and p.suffix.lower() in {'.jpg', '.jpeg', '.png', '.webp', '.bmp', '.tif', '.tiff'})
    selected = list(dict.fromkeys(stems.split(','))) if stems else sorted({p.stem for p in images})
    if not selected:
        raise ValueError(f'no reference images in {directory}')
    result = []
    for stem in selected[:limit]:
        matches = [p for p in images if p.stem == stem]
        if not is_identifier(stem) or len(matches) != 1:
            raise ValueError(f'expected exactly one image with an eligible stem "{stem}" in {directory}')
        path = matches[0].resolve()
        if not path.is_relative_to((root / 'data').resolve()):
            raise ValueError(f'reference resolves outside data/: {stem}')
        result.append(path.relative_to(root))
    return result


def next_attempt(case):
    evidence = case / 'evidence'
    numbers = [int(p.name[8:]) for p in evidence.glob('attempt-*')
               if p.is_dir() and p.name[8:].isdigit()]
    return max(numbers, default=0) + 1


def run_one(command, destination):
    start = time.monotonic()
    env = os.environ.copy()
    env['PYTHONPATH'] = os.pathsep.join(filter(None, [str(ROOT / 'src'), env.get('PYTHONPATH')]))
    with destination.open('x', encoding='utf-8') as log:
        try:
            proc = subprocess.run(command, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, check=False)
            code = proc.returncode
        except OSError as error:
            log.write(str(error))
            code = 1
    return code, round(time.monotonic() - start, 3)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('agents', metavar='AGENT', nargs='+', choices=AGENTS)
    parser.add_argument('--reference-dir', type=Path, default=Path('data/textures'))
    parser.add_argument('--stems', help='comma-separated reference stems in the required order')
    parser.add_argument('--prompt-file', type=Path, default=Path('prompts/tasks/material-brief.md'))
    parser.add_argument('--output-version')
    parser.add_argument('--config', type=Path)
    parser.add_argument('--evaluator', type=int, choices=(0, 1), default=0)
    parser.add_argument('--card-selection', choices=('dynamic', 'frozen'), default=None,
                        help='visual evaluator mode for --evaluator 1 (default: evaluator.yaml)')
    parser.add_argument('--limit', type=int)
    parser.add_argument('--jobs', type=int, default=1, help='maximum simultaneous cases across all selected agents')
    parser.add_argument('--max-rounds', type=int)
    parser.add_argument('--no-node-preview', action='store_true')
    parser.add_argument('--timeout-seconds', type=int)
    parser.add_argument('--dry-run', action='store_true', help='print the commands without creating files or sessions')
    args = parser.parse_args(argv)
    if args.card_selection is not None and not args.evaluator:
        parser.error('--card-selection requires --evaluator 1')
    if args.jobs < 1 or (args.limit is not None and args.limit < 1):
        parser.error('--jobs and --limit must be positive')
    if not (ROOT / args.prompt_file).is_file():
        parser.error('missing prompt file')
    if args.config and set(args.agents) != {'codex'}:
        parser.error('--config is supported for Codex only')
    if args.evaluator and 'dsh' in args.agents:
        parser.error('DSH supports self review only')
    from pmg_agent.task.run import configured_model
    try:
        version = args.output_version or output_version()
        if not is_model_slug(version):
            raise ValueError('invalid output version')
        refs = references(ROOT, args.reference_dir, args.stems, args.limit)
        config = ROOT / (args.config or 'config/llm.yaml')
        jobs = []
        for agent in dict.fromkeys(args.agents):
            model = model_slug(configured_model(agent, config))
            for ref in refs:
                attempt = next_attempt(ROOT / 'output' / 'versions' / version / agent / model / ref.stem)
                command = [sys.executable, '-X', 'utf8', '-m', 'pmg_agent', 'run', agent, '--reference', str(ref),
                           '--output-version', version, '--prompt-file', str(args.prompt_file),
                           '--evaluator', str(args.evaluator), '--attempt', str(attempt)]
                if agent == 'codex' and args.no_node_preview:
                    command.append('--no-node-preview')
                for flag, value in [('--config', args.config), ('--card-selection', args.card_selection),
                                    ('--max-rounds', args.max_rounds),
                                    ('--timeout-seconds', args.timeout_seconds)]:
                    if value is not None:
                        command.extend([flag, str(value)])
                jobs.append((agent, ref.stem, attempt, command))
    except (ValueError, KeyError, OSError) as error:
        parser.error(str(error))
    if args.dry_run:
        for _, _, _, command in jobs:
            print(subprocess.list2cmdline(command) if os.name == 'nt' else shlex.join(command))
        return 0
    parent = ROOT / 'output' / 'reports' / version / 'batches'
    parent.mkdir(parents=True, exist_ok=True)
    prefix = datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%SZ-')
    directory = Path(tempfile.mkdtemp(prefix=prefix, dir=parent))
    print(f'Running {len(jobs)} cases; logs: {directory}', flush=True)
    failed = False
    with (directory / 'results.jsonl').open('x', encoding='utf-8') as index, ThreadPoolExecutor(args.jobs) as workers:
        futures = {workers.submit(run_one, command, directory / f'{agent}-{stem}.log'): (agent, stem, attempt)
                   for agent, stem, attempt, command in jobs}
        for future in as_completed(futures):
            agent, stem, attempt = futures[future]
            code, seconds = future.result()
            row = {'agent': agent, 'stem': stem, 'attempt': attempt, 'exit_code': code, 'elapsed_seconds': seconds}
            index.write(json.dumps(row) + '\n')
            index.flush()
            print(f'{agent}/{stem}: attempt {attempt}, exit {code}, {seconds:.1f}s', flush=True)
            failed |= code != 0
    return int(failed)


if __name__ == '__main__':
    raise SystemExit(main())
