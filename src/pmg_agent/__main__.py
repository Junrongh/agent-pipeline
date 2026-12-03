import argparse
from pathlib import Path
import sys

from .paths import AGENTS, MAX_ATTEMPTS, ROOT


def main():
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description='PMG: native Claude / Codex / Gemini / DSH command line')
    commands = parser.add_subparsers(dest='command', required=True)
    cleanup = commands.add_parser('clean-work', help='preview or remove archived call scratch for a local case')
    cleanup.add_argument('case', type=Path)
    cleanup.add_argument('--older-than-days', type=int, default=0)
    cleanup.add_argument('--apply', action='store_true', help='perform the listed cleanup')
    cli = commands.add_parser('cli', help='run an isolated native agent CLI')
    cli.add_argument('agent', choices=AGENTS)
    cli.add_argument('arguments', nargs=argparse.REMAINDER)
    smoke = commands.add_parser('smoke', help='Minimal real-model check; the reply must be SUCCESS')
    smoke.add_argument('agent', choices=['all', *AGENTS], default='all', nargs='?')
    smoke.add_argument('--timeout-seconds', type=int, default=180)
    task = commands.add_parser('run', help='create a material and validate the delivery')
    task.add_argument('agent', choices=AGENTS)
    task.add_argument('--reference', required=True, type=Path)
    task.add_argument('--output-version', help='case and workspace version for this run (default: config/output.yaml)')
    task.add_argument('--compare-group', choices=('sol', 'astra'),
                      help='write the judged case directly under output/compare/evaluator/agent-create-<group>')
    prompt = task.add_mutually_exclusive_group(required=True)
    prompt.add_argument('--prompt', help='material brief, or - to read it from stdin')
    prompt.add_argument('--prompt-file', type=Path, help='UTF-8 material brief; the runner supplies the operating rules')
    task.add_argument('--preview-prompt', action='store_true', help='print the actual task prompt offline and exit')
    task.add_argument('--attempt', type=int, default=1, help=f'1-{MAX_ATTEMPTS}, in order')
    task.add_argument('--resume', action='store_true', help='continue the same attempt from its committed stage')
    task.add_argument('--creator-experiment', choices=('node-preview', 'continuous', 'fresh-per-call'),
                      help='Codex defaults to continuous creator with node previews; fresh-per-call and '
                           'the legacy node-preview option explicitly select separate creator sessions')
    task.add_argument('--no-node-preview', action='store_true',
                      help='disable optional intermediate node previews during Codex revisions')
    task.add_argument('--max-repairs', type=int, default=6, help='total technical repairs per attempt')
    task.add_argument('--max-trial-renders', type=int, choices=range(0, 21), default=None, metavar='0-20',
                      help='edited-script trial renders per revision round (default 3; 0 disables); '
                           'available for Codex workspace-edit revisions')
    task.add_argument('--max-calls', type=int, default=30, help='creator and self-review calls per attempt')
    task.add_argument('--call-retries', type=int, default=1, help='extra attempts for an invalid or failed model response')
    task.add_argument('--no-attempt-limit', action='store_true',
                      help=f'development only: allow attempts beyond {MAX_ATTEMPTS}')
    task.add_argument('--max-rounds', type=int, choices=range(0, 51), metavar='0-50',
                      help='maximum number of revision rounds after the initial render (round 0)')
    task.add_argument('--evaluator', type=int, choices=(0, 1), default=0,
                      help='0 (default): no evaluator, the agent judges its own rounds; 1: the rubric-1113 evaluator, '
                           'fresh read-only sessions of the same agent and model compare each render with the '
                           'reference (codex, claude, gemini)')
    task.add_argument('--card-selection', choices=('dynamic', 'frozen'), default=None,
                      help='visual evaluator mode for --evaluator 1 (default: evaluator.yaml; with --resume: saved mode)')
    task.add_argument('--timeout-seconds', type=int, default=1800)
    task.add_argument('--config', type=Path, default=ROOT / 'config/llm.yaml')
    task.add_argument('--usage-pricing', type=Path, default=ROOT / 'config/model-pricing.json')
    usage = commands.add_parser('usage', help='account task tokens and cost offline')
    target = usage.add_mutually_exclusive_group(required=True)
    target.add_argument('--task-output', type=Path)
    target.add_argument('--usage-file', type=Path, help='only update cost from an existing usage.json')
    usage.add_argument('--agent', choices=AGENTS)
    usage.add_argument('--pricing', type=Path, default=ROOT / 'config/model-pricing.json')
    usage.add_argument('--attempt', type=int)
    # No option prefix here: REMAINDER would not capture a leading `--help` or `--config` otherwise.
    evaluator = commands.add_parser('evaluator', help='independent model judge: classify, extract, evaluate, '
                                                      'prepare-store, prepare-cards (see `evaluator --help`)', add_help=False,
                                    prefix_chars='+')
    evaluator.add_argument('args', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.command == 'clean-work':
        from .pipeline.cleanup import run
        return run(args.case, args.older_than_days, args.apply)
    if args.command == 'evaluator':
        from .evaluator.cli import main as evaluator_main
        return evaluator_main(args.args)
    if args.command == 'usage':
        from .usage.account import account_task, format_usage_summary, reprice_usage_file
        if args.usage_file and (args.agent or args.attempt is not None):
            parser.error('--agent/--attempt apply only to --task-output; --usage-file keeps its original scope')
        if args.task_output:
            from .pipeline.state import read, case_lock
            from .pipeline.archive import summarize_calls
            case = args.task_output.resolve()
            manifest = read(case / 'manifest.json')
            if manifest.get('pipeline_version'):
                if args.agent and args.agent != manifest['agent']:
                    parser.error('agent does not match the case manifest')
                n = args.attempt or manifest['run']['attempts']
                attempt = case / 'evidence' / f'attempt-{n}'
                if not (attempt / 'state.json').is_file():
                    parser.error('unknown attempt')
                with case_lock(case):
                    summarize_calls(case, attempt, args.pricing, manifest['run']['model'],
                                    latest=n == manifest['run']['attempts'])
                print(attempt / 'usage.json')
                return 0
        report = (reprice_usage_file(args.usage_file, args.pricing) if args.usage_file else
                  account_task(args.task_output, args.agent, args.pricing, args.attempt))
        print(format_usage_summary(report))
        print(args.usage_file or args.task_output / 'usage.json')
        return 0
    if args.command == 'smoke':
        if args.timeout_seconds <= 0:
            parser.error('--timeout-seconds must be a positive integer')
        from .agents.smoke import run_smoke
        return run_smoke(args.agent, args.timeout_seconds)
    if args.command == 'cli':
        from .agents.cli import codex_cli, run_dsh, run_claude, run_gemini
        return {'codex': codex_cli, 'dsh': run_dsh, 'claude': run_claude, 'gemini': run_gemini}[args.agent](args.arguments)
    if args.card_selection is not None and not args.evaluator:
        parser.error('--card-selection requires --evaluator 1')
    if args.attempt < 1 or (args.attempt > MAX_ATTEMPTS and not args.no_attempt_limit):
        parser.error(f'--attempt must be between 1 and {MAX_ATTEMPTS} (--no-attempt-limit lifts the cap)')
    if not 0 < args.timeout_seconds <= 3600:
        parser.error('--timeout-seconds must be between 1 and 3600')
    if args.agent != 'codex' and args.config != ROOT / 'config/llm.yaml':
        parser.error('--config is only for Codex')
    if args.max_repairs < 0 or args.max_calls < 1 or args.call_retries < 0:
        parser.error('max-calls must be positive and repair/retry limits must be non-negative')
    from .pipeline.runner import run_pipeline
    try:
        return run_pipeline(args)
    except (OSError, ValueError, RuntimeError) as error:
        print(f'pipeline: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
