from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
AGENTS = ('claude', 'codex', 'gemini', 'dsh')
MAX_ATTEMPTS = 5  # Per material case; resumes and repairs count as attempts.
_IDENTIFIER = re.compile(r'[A-Za-z0-9_-]+')
_MODEL_SLUG = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*')
# Anthropic IDs hyphenate the version (claude-sonnet-5-5) where OpenRouter dots it.
_CLAUDE_VERSION = re.compile(r'(claude-[a-z]+-\d+)-(\d+)')


def project_relative(path):
    """Project-relative POSIX path, or the absolute path when outside the project."""
    path = Path(path).resolve()
    try:
        return path.relative_to(ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def is_identifier(value):
    """Case stems and native session IDs: non-empty ASCII letters, digits, `_` or `-`."""
    return isinstance(value, str) and _IDENTIFIER.fullmatch(value) is not None


def is_model_slug(value):
    """Model folder names: ASCII letters, digits, `.`, `_` or `-`, not starting with a dot."""
    return isinstance(value, str) and _MODEL_SLUG.fullmatch(value) is not None


OUTPUT_CONFIG = ROOT / 'config' / 'output.yaml'


def output_version(config=None):
    """The output version new runs write to, from config/output.yaml (a folder name such as v2-rounds)."""
    import yaml
    path = Path(config) if config is not None else OUTPUT_CONFIG
    version = (yaml.safe_load(path.read_text(encoding='utf-8-sig')) or {}).get('version')
    if not is_model_slug(version):
        raise ValueError(f'{path.name} must set version to a folder name (letters, digits, ".", "_" or "-")')
    return version


def versions_root(root=None):
    """output/versions: one folder per output version, each holding <agent>/<model>/<stem> cases."""
    return (root if root is not None else ROOT) / 'output' / 'versions'


def model_slug(model):
    """Folder for a model ID: its last path segment, e.g. openai/gpt-6-astra -> gpt-6-astra.

    Claude versions use the dotted form, so the Anthropic ID claude-sonnet-5-5 and the
    OpenRouter ID anthropic/claude-sonnet-5.5 share one folder."""
    slug = str(model or '').rsplit('/', 1)[-1]
    if version := _CLAUDE_VERSION.fullmatch(slug):
        slug = f'{version[1]}.{version[2]}'
    if not is_model_slug(slug):
        raise ValueError(f'cannot derive a directory name from model ID: {model!r}')
    return slug
