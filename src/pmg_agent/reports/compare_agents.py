"""Side-by-side comparison page for two or more agent/model folders of one output version.

One row per reference stem: the reference, then each agent's final render, validation verdicts,
attempts and rounds, cost/tokens/time and a strip of every round's render. A summary band at the
top compares the shown agents over the stems all of them have; a checkbox per agent picks which are shown. Thumbnails are embedded in the page; the
full-size images are linked from the case folders in place.

`--model` may carry a version, `VERSION:AGENT/MODEL`, to put the same model from two output versions side by side
(e.g. a run without and one with the evaluator). When a model appears in two versions the page adds an
"Evaluator effect" band: the later column minus the earlier one over the stems both finished, including the judge's
tokens and estimated cost (the judge is billed apart from the creator), the judge's final decisions and scores or status counts, and
the delivered round in every round strip.
"""
import argparse
import base64
import html
import io
import json
import statistics
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from ..paths import ROOT, is_identifier, is_model_slug, output_version, versions_root
from ..usage.pricing import DEFAULT_PRICING, estimate_money, load_pricing


DEFAULT_MODELS = ('claude/claude-sonnet-5.5', 'codex/gpt-6.1-sol')
# The page sits in output/visualization/<version>/, two levels below output/.
CASES = '../../versions/{version}/{folder}/{stem}'


def seconds(run):
    try:
        return (datetime.fromisoformat(run['ended_at']) - datetime.fromisoformat(run['started_at'])).total_seconds()
    except (KeyError, TypeError, ValueError):
        return None


def thumbnail(source, size, quality=80):
    """A JPEG data URI no larger than size x size, so the page shows thumbnails on its own."""
    from PIL import Image
    buffer = io.BytesIO()
    with Image.open(source) as image:
        image = image.convert('RGB')
        image.thumbnail((size, size))
        image.save(buffer, 'JPEG', quality=quality)
    return 'data:image/jpeg;base64,' + base64.b64encode(buffer.getvalue()).decode('ascii')


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def evaluator_text(evaluation):
    """'decision: C1=3 C2=2 ...' (scores) or 'decision: match=3 difference=1 uncertain=0' (open-rubric status counts)
    for a rounds.json row's successful evaluation, else ''."""
    if isinstance(evaluation, dict) and evaluation.get('status') == 'ok' and isinstance(evaluation.get('counts'), dict):
        return f'{evaluation.get("decision")}: ' + ' '.join(f'{key}={value}' for key, value in evaluation['counts'].items())
    if not isinstance(evaluation, dict) or evaluation.get('status') != 'ok' or not isinstance(evaluation.get('scores'), dict):
        return ''
    scores = ' '.join(f'{key}={"n/a" if value is None else value}' for key, value in evaluation['scores'].items())
    return f'{evaluation.get("decision")}: {scores}'


def evaluator_overview(table):
    """The evaluator's final decision and whether it agrees with the agent's verdict; None without evaluator data."""
    overview = table.get('evaluator') if isinstance(table, dict) else None
    if not isinstance(overview, dict):
        return None
    return {'decision': overview.get('final_decision'), 'agreement': overview.get('verdict_agreement'),
            # Only when the judge replaced the agent's review, so other cases keep exactly these two keys.
            **({'delivered_by': overview['delivered_by']} if overview.get('delivered_by') else {}),
            # Final criterion scores (0-4) or, for open-rubric runs, the final status counts, and the per-round
            # trajectory (round -> scores or counts), when recorded.
            **({'scores': overview['final_scores']} if isinstance(overview.get('final_scores'), dict) else {}),
            **({'counts': overview['final_counts']} if isinstance(overview.get('final_counts'), dict) else {}),
            **({'trajectory': overview['trajectory']} if isinstance(overview.get('trajectory'), dict) else {})}


_PRICING = []


def pricing_table():
    """The configured rate table, loaded once; None when it cannot be read."""
    if not _PRICING:
        try:
            _PRICING.append(load_pricing(DEFAULT_PRICING))
        except (OSError, ValueError):
            _PRICING.append(None)
    return _PRICING[0]


def judge_cost(judge, run):
    """(usd, estimated) for one attempt's judge usage: a USD the usage record carries, else an estimate at the
    creator's model rates (what `pmg_agent usage` uses), priced per judge session since context tiers are per request."""
    for source in (judge.get('money'), judge):
        value = source.get('usd') if isinstance(source, dict) else None
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return value, False
    pricing, tokens, sessions = pricing_table(), judge.get('tokens') or {}, judge.get('sessions')
    model = run.get('runtime_model') or run.get('configured_model')
    if pricing is None or not model or not isinstance(sessions, int) or sessions < 1:
        return None, True
    average = {key: (tokens[key] / sessions if isinstance(tokens.get(key), (int, float)) else None)
               for key in ('input', 'output', 'cache_read', 'cache_write')}
    try:
        usd = estimate_money(average, model, pricing, granular=True)['usd']
    except (KeyError, TypeError, ValueError):
        usd = None
    return (usd * sessions if usd is not None else None), True


def judge_summary(usage):
    """The judge's tokens and cost over all attempts, or None for a case without judge sessions. Card-creation sessions
    of a task that created its reference card count as judge sessions.
    The creator's totals exclude it, so the page shows creator, judge and total apart."""
    found = []
    for attempt in usage.get('attempts') or []:
        if not isinstance(attempt, dict):
            continue
        run = attempt.get('run') if isinstance(attempt.get('run'), dict) else {}
        evaluator = run.get('evaluator') if isinstance(run.get('evaluator'), dict) else {}
        for judge in (attempt.get('judge') or evaluator.get('judge_usage'), attempt.get('card') or evaluator.get('card_usage')):
            if isinstance(judge, dict) and isinstance(judge.get('tokens'), dict):
                found.append((judge, run))
    if not found:
        return None
    costs = [judge_cost(judge, run) for judge, run in found]
    totals = [judge['tokens'].get('total') for judge, _ in found]
    return {'sessions': sum(judge.get('sessions') or 0 for judge, _ in found),
            'tokens': sum(totals) if all(isinstance(t, (int, float)) for t in totals) else None,
            'usd': sum(usd for usd, _ in costs) if all(usd is not None for usd, _ in costs) else None,
            'estimated': any(estimated for _, estimated in costs)}


def split_column(column, default):
    """('version', 'agent/model') for a column given as 'agent/model' (the default version) or 'version:agent/model'."""
    version, separator, folder = column.rpartition(':')
    return (version, folder) if separator else (default, folder)


