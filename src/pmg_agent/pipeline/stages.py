"""Restartable PySBS build, dynamic/legacy visual judging and delivery stages."""

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import shutil
import tempfile
import time
import uuid
from xml.etree import ElementTree

from ..evaluator import cards, files, open_judge, open_rubric, review
from ..paths import ROOT, is_identifier
from ..rounds import records
from ..sbs import tools as sbs
from ..task.delivery import digest, reject_links
from .stage_sessions import RecordedSession
from .state import read as _read, write as _save


def _build_directory(attempt, build_id):
    if not isinstance(build_id, str) or not build_id.isascii() or not build_id.isdecimal():
        raise ValueError('build ID must be decimal digits')
    return reject_links(Path(attempt) / 'builds' / build_id)


def _builder_environment():
    # Build scripts need Python, SAT and OS libraries. Never give them provider credentials.
    keep = {'path', 'systemroot', 'windir', 'comspec', 'pathext', 'temp', 'tmp', 'tmpdir',
            'homedrive', 'userprofile', 'appdata', 'localappdata', 'programdata', 'home', 'lang',
            'ld_library_path', 'conda_prefix', 'number_of_processors'}
    return {key: value for key, value in os.environ.items() if key.casefold() in keep}


def build_candidate(attempt, build_id, script, stem, toolchain):
    """Publish an immutable build snapshot. A candidate failure returns a diagnostic; host failures raise."""
    if not is_identifier(stem):
        raise ValueError(f'invalid material stem: {stem}')
    destination = _build_directory(attempt, build_id)
    original = reject_links(Path(script)).read_bytes()
    script_hash = hashlib.sha256(original).hexdigest()
    if destination.exists():
        saved = _read(destination / 'build.json')
        if saved['script_sha256'] != script_hash or digest(destination / 'build.py') != script_hash:
            raise ValueError(f'build {build_id} script differs from its committed input')
        if saved['status'] == 'passed':
            if (digest(destination / files.RENDER) != saved['render_sha256']
                    or digest(destination / f'{stem}.sbs') != saved['sbs_sha256']):
                raise ValueError(f'build {build_id} output digest mismatch')
        return saved
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Rename only after every artifact and the result agree. A killed script cannot publish a partial build.
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix='.building-') as scratch:
        stage = Path(scratch) / 'snapshot'
        stage.mkdir()
        work = Path(scratch) / 'work'
        work.mkdir()
        script = work / 'build.py'
        script.write_bytes(original)
        (stage / 'build.py').write_bytes(original)
        package = work / f'{stem}.sbs'
        steps = {}
        result = {'build': build_id, 'script_sha256': script_hash, 'status': 'failed',
                  'round': None, 'repeat_of': None, 'started_at': sbs.now(), 'steps': steps}
        try:
            steps['script'] = sbs.run_script(toolchain, script, work, package, environment=_builder_environment())
            reject_links(package)
            steps['structure'] = sbs.inspect_sbs(package)
            graph, output = sbs.check_structure(steps['structure'])
            sbs.check_parameters(toolchain, package, steps)
            result.update(graph=graph, output=output)
            steps['compile'], archive = sbs.cook(toolchain, package, work)
            steps['render'], image = sbs.render(toolchain, archive, work, graph, output)
            steps['image'] = sbs.normalize_png(image, stage / files.RENDER)
            prior = records.passed_builds(destination.parent)
            number, repeat = records.number_rounds(prior + [(build_id, original)])[build_id]
            result.update(status='passed', round=number, repeat_of=repeat,
                          render_sha256=digest(stage / files.RENDER), sbs_sha256=digest(package))
        except sbs.BuildError as error:
            result.update(failed_step=error.step, error=str(error))
        except ElementTree.ParseError as error:
            result.update(failed_step='structure', error=str(error))
        for source in (package, work / 'script.log', work / 'cook.log', work / 'render.log'):
            if source.is_file():
                shutil.copyfile(reject_links(source), stage / source.name)
        result['ended_at'] = sbs.now()
        _save(stage / 'build.json', result)
        stage.rename(destination)
    return result


