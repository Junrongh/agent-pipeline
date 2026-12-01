"""The frozen reference cards of the open-rubric judge: one per reference and judge model, shared by every run.

output/evaluator/rubric-1113/<model slug>/cards/<stem>/card.json (the `open_rubric.card_store` setting can move the
cards folder) with the stage-1 prompt, call record and session logs beside it. A card is created once by a
reference-only judge session of the creating agent's own CLI and model, then never changed: a card whose reference
or rubric hash no longer matches is stale and is refused, not overwritten. Batches run in parallel, so a card is
built in a temporary folder beside its target and renamed into place; when the target appeared meanwhile, the
existing card wins.
"""
import os
from pathlib import Path
import shutil
import uuid

from ..paths import ROOT, model_slug
from ..task.delivery import digest as file_digest
from . import open_judge, open_rubric
from .common import now, read, serialize, short

CARD = 'card.json'
WORK_VERSION = 'rubric-1113-cards'  # the pseudo output version of the judge sessions' folders under agent-state
USAGE_SOURCE = "card creation session event logs; not part of the creator's usage"


def store_directory(settings, model, root=ROOT):
    """The folder holding <stem>/card.json for a judge model: the configured card_store, else the default."""
    if settings.card_store is not None:
        path = Path(settings.card_store)
        return path if path.is_absolute() else Path(root) / path
    return Path(root) / 'output' / 'evaluator' / open_rubric.VERSION / model_slug(model) / 'cards'


def card_directory(store, stem):
    return Path(store) / stem


def load(path):
    """The card.json mapping at `path`; ValueError when it is unreadable or its frozen hash does not match its package."""
    try:
        card = read(path)
        package = card['package']
        package['reference_card']['checks']
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ValueError(f'unreadable reference card {path}: {type(error).__name__}') from error
    if card.get('frozen_sha256') != open_rubric.sha256(open_rubric.canonical(package)):
        raise ValueError(f'reference card {path} was edited: its frozen hash does not match its content')
    return card


def state(directory, reference_sha256):
    """('ok' | 'missing' | 'stale', card or None) of the card in `directory` for a reference.

    Stale: its reference, rubric or protocol version no longer matches. An unreadable or edited card raises ValueError."""
    path = Path(directory) / CARD
    if not path.is_file():
        return 'missing', None
    card = load(path)
    current = (card.get('reference_sha256') == reference_sha256 and card.get('rubric_sha256') == open_rubric.rubric_sha256()
               and card.get('protocol_version') == open_rubric.PROTOCOL
               and card.get('rubric_version') == open_rubric.RUBRIC_VERSION)
    return ('ok' if current else 'stale'), card


def stale_error(stem, directory):
    return ValueError(f'the reference card of {stem} is stale (its reference or the rubric changed since it was frozen); '
                      f'frozen cards are never overwritten: move {directory} away to create a new one')


def _work_workspace(root, agent, model, stem):
    """A workspace path whose .judge sibling satisfies the native CLIs' cwd rules; never used by a task."""
    return (Path(root) / 'agent-state' / agent / 'workspace' / WORK_VERSION / model_slug(model) / stem / 'attempt-1')


