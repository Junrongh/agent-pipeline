"""Loads and validates config/evaluator.yaml."""
from dataclasses import dataclass
from pathlib import Path

import yaml

from ..paths import ROOT, is_model_slug, model_slug
from . import open_rubric, prepare

CONFIG = ROOT / 'config' / 'evaluator.yaml'
KEYS = {'enabled', 'judge_model', 'reasoning_effort', 'max_retries', 'call_timeout_seconds',
        'wait_timeout_seconds', 'max_tile_side', 'store', 'contract', 'versions', 'deliver_round_versions', 'open_rubric'}
OPTIONAL_KEYS = {'versions', 'deliver_round_versions', 'open_rubric'}
OPEN_RUBRIC_KEYS = {'match_mode', 'max_retries', 'session_timeout_seconds', 'wait_timeout_seconds', 'card_store'}
OPTIONAL_OPEN_RUBRIC_KEYS = {'accept_minor_max', 'early_stop_minor_max', 'card_selection'}
CARD_SELECTIONS = ('dynamic', 'frozen')


@dataclass(frozen=True)
class OpenRubricConfig:
    """Settings of the round loop's evaluator (`run --evaluator 1`, rubric-1113); the defaults match the project config.

    `card_store` is the folder holding <stem>/card.json (None: the default under output/evaluator/rubric-1113/<model>/)."""
    match_mode: str = 'texture'
    max_retries: int = 1
    session_timeout_seconds: int = 600
    wait_timeout_seconds: int = 1300
    card_store: Path = None
    accept_minor_max: int = open_rubric.DEFAULT_ACCEPT_MINOR_MAX
    early_stop_minor_max: int = 0
    card_selection: str = 'dynamic'


@dataclass(frozen=True)
class EvaluatorConfig:
    enabled: bool
    judge_model: str
    reasoning_effort: str
    max_retries: int
    call_timeout_seconds: int
    wait_timeout_seconds: int
    max_tile_side: int
    store: Path  # resolved: the configured path, or the default for the library version and judge model
    contract: dict
    # Legacy (category-v3 round loop, archived v4/v5 runs); read but no longer enable anything.
    versions: tuple = ()
    deliver_round_versions: tuple = ()
    open_rubric: OpenRubricConfig = None


def default_store(judge_model, root=None):
    """output/evaluator/<library version>/<judge model slug>/store"""
    base = Path(root) if root is not None else ROOT
    return base / 'output' / 'evaluator' / prepare.VERSION / model_slug(judge_model) / 'store'


def _integer(config, key, minimum):
    value = config[key]
    if type(value) is not int or value < minimum:
        raise ValueError(f'evaluator.yaml: {key} must be an integer >= {minimum}')
    return value


