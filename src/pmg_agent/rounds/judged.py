"""Rounds of a task whose judge replaces the agent's own review (`run --evaluator 1`, run.evaluator.review "replaced").

The agent writes only a work record per round (rounds/round-<k>.json, work.schema.json: what it changed and what
became of the judge's improvements). The runner's worker writes the review of each round beside the judge's
feedback (builds/<n>/evaluation/review.json, evaluator/review.py): observations, comparison with the previous
reviewed round, continue/stop and the next suggestions, all derived from the judge's validated result. This module
checks the work records against the reviews, gates builds on both, picks the delivered round (the reviewed round with
the best severity-aware rank, then the later one) and joins work records and reviews into
rounds.json. rounds.py dispatches here when
`RoundRules.replaced` is set; mode 0 never reaches this module.
"""
from pathlib import Path

from . import records as rounds
from ..evaluator import files, open_rubric
from ..evaluator.review import SOURCE

WORK_SCHEMA_PATH = Path(__file__).with_name('work.schema.json')
ACCEPT = 'no_difference_observed'


def carried(entries):
    """The improvements the next round must address: the last ok-reviewed round's that no later record marked done.

    `entries` are the earlier rounds' entries. Right after a reviewed round that is all of its improvements; after a
    round without a review (the judge was unavailable) it is the last reviewed round's improvements still open."""
    last = next((entry for entry in reversed(entries) if entry['review_state'] == 'ok'), None)
    if last is None:
        return []
    latest = {}
    for entry in entries:
        if entry['round'] > last['round'] and isinstance(entry['record'], dict) and not entry['schema_problems']:
            latest.update({item['suggestion']: item['status'] for item in entry['record']['addressed']})
    return [item for item in last['review']['next'] if latest.get(item['id']) != 'done']


def check_work_record(record, number, builds, expected, schema_problems):
    """Problems with round `number`'s work record; `expected` are the improvements it must address (see carried)."""
    if schema_problems:
        return list(schema_problems)
    problems = []
    if record['round'] != number:
        problems.append(f'round is {record["round"]}, expected {number}')
    if record['build'] not in builds:
        problems.append(f'build is {record["build"]}, expected {builds[0]}')
    if number and not record['based_on_round'] < number:
        problems.append(f'based_on_round must be an earlier round than {number}')
    addressed = [item['suggestion'] for item in record['addressed']]
    wanted = [item['id'] for item in expected]
    if sorted(addressed) != sorted(wanted):
        problems.append(f'addressed must list each improvement of the last reviewed round exactly once: {wanted}')
    for change in record['changes']:
        if change['suggestion'] is not None and change['suggestion'] not in addressed:
            problems.append(f'change cites {change["suggestion"]}, which is not in addressed')
    return problems


def load_records(workspace, rules):
    """Validate every round's work record against the reviews; frozen copies win over later edits.

    Returns (entries, table); each entry has round, builds, record (or None), problems, schema_problems, `expected`
    (the improvements the record must address), review_state (ok, unavailable or pending), review and done."""
    workspace = Path(workspace)
    table = rounds.number_rounds(rounds.passed_builds(workspace / rounds.BUILDS))
    entries = []
    for number, builds in sorted(rounds.round_builds(table).items()):
        build = workspace / rounds.BUILDS / builds[0]
        record, problems = rounds.load_record(workspace, number, builds[0])
        schema_problems = None
        expected = carried(entries) if number else []
        if record is not None:
            schema_problems = rounds.schema_errors(WORK_SCHEMA_PATH, record)
            problems += check_work_record(record, number, builds, expected, schema_problems)
        state, review = files.review_state(build, files.wait_timeout(rules.evaluator, number))
        entries.append({'round': number, 'builds': builds, 'record': record, 'problems': problems,
                        'schema_problems': schema_problems, 'expected': expected, 'review_state': state,
                        'review': review, 'done': files.read_done(build)})
    return entries, table


def _ended(entries, rules):
    """True when the judge ended the task: the last round's review stops, or the round cap was reached."""
    last = entries[-1]
    if last['review_state'] == 'ok':
        return last['review']['decision'] == 'stop'
    return last['review_state'] == 'unavailable' and last['round'] >= rules.max_rounds


def gate(workspace, rules):
    """Before a new build: the latest round needs its review (or a lapsed wait) and a valid work record, and must not end the task."""
    entries, _ = load_records(workspace, rules)
    if not entries:
        return
    latest = entries[-1]
    number, build = latest['round'], latest['builds'][0]
    if latest['review_state'] == 'pending':
        raise ValueError(f'the judge has not yet reviewed round {number} (build {build}), so no new build was started. '
                         'Run the evaluation command from the task prompt (evaluation-feedback) to wait for it, '
                         'then follow the last line of its output.')
    if latest['problems']:
        raise ValueError(f'round {number} (build {build}) has no valid work record, so no new build was started. '
                         f'Write {rounds.ROUNDS}/round-{number}.json following {WORK_SCHEMA_PATH.as_posix()}. '
                         'Problems: ' + '; '.join(latest['problems']))
    if latest['review_state'] == 'ok' and latest['review']['decision'] == 'stop':
        raise ValueError(f'the judge stopped the task after round {number} ({latest["review"]["stop_reason"]}); '
                         'no further builds are allowed. Finish the manifest instead.')
    if number >= rules.max_rounds:
        raise ValueError(f'round {number} is the last allowed round (limit {rules.max_rounds}); '
                         'no further builds are allowed. Finish the manifest instead.')
    rounds.freeze(workspace, build, latest['record'])