def _create(store, stem, reference_path, reference_sha256, agent, model, settings, session, root):
    """Run the stage-1 session and freeze its card; (card, usage). Raises RuntimeError when no valid card was produced."""
    store.mkdir(parents=True, exist_ok=True)
    target = card_directory(store, stem)
    temporary = store / f'.{stem}.tmp-{uuid.uuid4().hex[:12]}'
    temporary.mkdir()
    context = open_judge.new_context()
    folder = open_judge.judge_folder(_work_workspace(root, agent, model, stem), str(uuid.uuid4().int % 10**12))
    try:
        images = open_judge.write_images(folder, Path(reference_path))
        rule_table = open_rubric.rules()
        access_mode = getattr(session, 'image_access_mode', 'files')
        prompt = open_rubric.prompt('card', agent, [(role, path.as_posix()) for role, path in images],
                                    settings.match_mode, image_access_mode=access_mode)
        try:
            data = open_judge.call(session, agent, settings, folder, prompt, [path for _, path in images],
                                   lambda answer: open_rubric.raise_for(open_rubric.card_errors(answer, rule_table)),
                                   f'card-{stem}', context, temporary)
        except RuntimeError:
            failed = store / f'{stem}.failed'
            shutil.rmtree(failed, ignore_errors=True)
            os.rename(temporary, failed)  # keeps the prompt, logs and call record of the failed attempt
            raise
        package = {key: data[key] for key in ('observation_scope', 'assumptions', 'evidence_limitations', 'reference_card')}
        usage = {**open_judge.session_usage(context), 'source': USAGE_SOURCE}
        card = {'protocol_version': open_rubric.PROTOCOL, 'rubric_version': open_rubric.RUBRIC_VERSION,
                'kind': 'reference_card', 'reference_id': stem, 'reference_sha256': reference_sha256,
                'rubric_sha256': open_rubric.rubric_sha256(),
                'prompt_template_sha256': open_rubric.template_sha256('reference-card.md'),
                'judge': {'agent': agent, 'model': model}, 'match_mode': settings.match_mode,
                'candidate_visible_during_card_creation': False, 'created_at': now(),
                'frozen_sha256': open_rubric.sha256(open_rubric.canonical(package)), 'package': package}
        (temporary / CARD).write_text(serialize(card), encoding='utf-8')
        if not target.exists():
            try:
                os.rename(temporary, target)
                return card, usage
            except OSError:
                pass  # another run froze this card first
        if not (target / CARD).is_file():
            raise RuntimeError(f'{target} exists without {CARD}; remove it to let the card be created')
        shutil.rmtree(temporary, ignore_errors=True)
        existing_state, existing = state(target, reference_sha256)
        if existing_state != 'ok':
            raise stale_error(stem, target)
        return existing, usage
    finally:
        shutil.rmtree(temporary, ignore_errors=True)
        shutil.rmtree(folder, ignore_errors=True)


def ensure(store, stem, reference_path, agent, model, settings, session=None, root=ROOT):
    """(card, usage) for a reference: the frozen card, created first by one reference-only judge session when missing.

    `usage` is None when the card already existed, else the creating sessions' {sessions, tokens, cost, source}.
    ValueError when the existing card is stale; with no `session` a missing card is an error too (RuntimeError)."""
    directory = card_directory(store, stem)
    found, card = state(directory, file_digest(reference_path))
    if found == 'ok':
        return card, None
    if found == 'stale':
        raise stale_error(stem, directory)
    if session is None:
        raise RuntimeError(f'no reference card for {stem} and no session to create one')
    return _create(Path(store), stem, reference_path, file_digest(reference_path), agent, model, settings, session, root)


def run(args, config, root=ROOT, session_for=None, references=None, say=print):
    """The `prepare-cards` command: create the missing cards of the data set's references for the agent's own model.

    One line per stem (exists, created or failed); existing cards are skipped, a stale one is reported as failed and
    left alone. Online (one judge session per missing card). Returns the exit code (1 when any card is missing after the run)."""
    from ..agents.cli import load_config
    from ..paths import is_identifier
    from ..task.run import configured_model
    from . import session as native, store
    llm_path = Path(args.llm_config) if args.llm_config else Path('config') / 'llm.yaml'
    llm_path = llm_path if llm_path.is_absolute() else Path(root) / llm_path
    model = configured_model(args.agent, llm_path)
    settings = config.open_rubric
    directory = store_directory(settings, model, root)
    found = {item.stem: item for item in (references if references is not None else store.default_references())
             if is_identifier(item.stem)}
    stems = [item.strip() for item in args.stems.split(',') if item.strip()] if args.stems else sorted(found)
    unknown = [stem for stem in stems if stem not in found]
    if unknown:
        raise ValueError(f'no such reference in the data set: {", ".join(unknown)}')
    session = (session_for or native.runner_for)(args.agent, load_config(llm_path))
    say(f'prepare-cards: {args.agent}/{model_slug(model)}, {len(stems)} reference(s), cards in {directory}', flush=True)
    failed = 0
    for position, stem in enumerate(stems, 1):
        label = f'[{position}/{len(stems)}] {stem}:'
        try:
            reference = found[stem]
            if state(card_directory(directory, stem), file_digest(reference))[0] == 'ok':
                say(f'{label} exists', flush=True)
                continue
            card, usage = ensure(directory, stem, reference, args.agent, model, settings, session, root)
            money = '$?' if usage is None or usage['cost'] is None else f'${usage["cost"]:.4f}'
            say(f'{label} created, {len(open_rubric.checks(card))} checks, '
                f'{usage["sessions"] if usage else 0} session(s) {money}', flush=True)
        except (ValueError, RuntimeError, OSError) as error:
            failed += 1
            say(f'{label} failed ({short(error, 300)})', flush=True)
    return 1 if failed else 0
