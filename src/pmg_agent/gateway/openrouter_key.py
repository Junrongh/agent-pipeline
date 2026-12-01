import os

from dotenv import dotenv_values

from ..paths import ROOT


def read_key(name='OPENROUTER_API_KEY'):
    values = dotenv_values(ROOT / 'config' / '.env', interpolate=False)
    key = os.environ.get(name) or values.get(name)
    if not key or not key.strip() or any(char.isspace() for char in key):
        raise ValueError(f'{name} must not be empty or contain whitespace')
    return key