def case_entry(case, version, folder):
    manifest = read_json(case / 'manifest.json')
    stem, run = case.name, manifest.get('run') or {}
    attempt = run.get('attempts') or 1
    url = lambda relative: quote(f'{CASES.format(version=version, folder=folder, stem=stem)}/{relative}', safe='/')
    thumb = lambda source, size: thumbnail(source, size) if source.is_file() else None

    # Follow the manifest: a null image means the current attempt has none, even if an older file remains.
    images = manifest.get('images') or {}
    render, comparison, reference = (images.get(key) for key in ('render', 'comparison', 'reference'))
    evidence = case / 'evidence' / f'attempt-{attempt}'
    rounds_path = evidence / 'rounds.json'
    table = read_json(rounds_path) if rounds_path.is_file() else {}
    rounds = table.get('rounds') or []
    rounds = [item for item in rounds if isinstance(item, dict)]
    strip = [{'round': item.get('round'),
              'thumb': thumb(evidence / item['render'], 96),
              'full': url(f'evidence/attempt-{attempt}/{item["render"]}'),
              # Only for evaluated rounds, so other cases keep exactly these three keys.
              **({'evaluator': evaluator_text(item['evaluator'])} if evaluator_text(item.get('evaluator')) else {})}
             for item in rounds if isinstance(item.get('render'), str)]

    usage = read_json(case / 'usage.json') if (case / 'usage.json').is_file() else {}
    # The round whose render was delivered (the table's own, else the last round) against the last round.
    numbers = [item['round'] for item in rounds if isinstance(item.get('round'), int)]
    delivered = table.get('delivered_round') if isinstance(table.get('delivered_round'), int) else (max(numbers) if numbers else None)
    judge = judge_summary(usage)
    tokens, money = usage.get('tokens') or {}, usage.get('money') or {}
    validation = manifest.get('validation') or {}
    return {
        'status': manifest.get('status'),
        # A manifest status of 'running' also covers a finished case whose visual check is not_checked.
        'finished': bool(run.get('ended_at')),
        'checks': {key: (validation.get(key) or {}).get('status') for key in ('compile', 'render', 'visual')},
        'attempt': attempt,
        'rounds': max(len(rounds) - 1, 0),
        'max_rounds': run.get('max_rounds'),
        'seconds': seconds(run),
        # usd is null when any attempt is unpriced; known_usd still sums the priced ones.
        'usd': money.get('usd') if money.get('usd') is not None else money.get('known_usd'),
        'usd_complete': money.get('complete'),
        'tokens': tokens.get('total'),
        'cached': tokens.get('cache_read'),
        'usage_complete': usage.get('completeness') == 'native_records' and tokens.get('total') is not None,
        'render_thumb': thumb(case / render, 256) if render else None,
        'render': url(render) if render else None,
        'comparison': url(comparison) if comparison and (case / comparison).is_file() else None,
        'strip': strip,
        **({'evaluator': overview} if (overview := evaluator_overview(table)) else {}),
        **({'delivered_round': delivered, 'last_round': max(numbers)} if delivered is not None and numbers else {}),
        **({'judge': judge} if judge else {}),
    }, thumb(case / reference, 256) if reference else None, url(reference) if reference else None


def collect(root, version, folders):
    """Rows by stem; each column is 'agent/model' of `version` or 'version:agent/model', and keys the cases."""
    rows = {}
    for column in folders:
        column_version, folder = split_column(column, version)
        base = versions_root(root) / column_version / folder
        if not base.is_dir():
            continue
        for case in sorted(path for path in base.iterdir() if (path / 'manifest.json').is_file()):
            entry, ref_thumb, ref_url = case_entry(case, column_version, folder)
            row = rows.setdefault(case.name, {'stem': case.name, 'cases': {}})
            row['cases'][column] = entry
            row.setdefault('reference_thumb', ref_thumb)
            row.setdefault('reference', ref_url)
    return [rows[stem] for stem in sorted(rows)]


def summary(rows, folders):
    shared = [row for row in rows if all(folder in row['cases'] for folder in folders)]
    result = {}
    for folder in folders:
        cases = [row['cases'][folder] for row in shared]
        known = lambda key: [case[key] for case in cases if case[key] is not None]
        result[folder] = {
            'cases': len(cases),
            'accepted': sum(case['checks']['visual'] == 'passed' for case in cases),
            'compiled': sum(case['checks']['compile'] == 'passed' and case['checks']['render'] == 'passed' for case in cases),
            'usd': sum(known('usd')),
            'usd_complete': all(case['usd_complete'] for case in cases),
            'usd_median': statistics.median(known('usd')) if known('usd') else None,
            # None, not 0, when no case has the count; tokens_complete flags partial sums.
            'tokens': sum(known('tokens')) if known('tokens') else None,
            'cached': sum(known('cached')) if known('cached') else None,
            'tokens_complete': all(case['usage_complete'] and case['cached'] is not None for case in cases),
            'seconds_median': statistics.median(known('seconds')) if known('seconds') else None,
            'rounds_median': statistics.median(known('rounds')) if known('rounds') else None,
            'retried': sum(case['attempt'] > 1 for case in cases),
        }
    return {'shared': len(shared), 'agents': result}


def column_meta(version, folders):
    """version, agent and model of every column."""
    meta = {}
    for column in folders:
        column_version, folder = split_column(column, version)
        agent, _, model = folder.partition('/')
        meta[column] = {'version': column_version, 'agent': agent, 'model': model, 'folder': folder}
    return meta


def effect_pairs(version, folders):
    """(baseline, treated) column pairs: a model in several versions, the earlier-listed column against each later one."""
    meta, pairs = column_meta(version, folders), []
    for column in folders:
        for later in folders[folders.index(column) + 1:]:
            if meta[later]['folder'] == meta[column]['folder'] and meta[later]['version'] != meta[column]['version']:
                pairs.append((column, later))
    return pairs


def labels(folders, version=None):
    """The agent name, plus the model where several folders share an agent (as the page does); with columns from
    several versions, also the version (model only when all columns share the agent)."""
    meta = column_meta(version, folders)
    agents = [meta[column]['agent'] for column in folders]
    result = [agent.capitalize() if agents.count(agent) == 1 else f'{agent.capitalize()} · {meta[column]["model"]}'
              for agent, column in zip(agents, folders)]
    if len({item['version'] for item in meta.values()}) > 1:
        shared = len(set(agents)) == 1
        result = [f'{meta[column]["model"] if shared else label} · {meta[column]["version"]}'
                  for label, column in zip(result, folders)]
    return result


