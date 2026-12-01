"""Runner-owned record of every pysbs build: copies, scores against the reference, contact sheet.

Scores compare global colour and texture statistics only. They track the trend of the
optimisation; they cannot tell whether the structure matches, so visual review decides.
"""
import json
import os
from pathlib import Path
import shutil

from PIL import Image, ImageDraw, ImageFilter, ImageStat

from ..task.delivery import digest
from ..evaluator.files import DONE, EVALUATION, FEEDBACK, RENDER, REVIEW, TEMPORARY, TRIGGER, load_json
from .records import BUILD_SCRIPT, BUILDS, number_rounds, passed_builds

# Small text files and the SBS are kept; the SBSAR is reproducible from the SBS.
KEPT = (BUILD_SCRIPT, 'build.json', 'script.log', 'cook.log', 'render.log', RENDER)
SIZE = 512
TILE = 256
COLUMNS = 6


def _image(path):
    with Image.open(path) as image:
        return image.convert('RGB').resize((SIZE, SIZE), Image.Resampling.LANCZOS)


def _features(image):
    grey = image.convert('L')
    return {'mean': ImageStat.Stat(image).mean, 'histogram': image.histogram(),
            'contrast': ImageStat.Stat(grey).stddev[0],
            'edges': ImageStat.Stat(grey.filter(ImageFilter.FIND_EDGES)).mean[0]}


def _overlap(first, second, bins=32):
    """Mean per-channel histogram intersection (0-1) on `bins` buckets."""
    total = 0.0
    for channel in range(3):
        a = first[channel * 256:(channel + 1) * 256]
        b = second[channel * 256:(channel + 1) * 256]
        step = 256 // bins
        a = [sum(a[index:index + step]) for index in range(0, 256, step)]
        b = [sum(b[index:index + step]) for index in range(0, 256, step)]
        total += sum(min(x / sum(a), y / sum(b)) for x, y in zip(a, b))
    return total / 3


def score(render, reference):
    """Global similarity of a render to the reference; ratios are 1.0 when they match."""
    image, target = _features(render), _features(reference)
    return {'colour_histogram_overlap': round(_overlap(image['histogram'], target['histogram']), 3),
            'mean_colour_distance': round(sum((a - b) ** 2 for a, b in zip(image['mean'], target['mean'])) ** 0.5, 2),
            'contrast_ratio': round(image['contrast'] / target['contrast'], 3) if target['contrast'] else None,
            'edge_energy_ratio': round(image['edges'] / target['edges'], 3) if target['edges'] else None}


def _sha256(path):
    try:
        return digest(Path(path))
    except OSError:
        return None


def _links(folder):
    """Symbolic links anywhere under `folder` (not followed)."""
    found = []
    for base, directories, files in os.walk(folder):
        found += [Path(base) / name for name in (*directories, *files) if (Path(base) / name).is_symlink()]
    return found


def _copy_evaluation(build, destination):
    """Copy evaluation-trigger.json and the whole evaluation/ tree; never links or the scratch directory."""
    trigger = build / TRIGGER
    if trigger.is_file() and not trigger.is_symlink():
        shutil.copyfile(trigger, destination / TRIGGER)
    source = build / EVALUATION
    if not source.is_dir() or source.is_symlink():
        return
    for base, directories, files in os.walk(source):
        relative = Path(base).relative_to(source)
        (destination / EVALUATION / relative).mkdir(parents=True, exist_ok=True)
        directories[:] = [name for name in directories if not (Path(base) / name).is_symlink()]
        for name in files:
            if not (Path(base) / name).is_symlink():
                shutil.copyfile(Path(base) / name, destination / EVALUATION / relative / name)


def _json(path):
    """The JSON object in a file, or None (also for a missing, unreadable or non-object file)."""
    value, _ = load_json(path)
    return value if isinstance(value, dict) else None


def evaluation_integrity(workspace, directory, rows, records, delivered=None):
    """Problems (strings) found by cross-checking the archived evaluations; never raises.

    `directory` holds the archived builds, `rows` is record_build_history's table and `records` the
    evaluator worker's own record per build (what it wrote), or None when the worker left none.
    `delivered` is (build name, delivered render.png) for a task that may choose the delivered round: that
    render must be the one the build's evaluation scored.
    """
    problems, records = [], records or {}
    try:
        for row in rows:
            name = row['build']
            label = f'build {name}'
            source, folder = Path(workspace) / BUILDS / name, Path(directory) / BUILDS / name
            evaluation, record = folder / EVALUATION, records.get(name)
            trigger = (folder / TRIGGER).is_file()
            abandoned = (source / TEMPORARY).exists()
            if abandoned:
                problems.append(f'{label}: evaluation was still running when the task ended (abandoned, not archived)')
            for link in _links(source):
                if EVALUATION in link.relative_to(source).parts or link.name == TRIGGER:
                    problems.append(f'{label}: symbolic link {link.relative_to(source).as_posix()} was not archived')
            if row.get('status') == 'passed' and 'round' in row and not row.get('repeat_of') and not trigger:
                problems.append(f'{label}: new round {row["round"]} has no evaluation trigger (skipped or deleted)')
            if not evaluation.is_dir():
                if record is not None:
                    problems.append(f'{label}: the evaluation the worker wrote is missing')
                elif trigger and not abandoned:
                    problems.append(f'{label}: evaluation trigger without an evaluation')
                continue
            if record is None:
                problems.append(f'{label}: evaluation unknown to the worker')
                continue
            problems += _check_evaluation(label, folder, evaluation, record)
        if delivered is not None and (records.get(delivered[0]) or {}).get('render_sha256'):
            if _sha256(delivered[1]) != records[delivered[0]]['render_sha256']:
                problems.append(f'build {delivered[0]}: the delivered render.png is not the render that was evaluated')
    except Exception as error:  # Archiving must not fail because the cross-check did.
        problems.append(f'integrity check failed: {type(error).__name__}: {error}')
    return problems


