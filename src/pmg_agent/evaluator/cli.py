"""`python -m pmg_agent evaluator ...`: offline preparation, the model runner, store preparation, reference cards and rejudge.

Model, effort, retries, timeouts, store and contract default from config/evaluator.yaml;
explicit flags override them.
"""
import argparse
import dataclasses
import json
from pathlib import Path
import sys

from . import config as evaluator_config
from . import cards, prepare, rejudge, runner, store
from .common import read, short


def build_parser():
    parser = argparse.ArgumentParser(prog='python -m pmg_agent evaluator', description=__doc__)
    parser.add_argument('--config', type=Path, default=evaluator_config.CONFIG, help='evaluator config file')
    commands = parser.add_subparsers(dest='command', required=True)

    def model_options(command, with_store=True):
        command.add_argument('--model', help='judge model ID (default: judge_model)')
        command.add_argument('--reasoning-effort', help='default: reasoning_effort')
        command.add_argument('--temperature', type=float, help='sent only when given')
        command.add_argument('--max-retries', type=int, help='default: max_retries')
        command.add_argument('--timeout', type=int, help='seconds per request; default: call_timeout_seconds')
        if with_store:
            command.add_argument('--store', type=Path, help='frozen per-reference store; default: the configured store')
            command.add_argument('--contract', type=Path, help='contract JSON; default: the configured contract')
            command.add_argument('--max-tile-side', type=int, help='default: max_tile_side')
            command.add_argument('--allow-store-model-mismatch', action='store_true')

    classify = commands.add_parser('classify', help='write the classification input for a reference (offline)')
    classify.add_argument('--reference', type=Path, required=True)
    classify.add_argument('--out', type=Path, required=True)
    extract = commands.add_parser('extract', help='write the target-extraction input (offline)')
    extract.add_argument('--route', type=Path, required=True)
    extract.add_argument('--reference', type=Path, required=True)
    extract.add_argument('--out', type=Path, required=True)
    evaluate = commands.add_parser('evaluate', help='write the evaluation input (offline)')
    for name in ('route', 'manifest', 'targets', 'out'):
        evaluate.add_argument('--' + name, type=Path, required=True)
    evaluate.add_argument('--contract', type=Path, help='contract JSON; default: the configured contract')
    evaluate.add_argument('--allow-incomplete', action='store_true')
    evaluate.add_argument('--max-tile-side', type=int, help='default: max_tile_side')
    validate = commands.add_parser('validate', help='check a model result against its prepared input (offline)')
    validate.add_argument('--prepared', type=Path, required=True, help='prepared request.json')
    validate.add_argument('--result', type=Path, required=True)
    commands.add_parser('build-prompts', help='regenerate the packaged category prompts (development only)')

    call = commands.add_parser('call', help='one stateless judge request for a prepared directory')
    call.add_argument('--prepared', type=Path, required=True)
    call.add_argument('--out', type=Path, required=True)
    model_options(call, with_store=False)
    pipeline = commands.add_parser('pipeline', help='one reference-candidate pair: frozen stages, then evaluation')
    pipeline.add_argument('--reference', type=Path, required=True)
    pipeline.add_argument('--candidate', type=Path, required=True)
    pipeline.add_argument('--candidate-provenance')
    pipeline.add_argument('--out', type=Path, required=True)
    model_options(pipeline)
    batch = commands.add_parser('batch', help='many pairs, sequentially; one failure does not stop the rest')
    batch.add_argument('--pairs', type=Path, required=True,
                       help='JSON list of {case_id, reference, candidate, candidate_provenance}')
    batch.add_argument('--out', type=Path, required=True)
    model_options(batch)
    prepare_store = commands.add_parser(
        'prepare-store', help='classify and extract targets for references into the store and write its index')
    prepare_store.add_argument('--references', type=Path, nargs='+', metavar='PATH',
                               help='reference images; default: every image in data/textures')
    model_options(prepare_store)
    again = commands.add_parser(
        'rejudge', help='judge the delivered render of finished cases with the open-rubric judge (online; cases are only read)')
    again.add_argument('--version', required=True, help='output version of the cases, e.g. v2-rounds')
    again.add_argument('--agent', required=True, choices=('codex', 'claude', 'gemini'))
    again.add_argument('--model', required=True, help='model folder of the cases, e.g. gpt-6.1-sol')
    chosen = again.add_mutually_exclusive_group()
    chosen.add_argument('--stems', help='comma-separated stems; default: every case of the model folder')
    chosen.add_argument('--limit', type=int, help='judge only the first N stems')
    again.add_argument('--judge-model', help="default: the case's own model (codex: openai/<run.model>)")
    again.add_argument('--llm-config', default=rejudge.DEFAULT_LLM_CONFIG,
                       help='llm config for the judge session (default config/llm.yaml)')
    again.add_argument('--force', action='store_true', help='judge cases that already have an ok feedback.json again')
    make = commands.add_parser(
        'prepare-cards', help='create the missing frozen reference cards of the open-rubric judge (online; one judge '
                              'session per missing card, existing cards are skipped)')
    make.add_argument('--agent', required=True, choices=('codex', 'claude', 'gemini'),
                      help="the judge: this agent's own CLI and configured model; the cards are per model")
    make.add_argument('--config', dest='llm_config', help='llm config naming the model (default config/llm.yaml)')
    make.add_argument('--stems', help='comma-separated reference stems; default: every image in data/textures')
    compare = commands.add_parser('rejudge-compare', help='summarize two rejudge indexes (offline)')
    compare.add_argument('--a', required=True, metavar='VERSION:AGENT/MODEL')
    compare.add_argument('--b', required=True, metavar='VERSION:AGENT/MODEL')
    return parser


