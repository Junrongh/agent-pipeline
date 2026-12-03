"""Runner-side evaluation worker: answers build-material's evaluation triggers with judge feedback.

Two judges exist. The category-v3 judge (archived v4/v5 runs and the evaluator tools) is an OpenRouter call;
the open-rubric judge (`run --evaluator 1`) is a fresh read-only session of the creating agent's own CLI and model,
started in a folder outside the creator's workspace, that compares the render with the reference's frozen card. The worker runs in the runner process, never in the agent
sandbox, so the provider key stays out of the agent's environment. A daemon thread polls the task workspace for builds/<n>/evaluation-trigger.json and
evaluates one build at a time. It trusts nothing in the trigger: the judge input is built here from the
frozen route and targets in the store, the configured contract, the runner's reference copy and a
snapshot of builds/<n>/render-rgb.png, with an anonymous manifest (no paths, model or agent names).

Results go into builds/<n>/.evaluation-tmp/ and the directory is renamed to builds/<n>/evaluation/ only
when done.json, written last, is in place. Any failure becomes done.json with status "unavailable"; the
worker never raises into the task.
"""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import shutil
import threading
import time

from ..paths import project_relative
from ..rounds import records as rounds
from ..task.delivery import digest as file_digest
from ..usage.native import sum_tokens
from . import cards, files, open_judge, prepare, review as review_module, runner
from .common import add, dump, now, read, short
from .ranking import best_round, critical_ids, round_row

POLL_SECONDS = 1.0
# How long stop() lets an evaluation in flight finish before abandoning it.
GRACE_SECONDS = 5.0
REFERENCE_PROVENANCE = 'task reference'
RENDER_PROVENANCE = 'round render'


def _cell(value):
    return ' '.join(str(value if value is not None else '-').split()).replace('|', '/')


def feedback_markdown(feedback):
    """UTF-8 Markdown for the agent: one row per criterion, the improvements, the decision and the targets."""
    number, build = feedback['round'], feedback['build']
    lines = [f'# Evaluator feedback for round {number} (build {build})', '',
             f'Decision: {feedback["decision"]}', '',
             'Note: the judge only saw the reference and this round\'s render, not your script, notes or earlier rounds.',
             '', '## Criteria', '', '| id | name | status | score (0-4) | difference |', '|---|---|---|---|---|']
    for item in feedback['criteria']:
        lines.append(f'| {_cell(item["id"])} | {_cell(item["name"])} | {_cell(item["status"])} | '
                     f'{_cell(item["score"])} | {_cell(item["difference"])} |')
    lines += ['', '## Improvements (address each one in the next round\'s addressed list)', '']
    if feedback['improvements']:
        lines += [f'- {item["id"]} [{", ".join(item["criterion_ids"])}]: {_cell(item["target"])}'
                  for item in feedback['improvements']]
    else:
        lines.append('- none')
    if 'rounds_so_far' in feedback:
        best = (feedback.get('best_round') or {}).get('round')
        ids = critical_ids(feedback)
        lines += ['', "## Rounds so far (judge's view)", '',
                  "Information only: the judge's own ranking of the rounds it has scored, not a decision. You decide by "
                  'viewing the renders.', '',
                  f'| round | build | decision | {" | ".join(ids)} | rated >= 3 | score sum | judge best |',
                  '|---|---|---|' + '---|' * len(ids) + '---|---|---|']
        lines += [f'| {_cell(row["round"])} | {_cell(row["build"])} | {_cell(row["decision"])} | '
                  + ''.join(f'{_cell(row.get(name))} | ' for name in ids)
                  + f'{_cell(row["rated_at_least_3"])} | {_cell(row["score_sum"])} | '
                  f'{"best so far" if row["round"] == best else "-"} |' for row in feedback['rounds_so_far']]
    lines += ['', '## Frozen reference targets', '']
    lines += [f'- {key}: {_cell(value)}' for key, value in feedback['frozen_targets'].items()]
    return '\n'.join(lines) + '\n'


def _sum_session_tokens(values):
    """Summed token counters of judge sessions (None entries skipped); None when no session reported any."""
    values = [value for value in values if value]
    return sum_tokens(values) if values else None


