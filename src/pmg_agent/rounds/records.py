"""Per-round agent records: numbering, validation, the build gate and the collected history.

A round is one successful build of a changed build.py; round 0 is the first. After each
round the agent writes rounds/round-<k>.json in its workspace. build-material refuses the
next build until that record is valid and freezes it into the round's build directory;
the runner later joins the records with the builds into evidence/attempt-<n>/rounds.json.

When the task's evaluator is enabled (run.evaluator in the manifest), a passed build that starts a
round also gets builds/<n>/evaluation-trigger.json; the runner's worker answers it with
builds/<n>/evaluation/ (feedback.json, feedback.md, done.json). The records then also carry an
`evaluator` response, and the gate waits for a pending evaluation. In a task whose run.evaluator also has
`deliver_round`, the stopping record may name an earlier round to deliver instead of its own (the runner
then re-delivers that round's saved build); `verdict`, `delivered` and `archive` follow that choice.

With `run.evaluator.review == "replaced"` (`run --evaluator 1`) the judge replaces the agent's own review: the
agent's record is a reduced work record (work.schema.json), the runner writes each round's review
(evaluator/review.json) and judged.py applies the same gate, verdict, delivered round and archive on both.
"""
import difflib
from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path

from jsonschema import Draft202012Validator

from . import judged
from ..sbs import graph as sbs_graph
from ..evaluator.files import (EVALUATION, FEEDBACK, FEEDBACK_MD, RENDER, evaluation_state, feedback_improvements,
                              load_json, read_done, wait_timeout)

SCHEMA_PATH = Path(__file__).with_name('round.schema.json')
# Stop reasons that accept the final render; the last round's record is the visual verdict.
ACCEPTING = ('matches', 'only_minor_differences')
# Modification rounds after round 0; a round is one cheap pysbs build.
DEFAULT_MAX_ROUNDS = 6
ROUNDS = 'rounds'
BUILDS = 'builds'
BUILD_SCRIPT = 'build.py'
FROZEN = 'round.json'


def record_path(workspace, number):
    return Path(workspace) / ROUNDS / f'round-{number}.json'


def passed_builds(builds):
    """[(name, build.py bytes or None)] of passed builds under `builds`, in build order."""
    rows = []
    if not Path(builds).is_dir():
        return rows
    for build in sorted(item for item in Path(builds).iterdir() if item.is_dir() and item.name.isdigit()):
        try:
            passed = json.loads((build / 'build.json').read_text(encoding='utf-8')).get('status') == 'passed'
        except (OSError, ValueError):
            passed = False
        if passed:
            script = build / BUILD_SCRIPT
            rows.append((build.name, script.read_bytes() if script.is_file() else None))
    return rows


def number_rounds(builds):
    """{name: (round, repeat_of)}: a rebuild of the previous build's unchanged script is not a new round."""
    table, previous, count = {}, None, 0
    for name, script in builds:
        if previous is not None and script is not None and script == previous[1]:
            table[name] = (previous[2], previous[0])
        else:
            table[name] = (count, None)
            count += 1
        previous = (name, script, table[name][0])
    return table


def round_builds(table):
    """{round: [build names]}, the first build of each round first."""
    rounds = {}
    for name, (number, _) in table.items():
        rounds.setdefault(number, []).append(name)
    return rounds


def evaluator_enabled(evaluator):
    """True for a run.evaluator mapping that enables the evaluator."""
    return isinstance(evaluator, dict) and evaluator.get('enabled') is True


def review_replaced(evaluator):
    """True for a run.evaluator mapping whose judge replaces the agent's own review (the agent writes work records only)."""
    return evaluator_enabled(evaluator) and evaluator.get('review') == 'replaced'


def evaluator_delivers(evaluator):
    """True for a run.evaluator mapping that enables the evaluator and lets the final record choose the round."""
    return evaluator_enabled(evaluator) and evaluator.get('deliver_round') is True


