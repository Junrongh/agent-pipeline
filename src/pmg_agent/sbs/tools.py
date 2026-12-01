"""Headless build, compile and render for the pysbs backend.

Agents write build.py with pysbs. build_material runs it, checks the graph has a
single baseColor output and no local files, cooks with Designer's sbscooker and
renders 512x512 with its sbsrender. Success delivers the SBS, render.png and
compile/render evidence to staging; certify_delivery repeats cook and render on
the collected case so the runner, not the agent, vouches for both checks. Each
new build first passes the round gate in rounds.py. With the evaluator enabled for the task, a passed
build that starts a round also leaves an evaluation trigger for the runner's worker (see
evaluator/worker.py); evaluation_feedback is the agent's way to wait for and read the result.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from xml.etree import ElementTree

from PIL import Image, ImageChops, ImageStat

from ..rounds import judged
from ..rounds import records as rounds
from . import graph as sbs_graph
from .parameters import inspect_parameters
from ..sbs_build import DEFAULT_RECORD, SBS_VERSION
from ..evaluator import files as evaluation_files
from ..paths import ROOT
from ..processes import run_process


CONFIG_PATH = ROOT / 'config' / 'designer.yaml'
BUILD_SCRIPT = rounds.BUILD_SCRIPT
BUILDS = rounds.BUILDS
RENDER_SIZE = 512
OUTPUT_SIZE_VALUE = '$outputsize@9,9'  # log2(512) per axis
EVIDENCE = 'evidence/material'
# Mean absolute difference (0-255) tolerated between the delivered and certified renders.
CERTIFY_TOLERANCE = 1.0
FLAT_STDDEV = 1.0
# The evaluation-feedback command returns after this long (agent shell tools time out at about 120 s).
EVALUATION_WAIT_SECONDS = 90
EVALUATION_POLL_SECONDS = 2
# Isolated interpreter: put only this checkout's src on the path, then run the script.
BOOTSTRAP = ('import runpy, sys; sys.path.insert(0, sys.argv[1]); sys.argv = sys.argv[2:]; '
             'runpy.run_path(sys.argv[0], run_name="__main__")')


class BuildError(ValueError):
    def __init__(self, step, message):
        super().__init__(f'{step}: {message}')
        self.step = step


@dataclass(frozen=True)
class Toolchain:
    cooker: tuple
    render: tuple
    authoring_packages: Path
    timeout: int
    python: str = sys.executable


def load_toolchain(path=CONFIG_PATH):
    from ..settings import load_settings
    config = load_settings(path, 'designer')
    designer, sat = Path(config['designer_dir']), Path(config['sat_dir'])
    timeout = config.get('step_timeout_seconds', 300)
    if type(timeout) is not int or timeout <= 0:
        raise ValueError('step_timeout_seconds must be a positive integer')
    paths = {'sbscooker': designer / 'sbscooker.exe', 'sbsrender': designer / 'sbsrender.exe',
             'SAT packages': sat / 'resources' / 'packages'}
    for name, item in paths.items():
        if not item.exists():
            raise FileNotFoundError(f'{name} not found: {item}; check {path}')
    return Toolchain((str(paths['sbscooker']),), (str(paths['sbsrender']),), paths['SAT packages'], timeout)


def now():
    return datetime.now(timezone.utc).isoformat()


def _run(command, cwd, log, timeout, env=None):
    with log.open('w', encoding='utf-8', errors='replace') as stream:
        try:
            code = run_process([str(item) for item in command], cwd=cwd, env=env,
                               timeout=timeout, stdout=stream, stderr=subprocess.STDOUT)
        except subprocess.TimeoutExpired:
            code = None
    text = log.read_text(encoding='utf-8', errors='replace')
    return {'command': [str(item) for item in command], 'exit_code': code,
            'timed_out': code is None, 'log': log.name}, text


def _tail(text, lines=30):
    return '\n'.join(text.strip().splitlines()[-lines:])


def inspect_sbs(path):
    """Graphs, outputs with usages, and local file references in a saved SBS."""
    root = ElementTree.parse(path).getroot()
    graphs = [{'identifier': sbs_graph.attr(graph, 'identifier'),
               'outputs': [{'identifier': sbs_graph.attr(output, 'identifier'),
                            'usages': [usage.get('v') for usage in output.iterfind('usages/usage/name')]}
                           for output in graph.iterfind('graphOutputs/graphoutput')]}
              for graph in root.iter('graph')]
    local = sorted({element.get('v') for element in root.iter() if element.tag in ('filename', 'filepath')
                    and element.get('v') and not element.get('v').startswith('sbs://')})
    return {'format_version': sbs_graph.attr(root, 'formatVersion'), 'graphs': graphs, 'local_files': local}


def check_structure(report):
    """Return (graph, output) identifiers or raise: one graph, one baseColor output, no local files."""
    if report['local_files']:
        raise BuildError('structure', f'only sbs:// library dependencies are allowed; local file references: {report["local_files"]}')
    if len(report['graphs']) != 1:
        raise BuildError('structure', f'the SBS must contain exactly 1 graph, found {len(report["graphs"])}')
    graph = report['graphs'][0]
    outputs = graph['outputs']
    if len(outputs) != 1 or [usage.lower() for usage in outputs[0]['usages']] != ['basecolor']:
        raise BuildError('structure', f'the graph must have exactly 1 output, with usage baseColor; found {outputs}')
    return graph['identifier'], outputs[0]['identifier']


def _render_report(text):
    """sbsrender prints log lines before its JSON report; parse from the last top-level '['."""
    lines = text.splitlines()
    for index in range(len(lines) - 1, -1, -1):
        if lines[index].strip() == '[':
            try:
                return json.loads('\n'.join(lines[index:]))
            except ValueError:
                return None
    return None


def check_parameters(toolchain, package, steps, defaults=None):
    packages = Path(toolchain.cooker[0]).parent / 'resources/packages'
    if defaults is None:
        defaults = steps.get('script', {}).get('exposed_defaults', [])
    report = steps['parameters'] = inspect_parameters(package, packages, defaults)
    if report['errors']:
        raise BuildError('parameters', '\n'.join(report['errors']))


def cook(toolchain, sbs, directory):
    step, text = _run([*toolchain.cooker, '--inputs', sbs, '--output-path', directory],
                      directory, directory / 'cook.log', toolchain.timeout)
    sbsar = directory / f'{Path(sbs).stem}.sbsar'
    step['sbsar'] = sbsar.name if sbsar.is_file() else None
    if step['exit_code'] != 0 or step['sbsar'] is None:
        raise BuildError('compile', f'sbscooker failed (exit={step["exit_code"]})\n{_tail(text)}')
    return step, sbsar


def render(toolchain, sbsar, directory, graph, output):
    step, text = _run([*toolchain.render, 'render', '--inputs', sbsar, '--input-graph', graph,
                       '--input-graph-output', output, '--output-path', directory,
                       '--output-name', 'render', '--output-format', 'png',
                       '--output-bit-depth', '8', '--set-value', OUTPUT_SIZE_VALUE],
                      directory, directory / 'render.log', toolchain.timeout)
    step['report'] = _render_report(text)
    png = directory / 'render.png'
    if step['exit_code'] != 0 or not png.is_file():
        raise BuildError('render', f'sbsrender failed (exit={step["exit_code"]})\n{_tail(text)}')
    return step, png


def normalize_png(source, destination):
    """Losslessly convert an 8-bit L/RGBA render to RGB; reject other sizes, depths or alpha."""
    with Image.open(source) as image:
        facts = {'format': image.format, 'size': list(image.size), 'source_mode': image.mode}
        if image.format != 'PNG' or image.size != (RENDER_SIZE, RENDER_SIZE):
            raise BuildError('image', f'render must be a {RENDER_SIZE}x{RENDER_SIZE} PNG, got {facts}')
        if image.mode not in ('L', 'RGB', 'RGBA'):
            raise BuildError('image', f'render must be 8-bit L/RGB/RGBA, got mode {image.mode}')
        if image.mode == 'RGBA' and image.getchannel('A').getextrema() != (255, 255):
            raise BuildError('image', 'render has non-opaque alpha; cannot convert to RGB losslessly')
        rgb = image.convert('RGB')
    rgb.save(destination, format='PNG')
    stat = ImageStat.Stat(rgb)
    facts.update({'mode': 'RGB', 'bit_depth': 8, 'converted': facts['source_mode'] != 'RGB',
                  'mean': [round(value, 2) for value in stat.mean],
                  'stddev': [round(value, 2) for value in stat.stddev]})
    facts['flat'] = max(stat.stddev) < FLAT_STDDEV
    return facts


def task_clock(manifest_path, at=None, builds=None):
    """Elapsed and remaining task time from the staging manifest; None when the start is unknown.

    Agents have no clock, so every build report states how much time is left.
    run.started_at is written by the runner; run.timeout_seconds is pysbs-only.
    With `builds`, the judge's latency (wait_seconds of the finished evaluations there) is not
    counted: the runner extends the process timeout by the same amount.
    """
    try:
        run = json.loads(Path(manifest_path).read_text(encoding='utf-8-sig'))['run']
        started = datetime.fromisoformat(run['started_at'])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if started.tzinfo is None:
        return None
    at = at if at is not None else datetime.now(timezone.utc)
    waited = evaluation_files.waited_seconds(builds) if builds is not None else 0
    clock = {'elapsed_seconds': max(0, int((at - started).total_seconds() - waited))}
    timeout = run.get('timeout_seconds')
    if type(timeout) is int and timeout > 0:
        clock.update(timeout_seconds=timeout, remaining_seconds=max(0, timeout - clock['elapsed_seconds']))
    return clock


def _minutes(seconds):
    return f'{seconds // 60}m{seconds % 60:02d}s'


def _next_build(workspace):
    builds = workspace / BUILDS
    builds.mkdir(exist_ok=True)
    numbers = [int(item.name) for item in builds.iterdir() if item.is_dir() and item.name.isdigit()]
    directory = builds / f'{max(numbers, default=0) + 1:03d}'
    directory.mkdir()
    return directory


def _passed_before(workspace, current):
    count = 0
    for build in (workspace / BUILDS).iterdir():
        if build.is_dir() and build.name < current.name and (build / 'build.json').is_file():
            try:
                count += json.loads((build / 'build.json').read_text(encoding='utf-8')).get('status') == 'passed'
            except ValueError:
                pass
    return count


def run_script(toolchain, script, directory, sbs, *, environment=None):
    environment = {**(os.environ if environment is None else environment), 'PMG_SBS_OUTPUT': str(sbs),
                   'PMG_SBS_PACKAGES': str(toolchain.authoring_packages)}
    step, text = _run([toolchain.python, '-I', '-u', '-X', 'utf8', '-c', BOOTSTRAP, ROOT / 'src', script],
                      directory, directory / 'script.log', toolchain.timeout, env=environment)
    step['output'] = _tail(text, 60)
    if step['exit_code'] != 0:
        raise BuildError('script', f'build.py failed (exit={step["exit_code"]})\n{_tail(text)}')
    if not sbs.is_file():
        raise BuildError('script', f'build.py did not save an SBS to output_path()\n{_tail(text)}')
    # Scripts can construct the package directly instead of using new_document().
    tree = ElementTree.parse(sbs, parser=ElementTree.XMLParser(
        target=ElementTree.TreeBuilder(insert_comments=True, insert_pis=True)))
    root = tree.getroot()
    changed = False
    for tag in ('formatVersion', 'updaterVersion'):
        element = root.find(tag)
        if element is None:
            element = ElementTree.SubElement(root, tag)
        if element.get('v') != SBS_VERSION:
            element.set('v', SBS_VERSION)
            changed = True
    if changed:
        tree.write(sbs, encoding='utf-8', xml_declaration=True)
    try:
        step['exposed_defaults'] = [json.loads(line[len(DEFAULT_RECORD):]) for line in text.splitlines()
                                    if line.startswith(DEFAULT_RECORD)]
    except ValueError as error:
        raise BuildError('script', 'invalid exposed-default declaration') from error
    return step


def build_material(workspace, stem, toolchain):
    """Run workspace/build.py through render; deliver to staging only when every step passes.

    Raises ValueError, starting no build, while the latest round lacks a valid record.
    """
    workspace = Path(workspace)
    script = workspace / BUILD_SCRIPT
    if not script.is_file():
        raise BuildError('script', f'{BUILD_SCRIPT} not found in the task workspace')
    rules = rounds.RoundRules.from_manifest(workspace / 'delivery' / 'manifest.json')
    rounds.gate(workspace, rules)
    directory = _next_build(workspace)
    shutil.copyfile(script, directory / BUILD_SCRIPT)
    sbs = directory / f'{stem}.sbs'
    record = {'build': directory.name, 'started_at': now(), 'status': 'failed', 'steps': {}}
    steps = record['steps']
    try:
        steps['script'] = run_script(toolchain, directory / BUILD_SCRIPT, directory, sbs)
        steps['structure'] = inspect_sbs(sbs)
        graph, output = check_structure(steps['structure'])
        check_parameters(toolchain, sbs, steps)
        record.update(graph=graph, output=output)
        steps['compile'], sbsar = cook(toolchain, sbs, directory)
        steps['render'], png = render(toolchain, sbsar, directory, graph, output)
        steps['image'] = normalize_png(png, directory / 'render-rgb.png')
        record['status'] = 'passed'
    except BuildError as error:
        record.update(failed_step=error.step, error=str(error))
    except ElementTree.ParseError as error:
        record.update(failed_step='structure', error=f'structure: SBS is not valid XML: {error}')
    record['ended_at'] = now()
    record['clock'] = task_clock(workspace / 'delivery' / 'manifest.json', builds=workspace / BUILDS)
    record['passed_builds'] = (record['status'] == 'passed') + _passed_before(workspace, directory)
    if record['status'] == 'passed':
        table = rounds.number_rounds([*rounds.passed_builds(workspace / BUILDS),
                                      (directory.name, (directory / BUILD_SCRIPT).read_bytes())])
        record['round'], record['repeat_of'] = table[directory.name]
        record['max_rounds'] = rules.max_rounds
        if rules.evaluator:
            # An unchanged rebuild repeats a round that already has (or had) its evaluation.
            record['evaluation'] = {'triggered': record['repeat_of'] is None}
            if rules.replaced:
                record['review'] = 'replaced'
    (directory / 'build.json').write_text(json.dumps(record, ensure_ascii=False, indent=2) + '\n',
                                          encoding='utf-8')
    if record['status'] == 'passed':
        deliver_build(workspace, stem, directory, record)
        if record.get('evaluation', {}).get('triggered'):
            # Last, after build.json and the delivery: the worker evaluates what is already in place.
            _write_json(directory / evaluation_files.TRIGGER, {'build': directory.name, 'round': record['round'],
                                                     'written_at': now()})
    return record


def _write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def deliver_build(workspace, stem, directory, record):
    """Copy a passed build to staging and record compile/render evidence in its manifest."""
    staging = workspace / 'delivery'
    manifest_path = staging / 'manifest.json'
    manifest = json.loads(manifest_path.read_text(encoding='utf-8-sig'))
    shutil.copyfile(directory / f'{stem}.sbs', staging / f'{stem}.sbs')
    shutil.copyfile(directory / 'render-rgb.png', staging / 'render.png')
    evidence = staging / EVIDENCE
    evidence.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(directory / BUILD_SCRIPT, evidence / BUILD_SCRIPT)
    steps = record['steps']
    common = {'build': record['build'], 'graph': record['graph'], 'output': record['output'],
              'source': 'pmg_agent.sbs.tools build-material (runner-executed)'}
    _write_json(evidence / 'compile.json', {**common, 'script': steps['script'],
                                            'structure': steps['structure'], 'compile': steps['compile']})
    _write_json(evidence / 'render.json', {**common, 'render': steps['render'], 'image': steps['image']})
    manifest['pmg'].update(path=f'{stem}.sbs', graph_id=record['graph'], dependencies=[])
    manifest['images']['render'] = 'render.png'
    manifest['validation']['compile'] = {'status': 'passed',
                                         'evidence': [f'{EVIDENCE}/compile.json', f'{EVIDENCE}/{BUILD_SCRIPT}']}
    manifest['validation']['render'] = {'status': 'passed', 'evidence': [f'{EVIDENCE}/render.json']}
    _write_json(manifest_path, manifest)


def certify_delivery(case, stem, toolchain, directory, defaults=None):
    """Re-cook and re-render the collected SBS and compare it with the delivered render.png."""
    directory.mkdir(parents=True, exist_ok=True)
    record = {'started_at': now(), 'status': 'failed'}
    try:
        record['structure'] = inspect_sbs(case / f'{stem}.sbs')
        graph, output = check_structure(record['structure'])
        check_parameters(toolchain, case / f'{stem}.sbs', record, defaults)
        record['compile'], sbsar = cook(toolchain, case / f'{stem}.sbs', directory)
        record['render'], png = render(toolchain, sbsar, directory, graph, output)
        record['image'] = normalize_png(png, directory / 'render-rgb.png')
        with Image.open(directory / 'render-rgb.png') as fresh, Image.open(case / 'render.png') as delivered:
            if delivered.size != fresh.size or delivered.mode != 'RGB':
                raise BuildError('certify', 'delivered render.png differs in size or mode from the certified render')
            difference = ImageStat.Stat(ImageChops.difference(fresh, delivered)).mean
        record['mean_abs_difference'] = round(max(difference), 3)
        if record['mean_abs_difference'] > CERTIFY_TOLERANCE:
            raise BuildError('certify', f'delivered render.png differs from the certified render (mean difference {record["mean_abs_difference"]})')
        record['status'] = 'passed'
    except BuildError as error:
        record['error'] = str(error)
    except ElementTree.ParseError as error:
        record['error'] = f'structure: SBS is not valid XML: {error}'
    record['ended_at'] = now()
    _write_json(directory / 'certify.json', record)
    return record


def format_build_report(record):
    """Short ASCII report for the agent's shell; relative paths only."""
    directory = f'{BUILDS}/{record["build"]}'
    lines = [f'build {record["build"]} {record["status"]}']
    output = record['steps'].get('script', {}).get('output')
    if record['status'] == 'passed':
        image = record['steps']['image']
        lines += [f'graph={record["graph"]} output={record["output"]}',
                  f'render: {directory}/render-rgb.png 512x512 RGB (source mode {image["source_mode"]}), '
                  f'mean={image["mean"]} stddev={image["stddev"]}',
                  'delivered: delivery/render.png, SBS, compile/render evidence; manifest updated']
        if image['flat']:
            lines.append('WARNING: render is a flat colour')
    else:
        lines.append(record['error'])
    if output:
        lines += ['build.py output:', output]
    if record['status'] != 'passed':
        lines.append(f'successful builds so far: {record["passed_builds"]} (failed builds are not rounds)')
    elif record.get('repeat_of'):
        lines.append(f'unchanged rebuild of round {record["round"]} (same build.py as build {record["repeat_of"]}); '
                     'no new round record is needed')
    elif record.get('review') == 'replaced':
        lines.append(f'round {record["round"]} (build {record["build"]}): the judge reviews this render, not you. Write the '
                     f'work record {rounds.ROUNDS}/round-{record["round"]}.json (what you changed and what became of the '
                     "judge's improvements) now, then run the evaluation command from the task prompt (evaluation-feedback) "
                     'and follow the last line of its output')
        if record['round'] >= record['max_rounds']:
            lines.append(f'this is the last allowed round (limit {record["max_rounds"]})')
    elif 'round' in record:
        lines.append(f'round {record["round"]} (build {record["build"]}): view {directory}/render-rgb.png, compare it '
                     f'with the reference, then write {rounds.ROUNDS}/round-{record["round"]}.json before changing '
                     'build.py again')
        if record['round'] >= record['max_rounds']:
            lines.append(f'this is the last allowed round (limit {record["max_rounds"]}): its record must decide stop')
        if record.get('evaluation', {}).get('triggered'):
            lines.append(f'evaluation of round {record["round"]} started; run the evaluation command from the task '
                         f'prompt (evaluation-feedback) to wait for it, then read {directory}/evaluation/feedback.md '
                         f'before writing {rounds.ROUNDS}/round-{record["round"]}.json')
    lines.append(f'details: {directory}/build.json')
    clock = record.get('clock')
    if clock:
        line = f'time: {_minutes(clock["elapsed_seconds"])} elapsed since the task started'
        if 'timeout_seconds' in clock:
            line += (f'; {_minutes(clock["remaining_seconds"])} left of the '
                     f'{_minutes(clock["timeout_seconds"])} timeout')
        lines.append(line)
    else:
        lines.append('time: unknown (delivery/manifest.json run.started_at missing or invalid)')
    return '\n'.join(lines).encode('ascii', 'backslashreplace').decode('ascii')