class EvaluationWorker:
    """Evaluates triggered builds of one task workspace in a background thread."""

    def __init__(self, workspace, case_reference_path, config, run_evaluator, entry, *,
                 max_rounds=rounds.DEFAULT_MAX_ROUNDS, poll_seconds=POLL_SECONDS, grace_seconds=GRACE_SECONDS,
                 agent=None, session=None, prepare_card=None):
        """`run_evaluator` is the task's frozen run.evaluator mapping; `entry` the store.entry_for result the
        runner looked up when the task started (route and targets_path are used, targets_sha256 is checked).

        For a mapping with mode "open-rubric", `config` is the EvaluatorConfig (its `open_rubric` section is used),
        `entry` is {'card_path': the frozen card.json, 'card_usage': what creating it cost or None}, `agent` is the
        creating agent and `session` the callable that starts one judge session (session.runner_for(agent, llm_config);
        tests pass a fake)."""
        self.workspace = Path(workspace)
        self.open_rubric = run_evaluator.get('mode') == 'open-rubric'
        self.agent = agent
        self.session = session
        self.reference = Path(case_reference_path)
        self.config = config
        self.run_evaluator = dict(run_evaluator)
        self._prepare_card = prepare_card
        self._card_pool = self._card_future = None
        self.card_error = None
        self.entry = entry
        self.options = runner.Options(
            model=config.judge_model, reasoning_effort=config.reasoning_effort, max_retries=config.max_retries,
            timeout=config.call_timeout_seconds, max_tile_side=config.max_tile_side)
        self.max_rounds = max_rounds
        self.cap = max_rounds + 1
        self.replaced = rounds.review_replaced(run_evaluator)  # also writes the runner's review of each round
        self.deliver_round = rounds.evaluator_delivers(run_evaluator)  # adds the rounds-so-far trajectory
        self.poll_seconds = poll_seconds
        self.grace_seconds = grace_seconds
        self.total_wait_seconds = 0.0  # judge latency so far: trigger first seen to done written
        self.evaluations = self.ok = self.unavailable = 0
        self.cost = None
        self.judge_sessions = 0
        self.judge_tokens = None  # the judge sessions' own token counters, never part of the creator's
        self.abandoned = None
        self._first_seen = {}
        self._handled = set()  # evaluated, or already evaluated before: counts toward the cap
        self._ignored = set()  # triggers that can never be evaluated
        self._current = None
        self._records = {}  # build id -> what the worker wrote, for the archive's tamper cross-check
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None

    # -- life cycle -------------------------------------------------------------------------

    def start(self):
        if self._thread is None:
            if self._prepare_card is not None:
                self._card_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='reference-card')
                self._card_future = self._card_pool.submit(self._prepare_card)
            self._thread = threading.Thread(target=self._loop, name='evaluation-worker', daemon=True)
            self._thread.start()
        return self

    def stop(self):
        """Stop polling; an evaluation in flight gets a short grace, then is abandoned (and recorded). Idempotent."""
        if self._stop.is_set():
            return
        self._stop.set()
        if self._card_pool is not None:
            self._card_pool.shutdown(wait=True)
            self._accept_card()
        thread = self._thread
        if thread is None:
            return
        thread.join(self.grace_seconds)
        if thread.is_alive():
            with self._lock:
                self.abandoned = self._current or 'unknown'

    def _accept_card(self):
        if self._card_future is None:
            return
        try:
            card, usage = self._card_future.result()
        except Exception as error:
            self.card_error = short(error, 300)
            return
        with self._lock:
            self.entry['card_usage'] = usage
            self.run_evaluator.update(rubric_sha256=card['frozen_sha256'], card=project_relative(self.entry['card_path']))

    def creator_wait_seconds(self):
        """Exclude time waiting for a triggered evaluation, including its outstanding card."""
        with self._lock:
            started = self._first_seen.get(self._current)
            elapsed = time.monotonic() - started if started is not None else 0
            return self.total_wait_seconds + elapsed

    def records(self):
        """{build id: {status, render_sha256, targets_sha256, feedback_sha256, done_sha256}} the worker wrote."""
        with self._lock:
            return {name: dict(record) for name, record in self._records.items()}

    def summary(self):
        """Short record for run.json."""
        with self._lock:
            summary = {'enabled': True, 'evaluations': self.evaluations, 'ok': self.ok, 'unavailable': self.unavailable,
                       'cost': self.cost, 'latency_seconds': round(self.total_wait_seconds, 1),
                       'abandoned': self.abandoned}
            if self.open_rubric:
                summary.update(mode='open-rubric', judge_usage={
                    'sessions': self.judge_sessions, 'tokens': self.judge_tokens,
                    'source': "judge session event logs; not part of the creator's usage"},
                    card_usage=self.entry.get('card_usage'))
            return summary

    # -- polling ----------------------------------------------------------------------------

    def _loop(self):
        while not self._stop.is_set():
            try:
                found = self._next_build()
                if found is not None:
                    self._evaluate(*found)
                    continue
            except Exception:  # The worker must never take the task down.
                pass
            self._stop.wait(self.poll_seconds)

    def _next_build(self):
        """(build name, round number) of the next triggered build to evaluate, or None."""
        builds = self.workspace / rounds.BUILDS
        if not builds.is_dir():
            return None
        names = sorted(item.name for item in builds.iterdir() if item.is_dir() and item.name.isdigit())
        triggered = []
        for name in names:
            trigger = builds / name / files.TRIGGER
            if name not in self._handled and name not in self._ignored and trigger.is_file() and not trigger.is_symlink():
                self._first_seen.setdefault(name, time.monotonic())
                triggered.append(name)
        if not triggered:
            return None
        table = rounds.number_rounds(rounds.passed_builds(builds))
        for name in triggered:
            if (builds / name / files.EVALUATION).exists():
                self._handled.add(name)
            elif name in table and table[name][1] is None and len(self._handled) < self.cap:
                return name, table[name][0]
            elif name in table:
                # An unchanged rebuild, or past the evaluation cap: never eligible, so polls skip it.
                self._ignored.add(name)
        return None

    # -- one evaluation ---------------------------------------------------------------------

    def _evaluate(self, name, number):
        build = self.workspace / rounds.BUILDS / name
        temporary = build / files.TEMPORARY
        self._current = name
        self._handled.add(name)
        context = {'cost': None, 'tokens': [], 'sessions': 0}
        done = {'status': 'unavailable', 'reason': None}
        feedback = None
        try:
            shutil.rmtree(temporary, ignore_errors=True)
            temporary.mkdir()
            judge = self._judge_open if self.open_rubric else self._judge
            feedback = judge(build, name, number, temporary, context)
            done['status'] = 'ok'
        except Exception as error:
            done['reason'] = short(error, 300)
        wait = time.monotonic() - self._first_seen.get(name, time.monotonic())
        if done['status'] == 'ok' and wait + 2 * self.poll_seconds > files.wait_timeout(self.run_evaluator, number):
            # The agent's evaluation-feedback command reports a timeout after wait_timeout_seconds and the
            # agent goes on without feedback; a late result must not change that round afterwards.
            done.update(status='unavailable', reason='finished after the wait timeout; feedback discarded')
            feedback = None
        done.update(wait_seconds=round(wait, 1), cost=context['cost'], finished_at=now())
        if self.open_rubric:
            done.update(judge_sessions=context['sessions'], judge_tokens=_sum_session_tokens(context['tokens']))
        with self._lock:
            if self.abandoned is not None:  # stop() gave up on this call; leave the workspace alone
                shutil.rmtree(temporary, ignore_errors=True)
                return
            try:
                record = {'status': done['status'], 'render_sha256': feedback['render_sha256'] if feedback else None,
                          'targets_sha256': feedback['targets_sha256'] if feedback else None,
                          'feedback_sha256': None}
                if feedback is not None:
                    dump(temporary / files.FEEDBACK, feedback)
                    markdown = open_judge.markdown if 'counts' in feedback else feedback_markdown
                    (temporary / files.FEEDBACK_MD).write_text(markdown(feedback), encoding='utf-8')
                    record['feedback_sha256'] = file_digest(temporary / files.FEEDBACK)
                if self.replaced:
                    dump(temporary / files.REVIEW, self._review(name, number, feedback, done, record['feedback_sha256']))
                    record['review_sha256'] = file_digest(temporary / files.REVIEW)
                dump(temporary / files.DONE, done)  # last: its presence means everything else is in place
                record['done_sha256'] = file_digest(temporary / files.DONE)
                os.rename(temporary, build / files.EVALUATION)
                self._records[name] = record
            except OSError as error:
                done.update(status='unavailable', reason=short(error, 300))
                shutil.rmtree(temporary, ignore_errors=True)
            self.evaluations += 1
            self.ok += done['status'] == 'ok'
            self.unavailable += done['status'] != 'ok'
            self.total_wait_seconds += wait
            self.cost = add(self.cost, context['cost'])
            if self.open_rubric:
                self.judge_sessions += context['sessions']
                self.judge_tokens = _sum_session_tokens([self.judge_tokens, *context['tokens']])
            self._current = None

    def _judge(self, build, name, number, temporary, context):
        targets = Path(self.entry['targets_path'])
        expected = self.run_evaluator.get('targets_sha256')
        if expected and file_digest(targets) != expected:
            raise RuntimeError('the frozen targets changed since the task started')
        render = build / files.RENDER
        if render.is_symlink() or not render.is_file():
            raise RuntimeError('render-rgb.png is missing')
        snapshot = temporary / files.RENDER
        shutil.copyfile(render, snapshot)
        manifest = [dict(view_id='reference', path=str(self.reference), provenance=REFERENCE_PROVENANCE),
                    dict(view_id='candidate', path=str(snapshot), provenance=RENDER_PROVENANCE)]
        try:
            request, result, validation, record = runner.evaluate_pair(
                self.entry['route'], targets, dict(self.config.contract), manifest, temporary, temporary / 'call',
                self.options, runner.quiet)
        except runner.CallFailed as error:
            context['cost'] = runner.cost(error.record)
            raise RuntimeError('the judge call failed: ' + str(error.record['final_error'])[:200]) from error
        context['cost'] = runner.cost(record)
        render_sha256 = next(item['sha256'] for item in request['image_manifest'] if item['view_id'] == 'candidate')
        names = {item['id']: item['name'] for item in prepare.categories()[request['category_id']]['criteria']}
        frozen = {item['id']: item['target'] for item in read(targets)['targets']}
        feedback = {
            'build': name, 'round': number, 'status': 'ok', 'decision': validation['decision'],
            'judge_model': self.config.judge_model, 'library_version': prepare.VERSION,
            'targets_sha256': request['targets_sha256'], 'render_sha256': render_sha256,
            'criteria': [{'id': item['id'], 'name': names.get(item['id']), 'status': item['status'],
                          'score': item['score'], 'candidate_observation': item['candidate_observation'],
                          'difference': item['difference']} for item in result['criteria']],
            'improvements': [{'id': f'r{number}-e{index}', 'criterion_ids': item['criterion_ids'],
                              'target': item['target']}
                             for index, item in enumerate(result['priority_improvements'], 1)],
            'frozen_targets': frozen, 'cost': context['cost'], 'call_record': 'call/call-record.json'}
        return self._with_trajectory(feedback, name)

    # -- the open-rubric judge --------------------------------------------------------------

    def _card(self):
        return cards.load(self.entry['card_path'])

    def _judge_open(self, build, name, number, temporary, context):
        if 'rubric_sha256' not in self.run_evaluator:
            self._accept_card()
            if self.card_error:
                raise RuntimeError(self.card_error)
        feedback = open_judge.judge(
            self.session, self.agent, self.config.open_rubric, self.run_evaluator, self._card(), self.workspace,
            self.reference, build, name, number, temporary, context)
        return self._with_trajectory(feedback, name)

    def _with_trajectory(self, feedback, name):
        if self.deliver_round:
            rows = self._earlier_rows(name) + [round_row(feedback)]
            feedback.update(rounds_so_far=rows, best_round=best_round(rows, critical_ids(feedback)))
        return feedback

    def _review(self, name, number, feedback, done, feedback_sha256):
        """The runner's review of this round (see review.py): derived only from the judge's validated feedback."""
        if feedback is None:
            return review_module.unavailable(self.run_evaluator, name, number, done.get('reason') or 'unavailable')
        return review_module.derive(self.run_evaluator, feedback, self._card(),
                                    self._previous_review(name), number >= self.max_rounds, feedback_sha256,
                                    accept_minor_max=self.config.open_rubric.accept_minor_max,
                                    early_stop_minor_max=self.config.open_rubric.early_stop_minor_max)

    def _previous_review(self, name):
        """The latest earlier ok review, trusting only files this worker wrote; None when there is none.

        Called with the worker's lock held, so it reads `_records` directly."""
        found = None
        for build, record in sorted(self._records.items()):
            path = self.workspace / rounds.BUILDS / build / files.EVALUATION / files.REVIEW
            try:
                if build >= name or not record.get('review_sha256') or file_digest(path) != record['review_sha256']:
                    continue
                value, _ = files.load_json(path)
                if value.get('status') == 'ok':
                    found = value
            except (OSError, AttributeError):
                continue
        return found

    def _earlier_rows(self, name):
        """Rounds-so-far rows of the other builds' ok feedback, trusting only files this worker wrote."""
        rows = []
        for build, record in self.records().items():
            path = self.workspace / rounds.BUILDS / build / files.EVALUATION / files.FEEDBACK
            try:
                if build == name or record.get('status') != 'ok' or file_digest(path) != record.get('feedback_sha256'):
                    continue
                value, _ = files.load_json(path)
                rows.append(round_row(value))
            except (OSError, KeyError, TypeError, AttributeError):
                continue  # missing, edited or malformed: not trusted
        return sorted(rows, key=lambda row: row['round'])