def _entry_problems(entries, rules):
    found = [f'round {entry["round"]}: {problem}' for entry in entries for problem in entry['problems']]
    if entries and not _ended(entries, rules):
        last = entries[-1]
        found.append(f'round {last["round"]}: the task ended before the judge stopped it '
                     f'(review {last["review_state"]}'
                     + (f', {last["review"]["decision"]}' if last['review_state'] == 'ok' else '') + ')')
    return found


def problems(workspace, rules):
    """Delivery-level problems: every round has a valid work record and the judge (or the round cap) ended the task."""
    return _entry_problems(load_records(workspace, rules)[0], rules)


def _delivered(entries, rules):
    """{'round', 'build', 'final_round'}: the best ok-reviewed round of a validly ended task, else None."""
    if not entries or entries[-1]['problems'] or not _ended(entries, rules):
        return None
    reviewed = [entry for entry in entries if entry['review_state'] == 'ok'
                and isinstance(entry['review'].get('ranking_row'), dict)]
    if not reviewed:
        return None
    best = open_rubric.best_round([entry['review']['ranking_row'] for entry in reviewed])['round']
    entry = next(item for item in reviewed if item['round'] == best)
    return {'round': best, 'build': entry['builds'][0], 'final_round': entries[-1]['round']}


def delivered(workspace, rules):
    """The delivered round of a validly ended task: {'round', 'build', 'final_round'}, else None."""
    return _delivered(load_records(workspace, rules)[0], rules)


def verdict(workspace, rules):
    """Visual acceptance from the judge: (status, delivered round or None).

    Passed with all checks matching or bounded minor-only differences; not_checked with only unresolved
    evidence, no ok review, or an invalidly ended task."""
    entries, _ = load_records(workspace, rules)
    chosen = _delivered(entries, rules)
    if chosen is None:
        return 'not_checked', None
    review = next(entry['review'] for entry in entries if entry['round'] == chosen['round'])
    accept_minor_max = (rules.evaluator.get('accept_minor_max', open_rubric.DEFAULT_ACCEPT_MINOR_MAX)
                        if isinstance(rules.evaluator, dict) else open_rubric.DEFAULT_ACCEPT_MINOR_MAX)
    return open_rubric.visual_status(review['ranking_row'], accept_minor_max=accept_minor_max), chosen['round']


def _overview(joined, chosen):
    """rounds.json's top-level `evaluator`: the per-round status counts and the judge's decision on the delivered round."""
    trajectory = {row['round']: row['evaluator']['counts'] for row in joined
                  if isinstance(row.get('evaluator'), dict) and row['evaluator'].get('counts') is not None}

    def decision(row):
        summary = row.get('evaluator') if isinstance(row, dict) else None
        return summary.get('decision') if isinstance(summary, dict) and summary.get('status') == 'ok' else None

    shown = next((row for row in joined if chosen and row['round'] == chosen['round']), None)
    final = decision(shown)
    return {'trajectory': trajectory, 'final_decision': final,
            'final_counts': shown['evaluator'].get('counts') if final else None,
            'agent_accepts': None, 'verdict_agreement': None,
            'last_round_decision': decision(joined[-1]) if joined else None,
            'delivered_by': 'judge' if chosen else None}


def archive(workspace, directory, stem, rules, scores=None):
    """Write directory/rounds/ (the work records, build.py diffs) and the joined rounds.json.

    Each row joins the agent's work fields with the runner's review (`review_source: open-rubric`).
    Returns (summary for run.json, evaluator overview)."""
    entries, _ = load_records(workspace, rules)
    workspace, directory = Path(workspace), Path(directory)
    target = directory / rounds.ROUNDS
    joined = []
    by_round = {entry['round']: entry for entry in entries}
    for entry in entries:
        number, build, record = entry['round'], entry['builds'][0], entry['record']
        review, state = entry['review'], entry['review_state']
        target.mkdir(parents=True, exist_ok=True)
        row = {**rounds.row_base(entry, stem), 'review_source': SOURCE, 'review_status': state}
        if isinstance(record, dict):
            rounds.copy_record(target, number, record, row)
            status = {item.get('suggestion'): item for item in record.get('addressed', []) if isinstance(item, dict)}
            for key in ('based_on_round', 'addressed', 'changes'):
                row[key] = record.get(key)
            row['previous_improvements'] = [
                {**item, 'status': status.get(item['id'], {}).get('status'), 'note': status.get(item['id'], {}).get('note')}
                for item in entry['expected']]
        ok = state == 'ok'
        row['review_reason'] = None if ok else review.get('reason')
        row['judge_decision'] = review['judge_decision'] if ok else None
        for key in ('observations', 'versus_previous', 'decision', 'stop_reason', 'next'):
            row[key] = review.get(key) if ok else None
        if (directory / rounds.BUILDS / build / files.EVALUATION / files.REVIEW).is_file():
            row['review'] = f'{rounds.BUILDS}/{build}/{files.EVALUATION}/{files.REVIEW}'
        row['evaluator'] = rounds.evaluation_summary(workspace / rounds.BUILDS / build, entry['done'])
        rounds.row_tail(workspace, target, by_round, stem, entry, row, scores)
        joined.append(row)
    found = _entry_problems(entries, rules)
    chosen = _delivered(entries, rules)
    table = {'max_rounds': rules.max_rounds, 'problems': found, 'review': 'replaced', 'rounds': joined,
             'delivered_round': chosen['round'] if chosen else None,
             'delivered_build': chosen['build'] if chosen else None, 'delivered_by': 'judge' if chosen else None}
    overview = _overview(joined, chosen)
    table['evaluator'] = overview
    return rounds.write_table(directory, table, joined, found), overview