def _status_line(feedback):
    """'counts: match=3 difference=1 uncertain=0' for open-rubric feedback, else 'scores: C1=3 ...'."""
    if isinstance(feedback, dict) and isinstance(feedback.get('counts'), dict):
        return 'counts: ' + ' '.join(f'{name}={value}' for name, value in feedback['counts'].items())
    scores = []
    for item in feedback.get('criteria', []) if isinstance(feedback, dict) else []:
        if isinstance(item, dict):
            score = item.get('score')
            scores.append(f'{item.get("id")}={score if type(score) is int else "n/a"}')
    return 'scores: ' + ' '.join(scores)


def _best_so_far(feedback):
    """['judge best so far: round <k> (<decision>)'] when the feedback carries the judge's best round, else []."""
    best = feedback.get('best_round') if isinstance(feedback, dict) else None
    if isinstance(best, dict) and type(best.get('round')) is int:
        return [f'judge best so far: round {best["round"]} ({best.get("decision")})']
    return []


def _judge_instruction(workspace, rules):
    """(extra lines, final instruction line) for the latest round of a task whose judge replaces the review."""
    entries, _ = judged.load_records(workspace, rules)
    latest, earlier = entries[-1], entries[:-1]
    number, review = latest['round'], latest['review']
    if latest['review_state'] == 'ok':
        if review['decision'] == 'stop':
            return [], ('stop: round cap reached' if review['stop_reason'] == 'round_limit'
                        else f'stop: judge accepted round {number}')
        ids = [item['id'] for item in review['next']]
        if not ids:
            return [], f'next: no improvements listed for round {number}; make your own changes in round {number + 1}'
        return [], f'next: address {ids[0]}' + (f'..e{len(ids)}' if len(ids) > 1 else '') + f' in round {number + 1}'
    if number >= rules.max_rounds:
        return [], 'stop: round cap reached'
    last = next((entry for entry in reversed(earlier) if entry['review_state'] == 'ok'), None)
    if last is None:
        return [], f'next: no review for round {number}; make your own changes in round {number + 1}'
    open_ids = ' '.join(item['id'] for item in judged.carried(entries)) or 'none'
    return ([f'open improvements to address in round {number + 1}: {open_ids}'],
            f"next: no review for round {number}; continue from round {last['round']}'s improvements")


