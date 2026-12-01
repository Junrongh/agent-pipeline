"""Helpers shared by both judges, the store and the CLI: JSON files, digests, timestamps, tiling, cost sums."""
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import re

from jsonschema import ValidationError
from PIL import Image


def read(path):
    return json.loads(Path(path).read_text('utf-8'))


def serialize(value):
    """The one JSON text format of this package: indented UTF-8 with a trailing newline."""
    return json.dumps(value, ensure_ascii=False, indent=2) + '\n'


def dump(path, value):
    Path(path).write_text(serialize(value), encoding='utf-8')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat()


def parse_json(text):
    text = text.strip()
    fenced = re.match(r'^```(?:json)?\s*\n?(.*?)\n?```$', text, re.S)
    value = json.loads(fenced.group(1) if fenced else text)
    if not isinstance(value, dict):
        raise ValueError('Model output must be a JSON object')
    return value


def short(error, limit=2000):
    message = error.message if isinstance(error, ValidationError) else str(error)
    return (type(error).__name__ + ': ' + message)[:limit]


def add(*values):
    values = [v for v in values if v is not None]
    return sum(values) if values else None


def tile(source, n, max_side):
    """Direct repetition of the decoded candidate; resized first (LANCZOS) only if n*side exceeds max_side.

    Returns (PNG bytes, scale or None)."""
    scale = None
    width, height = source.size
    if n * max(width, height) > max_side:
        scale = max_side / (n * max(width, height))
        source = source.resize((max(1, int(width * scale)), max(1, int(height * scale))), Image.LANCZOS)
        width, height = source.size
    out = Image.new('RGB', (width * n, height * n))
    for y in range(n):
        for x in range(n):
            out.paste(source, (x * width, y * height))
    buffer = io.BytesIO()
    out.save(buffer, format='PNG')
    return buffer.getvalue(), scale