@dataclass(frozen=True)
class RoundRules:
    """The round limit and the evaluator rules a task runs under.

    `evaluator` is the enabled run.evaluator mapping, or None when the evaluator is off, so consumers
    test its truthiness. Agent-side tools build the rules from the staging manifest, the runner from
    its own copy of the task's settings."""
    max_rounds: int
    evaluator: dict = None

    @property
    def replaced(self):
        """True when the judge reviews every round and decides stop and delivery (agent records are work records)."""
        return review_replaced(self.evaluator)

    @property
    def delivery_choice(self):
        """True when the stopping record may name an earlier round to deliver (evaluating tasks only)."""
        return evaluator_delivers(self.evaluator)

    @classmethod
    def from_run(cls, max_rounds, run_evaluator=None):
        return cls(max_rounds, run_evaluator if evaluator_enabled(run_evaluator) else None)

    @classmethod
    def from_manifest(cls, path):
        """run.max_rounds and run.evaluator of a manifest; defaults for an unreadable manifest."""
        try:
            run = json.loads(Path(path).read_text(encoding='utf-8-sig'))['run']
            max_rounds, evaluator = run.get('max_rounds'), run.get('evaluator')
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            max_rounds = evaluator = None
        return cls.from_run(max_rounds if type(max_rounds) is int and max_rounds > 0 else DEFAULT_MAX_ROUNDS,
                            evaluator)


def _ids(items, key='id'):
    return [item.get(key) for item in items if isinstance(item, dict)]


@lru_cache(maxsize=None)
def _validator(path):
    return Draft202012Validator(json.loads(Path(path).read_text(encoding='utf-8')))


def schema_errors(path, record):
    """Problems with `record` against the JSON schema at `path`."""
    return [f'{".".join(map(str, error.absolute_path)) or "record"}: {error.message}'
            for error in _validator(path).iter_errors(record)]


def _schema_problems(record):
    return schema_errors(SCHEMA_PATH, record)


def load_record(workspace, number, build):
    """(record, problems) of round `number` whose first build is `build`: the frozen copy wins over later edits."""
    current, status = load_json(record_path(workspace, number))
    frozen, _ = load_json(Path(workspace) / BUILDS / build / FROZEN)
    problems = []
    record = frozen if frozen is not None else current
    if frozen is not None and current != frozen:
        problems.append('record changed after the next build started; the frozen copy is used')
    if record is None:
        problems.append(f'rounds/round-{number}.json is {status}')
    return record, problems


