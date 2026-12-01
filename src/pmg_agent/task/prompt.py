import sys

from ..paths import ROOT


def load_prompt(prompt, prompt_file, root=ROOT):
    if prompt_file is not None:
        prompt = (root / prompt_file).read_text(encoding='utf-8-sig')
    elif prompt == '-':
        prompt = sys.stdin.read()
    if not prompt or not prompt.strip():
        raise ValueError('prompt must not be empty')
    return prompt