@contextmanager
def _card_lock(path, timeout):
    """OS-owned file lock, released even when a process dies mid-generation."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as stream:
        if os.name == 'nt':
            import msvcrt
            if not stream.tell():
                stream.write(b'0')
                stream.flush()
            end = time.monotonic() + timeout
            while True:
                try:
                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= end:
                        raise TimeoutError(f'timed out waiting for reference card {path.stem}')
                    time.sleep(0.2)
            try:
                yield
            finally:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(stream, fcntl.LOCK_UN)


def prepare_card(attempt, reference, agent, model, settings, session, *, root=ROOT, stem=None, config=None):
    """Freeze the exact reference-only card used by this attempt. Safe to submit to an executor."""
    attempt, reference = Path(attempt), Path(reference)
    stem = reference.stem if stem is None else stem
    if not is_identifier(stem):
        raise ValueError(f'invalid card stem: {stem}')
    store = cards.store_directory(settings, model, root)
    snapshot = attempt / 'card.json'
    if snapshot.exists():
        card = cards.load(snapshot)
        if (card['reference_sha256'] != digest(reference) or card['judge'] != {'agent': agent, 'model': model}
                or card['match_mode'] != settings.match_mode or card['reference_id'] != stem):
            raise ValueError('the frozen attempt card does not match this request')
        return card
    run = RecordedSession(session, attempt, 'card', agent, model, root, {'reference_sha256': digest(reference)},
                          config=config)
    timeout = settings.session_timeout_seconds * (1 + settings.max_retries) + 60
    with _card_lock(store / '.locks' / f'{stem}.lock', timeout):
        try:
            card, usage = cards.ensure(store, stem, reference, agent, model, settings, run, root)
        except RuntimeError:
            run.validation_results(store / f'{stem}.failed' / 'call-record.json')
            raise
        if card['match_mode'] != settings.match_mode or card['judge'] != {'agent': agent, 'model': model}:
            raise ValueError('the cache uses another judge or matching mode; select a separate card_store')
        if usage is None:
            usage = run.recover_card_creation(store / stem)
            if usage is None:
                run.reuse(card['frozen_sha256'])
        else:
            run.validation_results(store / stem / 'call-record.json')
        _save(attempt / 'card-source.json', {'action': 'reuse' if usage is None else 'create',
              'card': str(store / stem / cards.CARD), 'frozen_sha256': card['frozen_sha256'],
              'usage': usage, 'calls': run.call_ids})
        _save(snapshot, card)
    return card


def evaluate_build(attempt, build_id, number, reference, agent, model, settings, session, card,
                   previous_review, max_rounds, *, root=ROOT, config=None):
    """Judge directly, publish one evaluation per unique successful build, and return its derived review."""
    attempt, reference = Path(attempt), Path(reference)
    build = _build_directory(attempt, build_id)
    record = _read(build / 'build.json')
    if record['status'] != 'passed' or record['repeat_of'] is not None or record['round'] != number:
        raise ValueError(f'build {build_id} is ineligible for round {number}')
    inputs = {'build': build_id, 'round': number, 'reference_sha256': digest(reference),
              'render_sha256': digest(build / files.RENDER), 'script_sha256': digest(build / 'build.py'),
              'card_sha256': card['frozen_sha256'] if card else None, 'judge_agent': agent, 'judge_model': model,
              'max_rounds': max_rounds, 'early_stop_minor_max': settings.early_stop_minor_max,
              'accept_minor_max': settings.accept_minor_max, 'previous_review_sha256': (
                  open_rubric.sha256(open_rubric.canonical(previous_review)) if previous_review else None)}
    if card is None:
        inputs.update(selection_mode='dynamic', rubric_sha256=open_rubric.rubric_sha256(),
                      prompt_sha256=open_rubric.template_sha256('evaluate-dynamic.md'), match_mode=settings.match_mode)
    if inputs['render_sha256'] != record['render_sha256'] or inputs['script_sha256'] != record['script_sha256']:
        raise ValueError('build outputs changed before visual review')
    if card and inputs['reference_sha256'] != card['reference_sha256']:
        raise ValueError('reference image differs from its frozen card')
    if card and open_rubric.sha256(open_rubric.canonical(card['package'])) != card['frozen_sha256']:
        raise ValueError('frozen card content digest mismatch')
    destination = build / files.EVALUATION
    if destination.is_dir():
        done = _read(destination / files.DONE)
        if done['inputs'] != inputs or digest(destination / files.REVIEW) != done['review_sha256']:
            raise ValueError('committed review no longer matches its inputs')
        saved = _read(destination / files.REVIEW)
        if done['status'] == 'ok' and digest(destination / files.FEEDBACK) != saved['feedback_sha256']:
            raise ValueError('committed feedback no longer matches its review')
        if inputs.get('selection_mode') == 'dynamic' and done['status'] == 'ok':
            selection = cards.load(destination / 'card.json')
            if (selection['frozen_sha256'] != _read(destination / files.FEEDBACK)['targets_sha256']
                    or selection['reference_sha256'] != inputs['reference_sha256']
                    or selection['render_sha256'] != inputs['render_sha256']
                    or selection['round'] != number or selection['build'] != build_id):
                raise ValueError('committed round card no longer matches feedback')
        return saved
    evaluator = {'judge_agent': agent, 'judge_model': model, 'rubric_version': open_rubric.RUBRIC_VERSION,
                 'rubric_sha256': card['frozen_sha256'] if card else open_rubric.rubric_sha256()}
    context = open_judge.new_context()
    start = time.monotonic()
    run = RecordedSession(session, attempt, 'judge', agent, model, root, inputs,
                          deadline=start + settings.wait_timeout_seconds, config=config)
    with tempfile.TemporaryDirectory(dir=build, prefix='.judging-') as scratch:
        temporary = Path(scratch) / 'result'
        temporary.mkdir()
        try:
            feedback = open_judge.judge(run, agent, settings, evaluator, card, Path(scratch) / 'workspace',
                                        reference, build, build_id, number, temporary, context)
        except (RuntimeError, TimeoutError, ValueError) as error:
            result = review.unavailable(evaluator, build_id, number, str(error))
            run.validation_results(temporary / 'judge' / 'call-record.json')
        else:
            # Commit retry outcomes before deriving the review, so a restart can reuse the accepted answer.
            run.validation_results(temporary / 'judge' / 'call-record.json')
            if card is None:
                card = cards.load(temporary / 'card.json')
            _save(temporary / files.FEEDBACK, feedback)
            feedback_hash = digest(temporary / files.FEEDBACK)
            result = review.derive(evaluator, feedback, card, previous_review, number >= max_rounds, feedback_hash,
                              accept_minor_max=settings.accept_minor_max,
                              early_stop_minor_max=settings.early_stop_minor_max)
            (temporary / files.FEEDBACK_MD).write_text(open_judge.markdown(feedback), encoding='utf-8')
        _save(temporary / files.REVIEW, result)
        used = open_judge.session_usage(context)
        done = {'status': result['status'], 'reason': result.get('reason'), 'inputs': inputs,
                'wait_seconds': round(time.monotonic() - start, 3), 'judge_sessions': used['sessions'],
                'judge_tokens': used['tokens'], 'cost': used['cost'], 'finished_at': sbs.now(),
                'review_sha256': digest(temporary / files.REVIEW), 'calls': run.call_ids}
        _save(temporary / files.DONE, done)
        (temporary / files.RENDER).unlink(missing_ok=True)
        temporary.rename(destination)
    return result


def _replace_file(source, target):
    temporary = target.with_name('.' + target.name + '.' + uuid.uuid4().hex)
    shutil.copyfile(reject_links(source), temporary)
    os.replace(temporary, target)


def publish_delivery(case, attempt, stem, build_id, toolchain):
    """Recompile and rerender the selected immutable build before promoting its artifacts to the case."""
    from ..task.run import comparison
    case, attempt = Path(case), Path(attempt)
    build = _build_directory(attempt, build_id)
    record = _read(build / 'build.json')
    if not is_identifier(stem) or record['status'] != 'passed':
        raise ValueError('only a successful candidate can be delivered')
    sources = {'build.py': 'script_sha256', f'{stem}.sbs': 'sbs_sha256', files.RENDER: 'render_sha256'}
    for name, key in sources.items():
        if digest(reject_links(build / name)) != record[key]:
            raise ValueError(f'selected artifact changed after build: {name}')
    references = [path for path in case.glob('reference.*') if path.is_file()]
    if len(references) != 1:
        raise ValueError('delivery needs exactly one case reference snapshot')
    material = attempt / 'material'
    material.mkdir(exist_ok=True)
    _replace_file(build / 'build.py', material / 'build.py')
    steps = record['steps']
    _save(material / 'compile.json', {'build': build_id, 'script': steps['script'],
          'structure': steps['structure'], 'compile': steps['compile']})
    _save(material / 'render.json', {'build': build_id, 'render': steps['render'], 'image': steps['image']})
    with tempfile.TemporaryDirectory(dir=attempt, prefix='.delivering-') as scratch:
        stage = Path(scratch)
        shutil.copyfile(build / f'{stem}.sbs', stage / f'{stem}.sbs')
        shutil.copyfile(build / files.RENDER, stage / 'render.png')
        shutil.copyfile(reject_links(references[0]), stage / references[0].name)
        result = sbs.certify_delivery(stage, stem, toolchain, attempt / 'certify',
                                      defaults=steps['script'].get('exposed_defaults', []))
        if result['status'] == 'passed':
            comparison(stage, references[0].name)
            for name in (f'{stem}.sbs', 'render.png', 'comparison.png'):
                _replace_file(stage / name, case / name)
    return result
