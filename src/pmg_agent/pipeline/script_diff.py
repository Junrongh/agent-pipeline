"""Apply a single unified diff to the supplied build.py in memory."""
from difflib import unified_diff
import re


HUNK = re.compile(r'@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(?: .*)?')


def workspace_diff(base, edited):
    """Produce a byte-replayable UTF-8 patch, including CRLF and unterminated lines."""
    def lines(raw):
        parts = raw.decode('utf-8').split('\n')
        return [part + '\n' for part in parts[:-1]] + ([parts[-1]] if parts[-1] else [])

    diff = unified_diff(lines(base), lines(edited), fromfile='a/build.py', tofile='b/build.py')
    return ''.join(row if row.endswith('\n') else row + '\n\\ No newline at end of file\n' for row in diff)


def apply_script_diff(base, patch, corrections=None, *, preserve_cr=False):
    if not preserve_cr:
        patch = patch.replace('\r\n', '\n')
    lines = patch.removesuffix('\n').split('\n')
    if lines[:2] != ['--- a/build.py', '+++ b/build.py'] or len(lines) < 3:
        raise ValueError('expected a unified diff from a/build.py to b/build.py with at least one hunk')
    source = base.split('\n')
    source = [line + '\n' for line in source[:-1]] + ([source[-1]] if source[-1] else [])
    output = []
    cursor = 0
    i = 2
    while i < len(lines):
        match = HUNK.fullmatch(lines[i])
        if not match:
            raise ValueError(f'invalid build.py diff hunk header at patch line {i + 1}')
        old_line, old_count, new_line, new_count = (int(n) if n is not None else 1 for n in match.groups())
        old, new = [], []
        has_context = False
        i += 1
        while i < len(lines) and not lines[i].startswith('@@'):
            line = lines[i]
            if not line or line[0] not in ' +-':
                raise ValueError(f'invalid build.py diff body at patch line {i + 1}')
            i += 1
            text = line[1:] + '\n'
            if i < len(lines) and lines[i] == r'\ No newline at end of file':
                text = line[1:]
                i += 1
            if line[0] != '+':
                old.append(text)
            if line[0] != '-':
                new.append(text)
            has_context |= line[0] == ' '
        start = old_line - int(bool(old))
        if not old and (old_count or not new):
            raise ValueError(f'unanchored build.py hunk at line {old_line}')
        if old and source[start:start + len(old)] != old:
            # A shifted header is recoverable only at a unique, exact block including context.
            matches = [n for n, first in enumerate(source) if first == old[0]
                       and source[n:n + len(old)] == old] if has_context else []
            if len(matches) != 1:
                raise ValueError(f'build.py hunk context does not match uniquely at line {old_line}')
            start = matches[0]
        if not cursor <= start <= len(source):
            raise ValueError(f'out-of-order or out-of-range build.py hunk at line {old_line}')
        output.extend(source[cursor:start])
        target = len(output) + int(bool(new))
        if not old and target != new_line:
            raise ValueError(f'inconsistent destination line in build.py insertion at line {old_line}')
        actual = [start + int(bool(old)), len(old), target, len(new)]
        declared = [old_line, old_count, new_line, new_count]
        if corrections is not None and actual != declared:
            corrections.append({'declared': declared, 'applied': actual})
        output.extend(new)
        cursor = start + len(old)
    output.extend(source[cursor:])
    if any(not line.endswith('\n') for line in output[:-1]):
        raise ValueError('unexpected missing newline inside patched build.py')
    return ''.join(output)