def _check_evaluation(label, folder, evaluation, record):
    problems = []
    done, feedback_path = evaluation / DONE, evaluation / FEEDBACK
    if _sha256(done) != record.get('done_sha256'):
        problems.append(f'{label}: done.json differs from what the worker wrote')
    elif (_json(done) or {}).get('status') != record.get('status'):
        problems.append(f'{label}: done.json status differs from the worker record')
    expected = record.get('feedback_sha256')
    if _sha256(feedback_path) != expected:
        if not feedback_path.is_file():
            problems.append(f'{label}: feedback.json is missing')
        elif expected is None:
            problems.append(f'{label}: feedback.json was not written by the worker')
        else:
            problems.append(f'{label}: feedback.json was edited after the worker wrote it')
    if record.get('review_sha256') is not None or (evaluation / REVIEW).exists():
        # Only a task whose judge replaces the agent's review has one; it decides the loop, so it must be untouched.
        if _sha256(evaluation / REVIEW) != record.get('review_sha256'):
            problems.append(f'{label}: review.json '
                            + ('is missing' if not (evaluation / REVIEW).is_file()
                               else 'was not written by the worker' if record.get('review_sha256') is None
                               else 'was edited after the worker wrote it'))
    feedback = _json(feedback_path)
    if feedback is None:
        return problems
    claimed = feedback.get('render_sha256')
    if not claimed or claimed != record.get('render_sha256'):
        problems.append(f'{label}: feedback render_sha256 differs from the worker record')
    if claimed != _sha256(evaluation / RENDER):
        problems.append(f'{label}: evaluation render snapshot does not match feedback render_sha256')
    if claimed != _sha256(folder / RENDER):
        problems.append(f'{label}: archived render-rgb.png is not the render that was evaluated')
    if feedback.get('targets_sha256') != record.get('targets_sha256'):
        problems.append(f'{label}: feedback targets_sha256 differs from the worker record')
    return problems


def record_build_history(workspace, reference, directory, delivered=None, evaluations=None):
    """Copy workspace builds into directory/builds, score each and draw builds.png; return the table.

    `evaluations` is None unless the task is evaluated; then each build's evaluation-trigger.json and
    evaluation/ tree are copied too (see evaluation_integrity for the cross-check)."""
    source = Path(workspace) / BUILDS
    if not source.is_dir():
        return []
    target = _image(reference)
    rows, tiles = [], [('reference', target, None)]
    # Round 0 is the first successful build; failed builds do not count as rounds,
    # nor does a rebuild of an unchanged script (e.g. a final verification build).
    numbering = number_rounds(passed_builds(source))
    for build in sorted(item for item in source.iterdir() if item.is_dir() and item.name.isdigit()):
        destination = directory / BUILDS / build.name
        destination.mkdir(parents=True, exist_ok=True)
        for name in (*KEPT, *(path.name for path in build.glob('*.sbs'))):
            if (build / name).is_file():
                shutil.copyfile(build / name, destination / name)
        if evaluations is not None:
            _copy_evaluation(build, destination)
        try:
            record = json.loads((build / 'build.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            record = {'status': 'unknown'}
        row = {'build': build.name, 'status': record.get('status'), 'failed_step': record.get('failed_step'),
               'started_at': record.get('started_at')}
        render = build / RENDER
        if record.get('status') == 'passed' and render.is_file():
            row['round'], repeat_of = numbering[build.name]
            if repeat_of:
                row['repeat_of'] = repeat_of
            image = _image(render)
            row['scores'] = score(image, target)
            if delivered is not None and Path(delivered).is_file():
                row['delivered'] = render.read_bytes() == Path(delivered).read_bytes()
            tiles.append((build.name, image, row))
        else:
            tiles.append((build.name, None, row))
        rows.append(row)
    (directory / 'builds.json').write_text(json.dumps(rows, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    contact_sheet(tiles, directory / 'builds.png')
    return rows


def contact_sheet(tiles, path):
    rows = (len(tiles) + COLUMNS - 1) // COLUMNS
    sheet = Image.new('RGB', (COLUMNS * TILE, rows * (TILE + 34)), 'white')
    draw = ImageDraw.Draw(sheet)
    for index, (name, image, row) in enumerate(tiles):
        x, y = index % COLUMNS * TILE, index // COLUMNS * (TILE + 34)
        if image is not None:
            sheet.paste(image.resize((TILE, TILE)), (x, y + 34))
        else:
            draw.rectangle((x + 4, y + 38, x + TILE - 4, y + TILE + 30), fill=(225, 225, 225))
        if row is None:
            lines = [name, '']
        elif image is None:
            lines = [f'{name} {row["status"]}', str(row.get('failed_step') or '')]
        else:
            scores = row['scores']
            lines = [f'{name} round {row["round"]}' + (f' (= {row["repeat_of"]})' if row.get('repeat_of') else '')
                     + (' delivered' if row.get('delivered') else ''),
                     f'hist {scores["colour_histogram_overlap"]} contrast {scores["contrast_ratio"]}'
                     f' edges {scores["edge_energy_ratio"]}']
        for offset, line in enumerate(lines):
            draw.text((x + 6, y + 4 + offset * 14), line, fill='black')
    sheet.save(path)
