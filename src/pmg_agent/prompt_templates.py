"""Load project-owned prompts; substitute only tokens in the original template."""
import re

from .paths import ROOT

PROMPTS = ROOT / 'prompts'
TOKEN = re.compile(r'\{\{([a-zA-Z_]\w*)\}\}')


def read_prompt(name):
    return (PROMPTS / name).read_text(encoding='utf-8')


def render_prompt(template_name, **values):
    # A replacement may itself contain {{...}} (for example source code or a brief).
    # Never interpret those inserted values as template instructions.
    return TOKEN.sub(lambda match: str(values[match.group(1)]), read_prompt(template_name))