def freeze(workspace, build, record):
    """Write the round's frozen record copy into its build directory unless it exists."""
    frozen = Path(workspace) / BUILDS / build / FROZEN
    if not frozen.exists():
        frozen.write_text(json.dumps(record, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def _delivery_problems(record, number, rules, earlier):
    """Problems with a record's deliver_round (only called when it is not null); `earlier` are the earlier entries."""
    choice = record['deliver_round']
    if not rules.delivery_choice:
        return ['deliver_round is not available in this task']
    found = []
    if record['decision'] != 'stop':
        found.append('deliver_round is only allowed on a record that decides stop')
    if choice >= number:
        found.append(f'deliver_round must be an earlier round than {number}; leave it null to deliver round {number}')
        return found
    target = next((entry for entry in earlier if entry['round'] == choice), None)
    if target is None:
        found.append(f'deliver_round {choice} is not a round with a passed build')
    elif target['problems'] or target['record'] is None:
        found.append(f'deliver_round {choice} has no valid record (round {choice} has problems)')
    elif record['stop_reason'] in ACCEPTING and any(item['severity'] == 'major' for item in target['record']['observations']):
        found.append(f'stop_reason {record["stop_reason"]} accepts delivered round {choice}, '
                     "so none of that round's own observations may be major")
    if not str(record.get('deliver_reason') or '').strip():
        found.append('deliver_reason is required when deliver_round is set')
    return found


def check_record(record, number, builds, previous, rules, evaluation=None, schema_problems=None, earlier=()):
    """Problems with round `number`'s record.

    `previous` is round number-1's schema-valid record; None in round 0, or when that record
    is unusable (already reported for its own round), which skips the addressed check.
    `evaluation` is None unless the evaluator is enabled; then it is load_records' per-entry facts:
    {'done': this round's done.json mapping or None, 'previous_improvements': round number-1's
    improvements when its evaluation succeeded}. `schema_problems` is the record's schema check
    when the caller already ran it. `earlier` are the entries of the rounds before this one (load_records'),
    used to check deliver_round.
    """
    problems = _schema_problems(record) if schema_problems is None else list(schema_problems)
    if problems:
        return problems
    if record['round'] != number:
        problems.append(f'round is {record["round"]}, expected {number}')
    if record['build'] not in builds:
        problems.append(f'build is {record["build"]}, expected {builds[0]}')
    based = record['based_on_round']
    if number and not based < number:
        problems.append(f'based_on_round must be an earlier round than {number}')
    addressed = _ids(record['addressed'], 'suggestion')
    if number and previous is not None:
        planned = _ids(previous['next'])
        improvements = _ids(evaluation['previous_improvements']) if evaluation else []
        if sorted(addressed) != sorted(planned + improvements):
            if improvements:
                problems.append(f'addressed must list each suggestion and evaluator improvement of round '
                                f'{number - 1} exactly once: {planned + improvements}')
            else:
                problems.append(f'addressed must list each suggestion of round {number - 1} exactly once: {planned}')
    for change in record['changes']:
        if change['suggestion'] is not None and change['suggestion'] not in addressed:
            problems.append(f'change cites {change["suggestion"]}, which is not in addressed')
    observations = _ids(record['observations'])
    for kind, values in (('d', observations), ('s', _ids(record['next']))):
        if any(not value.startswith(f'r{number}-{kind}') for value in values) or len(set(values)) != len(values):
            problems.append(f'{"observation" if kind == "d" else "next"} ids must be unique and start with r{number}-{kind}')
    for suggestion in record['next']:
        missing = [target for target in suggestion['targets'] if target not in observations]
        if missing:
            problems.append(f'{suggestion["id"]} targets unknown observations {missing}')
    if record['stop_reason'] in ACCEPTING and any(item['severity'] == 'major' for item in record['observations']):
        problems.append(f'stop_reason {record["stop_reason"]} accepts the render, so no observation may be major')
    if record.get('deliver_round') is not None:
        problems += _delivery_problems(record, number, rules, earlier)
    if number >= rules.max_rounds and record['decision'] != 'stop':
        problems.append(f'round {number} is the last allowed round (limit {rules.max_rounds}); decision must be stop')
    if evaluation is not None:
        response = record.get('evaluator')
        if response is None:
            problems.append('evaluator response is required (evaluator.read, evaluator.agrees, evaluator.note)')
        elif evaluation['done'] and evaluation['done']['status'] == 'ok':
            if response['read'] is not True:
                problems.append('this round was evaluated, so evaluator.read must be true')
            if response['agrees'] is None:
                problems.append('this round was evaluated, so evaluator.agrees must be yes, partly or no')
        elif response['agrees'] is not None:
            problems.append('no evaluator feedback exists for this round, so evaluator.agrees must be null')
    return problems


def load_records(workspace, rules):
    """Validate every round's record in order; frozen copies win over later edits.

    The evaluator rules apply only when `rules.evaluator` is set. Returns (entries, table) where each
    entry has round, builds, record (or None), problems and evaluation (None without the evaluator, else
    {'done': the round's done.json mapping or None, 'previous_improvements': the improvements of the
    previous round's successful evaluation}).
    """
    workspace = Path(workspace)
    table = number_rounds(passed_builds(workspace / BUILDS))
    entries, previous, previous_build = [], None, None
    for number, builds in sorted(round_builds(table).items()):
        record, problems = load_record(workspace, number, builds[0])
        evaluation = None
        if rules.evaluator:
            evaluation = {'done': read_done(workspace / BUILDS / builds[0]),
                          'previous_improvements': (feedback_improvements(workspace / BUILDS / previous_build)
                                                    if previous_build else [])}
        schema_problems = None
        if record is not None:
            schema_problems = _schema_problems(record)
            problems += check_record(record, number, builds, previous, rules, evaluation, schema_problems, entries)
        entries.append({'round': number, 'builds': builds, 'record': record, 'problems': problems,
                        'evaluation': evaluation})
        previous = record if record is not None and not schema_problems else None
        previous_build = builds[0]
    return entries, table


def gate(workspace, rules):
    """Before a new build: the latest round needs a valid record that does not stop. Freezes it.

    With the evaluator enabled, a still-running evaluation of the latest round also holds the build back
    until it finishes or its wait timeout passes (then it counts as unavailable).
    """
    if rules.replaced:
        return judged.gate(workspace, rules)
    entries, _ = load_records(workspace, rules)
    if not entries:
        return
    latest = entries[-1]
    number, build = latest['round'], latest['builds'][0]
    if rules.evaluator:
        state, _ = evaluation_state(Path(workspace) / BUILDS / build, wait_timeout(rules.evaluator))
        if state == 'pending':
            raise ValueError(f'the evaluation of round {number} (build {build}) is still running, so no new build was '
                             'started. Run the evaluation command from the task prompt (evaluation-feedback) to wait for '
                             f'it, read builds/{build}/evaluation/feedback.md if it succeeded, then write or update '
                             f'{ROUNDS}/round-{number}.json and build again.')
    if latest['problems']:
        raise ValueError(f'round {number} (build {build}) has no valid record, so no new build was started. '
                         f'View builds/{build}/{RENDER}, compare it with the reference, then write '
                         f'{ROUNDS}/round-{number}.json following {SCHEMA_PATH.as_posix()}. Problems: '
                         + '; '.join(latest['problems']))
    if latest['record']['decision'] == 'stop':
        raise ValueError(f'round {number} decided stop; no further builds are allowed. '
                         'Finish the visual evidence and manifest instead.')
    freeze(workspace, build, latest['record'])


def _entry_problems(entries):
    found = [f'round {entry["round"]}: {problem}' for entry in entries for problem in entry['problems']]
    if entries and not entries[-1]['problems'] and entries[-1]['record']['decision'] != 'stop':
        found.append(f'round {entries[-1]["round"]}: the last round must decide stop')
    return found


def problems(workspace, rules):
    """Delivery-level problems: every round recorded and valid, and the last round decided stop."""
    if rules.replaced:
        return judged.problems(workspace, rules)
    return _entry_problems(load_records(workspace, rules)[0])


def _delivered(entries):
    """{'round', 'build', 'final_round'} of a validly stopped task, else None.

    `round` is the delivered round: the stopping record's deliver_round when it names one, else its own."""
    if not entries or entries[-1]['problems'] or entries[-1]['record']['decision'] != 'stop':
        return None
    last = entries[-1]
    number = last['record'].get('deliver_round')
    number = last['round'] if number is None else number
    entry = next(item for item in entries if item['round'] == number)
    return {'round': number, 'build': entry['builds'][0], 'final_round': last['round']}


def delivered(workspace, rules):
    """The delivered round of a validly stopped task: {'round', 'build', 'final_round'}, else None."""
    if rules.replaced:
        return judged.delivered(workspace, rules)
    return _delivered(load_records(workspace, rules)[0])


def verdict(workspace, rules):
    """Visual acceptance from the last round's record: (status, delivered round number or None).

    passed when it validly stops with an accepting reason, failed for any other stop reason,
    not_checked when the last round has no valid stopping record. The stop reason applies to the
    delivered round, which is the last round unless the record names an earlier one (deliver_round).
    With the judge replacing the review, the judge's decision on its best reviewed round decides (see judged.py).
    """
    if rules.replaced:
        return judged.verdict(workspace, rules)
    entries, _ = load_records(workspace, rules)
    chosen = _delivered(entries)
    if chosen is None:
        return 'not_checked', None
    return ('passed' if entries[-1]['record']['stop_reason'] in ACCEPTING else 'failed'), chosen['round']


def graph_stats(sbs):
    try:
        graphs = sbs_graph.extract(sbs)['graphs']
    except Exception as error:
        return {'error': f'{type(error).__name__}: {error}'}
    if len(graphs) != 1:
        return {'graphs': len(graphs)}
    graph = graphs[0]
    stats = graph['stats']
    return {'nodes': stats['nodes'], 'edges': stats['edges'], 'filters': stats['filters'],
            'instances': stats['instances'], 'pixel_processors': stats['filters'].get('pixelprocessor', 0),
            'fx_maps': stats['filters'].get('fxmaps', 0), 'frames': len(graph['frames']),
            'exposed_inputs': len(graph['inputs'])}


def evaluation_summary(build, done):
    """The row's evaluator facts from builds/<n>/evaluation/, or None when the build was not evaluated."""
    if done is None:
        return None
    summary = {'status': done['status'], 'reason': done.get('reason'), 'wait_seconds': done.get('wait_seconds'),
               'cost': done.get('cost')}
    feedback, _ = load_json(Path(build) / EVALUATION / FEEDBACK)
    if done['status'] == 'ok' and isinstance(feedback, dict):
        items = [item for item in feedback.get('criteria', []) if isinstance(item, dict)]
        # Open-rubric feedback has a status per check and their counts; category-v3 and archived prompted feedback, scores.
        shape = ({'counts': feedback['counts'], 'statuses': {item.get('id'): item.get('status') for item in items}}
                 if isinstance(feedback.get('counts'), dict) else {'scores': {item.get('id'): item.get('score') for item in items}})
        summary.update(decision=feedback.get('decision'), **shape,
                       improvements=[item.get('id') for item in feedback.get('improvements', [])
                                     if isinstance(item, dict)],
                       targets_sha256=feedback.get('targets_sha256'),
                       feedback=f'{BUILDS}/{Path(build).name}/{EVALUATION}/{FEEDBACK}',
                       feedback_md=f'{BUILDS}/{Path(build).name}/{EVALUATION}/{FEEDBACK_MD}')
    return summary


def _evaluator_overview(joined, delivery=None):
    """rounds.json's top-level `evaluator`: the score trajectory, the final decision and verdict agreement.

    The final decision and scores are those of the last round, or, with `delivery` (a mapping with the
    delivered `round` or None, for a task that may choose it), of the delivered round; the agent's verdict
    is still the last record's. `last_round_decision` then keeps the actual last round's decision."""
    trajectory = {row['round']: row['evaluator']['scores'] for row in joined
                  if isinstance(row.get('evaluator'), dict) and row['evaluator'].get('scores') is not None}
    last = joined[-1] if joined else {}
    shown = next((row for row in joined if delivery and row['round'] == delivery['round']), last)
    final = shown.get('evaluator') if isinstance(shown.get('evaluator'), dict) else {}
    decision = final.get('decision') if final.get('status') == 'ok' else None
    stopped = last.get('decision') == 'stop'
    accepted = last.get('stop_reason') in ACCEPTING if stopped else None
    # Agreement is only defined when the agent stopped and the last round was evaluated successfully.
    agreement = (accepted == (decision == 'provisional_visual_accept')) if accepted is not None and decision else None
    overview = {'trajectory': trajectory, 'final_decision': decision,
                'final_scores': final.get('scores') if decision else None,
                'agent_accepts': accepted, 'verdict_agreement': agreement}
    if delivery is not None:
        latest = last.get('evaluator') if isinstance(last.get('evaluator'), dict) else {}
        overview['last_round_decision'] = latest.get('decision') if latest.get('status') == 'ok' else None
    return overview


def script_diff(workspace, target, by_round, number, build, based):
    """The row keys for round-<number>.diff (build.py against the based-on round's), written into `target`; {} if none."""
    parent = by_round.get(based) if isinstance(based, int) else None
    if parent is None:
        return {}
    old = Path(workspace) / BUILDS / parent['builds'][0] / BUILD_SCRIPT
    new = Path(workspace) / BUILDS / build / BUILD_SCRIPT
    if not (old.is_file() and new.is_file()):
        return {}
    diff = ''.join(difflib.unified_diff(
        old.read_text(encoding='utf-8', errors='replace').splitlines(keepends=True),
        new.read_text(encoding='utf-8', errors='replace').splitlines(keepends=True),
        f'round-{based}/{BUILD_SCRIPT}', f'round-{number}/{BUILD_SCRIPT}'))
    (target / f'round-{number}.diff').write_text(diff, encoding='utf-8')
    return {'script_diff': f'{ROUNDS}/round-{number}.diff',
            'script_diff_lines': sum(1 for line in diff.splitlines() if line[:1] in '+-' and line[:3] not in ('+++', '---'))}


def row_base(entry, stem):
    """The first keys of a joined row: the round's builds and artifact paths, no record yet."""
    build = entry['builds'][0]
    return {'round': entry['round'], 'build': build, 'rebuilds': entry['builds'][1:],
            'sbs': f'{BUILDS}/{build}/{stem}.sbs', 'build_script': f'{BUILDS}/{build}/{BUILD_SCRIPT}',
            'render': f'{BUILDS}/{build}/{RENDER}', 'record': None, 'problems': entry['problems']}


def copy_record(target, number, record, row):
    """Write the effective record into `target` and point the row at it."""
    (target / f'round-{number}.json').write_text(json.dumps(record, ensure_ascii=False, indent=2) + '\n',
                                                  encoding='utf-8')
    row['record'] = f'{ROUNDS}/round-{number}.json'


def row_tail(workspace, target, by_round, stem, entry, row, scores):
    """Append the script diff, graph stats and scores to a joined row."""
    number, build, record = entry['round'], entry['builds'][0], entry['record']
    based = record.get('based_on_round') if isinstance(record, dict) else (number - 1 if number else None)
    row.update(script_diff(workspace, target, by_round, number, build, based))
    sbs = Path(workspace) / BUILDS / build / f'{stem}.sbs'
    row['graph'] = graph_stats(sbs) if sbs.is_file() else None
    if scores and build in scores:
        row['scores'] = scores[build]


def write_table(directory, table, joined, found):
    """Write rounds.json and return the run.json summary."""
    (directory / 'rounds.json').write_text(json.dumps(table, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    last = joined[-1] if joined else {}
    return {'rounds': len(joined), 'recorded': sum(row['record'] is not None for row in joined),
            'last_decision': last.get('decision'), 'stop_reason': last.get('stop_reason'),
            'problems': len(found), 'table': 'rounds.json'}


def archive(workspace, directory, stem, rules, scores=None):
    """Write directory/rounds/ (effective records, build.py diffs) and the joined rounds.json.

    `directory` is evidence/attempt-<n>, whose builds/ already holds the archived builds.
    Returns (summary for run.json, evaluator overview or None when the evaluator is off). When the rules let
    the final record choose the delivered round, rounds.json also gets delivered_round and delivered_build.
    """
    if rules.replaced:
        return judged.archive(workspace, directory, stem, rules, scores)
    entries, _ = load_records(workspace, rules)
    workspace, directory = Path(workspace), Path(directory)
    target = directory / ROUNDS
    joined, previous = [], None
    by_round = {entry['round']: entry for entry in entries}
    for entry in entries:
        number, build, record = entry['round'], entry['builds'][0], entry['record']
        evaluation = entry['evaluation']
        target.mkdir(parents=True, exist_ok=True)
        row = row_base(entry, stem)
        if isinstance(record, dict):
            copy_record(target, number, record, row)
            status = {item.get('suggestion'): item for item in record.get('addressed', []) if isinstance(item, dict)}
            row['previous_suggestions'] = [
                {**suggestion, 'status': status.get(suggestion.get('id'), {}).get('status'),
                 'note': status.get(suggestion.get('id'), {}).get('note')}
                for suggestion in (previous or {}).get('next', [])]
            for key in ('based_on_round', 'changes', 'observations', 'versus_previous', 'decision', 'stop_reason', 'next'):
                row[key] = record.get(key)
            if evaluation is not None:
                row['evaluator_response'] = record.get('evaluator')
                row['previous_improvements'] = [
                    {**item, 'status': status.get(item['id'], {}).get('status'),
                     'note': status.get(item['id'], {}).get('note')}
                    for item in evaluation['previous_improvements']]
        if evaluation is not None:
            row['evaluator'] = evaluation_summary(workspace / BUILDS / build, evaluation['done'])
        row_tail(workspace, target, by_round, stem, entry, row, scores)
        joined.append(row)
        previous = record if isinstance(record, dict) else None
    found = _entry_problems(entries)
    table = {'max_rounds': rules.max_rounds, 'problems': found, 'rounds': joined}
    chosen = _delivered(entries)
    if rules.delivery_choice:
        table.update(delivered_round=chosen['round'] if chosen else None,
                     delivered_build=chosen['build'] if chosen else None)
    overview = None
    if rules.evaluator:
        overview = _evaluator_overview(joined, (chosen or {'round': None}) if rules.delivery_choice else None)
    if overview is not None:
        table['evaluator'] = overview
    return write_table(directory, table, joined, found), overview


def evaluator_summary(overview):
    """The overview facts run.json keeps (None for each when there is no overview)."""
    keys = ('final_decision', 'final_counts' if 'final_counts' in (overview or {}) else 'final_scores', 'verdict_agreement')
    if 'last_round_decision' in (overview or {}):
        keys += ('last_round_decision',)
    return {key: (overview or {}).get(key) for key in keys}
