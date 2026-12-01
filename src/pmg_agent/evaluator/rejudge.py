"""`evaluator rejudge` / `rejudge-compare`: judge the delivered render of finished cases with the open-rubric judge.

The cases (output/versions/<version>/...) are only read. The judge is the round loop's own (open_judge.judge: a
fresh read-only session of the creating agent's CLI, by default with the case's own model, against the reference's
frozen card from the card store, created first when missing), so cases from different output versions can be
compared by the same statuses. Results go to
output/evaluator/rejudge/<library version>/<case version>/<agent>/<model>/<stem>/ with an index.json one level up.
"""
import copy
import json
from pathlib import Path
import shutil

from ..paths import ROOT, is_identifier, is_model_slug, model_slug, versions_root
from ..task.delivery import digest as file_digest
from . import cards, files, open_judge, open_rubric
from .common import dump, now, read, short

DEFAULT_LLM_CONFIG = 'config/llm.yaml'
FALLBACK_RENDER = 'render.png'


def output_directory(root, version, agent, model):
    """output/evaluator/rejudge/<library version>/<case version>/<agent>/<model>: holds the stems and index.json."""
    return Path(root) / 'output' / 'evaluator' / 'rejudge' / open_rubric.VERSION / version / agent / model_slug(model)


def list_stems(root, version, agent, model):
    folder = versions_root(root) / version / agent / model_slug(model)
    if not folder.is_dir():
        raise ValueError(f'no such case folder: {folder}')
    return sorted(item.name for item in folder.iterdir()
                  if item.is_dir() and is_identifier(item.name) and not item.name.startswith('_'))


def delivered_build(rounds):
    """(round number, build) of the delivered build: rounds.json delivered_build, else its last round; (None, None) if none."""
    rows = [row for row in (rounds or {}).get('rounds') or [] if isinstance(row, dict) and row.get('build')]
    wanted = (rounds or {}).get('delivered_build')
    if wanted:
        row = next((row for row in rows if row['build'] == wanted), None)
        return (row.get('round') if row else None), wanted
    if rows:
        return rows[-1].get('round'), rows[-1]['build']
    return None, None


def locate(case):
    """(manifest, attempt folder, round number, build, render path, source kind) of a finished case, or raise Skip."""
    try:
        manifest = read(case / 'manifest.json')
    except (OSError, ValueError) as error:
        raise Skip('no readable manifest.json') from error
    run = manifest.get('run') or {}
    if not run.get('ended_at'):
        raise Skip('case not finished (run.ended_at missing)')
    if manifest.get('pipeline_version') and not manifest.get('delivered_build'):
        raise Skip('pipeline attempt has no selected delivery')
    attempt = case / 'evidence' / f'attempt-{run.get("attempts")}'
    try:
        number, build = delivered_build(read(attempt / 'rounds.json'))
    except (OSError, ValueError):
        number = build = None
    if build:
        render = attempt / 'builds' / build / files.RENDER
        if render.is_file() and not render.is_symlink():
            return manifest, attempt, number, build, render, 'delivered-build'
    fallback = case / FALLBACK_RENDER
    if fallback.is_file() and not fallback.is_symlink():
        return manifest, attempt, number, build, fallback, 'render.png-fallback'
    raise Skip('no render (delivered build render-rgb.png and render.png both missing)')


class Skip(Exception):
    """A case that cannot be judged; the message is the recorded reason."""


def default_judge_model(agent, manifest, model, llm):
    """The model that judges a case: the case's own (v8 judged each model with itself)."""
    if agent == 'codex':
        used = (manifest.get('run') or {}).get('model') or model
        return used if '/' in used else 'openai/' + used
    from ..agents.runtime import AGENT_SECTIONS
    return llm[AGENT_SECTIONS[agent]]['model']


def judge_config(agent, llm, judge_model):
    """The llm config the judge session runs with. Codex takes the model from it; Claude and Gemini read
    config/llm.yaml themselves, so they can only judge with the model configured there."""
    from ..agents.runtime import AGENT_SECTIONS
    config = copy.deepcopy(llm)
    if agent == 'codex':
        if not judge_model.startswith('openai/') or '/' in judge_model[len('openai/'):]:
            raise ValueError(f'codex judge model must be openai/<model>, got {judge_model}')
        config['openai']['model'] = judge_model
    elif model_slug(judge_model) != model_slug(config[AGENT_SECTIONS[agent]]['model']):
        raise ValueError(f'{agent} judges with the model in config/llm.yaml ({config[AGENT_SECTIONS[agent]]["model"]}); '
                         f'cannot use {judge_model}')
    return config


def estimate_cost(context, judge_model):
    """(usd, estimated): the CLI's reported cost, else an estimate at the judge model's rates; (None, True) if unknown."""
    from ..reports.compare_agents import judge_cost
    judge = {'tokens': _total_tokens(context), 'sessions': context['sessions']}
    if context['cost'] is not None:
        judge['usd'] = context['cost']
    try:
        return judge_cost(judge, {'runtime_model': judge_model.rsplit('/', 1)[-1]})
    except Exception:
        return None, True