def _open_rubric(section, name, root=None):
    if section is None:
        return OpenRubricConfig()
    if not isinstance(section, dict):
        raise ValueError(f'{name}: open_rubric must be a mapping')
    unknown = set(section) - (OPEN_RUBRIC_KEYS | OPTIONAL_OPEN_RUBRIC_KEYS)
    missing = OPEN_RUBRIC_KEYS - set(section)
    if unknown or missing:
        raise ValueError(f'{name}: open_rubric unknown keys {sorted(unknown)}, missing keys {sorted(missing)}')
    card_selection = section.get('card_selection', OpenRubricConfig.card_selection)
    if card_selection not in CARD_SELECTIONS:
        raise ValueError(f'{name}: open_rubric.card_selection must be dynamic or frozen')
    try:
        open_rubric.check_match_mode(section['match_mode'])
    except ValueError as error:
        raise ValueError(f'{name}: open_rubric.{error}') from error
    for key, minimum in (('max_retries', 0), ('session_timeout_seconds', 1), ('wait_timeout_seconds', 1)):
        if type(section[key]) is not int or section[key] < minimum:
            raise ValueError(f'{name}: open_rubric.{key} must be an integer >= {minimum}')
    accept_minor_max = section.get('accept_minor_max', open_rubric.DEFAULT_ACCEPT_MINOR_MAX)
    if type(accept_minor_max) is not int or accept_minor_max < 0:
        raise ValueError(f'{name}: open_rubric.accept_minor_max must be an integer >= 0')
    early_stop_minor_max = section.get('early_stop_minor_max', 0)
    if type(early_stop_minor_max) is not int or early_stop_minor_max < 0 or early_stop_minor_max > accept_minor_max:
        raise ValueError(f'{name}: open_rubric.early_stop_minor_max must be an integer between 0 and accept_minor_max')
    store = section['card_store']
    if store is not None and (not isinstance(store, str) or not store.strip()):
        raise ValueError(f'{name}: open_rubric.card_store must be null or a path')
    resolved = None
    if store is not None:
        resolved = Path(store)
        if not resolved.is_absolute():
            resolved = (Path(root) if root is not None else ROOT) / resolved
    return OpenRubricConfig(match_mode=section['match_mode'], max_retries=section['max_retries'],
                            session_timeout_seconds=section['session_timeout_seconds'],
                            wait_timeout_seconds=section['wait_timeout_seconds'], card_store=resolved,
                            accept_minor_max=accept_minor_max, early_stop_minor_max=early_stop_minor_max,
                            card_selection=card_selection)


def load(path=None, root=None):
    """Reads the evaluator config; raises ValueError on unknown keys, wrong types or an invalid contract."""
    path = Path(path) if path is not None else CONFIG
    config = yaml.safe_load(path.read_text(encoding='utf-8-sig'))
    if not isinstance(config, dict):
        raise ValueError(f'{path.name} must be a mapping')
    unknown = set(config) - KEYS
    missing = KEYS - OPTIONAL_KEYS - set(config)
    if unknown or missing:
        raise ValueError(f'{path.name}: unknown keys {sorted(unknown)}, missing keys {sorted(missing)}')
    if type(config['enabled']) is not bool:
        raise ValueError(f'{path.name}: enabled must be true or false')
    model = config['judge_model']
    if not isinstance(model, str) or not model.strip():
        raise ValueError(f'{path.name}: judge_model must be a model ID')
    model_slug(model)
    effort = config['reasoning_effort']
    if effort is not None and (not isinstance(effort, str) or not effort.strip()):
        raise ValueError(f'{path.name}: reasoning_effort must be a non-empty string or null')
    prepare.check_max_tile_side(config['max_tile_side'])
    contract = config['contract']
    try:
        prepare.check_contract(contract)
    except ValueError as error:
        raise ValueError(f'{path.name}: contract: {error}') from error
    store = config['store']
    if store is None:
        resolved = default_store(model, root)
    elif isinstance(store, str) and store.strip():
        resolved = Path(store)
        if not resolved.is_absolute():
            resolved = (Path(root) if root is not None else ROOT) / resolved
    else:
        raise ValueError(f'{path.name}: store must be null or a path')
    versions = config.get('versions') or []
    if not isinstance(versions, list) or not all(is_model_slug(item) for item in versions):
        raise ValueError(f'{path.name}: versions must be a list of output version folder names')
    deliver = config.get('deliver_round_versions') or []
    if (not isinstance(deliver, list) or not all(isinstance(item, str) for item in deliver)
            or not set(deliver) <= set(versions)):
        raise ValueError(f'{path.name}: deliver_round_versions must be a list of strings, each also in versions')
    return EvaluatorConfig(
        enabled=config['enabled'], judge_model=model, reasoning_effort=effort,
        max_retries=_integer(config, 'max_retries', 0),
        call_timeout_seconds=_integer(config, 'call_timeout_seconds', 1),
        wait_timeout_seconds=_integer(config, 'wait_timeout_seconds', 1),
        max_tile_side=config['max_tile_side'], store=resolved, contract=dict(contract),
        versions=tuple(versions), deliver_round_versions=tuple(deliver),
        open_rubric=_open_rubric(config.get('open_rubric'), path.name, root))
