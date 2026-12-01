"""The runner's review of a round, derived from the open-rubric judge's validated feedback.

With `run --evaluator 1` the judge replaces the agent's own review: the agent writes only a work record
(what it changed), and the runner writes this review beside the feedback, in builds/<n>/evaluation/review.json,
with the observations, comparison with the previous reviewed round, continue/stop decision and next
suggestions. Nothing in it comes from the agent. Pure functions; the worker writes the file.

Differences drive revisions. Uncertainty alone stops without visual acceptance because the current loop has no
evidence-acquisition stage; it is reported separately with the requested evidence, never as a minor difference.
"""
from . import open_rubric

SOURCE = 'open-rubric'
# Round-record aspects for the card's layers (the record enum says colour, the card says color).
ASPECTS = {'structure': 'structure', 'color': 'colour', 'detail': 'detail'}
DEFAULT_ASPECT = 'structure'
LISTED = ('difference', 'uncertain')


def head(run_evaluator, build, number):
    """Fields every review has: its source, the round, the judge and the rubric."""
    return {'source': SOURCE, 'round': number, 'build': build, 'judge_agent': run_evaluator.get('judge_agent'),
            'judge_model': run_evaluator.get('judge_model'), 'rubric_version': run_evaluator.get('rubric_version')}


def unavailable(run_evaluator, build, number, reason):
    """The review of a round the judge could not evaluate: no observations, decision or suggestions."""
    return {'status': 'unavailable', **head(run_evaluator, build, number), 'reason': reason}


def _observations(feedback, card, number):
    layers = {item['check_id']: item['layer'] for item in open_rubric.checks(card)}
    rows = []
    for status in LISTED:  # every difference first, then every uncertain check, each in card order
        for item in feedback['criteria']:
            if item['status'] == status:
                rows.append({'criterion': item['id'], 'rule_id': item.get('rule_id'),
                             'aspect': ASPECTS.get(layers.get(item['id']), DEFAULT_ASPECT),
                             **open_rubric.assessment(item),
                             'status': status, 'render': item['candidate_observation'], 'difference': item['difference'],
                             'suggestion': item.get('suggestion')})
    return [{'id': f'r{number}-d{index}', **row} for index, row in enumerate(rows, 1)]


def _versus(row, statuses, previous):
    """Better, same or worse than the previous reviewed round by (differences, uncertain), with the check ids that moved."""
    if previous is None:
        return None
    now, before = open_rubric.round_key(row), open_rubric.round_key(previous['ranking_row'])
    earlier = previous['statuses']
    return {'against_round': previous['round'],
            'overall': 'better' if now > before else 'worse' if now < before else 'same',
            'improved': [name for name, status in statuses.items()
                         if earlier.get(name) == 'difference' and status == 'match'],
            'regressions': [name for name, status in statuses.items()
                            if earlier.get(name) == 'match' and status == 'difference']}


def derive(run_evaluator, feedback, card, previous, last_round, feedback_sha256):
    """The review of an evaluated round from its ok feedback.

    `card` is the loaded card.json, `previous` the latest earlier ok review (or None), `last_round` whether this round
    is the last allowed. All matches stop with matches; uncertainty alone stops with evidence_insufficient, without
    accepting the result. Differences continue until the round limit, regardless of their severity."""
    number, build = feedback['round'], feedback['build']
    observations = _observations(feedback, card, number)
    statuses = {item['id']: item['status'] for item in feedback['criteria']}
    row = open_rubric.ranking_row(feedback)
    judge_decision = open_rubric.decision(feedback['counts'])
    if judge_decision == 'no_difference_observed':
        decision, reason = 'stop', 'matches'
    elif judge_decision == 'needs_evidence':
        decision, reason = 'stop', 'evidence_insufficient'
    elif last_round:
        decision, reason = 'stop', 'round_limit'
    else:
        decision, reason = 'continue', None
    by_criterion = {}
    for item in observations:
        by_criterion.setdefault(item['criterion'], []).append(item['id'])
    suggestions = [{'id': item['id'], 'criterion_ids': item['criterion_ids'],
                    'targets': [target for name in item['criterion_ids'] for target in by_criterion.get(name, [])],
                    'target': item['target'], 'severity': item.get('severity', 'unknown')}
                   for item in feedback['improvements']]
    return {'status': 'ok', **head(run_evaluator, build, number), 'library_version': feedback.get('library_version'),
            'protocol_version': feedback.get('protocol_version'),
            'judge_decision': judge_decision, 'feedback_sha256': feedback_sha256,
            'observations': observations, 'versus_previous': _versus(row, statuses, previous) if number else None,
            'decision': decision, 'stop_reason': reason, 'next': suggestions,
            'evidence_requests': [{'criterion': item['id'], 'request': item.get('suggestion')}
                                  for item in feedback['criteria'] if item['status'] == 'uncertain'],
            'statuses': statuses, 'ranking_row': row}