def row_from_feedback(stem, feedback):
    """One index row from an ok feedback mapping."""
    return {'stem': stem, 'status': 'ok', 'reason': None, 'decision': feedback['decision'], 'counts': feedback['counts'],
            'statuses': {item['id']: item['status'] for item in feedback['criteria']},
            'ranking_row': open_rubric.ranking_row(feedback),
            'accept_minor_max': feedback.get('accept_minor_max', 0),
            'cost': feedback.get('judge_cost_usd'), 'cost_estimated': feedback.get('judge_cost_estimated'),
            'delivered_build': feedback['source']['build'], 'source_kind': feedback['source']['kind'],
            'judge_model': feedback['judge_model']}


def failed_row(stem, status, reason, **extra):
    return {'stem': stem, 'status': status, 'reason': reason, 'decision': None, 'counts': {}, 'statuses': {},
            'cost': None, **extra}


def write_index(directory, version, agent, model, rows):
    """Merge `rows` (by stem) into index.json and rewrite it."""
    path = directory / 'index.json'
    known = {}
    if path.is_file():
        try:
            known = {row['stem']: row for row in read(path).get('stems') or []}
        except (OSError, ValueError, KeyError, TypeError):
            known = {}
    known.update({row['stem']: row for row in rows})
    dump(path, {'library_version': open_rubric.VERSION, 'case_version': version, 'agent': agent, 'model': model_slug(model),
                'updated_at': now(), 'stems': [known[stem] for stem in sorted(known)]})


def rejudge_case(root, version, agent, model, stem, *, llm, session_for, judge_model=None, force=False):
    """Judge one case; return its index row. Raises nothing for an unusable case (a skipped row) or a failed judge."""
    case = versions_root(root) / version / agent / model_slug(model) / stem
    out = output_directory(root, version, agent, model) / stem
    previous = out / 'feedback.json'
    if previous.is_file() and not force:
        try:
            old = read(previous)
            if old.get('status') == 'ok':
                return {**row_from_feedback(stem, old), 'reused': True}
        except (OSError, ValueError, KeyError, TypeError):
            pass
    try:
        manifest, attempt, number, build, render, kind = locate(case)
        reference = Path(root) / manifest['input']['path']
        if not reference.is_file() or file_digest(reference) != manifest['input']['sha256']:
            raise Skip('reference missing or its sha256 differs from the manifest')
        judge_model = judge_model or default_judge_model(agent, manifest, model_slug(model), llm)
        from ..task.run import resolve_evaluator
        session = session_for(agent, judge_config(agent, llm, judge_model))
        try:  # the card is created here when missing; a card that cannot be had skips the case
            run_evaluator, config, entry = resolve_evaluator(reference, 1, agent, judge_model, session=session, root=root)
        except ValueError as error:
            raise Skip(short(error, 300)) from error
    except Skip as skip:
        return failed_row(stem, 'skipped', str(skip))
    except (ValueError, KeyError, OSError) as error:
        return failed_row(stem, 'failed', short(error, 300))
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    started, context = now(), {'cost': None, 'tokens': [], 'sessions': 0}
    # The judge folder must lie beside an attempt-<n> of a <version>/<model>/<stem> workspace under agent-state.
    workspace = (Path(root) / 'agent-state' / agent / 'workspace' / f'rejudge-{version}' / model_slug(model) / stem
                 / f'attempt-{(manifest["run"].get("attempts") or 1)}')
    source = out / '.source'
    try:
        source.mkdir()
        shutil.copyfile(render, source / files.RENDER)
        feedback = open_judge.judge(session, agent, config.open_rubric, run_evaluator, cards.load(entry['card_path']),
                                    workspace, reference, source, build or '000', number if number is not None else 0, out,
                                    context)
        usd, estimated = estimate_cost(context, judge_model)
        feedback.update(
            case_version=version, source=dict(path=_relative(root, render), sha256=file_digest(render), kind=kind,
                                              round=number, build=build or '000'),
            rubric_sha256=run_evaluator['rubric_sha256'], started_at=started, ended_at=now(),
            judge_sessions=context['sessions'], judge_tokens=_total_tokens(context),
            judge_cost_usd=usd, judge_cost_estimated=estimated, judge_model=judge_model,
            accept_minor_max=config.open_rubric.accept_minor_max)
        dump(previous, feedback)
        return row_from_feedback(stem, feedback)
    except Exception as error:  # one failed case never stops the batch
        usd, estimated = estimate_cost(context, judge_model)
        dump(previous, {'status': 'failed', 'error': short(error, 500), 'case_version': version, 'judge_model': judge_model,
                        'started_at': started, 'ended_at': now(), 'judge_sessions': context['sessions'],
                        'judge_cost_usd': usd, 'judge_cost_estimated': estimated})
        return failed_row(stem, 'failed', short(error, 300), cost=usd)
    finally:
        shutil.rmtree(source, ignore_errors=True)


def _relative(root, path):
    try:
        return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        return Path(path).as_posix()


def _total_tokens(context):
    from ..usage.native import sum_tokens
    tokens = [value for value in context['tokens'] if value]
    return sum_tokens(tokens) if tokens else None