def evaluation_feedback(workspace, wait_seconds=EVALUATION_WAIT_SECONDS, sleep=time.sleep, clock=time.monotonic):
    """Wait up to `wait_seconds` for the latest round's evaluation; return a short ASCII summary.

    Always a report, never an error: no evaluation, still running (run it again), unavailable
    (timed out or failed) or the result with a pointer to feedback.md.
    """
    workspace = Path(workspace)
    rules = rounds.RoundRules.from_manifest(workspace / 'delivery' / 'manifest.json')
    evaluator = rules.evaluator
    if not evaluator:
        return 'evaluation: not enabled for this task'
    table = rounds.number_rounds(rounds.passed_builds(workspace / BUILDS))
    if not table:
        return 'evaluation: no successful build yet, so no round to evaluate'
    number = max(round_number for round_number, _ in table.values())
    name = rounds.round_builds(table)[number][0]
    build = workspace / BUILDS / name
    timeout = evaluation_files.wait_timeout(evaluator, number)
    tail = '' if rules.replaced else '; continue with your own judgement'
    started = clock()
    while True:
        state, done = evaluation_files.evaluation_state(build, timeout)
        if state == 'none' and not rules.replaced:
            return f'evaluation: no evaluation for round {number} (build {name}); continue with your own judgement'
        if state in ('done', 'timeout', 'none') or clock() - started >= wait_seconds:
            break
        sleep(EVALUATION_POLL_SECONDS)
    head = f'evaluation of round {number} (build {name}):'
    if state == 'pending':
        lines = [f'{head} still running, run this command again']
    elif state in ('timeout', 'none'):
        lines = [f'{head} unavailable ({"timed out" if state == "timeout" else "no evaluation"}){tail}']
    elif done['status'] != 'ok':
        lines = [f'{head} unavailable ({str(done.get("reason") or "no reason given")[:160]}){tail}']
    else:
        feedback, _ = evaluation_files.load_json(build / evaluation_files.EVALUATION / evaluation_files.FEEDBACK)
        improvements = evaluation_files.feedback_improvements(build)
        lines = [f'{head} ok', f'decision: {feedback.get("decision") if isinstance(feedback, dict) else None}',
                 _status_line(feedback),
                 *_best_so_far(feedback),
                 'improvements: ' + (', '.join(f'{item["id"]} ({",".join(map(str, item.get("criterion_ids", [])))})'
                                               for item in improvements) or 'none'),
                 f'read {BUILDS}/{name}/evaluation/feedback.md' if rules.replaced else
                 f'read {BUILDS}/{name}/evaluation/feedback.md before writing {rounds.ROUNDS}/round-{number}.json']
    if rules.replaced and state != 'pending':
        extra, instruction = _judge_instruction(workspace, rules)
        lines += [*extra, instruction]
    return '\n'.join(lines).encode('ascii', 'backslashreplace').decode('ascii')
