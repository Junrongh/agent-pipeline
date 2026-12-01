"""The evaluation file layout inside a task workspace, and the readers of those files.

builds/<n>/evaluation-trigger.json is written by build-material; the runner's worker answers it with
builds/<n>/evaluation/ (feedback.json, feedback.md, done.json). Agent-side tools import this module, so it
must not import the runner, prepare or the store.
"""
from datetime import datetime, timezone
import json
from pathlib import Path

EVALUATION = 'evaluation'
TRIGGER = 'evaluation-trigger.json'
DONE = 'done.json'
FEEDBACK = 'feedback.json'
FEEDBACK_MD = 'feedback.md'
# Written by the worker beside feedback.json when the judge replaces the agent's own review.
REVIEW = 'review.json'
# The worker's scratch directory inside builds/<n>/; never archived.
TEMPORARY = '.evaluation-tmp'
RENDER = 'render-rgb.png'
DEFAULT_WAIT_TIMEOUT = 180


def load_json(path):
    """(value, None) of a JSON file, or (None, 'missing' | 'unreadable (<error type>)')."""
    try:
        return json.loads(Path(path).read_text(encoding='utf-8-sig')), None
    except FileNotFoundError:
        return None, 'missing'
    except (OSError, ValueError, UnicodeError) as error:
        return None, f'unreadable ({type(error).__name__})'


def wait_timeout(evaluator, round_number=None):
    value = evaluator.get('wait_timeout_seconds') if isinstance(evaluator, dict) else None
    base = value if type(value) is int and value > 0 else DEFAULT_WAIT_TIMEOUT
    extra = evaluator.get('card_wait_seconds') if round_number == 0 and isinstance(evaluator, dict) else None
    return base + extra if type(extra) is int and extra > 0 else base


def read_done(build):
    """builds/<n>/evaluation/done.json when it is a mapping with a known status, else None."""
    done, _ = load_json(Path(build) / EVALUATION / DONE)
    return done if isinstance(done, dict) and done.get('status') in ('ok', 'unavailable') else None


def trigger_age(build):
    """Seconds since the build's evaluation trigger was written; None when there is no trigger."""
    path = Path(build) / TRIGGER
    if not path.is_file():
        return None
    now = datetime.now(timezone.utc)
    trigger, _ = load_json(path)
    try:
        written = datetime.fromisoformat(trigger['written_at'])
        if written.tzinfo is None:
            raise ValueError('naive time')
    except (KeyError, TypeError, ValueError):
        try:
            written = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        except OSError:
            return None
    return max(0.0, (now - written).total_seconds())


def evaluation_state(build, timeout):
    """(state, done) of a build's evaluation: done, none (never triggered), pending or timeout."""
    done = read_done(build)
    if done is not None:
        return 'done', done
    age = trigger_age(build)
    if age is None:
        return 'none', None
    return ('timeout' if age > timeout else 'pending'), None


def feedback_improvements(build):
    """The improvement targets (id, criterion_ids, target) of a build whose evaluation succeeded."""
    done = read_done(build)
    if not done or done['status'] != 'ok':
        return []
    feedback, _ = load_json(Path(build) / EVALUATION / FEEDBACK)
    items = feedback.get('improvements') if isinstance(feedback, dict) else None
    return [item for item in items or [] if isinstance(item, dict) and isinstance(item.get('id'), str)]


def review_state(build, timeout):
    """(state, review) of a build's runner-written review: pending, ok or unavailable.

    ok is a review with status ok; unavailable covers a failed or timed-out evaluation, an evaluation that was
    never triggered and a missing or unreadable review file (the review is then a synthetic mapping with a reason)."""
    state, done = evaluation_state(build, timeout)
    if state == 'pending':
        return 'pending', None
    review, _ = load_json(Path(build) / EVALUATION / REVIEW)
    if (state == 'done' and done['status'] == 'ok' and isinstance(review, dict) and review.get('status') == 'ok'
            and review.get('decision') in ('continue', 'stop')):
        return 'ok', review
    reason = ((done or {}).get('reason') if state == 'done' else None) or {
        'done': 'the review is missing', 'timeout': 'the evaluation timed out', 'none': 'no evaluation'}[state]
    return 'unavailable', {'status': 'unavailable', 'reason': reason}


def waited_seconds(builds):
    """Summed wait_seconds of the finished evaluations under `builds` (the judge's latency)."""
    total = 0.0
    if not Path(builds).is_dir():
        return total
    for build in Path(builds).iterdir():
        done = read_done(build) if build.is_dir() else None
        if done and isinstance(done.get('wait_seconds'), (int, float)) and not isinstance(done['wait_seconds'], bool):
            total += max(0.0, done['wait_seconds'])
    return total