def _counts(row):
    count = row.get('counts') or {}
    return f'match={count.get("match")} difference={count.get("difference")} uncertain={count.get("uncertain")}'


def line(position, total, row):
    if row['status'] != 'ok':
        return f'[{position}/{total}] {row["stem"]}: {row["status"]} ({row["reason"]})'
    cost = row.get('cost')
    money = '$?' if cost is None else f'${cost:.4f}' + ('~' if row.get('cost_estimated') else '')
    return f'[{position}/{total}] {row["stem"]}: {row["decision"]} {_counts(row)} {money}'


def run(args, root=ROOT, session_for=None, say=print):
    """The `rejudge` command; returns the exit code (1 when any case failed)."""
    from ..agents.cli import load_config
    from .session import runner_for
    session_for = session_for or runner_for
    stems = [item.strip() for item in args.stems.split(',') if item.strip()] if args.stems else \
        list_stems(root, args.version, args.agent, args.model)
    if args.limit is not None:
        stems = stems[:args.limit]
    llm_path = Path(args.llm_config)
    llm = load_config(llm_path if llm_path.is_absolute() else Path(root) / llm_path)
    directory = output_directory(root, args.version, args.agent, args.model)
    say(f'rejudge: {args.version} {args.agent}/{model_slug(args.model)}, {len(stems)} case(s), judge '
        f'{args.judge_model or "the case model"}, output {_relative(root, directory)}', flush=True)
    failed = 0
    rows = []
    for position, stem in enumerate(stems, 1):
        row = rejudge_case(root, args.version, args.agent, args.model, stem, llm=llm, session_for=session_for,
                           judge_model=args.judge_model, force=args.force)
        failed += row['status'] == 'failed'
        rows.append(row)
        directory.mkdir(parents=True, exist_ok=True)
        write_index(directory, args.version, args.agent, args.model, [row])
        say(line(position, len(stems), row), flush=True)
    return 1 if failed else 0


# -- offline comparison ------------------------------------------------------------------------

def parse_spec(spec):
    """'VERSION:AGENT/MODEL' -> (version, agent, model)."""
    version, _, rest = spec.partition(':')
    agent, _, model = rest.partition('/')
    if not (is_model_slug(version) and agent and is_model_slug(model) and rest):
        raise ValueError(f'expected VERSION:AGENT/MODEL, got {spec}')
    return version, agent, model


def load_index(root, spec):
    version, agent, model = parse_spec(spec)
    path = output_directory(root, version, agent, model) / 'index.json'
    if not path.is_file():
        raise ValueError(f'no rejudge index for {spec}: {path}')
    return {row['stem']: row for row in read(path)['stems'] if row.get('status') == 'ok'}


def rank_key(row):
    return open_rubric.round_key(row.get('ranking_row', row['counts']))


def side(rows):
    decisions = {}
    for row in rows:
        decisions[row['decision']] = decisions.get(row['decision'], 0) + 1
    costs = [row['cost'] for row in rows if row['cost'] is not None]
    totals = {name: sum(row['counts'][name] for row in rows) for name in open_rubric.STATUSES}
    return {'cases': len(rows), 'decisions': dict(sorted(decisions.items())),
            'accepted': sum(open_rubric.visual_status(row.get('ranking_row', row['counts']),
                                                       accept_minor_max=row.get('accept_minor_max', 0)) == 'passed'
                            for row in rows), 'counts': totals,
            'cost': round(sum(costs), 4) if costs else None, 'cost_missing': len(rows) - len(costs)}


def compare(a_rows, b_rows):
    """Summary over the stems both indexes have ok: per side decisions, accepted, status counts, and b against a per stem.

    Acceptance uses the saved minor threshold (historical indexes remain strict). A stem is won
    by the side with the better severity-aware rank."""
    stems = sorted(set(a_rows) & set(b_rows))
    wins = ties = losses = 0
    for stem in stems:
        a, b = rank_key(a_rows[stem]), rank_key(b_rows[stem])
        wins += b > a
        ties += b == a
        losses += b < a
    return {'stems': stems, 'a': side([a_rows[stem] for stem in stems]), 'b': side([b_rows[stem] for stem in stems]),
            'b_vs_a': {'wins': wins, 'ties': ties, 'losses': losses}}


def run_compare(args, root=ROOT, say=print):
    summary = compare(load_index(root, args.a), load_index(root, args.b))
    say(f'rejudge-compare: {len(summary["stems"])} stem(s) ok in both: {", ".join(summary["stems"]) or "-"}')
    for label, spec in (('a', args.a), ('b', args.b)):
        part = summary[label]
        say(f'{label} {spec}: decisions {json.dumps(part["decisions"])} accepted {part["accepted"]}/{part["cases"]} '
            f'status counts {json.dumps(part["counts"])} judge cost ${part["cost"]}'
            + (f' ({part["cost_missing"]} without cost)' if part['cost_missing'] else ''))
    result = summary['b_vs_a']
    say(f'b vs a (fewest differences, then fewest uncertain): wins {result["wins"]} ties {result["ties"]} '
        f'losses {result["losses"]}')
    return 0