def resolve(args, config):
    """Returns (runner options, store path, contract) from the config with flags applied."""

    def pick(value, default):
        return default if value is None else value

    model = pick(getattr(args, 'model', None), config.judge_model)
    store_path = getattr(args, 'store', None)
    if store_path is None:
        store_path = config.store
        if model != config.judge_model and store_path == evaluator_config.default_store(config.judge_model):
            store_path = evaluator_config.default_store(model)
    o = runner.Options(
        model=model,
        reasoning_effort=pick(getattr(args, 'reasoning_effort', None), config.reasoning_effort),
        temperature=getattr(args, 'temperature', None),
        max_retries=pick(getattr(args, 'max_retries', None), config.max_retries),
        timeout=pick(getattr(args, 'timeout', None), config.call_timeout_seconds),
        max_tile_side=pick(getattr(args, 'max_tile_side', None), config.max_tile_side),
        allow_store_model_mismatch=getattr(args, 'allow_store_model_mismatch', False))
    contract_file = getattr(args, 'contract', None)
    contract = read(contract_file) if contract_file is not None else dict(config.contract)
    return o, Path(store_path), contract


def run_offline(args, config):
    if args.command == 'validate':
        print(json.dumps(prepare.validate_result(read(args.prepared), read(args.result)), ensure_ascii=False, indent=2))
        return 0
    if args.command == 'build-prompts':
        prepare.build_prompts()
        return 0
    assets = None
    if args.command == 'classify':
        request, messages = prepare.classify(args.reference)
    elif args.command == 'extract':
        request, messages = prepare.extract(read(args.route), args.reference)
    else:
        o, _, contract = resolve(args, config)
        request, messages, assets = prepare.evaluate(
            read(args.route), contract, read(args.manifest), args.manifest.parent, args.targets,
            args.allow_incomplete, o.max_tile_side)
    prepare.write(args.out, request, messages, assets)
    print(json.dumps(dict(output=str(args.out), kind=request['kind'], model_calls=0), ensure_ascii=False), flush=True)
    return 0


def run_online(args, config):
    o, store_path, contract = resolve(args, config)
    if args.command == 'call':
        record = runner.call(args.prepared, args.out, o)
        print(json.dumps(dict(out=str(args.out), accepted=record['accepted'], attempts=len(record['attempts']),
                              final_error=record['final_error']), ensure_ascii=False), flush=True)
        return 0 if record['accepted'] else 1
    if args.command == 'pipeline':
        runner.say(f'pipeline: {args.reference.name} vs {args.candidate.name}, model {o.model}')
        case = runner.pipeline(args.reference, args.candidate, contract, store_path, args.out, o,
                               args.candidate_provenance)
        print(json.dumps(case, ensure_ascii=False, indent=2), flush=True)
        return 0
    if args.command == 'batch':
        rows = runner.batch(args.pairs, contract, store_path, args.out, o)
        return 1 if any(row['error'] for row in rows) else 0
    references = args.references if args.references else store.default_references()
    prepared_config = dataclasses.replace(config, store=store_path)
    _, failed = store.prepare_store(references, prepared_config, o)
    return 1 if failed else 0


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == 'rejudge-compare':
            return rejudge.run_compare(args)
        if args.command == 'rejudge':
            return rejudge.run(args)
        config = evaluator_config.load(args.config)
        if args.command == 'prepare-cards':
            return cards.run(args, config)
        if args.command in ('classify', 'extract', 'evaluate', 'validate', 'build-prompts'):
            return run_offline(args, config)
        return run_online(args, config)
    except (runner.PipelineError, ValueError, RuntimeError, OSError) as error:
        print('ERROR: ' + short(error), file=sys.stderr, flush=True)
        return 1


if __name__ == '__main__':
    sys.exit(main())