def paired(rows, base, treated):
    """The cases of the rows both columns finished (the run has ended), as (baseline, treated) pairs."""
    done = lambda case: case is not None and case['finished']
    return [(row['cases'][base], row['cases'][treated]) for row in rows
            if done(row['cases'].get(base)) and done(row['cases'].get(treated))]


def case_totals(case):
    """(creator, judge, total) USD of a case; judge is None without judge sessions, total None when any part is unpriced."""
    judge = (case.get('judge') or {}).get('usd')
    creator = case['usd']
    complete = creator is not None and (judge is not None or not case.get('judge'))
    return creator, judge, (creator + (judge or 0) if complete else None)


def effect(rows, base, treated):
    """Reference for the page's Evaluator effect band (the script recomputes it for the shown columns)."""
    pairs = paired(rows, base, treated)

    def side(cases):
        known = lambda values: [v for v in values if v is not None]
        median = lambda values: statistics.median(values) if values else None
        totals = [case_totals(case) for case in cases]
        return {
            'success': sum(case['status'] == 'completed' for case in cases),
            'accepted': sum(case['checks']['visual'] == 'passed' for case in cases),
            # Finished without a visual verdict (e.g. an unreadable round record): neither accepted nor failed.
            'no_verdict': sum(case['checks']['visual'] not in ('passed', 'failed') for case in cases),
            # Who accepts: the judge when it delivered the round, else the agent's own review.
            'accepted_by': 'judge' if any((case.get('evaluator') or {}).get('delivered_by') == 'judge' for case in cases) else 'self-review',
            'rounds_median': median(known(case['rounds'] for case in cases)),
            'early_stop': sum(case['max_rounds'] is not None and case['rounds'] < case['max_rounds'] for case in cases),
            'seconds_median': median(known(case['seconds'] for case in cases)),
            'creator_usd_median': median(known(t[0] for t in totals)),
            'judge_usd_median': median(known(t[1] for t in totals)),
            'total_usd_median': median(known(t[2] for t in totals)),
            'total_usd': sum(known(t[2] for t in totals)),
            'retried': sum(case['attempt'] > 1 for case in cases),
            'delivered_not_last': sum(case.get('delivered_round') is not None and case['delivered_round'] != case.get('last_round')
                                      for case in cases),
        }

    decisions, scores, counts = {}, {}, {}
    for row in rows:
        case = row['cases'].get(treated)
        evaluator = case.get('evaluator') if case else None
        if evaluator and case['finished']:
            decisions[evaluator['decision']] = decisions.get(evaluator['decision'], 0) + 1
            for key, value in (evaluator.get('scores') or {}).items():
                if isinstance(value, (int, float)):
                    scores.setdefault(key, []).append(value)
            for key, value in (evaluator.get('counts') or {}).items():
                if isinstance(value, (int, float)):
                    counts.setdefault(key, []).append(value)
    return {'stems': len(pairs), 'base': side([a for a, _ in pairs]), 'treated': side([b for _, b in pairs]),
            'decisions': decisions, 'mean_scores': {key: sum(v) / len(v) for key, v in sorted(scores.items())},
            'mean_counts': {key: sum(v) / len(v) for key, v in sorted(counts.items())}}


def render_page(version, folders, rows):
    # The page computes the summary itself (summarize() in the script) so it follows the checkboxes;
    # summary() above is the reference for the full set.
    data = json.dumps({'version': version, 'folders': list(folders), 'meta': column_meta(version, folders), 'rows': rows},
                      ensure_ascii=False).replace('</', '<\\/')
    title = 'Agent comparison · ' + ' vs '.join(labels(folders, version))
    return PAGE.replace('__TITLE__', html.escape(title)).replace('__DATA__', data)


def main():
    parser = argparse.ArgumentParser(description='Build a side-by-side comparison page for two or more agent/model folders')
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--version', help='output version to compare (default: config/output.yaml)')
    parser.add_argument('--model', action='append', metavar='[VERSION:]AGENT/MODEL',
                        help=f'model folder to compare, optionally of another output version (give at least twice; '
                             f'default: {" and ".join(DEFAULT_MODELS)})')
    parser.add_argument('--name', default='compare-claude-codex', help='page name under output/visualization/<version>/')
    args = parser.parse_args()
    version = args.version or output_version()
    folders = tuple(args.model or DEFAULT_MODELS)
    if len(folders) < 2:
        parser.error('--model must be given at least twice')
    if len(set(folders)) != len(folders):
        parser.error('--model must not repeat a folder')
    if not is_identifier(args.name):
        parser.error('--name must be letters, digits, "_" or "-"')
    if len({split_column(column, version) for column in folders}) != len(folders):
        parser.error('--model must not repeat a folder')
    for column in folders:
        column_version, folder = split_column(column, version)
        agent, _, model = folder.partition('/')
        if not (is_identifier(agent) and is_model_slug(model)):
            parser.error(f'--model must be [VERSION:]AGENT/MODEL folder names: {column!r}')
        if not is_identifier(column_version):
            parser.error(f'--model version must be letters, digits, "_" or "-": {column!r}')
        if not (versions_root(args.root) / column_version / folder).is_dir():
            parser.error(f'no such model folder: output/versions/{column_version}/{folder}')
    rows = collect(args.root, version, folders)
    page = args.root / 'output' / 'visualization' / version / f'{args.name}.html'
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(render_page(version, folders, rows), encoding='utf-8', newline='\n')
    print(f'{len(rows)} stems -> {page}')


