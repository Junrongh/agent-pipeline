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
                             'status': 'blocked' if item.get('uncertain_cause') == 'dependency_blocked' else status, 'render': item['candidate_observation'], 'difference': item['difference'],
                             'suggestion': item.get('suggestion')})
    return [{'id': f'r{number}-d{index}', **row} for index, row in enumerate(rows, 1)]


def _versus(row, statuses, severities, previous):
    """Compare severity-aware ranks, separating minor shifts from hard regressions."""
    if previous is None:
        return None
    now, before = open_rubric.round_key(row), open_rubric.round_key(previous['ranking_row'])
    earlier = previous['statuses']
    earlier_sev = previous.get('severities') or {
        item['criterion']: item.get('severity') for item in previous.get('observations', [])}
    improved, regressions, minor_shifts = [], [], []
    for name, status in statuses.items():
        prev_status = earlier.get(name)
        prev_sev, cur_sev = earlier_sev.get(name), severities.get(name)
        def item_key(state, severity):
            return open_rubric.round_key({
                'difference': int(state == 'difference'),
                'uncertain': int(state in ('uncertain', 'blocked')),
                'blocked': int(state == 'blocked'),
                'difference_severity': {severity or 'unknown': 1} if state == 'difference' else {}})

        if prev_status is None:
            continue
        current_key, previous_key = item_key(status, cur_sev), item_key(prev_status, prev_sev)
        if prev_status in ('match', 'difference') and status in ('uncertain', 'blocked'):
            regressions.append(name)
        elif current_key > previous_key:
            improved.append(name)
        elif current_key < previous_key:
            (minor_shifts if prev_status == 'match' and status == 'difference'
             and cur_sev == 'minor' else regressions).append(name)
    return {'against_round': previous['round'],
            'overall': 'better' if now > before else 'worse' if now < before else 'same',
            'improved': improved, 'regressions': regressions, 'minor_shifts': minor_shifts}


def derive(run_evaluator, feedback, card, previous, last_round, feedback_sha256, *,
           accept_minor_max=open_rubric.DEFAULT_ACCEPT_MINOR_MAX, early_stop_minor_max=0):
    """The review of an evaluated round from its ok feedback.

    `card` is the loaded card.json, `previous` the latest earlier ok review (or None), `last_round` whether this round
    is the last allowed. All matches stop with matches; uncertainty alone stops with evidence_insufficient, without
    accepting the result. Minor-only differences may stop early at the configured stricter threshold;
    the delivery threshold applies at the last round."""
    feedback = open_rubric.normalize_feedback(feedback, open_rubric.checks(card))
    number, build = feedback['round'], feedback['build']
    observations = _observations(feedback, card, number)
    statuses = {item['id']: ('blocked' if item.get('uncertain_cause') == 'dependency_blocked' else item['status'])
                for item in feedback['criteria']}
    severities = {item['id']: open_rubric.assessment(item)['severity'] for item in feedback['criteria']}
    row = open_rubric.ranking_row(feedback)
    judge_decision = open_rubric.decision(feedback['counts'])
    if judge_decision == 'no_difference_observed':
        decision, reason = 'stop', 'matches'
    elif judge_decision == 'needs_evidence':
        decision, reason = 'stop', 'evidence_insufficient'
    elif open_rubric.accepts_minor_only(row, accept_minor_max if last_round else
                                        min(early_stop_minor_max, accept_minor_max)):
        decision, reason = 'stop', 'only_minor_differences'
    elif last_round:
        decision, reason = 'stop', 'round_limit'
    else:
        decision, reason = 'continue', None
    by_criterion = {}
    for item in observations:
        by_criterion.setdefault(item['criterion'], []).append(item['id'])
    suggestions = [] if decision == 'stop' else [{'id': item['id'], 'criterion_ids': item['criterion_ids'],
                    'targets': [target for name in item['criterion_ids'] for target in by_criterion.get(name, [])],
                    'target': item['target'], 'severity': item.get('severity', 'unknown')}
                   for item in feedback['improvements']]
    return {'status': 'ok', **head(run_evaluator, build, number), 'library_version': feedback.get('library_version'),
            'protocol_version': feedback.get('protocol_version'),
            'judge_decision': judge_decision, 'feedback_sha256': feedback_sha256,
            'selection_mode': feedback.get('selection_mode', 'frozen'),
            'observations': observations, 'versus_previous': (None if feedback.get('selection_mode') == 'dynamic'
                else _versus(row, statuses, severities, previous) if number else None),
            'comparison_note': ('Round-local checks are not comparable by ID or count.'
                                if feedback.get('selection_mode') == 'dynamic' else None),
            'decision': decision, 'stop_reason': reason, 'next': suggestions,
            'evidence_requests': [{'criterion': item['id'], 'request': item.get('suggestion')}
                                  for item in feedback['criteria'] if item['status'] == 'uncertain'
                                  and item.get('uncertain_cause') != 'dependency_blocked'],
            'statuses': statuses, 'severities': severities, 'ranking_row': row,
            'accept_minor_max': accept_minor_max, 'early_stop_minor_max': early_stop_minor_max}
