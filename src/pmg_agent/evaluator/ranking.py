"""Ranking of judged rounds: rounds-so-far rows and the judge's best round.

Pure functions shared by the worker (feedback, review) and the round loop (delivered round of a task whose
review the judge replaces); no I/O and no imports from the runner.
"""

# The criteria whose lowest score ranks a round, for feedback that names none (category-v3 feedback).
DEFAULT_CRITICAL = ('C1', 'C3')
# The judge's decisions, best first; a decision outside this table ranks below all of them.
DECISION_RANK = {'provisional_visual_accept': 3, 'needs_evidence': 2, 'needs_revision': 1,
                 'core_requirements_failed': 0}


def critical_ids(feedback):
    """The key criteria of a feedback mapping (the card's critical ones); C1 and C3 for category-v3 feedback."""
    ids = feedback.get('critical_ids')
    return tuple(ids) if isinstance(ids, list) and ids and all(isinstance(item, str) for item in ids) else DEFAULT_CRITICAL


def round_row(feedback):
    """One rounds-so-far row from an ok feedback mapping: decision, the key criteria's scores, rated criteria at 3+, score sum."""
    scores = {item.get('id'): item.get('score') for item in feedback['criteria']}
    rated = [score for score in scores.values() if type(score) is int]
    return {'round': feedback['round'], 'build': feedback['build'], 'decision': feedback['decision'],
            **{name: scores.get(name) for name in critical_ids(feedback)},
            'rated_at_least_3': sum(score >= 3 for score in rated), 'score_sum': sum(rated)}


def round_key(row, ids=DEFAULT_CRITICAL):
    """What ranks a row: its decision, the lowest score among the key criteria `ids` (missing = -1), the score sum."""
    return (DECISION_RANK.get(row['decision'], -1), min(-1 if row.get(name) is None else row[name] for name in ids),
            row['score_sum'])


def best_round(rows, ids=DEFAULT_CRITICAL):
    """The judge's best round so far, {round, build, decision}, from rounds-so-far rows.

    Ranked by decision, then the lowest score among the key criteria `ids` (a missing score counts as -1),
    then the score sum; a tie goes to the later round."""
    best = max(rows, key=lambda row: (*round_key(row, ids), row['round']))
    return {'round': best['round'], 'build': best['build'], 'decision': best['decision']}