PAGE = r'''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
:root {
  color-scheme: light;
  --surface-0: #f4f3f0; --surface-1: #fcfcfb; --border: #e2e1dc; --grid: #ebeae6;
  --text-primary: #0b0b0b; --text-secondary: #52514e; --text-muted: #77766f;
  --series-1: #2a78d6; --series-2: #eb6834; --series-3: #7b4bc4; --series-4: #14907f; --series-5: #c4457f; --series-6: #a68100;
  --good: #0ca30c; --critical: #d03b3b; --neutral: #9a9992;
}
@media (prefers-color-scheme: dark) {
  :root:where(:not([data-theme="light"])) {
    color-scheme: dark;
    --surface-0: #121211; --surface-1: #1a1a19; --border: #33332f; --grid: #2a2a27;
    --text-primary: #f0efec; --text-secondary: #c3c2b7; --text-muted: #96958c;
    --series-1: #3987e5; --series-2: #d95926; --series-3: #a07be0; --series-4: #2fb5a2; --series-5: #e0689d; --series-6: #cfa52a;
  }
}
:root[data-theme="dark"] {
  color-scheme: dark;
  --surface-0: #121211; --surface-1: #1a1a19; --border: #33332f; --grid: #2a2a27;
  --text-primary: #f0efec; --text-secondary: #c3c2b7; --text-muted: #96958c;
  --series-1: #3987e5; --series-2: #d95926; --series-3: #a07be0; --series-4: #2fb5a2; --series-5: #e0689d; --series-6: #cfa52a;
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--surface-0); color: var(--text-primary);
  font: 14px/1.45 system-ui, -apple-system, "Segoe UI", sans-serif; }
main { max-width: 1280px; margin: 0 auto; padding: 24px 16px 64px; }
h1 { font-size: 22px; margin: 0 0 4px; }
.sub { color: var(--text-secondary); margin: 0 0 20px; }
a { color: inherit; }
.band { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 12px; margin-bottom: 12px; }
.panel { background: var(--surface-1); border: 1px solid var(--border); border-radius: 10px; padding: 14px 16px; }
.agent-name { display: flex; align-items: center; gap: 8px; font-weight: 600; margin-bottom: 10px; }
.swatch { width: 10px; height: 10px; border-radius: 3px; flex: none; }
.stats { display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px 12px; }
.stat .v { font-size: 20px; font-weight: 600; font-variant-numeric: tabular-nums; }
.stat .k { color: var(--text-muted); font-size: 12px; }
.charts { display: grid; grid-template-columns: repeat(auto-fit, minmax(380px, 1fr)); gap: 12px; margin-bottom: 20px; }
.chart h2 { font-size: 14px; margin: 0 0 2px; }
.chart p { margin: 0 0 8px; color: var(--text-muted); font-size: 12px; }
.chart svg { width: 100%; height: auto; display: block; overflow: visible; }
.chart .axis text { fill: var(--text-muted); font-size: 11px; }
.chart .axis line { stroke: var(--grid); }
.chart .lane { fill: var(--text-secondary); font-size: 12px; }
.chart circle { stroke: var(--surface-1); stroke-width: 2; }
.chart circle:hover, .chart circle.hot { stroke: var(--text-primary); }
.legend { display: flex; flex-wrap: wrap; gap: 4px 16px; color: var(--text-secondary); font-size: 12px; margin-top: 6px; }
.legend span { display: inline-flex; align-items: center; gap: 6px; }
.controls { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin: 0 0 12px; }
.controls .label { color: var(--text-muted); font-size: 12px; margin-right: 2px; }
.seg { display: inline-flex; border: 1px solid var(--border); border-radius: 8px; overflow: hidden; background: var(--surface-1); }
.seg button { border: 0; background: none; color: var(--text-secondary); padding: 6px 10px; font: inherit; font-size: 13px; cursor: pointer; }
.seg button + button { border-left: 1px solid var(--border); }
.seg button[aria-pressed="true"] { background: var(--grid); color: var(--text-primary); font-weight: 600; }
.seg label { display: inline-flex; align-items: center; gap: 6px; padding: 6px 10px; font-size: 13px; color: var(--text-secondary); cursor: pointer; }
.seg label + label { border-left: 1px solid var(--border); }
.seg label:has(input:checked) { background: var(--grid); color: var(--text-primary); font-weight: 600; }
.seg label:has(input:disabled) { cursor: default; }
.seg input { margin: 0; accent-color: var(--text-secondary); }
.count { color: var(--text-muted); font-size: 12px; margin-left: auto; }
.rows { display: flex; flex-direction: column; gap: 10px; }
.row { display: grid; grid-template-columns: 150px repeat(var(--n, 2), minmax(0, 1fr)); gap: 12px; background: var(--surface-1);
  border: 1px solid var(--border); border-radius: 10px; padding: 12px; }
.ref a { display: block; }
.ref .stem { font-weight: 600; font-size: 15px; margin-top: 6px; font-variant-numeric: tabular-nums; }
.ref img, .cell .render img { width: 100%; aspect-ratio: 1; object-fit: cover; border-radius: 6px; display: block; background: var(--grid); }
.cell { display: grid; grid-template-columns: 150px 1fr; gap: 10px; min-width: 0; border-left: 3px solid var(--c); padding-left: 10px; }
.rows.many .cell { grid-template-columns: 1fr; }
.rows.many .cell .render { max-width: 150px; }
.cell .head { display: flex; align-items: center; gap: 6px; font-weight: 600; font-size: 13px; margin-bottom: 4px; }
.cell .missing { color: var(--text-muted); grid-column: 1 / -1; align-self: center; }
.checks { display: flex; flex-wrap: wrap; gap: 4px; margin-bottom: 6px; }
.chip { display: inline-flex; align-items: center; gap: 4px; font-size: 12px; padding: 1px 7px; border-radius: 999px;
  border: 1px solid var(--border); color: var(--text-secondary); }
.chip .dot { width: 7px; height: 7px; border-radius: 50%; }
.chip.passed .dot { background: var(--good); } .chip.failed .dot { background: var(--critical); }
.chip.other .dot { background: var(--neutral); }
.chip.visual { font-weight: 600; color: var(--text-primary); }
.meta { color: var(--text-secondary); font-size: 12px; font-variant-numeric: tabular-nums; }
.meta div { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.meta b { color: var(--text-primary); font-weight: 600; }
.strip { display: flex; gap: 3px; flex-wrap: wrap; margin-top: 6px; }
.strip a { position: relative; display: block; width: 44px; }
.strip img { width: 44px; height: 44px; object-fit: cover; border-radius: 4px; display: block; background: var(--grid); }
.strip span { position: absolute; left: 2px; bottom: 2px; font-size: 10px; line-height: 1; padding: 1px 3px; border-radius: 3px;
  background: rgba(0,0,0,.6); color: #fff; }
.links { font-size: 12px; margin-top: 6px; color: var(--text-muted); }
.links a { color: var(--text-secondary); margin-right: 8px; }
.effect { margin-bottom: 12px; display: grid; gap: 12px; }
.effect h2 { font-size: 14px; margin: 0 0 2px; }
.effect p { margin: 0 0 8px; color: var(--text-muted); font-size: 12px; }
.effect table { border-collapse: collapse; width: 100%; font-variant-numeric: tabular-nums; }
.effect th, .effect td { text-align: right; padding: 3px 10px; border-bottom: 1px solid var(--grid); font-size: 13px; }
.effect th:first-child, .effect td:first-child { text-align: left; color: var(--text-secondary); }
.effect th { color: var(--text-muted); font-weight: 600; font-size: 12px; }
.effect td.d { color: var(--text-primary); font-weight: 600; }
.effect .dist { margin-top: 8px; font-size: 12px; color: var(--text-secondary); }
.effect .dist b { color: var(--text-primary); }
.strip a.delivered img { outline: 2px solid var(--text-primary); outline-offset: 1px; }
.strip a.delivered span { background: var(--text-primary); color: var(--surface-1); }
.tip { position: fixed; pointer-events: none; background: var(--surface-1); border: 1px solid var(--border); border-radius: 8px;
  padding: 6px 9px; font-size: 12px; box-shadow: 0 4px 16px rgba(0,0,0,.15); display: none; z-index: 10; }
.note { color: var(--text-muted); font-size: 12px; margin-top: 18px; }
@media (max-width: 900px) {
  .row { grid-template-columns: 1fr; }
  .ref a { width: 110px; }
  .cell, .rows.many .cell { grid-template-columns: 110px 1fr; }
  .stats { grid-template-columns: repeat(2, 1fr); }
  .charts { grid-template-columns: 1fr; }
}
</style>
</head>
<body>
<main>
  <h1 id="title"></h1>
  <p class="sub" id="sub"></p>
  <section class="band" id="band"></section>
  <section class="effect" id="effect"></section>
  <section class="charts">
    <div class="panel chart"><h2>Cost per image</h2><p>Estimated USD, all attempts of the case. Each dot is one image.</p><div id="chart-usd"></div><div class="legend"></div></div>
    <div class="panel chart"><h2>Time per image</h2><p>Minutes, final attempt. Each dot is one image.</p><div id="chart-time"></div><div class="legend"></div></div>
  </section>
  <div class="controls">
    <span class="label">Compare</span>
    <div class="seg" id="compare"></div>
    <span class="label">Show</span>
    <div class="seg" id="filter"></div>
    <span class="label">Sort</span>
    <div class="seg" id="sort"></div>
    <span class="count" id="count"></span>
  </div>
  <section class="rows" id="rows"></section>
  <p class="note" id="note"></p>
</main>
<div class="tip" id="tip"></div>
<script>
const DATA = __DATA__;
const COLORS = [1, 2, 3, 4, 5, 6].map(n => `var(--series-${n})`);
const COLOR = Object.fromEntries(DATA.folders.map((f, i) => [f, COLORS[i % COLORS.length]]));
// A column is 'agent/model' of the page version or 'version:agent/model'; DATA.meta splits it.
const META = DATA.meta;
const name = f => META[f].agent.replace(/^./, c => c.toUpperCase());
const model = f => META[f].model;
const VERSIONS = [...new Set(DATA.folders.map(f => META[f].version))];
// The agent alone when it is unique among the folders, else with the model so e.g. several codex/* stay apart;
// with columns from several versions also the version (the model only, when all columns share the agent).
const label = f => {
  const base = DATA.folders.filter(g => META[g].agent === META[f].agent).length > 1 ? `${name(f)} · ${model(f)}` : name(f);
  if (VERSIONS.length < 2) return base;
  return new Set(DATA.folders.map(g => META[g].agent)).size === 1 ? `${model(f)} · ${META[f].version}` : `${base} · ${META[f].version}`;
};
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
const usd = v => v == null ? 'n/a' : '$' + v.toFixed(2);
const mins = s => s == null ? 'n/a' : `${Math.floor(s / 60)}m${String(Math.round(s % 60)).padStart(2, '0')}s`;
const big = n => n == null ? 'n/a' : n >= 1e6 ? (n / 1e6).toFixed(n >= 1e7 ? 0 : 1) + 'M' : n >= 1e3 ? Math.round(n / 1e3) + 'k' : String(n);
const pass = c => c && c.checks.visual === 'passed';
const pct = (part, whole) => part == null || !whole ? 'n/a' : Math.round(100 * part / whole) + '%';
const sum = a => a.reduce((x, y) => x + y, 0);
const median = a => { if (!a.length) return null; const s = [...a].sort((x, y) => x - y), m = s.length >> 1; return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2; };

document.getElementById('title').textContent = DATA.folders.map(label).join(' vs ') + (VERSIONS.length > 1 ? '' : ` · ${DATA.version}`);
const fix = (v, d = 1) => v == null ? 'n/a' : String(+v.toFixed(d));
const judgeUsd = c => c.judge ? c.judge.usd : 0;
// Creator + judge; null when either part is unpriced (the creator's own usd excludes the judge).
const totalUsd = c => c.usd == null || judgeUsd(c) == null ? null : c.usd + judgeUsd(c);
const showDelivered = c => c.delivered_round != null && (c.evaluator || c.delivered_round !== c.last_round);

// Summary over the stems every shown agent ran (the same numbers as summary() in compare_agents.py).
function summarize(V) {
  const shared = DATA.rows.filter(r => V.every(f => r.cases[f]));
  const agents = {};
  V.forEach(f => {
    const cases = shared.map(r => r.cases[f]);
    const known = key => cases.map(c => c[key]).filter(v => v != null);
    agents[f] = {
      cases: cases.length,
      accepted: cases.filter(c => c.checks.visual === 'passed').length,
      compiled: cases.filter(c => c.checks.compile === 'passed' && c.checks.render === 'passed').length,
      usd: sum(known('usd')),
      usd_complete: cases.every(c => c.usd_complete),
      usd_median: median(known('usd')),
      // null, not 0, when no case has the count; tokens_complete flags partial sums.
      tokens: known('tokens').length ? sum(known('tokens')) : null,
      cached: known('cached').length ? sum(known('cached')) : null,
      tokens_complete: cases.every(c => c.usage_complete && c.cached != null),
      seconds_median: median(known('seconds')),
      rounds_median: median(known('rounds')),
      retried: cases.filter(c => c.attempt > 1).length,
    };
  });
  return {shared: shared.length, agents};
}

// Evaluator effect: a model in two versions, the later-listed column minus the earlier one over the stems both finished
// (the same numbers as effect() in compare_agents.py).
function side(cases) {
  const known = a => a.filter(v => v != null);
  const totals = cases.map(c => [c.usd, c.judge ? c.judge.usd : null, totalUsd(c)]);
  return {
    n: cases.length,
    success: cases.filter(c => c.status === 'completed').length,
    accepted: cases.filter(c => c.checks.visual === 'passed').length,
    no_verdict: cases.filter(c => c.checks.visual !== 'passed' && c.checks.visual !== 'failed').length,
    accepted_by: cases.some(c => c.evaluator && c.evaluator.delivered_by === 'judge') ? 'judge' : 'self-review',
    rounds_median: median(known(cases.map(c => c.rounds))),
    early_stop: cases.filter(c => c.max_rounds != null && c.rounds < c.max_rounds).length,
    seconds_median: median(known(cases.map(c => c.seconds))),
    creator_usd_median: median(known(totals.map(t => t[0]))),
    judge_usd_median: median(known(totals.map(t => t[1]))),
    total_usd_median: median(known(totals.map(t => t[2]))),
    total_usd: sum(known(totals.map(t => t[2]))),
    retried: cases.filter(c => c.attempt > 1).length,
    delivered_not_last: cases.filter(c => c.delivered_round != null && c.delivered_round !== c.last_round).length,
  };
}
function effectBand(V) {
  const pairs = [];
  V.forEach((f, i) => V.slice(i + 1).forEach(g => {
    if (META[g].folder === META[f].folder && META[g].version !== META[f].version) pairs.push([f, g]);
  }));
  const done = c => c && c.finished;
  document.getElementById('effect').innerHTML = pairs.map(([f, g]) => {
    const both = DATA.rows.filter(r => done(r.cases[f]) && done(r.cases[g]));
    const a = side(both.map(r => r.cases[f])), b = side(both.map(r => r.cases[g]));
    const count = (k, x) => `${x[k]}/${x.n}`;
    const metrics = [
      ['Completed', x => count('success', x), x => x.success],
      ['Visual accepted', x => `${count('accepted', x)} (${x.accepted_by})`, x => x.accepted],
      ['No visual verdict (finished, not accepted)', x => count('no_verdict', x), x => x.no_verdict],
      ['Median rounds', x => fix(x.rounds_median), x => x.rounds_median],
      ['Stopped before the round cap', x => count('early_stop', x), x => x.early_stop],
      ['Median time / image', x => mins(x.seconds_median), x => x.seconds_median, v => mins(Math.abs(v))],
      ['Median creator cost', x => usd(x.creator_usd_median), x => x.creator_usd_median, v => usd(Math.abs(v))],
      ['Median judge cost', x => usd(x.judge_usd_median), x => x.judge_usd_median, v => usd(Math.abs(v))],
      ['Median total cost', x => usd(x.total_usd_median), x => x.total_usd_median, v => usd(Math.abs(v))],
      ['Total cost (all stems)', x => usd(x.total_usd), x => x.total_usd, v => usd(Math.abs(v))],
      ['Needed attempt 2+', x => count('retried', x), x => x.retried],
      ['Delivered round is not the last', x => count('delivered_not_last', x), x => x.delivered_not_last],
    ];
    const delta = ([, , value, fmt]) => {
      const x = value(a), y = value(b);
      if (x == null || y == null) return '';
      const d = y - x;
      return (d > 0 ? '+' : d < 0 ? '−' : '') + (fmt ? fmt(d) : fix(Math.abs(d)));
    };
    // The judge's own verdicts and scores over every finished case of the later column, not only the paired ones.
    const judged = DATA.rows.map(r => r.cases[g]).filter(c => done(c) && c.evaluator);
    const decisions = {};
    judged.forEach(c => { const d = c.evaluator.decision ?? 'n/a'; decisions[d] = (decisions[d] || 0) + 1; });
    const scores = {};
    judged.forEach(c => Object.entries(c.evaluator.scores || {}).forEach(([k, v]) => { if (typeof v === 'number') (scores[k] ||= []).push(v); }));
    const counts = {};
    judged.forEach(c => Object.entries(c.evaluator.counts || {}).forEach(([k, v]) => { if (typeof v === 'number') (counts[k] ||= []).push(v); }));
    const dist = Object.entries(decisions).map(([d, n]) => `<b>${esc(d)}</b> ${n}`).join(' · ');
    const mean = Object.keys(scores).sort().map(k => `${esc(k)} <b>${fix(sum(scores[k]) / scores[k].length, 2)}</b>`).join(' · ');
    const meanCounts = Object.keys(counts).sort().map(k => `${esc(k)} <b>${fix(sum(counts[k]) / counts[k].length, 2)}</b>`).join(' · ');
    return `<div class="panel"><h2>Evaluator effect · ${esc(model(f))}</h2>
      <p>${esc(label(g))} minus ${esc(label(f))}, paired over the <b>${both.length}</b> stems both finished (unfinished cases left out).</p>
      <table><tr><th></th><th>${esc(label(f))}</th><th>${esc(label(g))}</th><th>Change</th></tr>
      ${metrics.map(m => `<tr><td>${m[0]}</td><td>${m[1](a)}</td><td>${m[1](b)}</td><td class="d">${delta(m)}</td></tr>`).join('')}</table>
      <div class="dist">Judge final decisions in ${esc(label(g))} (${judged.length} cases): ${dist || 'none yet'}</div>
      ${meanCounts ? `<div class="dist">Mean final check counts per case: ${meanCounts}</div>` : `<div class="dist">Mean final score per criterion (0-4): ${mean || 'none yet'}</div>`}</div>`;
  }).join('');
}

// Dot strip charts: one lane per shown agent, shared x axis.
const tip = document.getElementById('tip');
function showTip(e, text) { tip.innerHTML = text; tip.style.display = 'block';
  const x = Math.min(e.clientX + 12, innerWidth - tip.offsetWidth - 8); tip.style.left = x + 'px'; tip.style.top = (e.clientY + 12) + 'px'; }
function hideTip() { tip.style.display = 'none'; }
function strip(el, key, fmt, scale, V) {
  const L = Math.max(70, Math.min(190, Math.round(Math.max(...V.map(f => label(f).length)) * 6.6) + 16)), W = 560 + L - 70, R = 12;
  const lanes = V.map((f, i) => 34 + 40 * i), H = 40 * V.length + 48;
  const values = DATA.rows.flatMap(r => V.map(f => r.cases[f]?.[key])).filter(v => v != null).map(scale);
  const max = Math.max(...values, 0) * 1.05 || 1;
  const step = [0.1, 0.2, 0.25, 0.5, 1, 2, 5, 10, 20].find(s => max / s <= 6) || 50;
  const x = v => L + (W - L - R) * v / max;
  let svg = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(el.previousElementSibling.previousElementSibling.textContent)}"><g class="axis">`;
  for (let t = 0; t <= max; t += step) svg += `<line x1="${x(t)}" x2="${x(t)}" y1="12" y2="${H - 26}"/><text x="${x(t)}" y="${H - 10}" text-anchor="middle">${fmt(t)}</text>`;
  svg += '</g>';
  V.forEach((f, i) => {
    svg += `<text class="lane" x="${L - 10}" y="${lanes[i] + 4}" text-anchor="end">${esc(label(f))}</text>`;
    DATA.rows.forEach((r, j) => {
      const v = r.cases[f]?.[key]; if (v == null) return;
      const jitter = ((j * 7919) % 13 - 6) * 1.4;
      svg += `<circle data-stem="${esc(r.stem)}" data-f="${esc(f)}" cx="${x(scale(v)).toFixed(1)}" cy="${(lanes[i] + jitter).toFixed(1)}" r="4.5" fill="${COLOR[f]}"/>`;
    });
  });
  el.innerHTML = svg + '</svg>';
  el.querySelectorAll('circle').forEach(c => {
    const r = DATA.rows.find(r => r.stem === c.dataset.stem), cs = r.cases[c.dataset.f];
    c.addEventListener('mousemove', e => showTip(e, `<b>${esc(r.stem)}</b> · ${esc(label(c.dataset.f))}<br>${fmt(scale(cs[key]))} · visual ${esc(cs.checks.visual)}`));
    c.addEventListener('mouseleave', hideTip);
    c.addEventListener('click', () => document.getElementById('row-' + r.stem)?.scrollIntoView({behavior: 'smooth', block: 'center'}));
  });
}

// Rows
function chip(label, status, cls = '') {
  const kind = status === 'passed' ? 'passed' : status === 'failed' ? 'failed' : 'other';
  const word = status === 'passed' ? '✓' : status === 'failed' ? '✗' : '–';
  return `<span class="chip ${kind} ${cls}" title="${esc(label)}: ${esc(status)}"><span class="dot"></span>${word} ${esc(label)}</span>`;
}
function cell(f, c) {
  const head = `<div class="head"><span class="swatch" style="background:${COLOR[f]}"></span>${esc(label(f))}</div>`;
  if (!c) return `<div class="cell" style="--c:${COLOR[f]}">${head}<div class="missing">Not run for this stem.</div></div>`;
  return `<div class="cell" style="--c:${COLOR[f]}">
    <a class="render" ${c.render ? `href="${esc(c.render)}" target="_blank"` : ''}>${c.render_thumb ? `<img loading="lazy" src="${c.render_thumb}" alt="${esc(label(f))} render">` : ''}</a>
    <div style="min-width:0">${head}
      <div class="checks">${chip('visual', c.checks.visual, 'visual')}${chip('compile', c.checks.compile)}${chip('render', c.checks.render)}</div>
      <div class="meta">
        <div><b>${c.rounds}</b> of ${c.max_rounds ?? '?'} rounds · attempt <b>${c.attempt}</b></div>
        <div><b>${usd(c.usd)}</b>${c.usd_complete === false ? '*' : ''} · ${big(c.tokens)} tokens (${pct(c.cached, c.tokens)} cached)</div>
        ${c.judge ? `<div>Judge <b>${usd(c.judge.usd)}</b>${c.judge.estimated ? ' est.' : ''} · ${big(c.judge.tokens)} tokens · total <b>${usd(totalUsd(c))}</b></div>` : ''}
        <div><b>${mins(c.seconds)}</b> final attempt</div>
        ${VERSIONS.length > 1 ? `<div>Visual: <b>${c.checks.visual === 'passed' ? 'accepted' : c.checks.visual === 'failed' ? 'not accepted' : 'no verdict'}</b>${c.checks.visual === 'passed' || c.checks.visual === 'failed' ? ` (${c.evaluator && c.evaluator.delivered_by === 'judge' ? 'judge' : 'self-review'})` : ''}</div>` : ''}
        ${c.evaluator ? `<div>Evaluator: <b>${esc(c.evaluator.decision ?? 'n/a')}</b>${c.evaluator.delivered_by ? ' · delivered by the ' + esc(c.evaluator.delivered_by) : ''}${c.evaluator.agreement == null ? '' : c.evaluator.agreement ? ' · agrees with the agent' : ' · differs from the agent'}</div>` : ''}
        ${c.evaluator && c.evaluator.counts ? `<div title="Judge's final status counts over the reference's checks">Checks: ${Object.entries(c.evaluator.counts).map(([k, v]) => `${esc(k)} <b>${v}</b>`).join(' · ')}</div>` : ''}
        ${c.evaluator && c.evaluator.scores ? `<div title="Judge's final scores, 0-4">Scores: ${Object.entries(c.evaluator.scores).map(([k, v]) => `${esc(k)} <b>${v ?? 'n/a'}</b>`).join(' · ')}</div>` : ''}
        ${showDelivered(c) ? `<div>Delivered round <b>${esc(c.delivered_round)}</b>${c.delivered_round !== c.last_round ? ` (last is ${esc(c.last_round)})` : ''}</div>` : ''}
      </div>
      <div class="strip">${c.strip.map(s => { const d = showDelivered(c) && s.round === c.delivered_round; return `<a ${d ? 'class="delivered" ' : ''}href="${esc(s.full)}" target="_blank" title="round ${esc(s.round)}${d ? ' · delivered' : ''}${s.evaluator ? ' · evaluator ' + esc(s.evaluator) : ''}">${s.thumb ? `<img loading="lazy" src="${s.thumb}" alt="round ${esc(s.round)}">` : ''}<span>${esc(s.round)}${d ? ' ★' : ''}</span></a>`; }).join('')}</div>
      <div class="links">${c.comparison ? `<a href="${esc(c.comparison)}" target="_blank">comparison</a>` : ''}${c.render ? `<a href="${esc(c.render)}" target="_blank">full render</a>` : ''}</div>
    </div></div>`;
}
// Filters and sorts follow the shown agents V.
const filters = V => [
  ['all', 'All', r => true],
  ['every', 'All accepted', r => V.every(f => pass(r.cases[f]))],
  ['any', 'Any accepted', r => V.some(f => pass(r.cases[f]))],
  ...V.map(f => [`only:${f}`, `Only ${label(f)} accepted`, r => V.every(g => !!pass(r.cases[g]) === (g === f))]),
  ['none', 'None accepted', r => !V.some(f => pass(r.cases[f]))],
];
const sorts = V => [
  ['stem', 'Stem', (x, y) => x.stem.localeCompare(y.stem)],
  ...V.map(f => [`cost:${f}`, `${label(f)} cost`, (x, y) => (y.cases[f]?.usd ?? -1) - (x.cases[f]?.usd ?? -1)]),
];
const state = {filter: 'all', sort: 'stem', models: null};
try { Object.assign(state, JSON.parse(localStorage.getItem('compare-agents') || '{}')); } catch (e) {}
const save = () => { try { localStorage.setItem('compare-agents', JSON.stringify(state)); } catch (e) {} };
// The checked agents in folder order; stored names missing from DATA.folders are ignored, and never none.
const chosen = () => {
  const on = Array.isArray(state.models) ? DATA.folders.filter(f => state.models.includes(f)) : [];
  return on.length ? on : DATA.folders;
};
function seg(id, items, key) {
  const el = document.getElementById(id);
  el.innerHTML = items.map(([k, label, test]) => {
    const n = key === 'filter' ? ` (${DATA.rows.filter(test).length})` : '';
    return `<button data-k="${esc(k)}" aria-pressed="${state[key] === k}">${esc(label)}${n}</button>`;
  }).join('');
  el.onclick = e => { const b = e.target.closest('button'); if (!b) return; state[key] = b.dataset.k; save(); draw(); };
}
function draw() {
  const V = chosen(), FILTERS = filters(V), SORTS = sorts(V);
  if (!FILTERS.some(f => f[0] === state.filter)) state.filter = 'all';
  if (!SORTS.some(s => s[0] === state.sort)) state.sort = 'stem';

  const compare = document.getElementById('compare');
  compare.innerHTML = DATA.folders.map(f => `<label><input type="checkbox" data-f="${esc(f)}" ${V.includes(f) ? 'checked' : ''} ${V.length === 1 && V[0] === f ? 'disabled' : ''}><span class="swatch" style="background:${COLOR[f]}"></span>${esc(label(f))}</label>`).join('');
  compare.onchange = () => { state.models = [...compare.querySelectorAll('input:checked')].map(i => i.dataset.f); save(); draw(); };

  const totals = summarize(V);
  document.getElementById('sub').textContent =
    `${[...new Set(V.map(model))].join(', ')} on the same references. Summary covers the ${totals.shared} stems ${V.length > 1 ? 'all shown agents' : 'it'} ran.`;
  document.getElementById('band').innerHTML = V.map(f => {
    const s = totals.agents[f];
    const stat = (v, k) => `<div class="stat"><div class="v">${v}</div><div class="k">${k}</div></div>`;
    return `<div class="panel"><div class="agent-name"><span class="swatch" style="background:${COLOR[f]}"></span>${esc(name(f))} · ${esc(model(f))}${VERSIONS.length > 1 ? ' · ' + esc(META[f].version) : ''}</div>
      <div class="stats">
        ${stat(`${s.accepted}/${s.cases}`, 'visual accepted')}
        ${stat(`${s.compiled}/${s.cases}`, 'compiled + rendered')}
        ${stat(usd(s.usd) + (s.usd_complete ? '' : '*'), 'total cost' + (s.usd_complete ? '' : ' (partial)'))}
        ${stat(usd(s.usd_median) + (s.usd_complete ? '' : '*'), 'median cost / image')}
        ${stat(mins(s.seconds_median), 'median time / image')}
        ${stat(s.rounds_median ?? 'n/a', 'median rounds')}
        ${stat(big(s.tokens) + (s.tokens_complete ? '' : '*'), 'tokens' + (s.tokens_complete ? '' : ' (partial)'))}
        ${stat(pct(s.cached, s.tokens), 'cached')}
        ${stat(s.retried, 'needed attempt 2+')}
      </div></div>`;
  }).join('');

  effectBand(V);
  strip(document.getElementById('chart-usd'), 'usd', v => '$' + (+v.toFixed(2)), v => v, V);
  strip(document.getElementById('chart-time'), 'seconds', v => (+v.toFixed(1)) + 'm', v => v / 60, V);
  document.querySelectorAll('.legend').forEach(l => l.innerHTML =
    V.map(f => `<span><span class="swatch" style="background:${COLOR[f]}"></span>${esc(label(f))}</span>`).join(''));

  seg('filter', FILTERS, 'filter'); seg('sort', SORTS, 'sort');
  const test = FILTERS.find(f => f[0] === state.filter)[2];
  const order = SORTS.find(s => s[0] === state.sort)[2];
  const rows = DATA.rows.filter(test).sort(order);
  document.getElementById('count').textContent = `${rows.length} of ${DATA.rows.length} stems`;
  const list = document.getElementById('rows');
  list.style.setProperty('--n', V.length);
  list.classList.toggle('many', V.length > 2);
  list.innerHTML = rows.map(r => `<article class="row" id="row-${esc(r.stem)}">
    <div class="ref"><a ${r.reference ? `href="${esc(r.reference)}" target="_blank"` : ''}>${r.reference_thumb ? `<img loading="lazy" src="${r.reference_thumb}" alt="reference ${esc(r.stem)}">` : ''}</a><div class="stem">${esc(r.stem)}</div></div>
    ${V.map(f => cell(f, r.cases[f])).join('')}</article>`).join('');
}
draw();
document.getElementById('note').textContent =
  'Visual acceptance is the agent\'s own last-round verdict (the judge\'s decision where marked as delivered by the judge), not a human review. Cost is an API-price estimate over every attempt of the case (* = some usage unpriced); '
  + 'time is the final attempt. The round strip shows each round\'s render, round 0 first (the delivered round is outlined when it is the judge\'s pick or not the last); click any image for the full size. '
  + 'Judge cost is an estimate at the creator model\'s rates from the judge sessions\' tokens; the creator cost excludes it.';
</script>
</body>
</html>
'''


if __name__ == '__main__':
    main()
