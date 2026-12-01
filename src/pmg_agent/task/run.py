"""Task inputs and shared helpers for standalone runs and reevaluation."""
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

from ..agents.runtime import AGENT_SECTIONS
from ..paths import ROOT, is_identifier, is_model_slug, model_slug, output_version, project_relative, versions_root
from .delivery import digest
from .prompt import load_prompt


def read_input(reference, prompt, prompt_file, root=ROOT):
    reference = (root / reference).resolve(strict=True)
    if not reference.is_relative_to((root / 'data').resolve()):
        raise ValueError('reference image must be inside the project data/ directory')
    if not is_identifier(reference.stem):
        raise ValueError('reference image file name may only contain ASCII letters, digits, underscores and hyphens')
    with Image.open(reference) as image:
        image.verify()
    return reference, load_prompt(prompt, prompt_file, root)


def resolve_evaluator(reference, mode=0, agent=None, model=None, session=None, root=None):
    """(run.evaluator mapping, EvaluatorConfig or None, card info or None) for `run --evaluator <mode>`.

    Mode 0 (default) is no evaluator at all: the agent judges its own rounds. Mode 1 is the open-rubric evaluator
    (rubric-1113): the creating agent's own CLI and model judge each round in a fresh read-only session against the
    reference's frozen card (evaluator/cards.py), and that judge replaces the agent's own review (`review: replaced`):
    the agent only records its work, and the round with the best severity-aware rank is delivered
    (`delivered_by: judge`, so the agent's `deliver_round` choice is off). It is refused (ValueError, before any agent
    starts) when the agent cannot judge, the evaluator config is unusable or the card is stale.
    `reference` is the reference image file, `model` the agent's configured model (looked up from config/llm.yaml
    when not given). `session` is the callable from session.runner_for: with it a missing card is created now by one
    reference-only judge session (its usage lands in the card info's `card_usage`); without it (previews, the
    up-front check) a missing card is left out, so the mapping has no `rubric_sha256` and no `card`.
    """
    if mode == 0:
        return {'enabled': False, 'mode': 0, 'reason': 'no evaluator (--evaluator 0)'}, None, None
    if mode != 1:
        raise ValueError('--evaluator must be 0 or 1')
    from ..evaluator import cards, config as evaluator_config, open_rubric, session as evaluator_session
    if agent not in evaluator_session.JUDGE_AGENTS:
        raise ValueError(f'--evaluator 1 supports {", ".join(evaluator_session.JUDGE_AGENTS)}; {agent} reads images only '
                         'through a sub-agent, which is not verified for the judge')
    root = ROOT if root is None else root
    try:
        config = evaluator_config.load(root / 'config' / 'evaluator.yaml', root=root)
    except Exception as error:
        raise ValueError(f'--evaluator 1: evaluator config unavailable: {type(error).__name__}: {error}') from error
    model = model or configured_model(agent, root / 'config' / 'llm.yaml')
    settings = config.open_rubric
    store = cards.store_directory(settings, model, root)
    directory = cards.card_directory(store, reference.stem)
    try:
        if session is not None:
            card, usage = cards.ensure(store, reference.stem, reference, agent, model, settings, session, root)
        else:
            found, card = cards.state(directory, digest(reference))
            usage = None
            if found == 'stale':
                raise cards.stale_error(reference.stem, directory)
    except RuntimeError as error:
        raise ValueError(f'--evaluator 1: no reference card for {reference.stem}: {error}') from error
    except ValueError as error:
        raise ValueError(f'--evaluator 1: {error}') from error
    mapping = {'enabled': True, 'mode': 'open-rubric', 'judge_agent': agent, 'judge_model': model,
               'library_version': open_rubric.VERSION, 'rubric_version': open_rubric.RUBRIC_VERSION,
               'match_mode': card['match_mode'] if card else settings.match_mode,
               'accept_minor_max': settings.accept_minor_max,
               'wait_timeout_seconds': settings.wait_timeout_seconds, 'deliver_round': False,
               'review': 'replaced', 'delivered_by': 'judge'}
    if card:
        mapping.update(rubric_sha256=card['frozen_sha256'], card=project_relative(directory / cards.CARD))
    return mapping, config, {'card_path': str(directory / cards.CARD), 'card_usage': usage}


def comparison(case, reference_name):
    canvas = Image.new('RGB', (2048, 1060), 'white')
    draw = ImageDraw.Draw(canvas)
    for index, (name, label) in enumerate([(reference_name, 'Reference'), ('render.png', 'Render')]):
        with Image.open(case / name) as source:
            resized = ImageOps.contain(source.convert('RGB'), (1024, 1024))
            canvas.paste(resized, (index * 1024 + (1024 - resized.width) // 2,
                                  36 + (1024 - resized.height) // 2))
        draw.text((index * 1024 + 16, 10), label, fill='black')
    canvas.save(case / 'comparison.png')


def configured_model(agent, config_path):
    """Model ID configured for an agent, read without credentials (also for offline previews)."""
    import yaml
    config = yaml.safe_load(Path(config_path).read_text(encoding='utf-8-sig'))
    return config[AGENT_SECTIONS[agent]]['model']


def case_directory(agent, stem, model, root=None, version=None, compare_group=None):
    """output/versions/<version>/<agent>/<model folder>/<stem>: results and attempts are per version and model.

    The version defaults to config/output.yaml, so a new version starts its cases and attempts afresh.
    """
    version = version if version is not None else output_version()
    if not is_model_slug(version):
        raise ValueError('output version must be a single version folder name')
    root = ROOT if root is None else root
    if compare_group is not None:
        if compare_group not in ('sol', 'astra') or agent != 'codex' or not is_identifier(stem):
            raise ValueError('invalid comparison case')
        return root / 'output/compare/evaluator' / f'agent-create-{compare_group}' / stem
    return versions_root(root) / version / agent / model_slug(model) / stem
