"""The round loop's evaluator (`run --evaluator 1`): the rubric-1113 open-description protocol, offline.

Ported from the benchmark's open_rubric.py. Stage 1 turns the reference image and the generic rubric (3 layers, 9
entries, 34 rules) into a frozen reference card of per-image checks; stage 2 gives each check exactly one status
(match, difference or uncertain) for a candidate render. No scores, weights or grades: the counts below are the loop's
own bookkeeping, never a score. The prompts and the rubric live in prompts/visual-evaluator/ (English, with shared visual terminology). The judge is an agent CLI session (open_judge.py, session.py), so nothing here touches a provider.
"""
from collections import Counter
import hashlib
import json
from pathlib import Path
import re

from ..paths import ROOT
from ..prompt_templates import render_prompt, read_prompt as read_shared_prompt

PROMPTS = ROOT / 'prompts' / 'visual-evaluator'
PROTOCOL = 'pmg-open-reference-rubric-1113-v1'
DYNAMIC_PROTOCOL = 'pmg-open-reference-rubric-1113-dynamic-v1'
EVALUATION_PROTOCOL = 'pmg-open-reference-rubric-1113-evaluation-v3'
RUBRIC_VERSION = 'rubric-1113-draft-1'
VERSION = 'rubric-1113'  # library_version of feedback and the output folder name
ENTRIES = ('S1', 'S2', 'S3', 'C1', 'C2', 'C3', 'T1', 'T2', 'T3')
STATUSES = ('match', 'difference', 'uncertain')
LAYERS = {'S': 'structure', 'C': 'color', 'T': 'detail'}
LAYER_NAMES = ('structure', 'color', 'detail')
MATCH_MODES = ('texture', 'layout')
MAX_IMPROVEMENTS = 5
DEFAULT_ACCEPT_MINOR_MAX = 3
DECISIONS = ('no_difference_observed', 'differences_observed', 'needs_evidence')


def sha256(data):
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode('utf-8')).hexdigest()


def canonical(value):
    """Stable JSON text, the input of the freezing hash."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def read_prompt(name):
    """Text of a file in prompts/visual-evaluator/ ('rubric.md', 'common.md', 'reference-card.md' or 'evaluate-candidate.md')."""
    return (PROMPTS / name).read_text(encoding='utf-8')


def rubric_sha256():
    """sha256 of the generic rubric and shared terminology; it is part of every card and of its staleness check."""
    return sha256(read_prompt('rubric.md') + read_shared_prompt('shared/visual-terminology.md'))


def parse_rules(text):
    """{rule id: {id, entry, layer, name, description}} from the rubric's rule tables; ValueError unless all nine entries occur."""
    rows = re.findall(r'^\| ([SCT][123]\.[a-f]) \| (.+?) \| (.+?) \|$', text, re.M)
    result = {rid: {'id': rid, 'entry': rid[:2], 'layer': LAYERS[rid[0]], 'name': name, 'description': desc}
              for rid, name, desc in rows}
    if len(rows) != len(result) or {rule['entry'] for rule in result.values()} != set(ENTRIES):
        raise ValueError('Expected unique generic rule IDs covering all nine entries')
    return result


def rules():
    return parse_rules(read_prompt('rubric.md'))


def check_match_mode(value):
    if value not in MATCH_MODES:
        raise ValueError(f'match_mode must be one of {list(MATCH_MODES)}')


# -- prompts --------------------------------------------------------------------------------

def fill(text, values):
    for key, value in values.items():
        text = text.replace('{{' + key + '}}', value)
    left = re.findall(r'\{\{\w+\}\}', text)
    if left:
        raise ValueError(f'Unfilled placeholders in the prompt template: {left}')
    return text


def image_access(agent, images, *, access_mode='files'):
    """How the judge gets its images; `images` is [(role, absolute path)] in the order to be opened.

    Codex receives attachments. Other backends use exact file paths in files mode or
    pmg read_image with basenames in mcp mode, overriding the common text's file-access restriction."""
    if agent == 'codex':
        order = '; '.join(f'image {index}: {role}' for index, (role, _) in enumerate(images, 1))
        return render_prompt('shared/images-attached.txt', order=order)
    if access_mode == 'mcp':
        listing = '; '.join(f'{role}: `{Path(path).name}`' for role, path in images)
        return render_prompt('shared/judge-image-tool.txt', listing=listing)
    if access_mode != 'files':
        raise ValueError(f'unsupported image access_mode: {access_mode}')
    listing = '; '.join(f'{role}: `{path}`' for role, path in images)
    return render_prompt('shared/images-files.txt', listing=listing)


def _stage_template(name):
    return read_prompt(name)


def template_sha256(name):
    """Hash the stage's actual static inputs, including shared terminology."""
    extra = read_prompt('rubric.md') if name in ('reference-card.md', 'evaluate-dynamic.md') else ''
    return sha256(_stage_template(name) + read_prompt('common.md') + extra
                  + read_shared_prompt('shared/visual-terminology.md'))


def judge_package(package):
    """Evaluation-only view; leave the frozen package and its digest unchanged."""
    card = package.get('reference_card') or {}
    return {
        **{key: package[key] for key in ('observation_scope', 'assumptions', 'evidence_limitations') if key in package},
        'reference_card': {key: card[key] for key in ('summaries', 'objects', 'checks') if key in card},
    }


def prompt(phase, agent, images, match_mode, package=None, *, image_access_mode='files'):
    """Render a legacy card/evaluate prompt or the single-call dynamic pair evaluation."""
    check_match_mode(match_mode)
    if phase not in ('card', 'evaluate', 'dynamic'):
        raise ValueError('phase must be card, evaluate or dynamic')
    return fill(_stage_template({'card': 'reference-card.md', 'evaluate': 'evaluate-candidate.md', 'dynamic': 'evaluate-dynamic.md'}[phase]), {
        'common': read_prompt('common.md'),
        'terminology': read_shared_prompt('shared/visual-terminology.md'),
        'protocol': DYNAMIC_PROTOCOL if phase == 'dynamic' else PROTOCOL if phase == 'card' else EVALUATION_PROTOCOL,
        'rubric_version': RUBRIC_VERSION,
        'match_mode': match_mode, 'image_access': image_access(agent, images, access_mode=image_access_mode),
        'rubric': read_prompt('rubric.md') if phase in ('card', 'dynamic') else '',
        'package': json.dumps(package, ensure_ascii=False, indent=2)})


# -- validation -----------------------------------------------------------------------------

def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def common_errors(data, phase):
    errors = []
    expected_protocol = EVALUATION_PROTOCOL if phase == 'evaluate_frozen' else PROTOCOL
    if data.get('protocol_version') != expected_protocol or data.get('phase') != phase:
        errors.append('protocol_version or phase mismatch')
    if data.get('rubric_version') != RUBRIC_VERSION:
        errors.append('rubric_version mismatch')
    if data.get('input_status') != 'ok':  # an answer that reports a problem with its inputs is a failed attempt
        errors.append(f'input_status is {data.get("input_status")!r}, not ok')
    for name in ('assumptions', 'evidence_limitations'):
        if not isinstance(data.get(name), list):
            errors.append(f'{name} must be an array')
    return errors


def card_errors(data, rule_table):
    """Problems of a stage-1 answer (empty: it can be frozen); `rule_table` is parse_rules' result."""
    errors = common_errors(data, 'reference_only')
    card = data.get('reference_card')
    if not isinstance(card, dict):
        return errors + ['reference_card missing']
    if not isinstance(card.get('summaries'), dict) or not all(nonempty(card['summaries'].get(key)) for key in LAYER_NAMES):
        errors.append('three layer summaries required')
    objects = card.get('objects')
    if not isinstance(objects, list) or not all(
            isinstance(item, dict) and nonempty(item.get('id')) and nonempty(item.get('description')) for item in objects):
        errors.append('objects must contain id and description')
        objects = []
    object_ids = [item['id'] for item in objects]
    if len(set(object_ids)) != len(object_ids):
        errors.append('duplicate object IDs')
    checks = card.get('checks')
    if not isinstance(checks, list) or not checks or not all(isinstance(item, dict) for item in checks):
        return errors + ['nonempty checks array required']
    ids = [item.get('check_id') for item in checks]
    if not all(nonempty(item) for item in ids) or len(set(ids)) != len(ids):
        return errors + ['unique check IDs required']
    for check in checks:
        rid = check.get('rule_id')
        if rid not in rule_table:
            errors.append(f'unknown generic rule {rid}')
            continue
        for field in ('target', 'reference_evidence', 'required', 'evidence_scope'):
            if not nonempty(check.get(field)):
                errors.append(f'{check["check_id"]}.{field} required')
        if check.get('entry') != rid[:2] or check.get('layer') != rule_table[rid]['layer']:
            errors.append(f'{check["check_id"]} entry/layer mismatch')
        if not isinstance(check.get('allowed_variation'), list):
            errors.append('allowed_variation must be array')
        targets = check.get('target_ids')
        if not isinstance(targets, list) or not targets or any(item not in object_ids for item in targets):
            errors.append('target_ids must reference objects')
        deps = check.get('depends_on')
        if not isinstance(deps, list) or any(item not in ids or item == check['check_id'] for item in deps):
            errors.append('invalid dependency')
    groups = card.get('groups')
    if not isinstance(groups, dict) or set(groups) != set(ENTRIES):
        errors.append('groups must cover nine entries')
    else:
        for entry, group in groups.items():
            wanted = {check['check_id'] for check in checks if check.get('entry') == entry}
            if not isinstance(group, dict) or set(group.get('check_ids', [])) != wanted or not nonempty(group.get('rationale')):
                errors.append(f'{entry} group references/rationale mismatch')
    for field in ('pending_checks', 'library_gaps'):
        if not isinstance(card.get(field), list):
            errors.append(f'{field} must be array')
    if not nonempty(data.get('observation_scope')):
        errors.append('observation_scope required')
    # A cycle would make dependency handling ambiguous.
    graph = {item['check_id']: item.get('depends_on') if isinstance(item.get('depends_on'), list) else [] for item in checks}

    def cyclic(node, stack):
        return node in stack or any(cyclic(dep, stack | {node}) for dep in graph.get(node, []) if dep in graph)

    if any(cyclic(node, set()) for node in graph):
        errors.append('cyclic dependencies')
    return errors


def evaluation_errors(data, reference_card, *, require_uncertain_cause=True):
    """Problems of a stage-2 answer against the frozen `reference_card` mapping (its checks); empty: valid.

    A `match` item contains only check_id and status. difference/uncertain items need the comparison fields,
    related list, evidence, severity and its explanation; uncertainty never receives a severity grade."""
    errors = common_errors(data, 'evaluate_frozen')
    items = data.get('evaluations')
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        return errors + ['evaluations must be object array']
    wanted = [item['check_id'] for item in reference_card['checks']]
    if Counter(item.get('check_id') for item in items) != Counter(wanted):
        errors.append('each frozen check requires exactly one evaluation')
    for item in items:
        if item.get('status') not in STATUSES:
            errors.append('status must be match/difference/uncertain')
        if 'score' in item:
            errors.append('numeric scores are not part of this protocol')
        compact = item.get('status') == 'match'
        if (item.get('status') == 'uncertain'
                and (require_uncertain_cause or 'uncertain_cause' in item)
                and item.get('uncertain_cause') not in (
                'dependency_blocked', 'evidence_insufficient')):
            errors.append('uncertain requires uncertain_cause dependency_blocked/evidence_insufficient')
        if compact:
            if set(item) != {'check_id', 'status'}:
                errors.append('match requires only check_id and status')
        else:
            expected_evidence = 'insufficient' if item.get('status') == 'uncertain' else 'sufficient'
            if item.get('evidence') != expected_evidence:
                errors.append('evidence must agree with the observed status')
            if 'severity' not in item or (item.get('status') == 'uncertain' and item['severity'] is not None):
                errors.append('uncertain requires explicit null severity')
            if item.get('status') == 'difference' and item.get('severity') not in ('major', 'minor', 'unknown'):
                errors.append('difference requires major/minor/unknown severity')
            if not nonempty(item.get('severity_reason')):
                errors.append('severity_reason required')
        for field in ('candidate_evidence', 'comparison', 'inspection_scope', 'suggestion'):
            if compact and field not in item:
                continue
            if compact:
                if not isinstance(item[field], str):
                    errors.append(f'{item.get("check_id")}.{field} must be a string')
            elif not nonempty(item.get(field)):
                errors.append(f'{item.get("check_id")}.{field} required')
        related = item.get('related_check_ids')
        if compact and 'related_check_ids' not in item:
            continue
        if not isinstance(related, list) or any(entry not in wanted for entry in related):
            errors.append('invalid related check IDs')
    for field in ('render_analysis', 'layer_summaries'):
        if not isinstance(data.get(field), dict) or not all(nonempty(data[field].get(key)) for key in LAYER_NAMES):
            errors.append(f'{field} needs three nonempty summaries')
    return errors


def raise_for(errors):
    """ValueError listing the first problems, or nothing when `errors` is empty."""
    if errors:
        raise ValueError('; '.join(dict.fromkeys(errors))[:600])


def checks(card):
    """The check list of a loaded card.json mapping."""
    return card['package']['reference_card']['checks']


# -- counts, decision, ranking and improvements ----------------------------------------------

def counts(evaluations):
    """{'match', 'difference', 'uncertain'} counts of evaluation or criteria mappings that carry a `status`."""
    found = Counter(item['status'] for item in evaluations)
    blocked = sum(item['status'] == 'uncertain' and item.get('uncertain_cause') == 'dependency_blocked'
                  for item in evaluations)
    return {**{status: found.get(status, 0) for status in STATUSES},
            'blocked': blocked, 'evidence_uncertain': found['uncertain'] - blocked}


def classify_uncertainty(criteria, reference_checks):
    """Return copies with model attribution unioned with conservative DAG evidence.

    Traverse dependencies before dependents; observable match/minor checks stop
    propagation. Frozen checks and original model records are never modified.
    """
    by_id = {item['id']: dict(item) for item in criteria}
    checks_by_id = {check['check_id']: check for check in reference_checks}
    severe = {name for name, item in by_id.items() if item['status'] == 'difference'
              and assessment(item)['severity'] in ('major', 'unknown')}
    anchors = [check for check in reference_checks if check['check_id'] in severe
               and assessment(by_id[check['check_id']])['severity'] == 'major'
               and (check.get('entry') == 'S1' or check.get('rule_id', '').startswith('S1.')
                    or check.get('rule_id') == 'C2.a')]
    active, visited = set(severe), set()

    def visit(name):
        if name in visited:
            return
        visited.add(name)
        check = checks_by_id.get(name, {})
        parents = check.get('depends_on', [])
        for parent in parents:
            visit(parent)
        upstream = any(parent in active for parent in parents)
        item = by_id.get(name)
        if item and item['status'] == 'uncertain':
            targets = set(check.get('target_ids', []))
            model_blocked = item.get('uncertain_cause') == 'dependency_blocked'
            blocked = (model_blocked or upstream
                       or bool(severe.intersection(item.get('related_check_ids') or []))
                       or any(targets and targets == set(anchor.get('target_ids', [])) for anchor in anchors))
            item['uncertain_cause'] = 'dependency_blocked' if blocked else 'evidence_insufficient'
            if blocked:
                if not model_blocked:
                    item['suggestion'] = 'Restore the missing host/pattern or erased detail, then re-evaluate this dependent property.'
                active.add(name)

    for name in by_id:
        visit(name)
    return [by_id[item['id']] for item in criteria]


def normalize_feedback(feedback, reference_checks):
    criteria = classify_uncertainty(feedback['criteria'], reference_checks)
    count = counts(criteria)
    return {**feedback, 'criteria': criteria, 'counts': count, 'decision': decision(count),
            'improvements': improvements(feedback['round'], [c['check_id'] for c in reference_checks],
                                         criteria, reference_checks)}


def decision(count):
    """Confirmed differences, unresolved evidence, or all checks matching; never accept uncertainty."""
    if count['difference'] or count.get('blocked'):
        return 'differences_observed'
    return 'needs_evidence' if count['uncertain'] else 'no_difference_observed'


def assessment(item):
    """Normalize assessment axes; historical missing severity remains unknown, never inferred as major/minor."""
    status = item['status']
    return {'evidence': item.get('evidence', 'insufficient' if status == 'uncertain' else 'sufficient'),
            'severity': item.get('severity', 'unknown') if status == 'difference' else None,
            'severity_reason': item.get('severity_reason'),
            **({'uncertain_cause': item['uncertain_cause']} if 'uncertain_cause' in item else {})}


def severity_counts(row):
    """Count difference severities; missing or inconsistent historical data remains unknown."""
    difference = row.get('difference', 0)
    severity = row.get('difference_severity')
    if isinstance(severity, dict):
        values = {key: severity.get(key, 0) for key in ('major', 'minor', 'unknown')}
        if all(type(value) is int and value >= 0 for value in values.values()):
            total = sum(values.values())
            if total <= difference:
                values['unknown'] += difference - total
                return values
    return {'major': 0, 'minor': 0, 'unknown': difference}


def accepts_minor_only(row, accept_minor_max=DEFAULT_ACCEPT_MINOR_MAX):
    """Accept bounded minor-only differences, never unresolved evidence or unknown impact."""
    if row.get('uncertain') or row.get('blocked') or accept_minor_max <= 0:
        return False
    severity = severity_counts(row)
    return (severity['major'] == 0 and severity['unknown'] == 0
            and 0 < severity['minor'] <= accept_minor_max)


def visual_status(row, accept_minor_max=DEFAULT_ACCEPT_MINOR_MAX):
    """Delivery status with bounded minor-only acceptance and conservative legacy handling."""
    if row.get('blocked'):
        return 'failed'
    if row['uncertain']:
        return 'failed' if row['difference'] else 'not_checked'
    if not row['difference']:
        return 'passed'
    return 'passed' if accepts_minor_only(row, accept_minor_max) else 'failed'


def ranking_row(feedback):
    """One rounds-so-far row from an ok feedback mapping."""
    count = counts(feedback['criteria'])
    severity = Counter(assessment(item)['severity'] for item in feedback['criteria'] if item['status'] == 'difference')
    return {'round': feedback['round'], 'build': feedback['build'], 'decision': feedback['decision'], **count,
            'difference_severity': {key: severity[key] for key in ('major', 'minor', 'unknown')}}


def round_key(row):
    """Rank identical frozen check sets by unresolved count, collapse, then severity.

    Legacy unsplit uncertainty is evidence-uncertain. The first axis protects
    match/minor observability; the second prevents major-to-blocked arbitrage.
    """
    severity = severity_counts(row)
    blocked = row.get('blocked', 0)
    uncertain = row.get('evidence_uncertain', row.get('uncertain', 0) - blocked)
    serious = severity['major'] + severity['unknown']
    return (-(serious + blocked + uncertain), -blocked, -serious,
            -severity['major'], -severity['minor'])


def best_round(rows):
    """Select by severity-aware rank, breaking exact ties with the later round."""
    best = max(rows, key=lambda row: (*round_key(row), row['round']))
    return {'round': best['round'], 'build': best['build'], 'decision': best['decision']}


def _blocked_repair_roots(criteria, reference_checks):
    """Find severe repair roots using the same blocking evidence as classification.

    Match/minor nodes stop dependency traversal. Exact-target anchors remain an
    independent fallback for missing links; related checks can also identify a root.
    """
    by_id = {item['id']: item for item in criteria}
    checks = {check['check_id']: check for check in reference_checks}
    severe = {name for name, item in by_id.items() if item['status'] == 'difference'
              and assessment(item)['severity'] in ('major', 'unknown')}
    blocked = {name for name, item in by_id.items() if item['status'] == 'uncertain'
               and item.get('uncertain_cause') == 'dependency_blocked'}
    anchors = [check for name, check in checks.items() if name in severe
               and assessment(by_id[name])['severity'] == 'major'
               and (check.get('entry') == 'S1' or check.get('rule_id', '').startswith('S1.')
                    or check.get('rule_id') == 'C2.a')]
    result = {}
    for name in blocked:
        roots, visited, pending = set(), set(), [name]
        while pending:
            current = pending.pop()
            if current in visited:
                continue
            visited.add(current)
            if current in severe:
                roots.add(current)
                continue
            if current not in blocked:
                continue
            check = checks.get(current, {})
            pending.extend(check.get('depends_on', []))
            roots.update(severe.intersection(by_id[current].get('related_check_ids') or []))
            targets = set(check.get('target_ids', []))
            roots.update(anchor['check_id'] for anchor in anchors
                         if targets and targets == set(anchor.get('target_ids', [])))
        result[name] = roots
    return result


def improvements(number, order, criteria, reference_checks=()):
    """The improvements to address next, from the `difference` checks of `criteria` (feedback criteria items).

    Differences linked through related_check_ids form one group. Prioritize major, unknown, then minor groups;
    use card order within a priority, with at most MAX_IMPROVEMENTS. Blocked checks request
    host restoration, folded into a severe repair root where available; only external
    evidence uncertainty is excluded from edit requests."""
    differences = {item['id']: item for item in criteria if item['status'] == 'difference'
                   or item.get('uncertain_cause') == 'dependency_blocked'}
    rank = {name: index for index, name in enumerate(order)}
    ids = sorted(differences, key=lambda name: rank.get(name, len(rank)))
    parent = {name: name for name in ids}

    def find(name):
        while parent[name] != name:
            parent[name] = parent[parent[name]]
            name = parent[name]
        return name

    repair_roots = _blocked_repair_roots(criteria, reference_checks)
    for name in ids:
        for other in differences[name].get('related_check_ids') or []:
            if other in parent and not repair_roots.get(name) and not repair_roots.get(other):
                first, second = sorted((find(name), find(other)), key=lambda item: rank.get(item, len(rank)))
                parent[second] = first
    for name in ids:
        roots = repair_roots.get(name, set())
        if roots:
            # Assign once in card order, without merging independent severe repairs.
            root = min(roots, key=lambda item: (rank.get(item, len(rank)), item))
            parent[name] = find(root)
    groups = {}
    for name in ids:
        groups.setdefault(find(name), []).append(name)
    dependencies = {check['check_id']: check.get('depends_on', []) for check in reference_checks}
    major = {name for name, item in differences.items() if assessment(item)['severity'] == 'major'}

    def upstream(name):
        visited, pending = {name}, list(dependencies.get(name, []))
        while pending:
            parent_id = pending.pop()
            if parent_id in visited:
                continue
            visited.add(parent_id)
            pending.extend(dependencies.get(parent_id, []))
        return (visited - {name}) & major

    result = []
    for members in groups.values():
        actionable = [name for name in members if not repair_roots.get(name)]
        severity = min((assessment(differences[name])['severity'] or 'unknown' for name in actionable or members),
                       key=lambda value: {'major': 0, 'unknown': 1, 'minor': 2}[value])
        target = (f'{members[0]} ({severity}): see observation' if len(members) == 1 else
                  f'Cluster {", ".join(members)} ({severity}): see linked observations')
        blockers = sorted(set().union(*(upstream(name) for name in actionable)), key=lambda name: rank.get(name, len(rank)))
        folded = sum(bool(repair_roots.get(name)) for name in members)
        if folded:
            target += f' [unblocks {folded} blocked check(s)]'
            other_roots = sorted(set().union(*(repair_roots.get(name, set()) for name in members))
                                 - set(members), key=lambda name: (rank.get(name, len(rank)), name))
            if other_roots:
                target += f' [also requires repairs: {", ".join(other_roots)}]'
        if any(differences[name].get('uncertain_cause') == 'dependency_blocked'
               and not repair_roots.get(name) for name in members):
            target += ' [dependency blocked: restore the missing host/pattern, then re-evaluate; no additional image evidence requested]'
        if blockers:
            target += f' [upstream major active: {", ".join(blockers)}; repair upstream structure first, then re-evaluate dependent scale/detail advice]'
        result.append({'criterion_ids': members, 'target': target, 'severity': severity,
                       **({'upstream_major': blockers} if blockers else {})})
    result.sort(key=lambda item: (bool(set(item.get('upstream_major', [])) - set(item['criterion_ids'])),
                                 {'major': 0, 'unknown': 1, 'minor': 2}[item['severity']]))
    return [{'id': f'r{number}-e{index}', **item} for index, item in enumerate(result[:MAX_IMPROVEMENTS], 1)]


def dynamic_errors(data, match_mode):
    """Validate a new dynamic response, requiring explicit uncertainty attribution.

    Historical feedback loading does not pass through this live-response validator."""
    errors = []
    if data.get('protocol_version') != DYNAMIC_PROTOCOL or data.get('phase') != 'evaluate_dynamic':
        errors.append('dynamic protocol_version or phase mismatch')
    if data.get('match_mode') != match_mode:
        errors.append('match_mode mismatch')
    errors += card_errors({**data, 'protocol_version': PROTOCOL, 'phase': 'reference_only'}, rules())
    if isinstance(data.get('reference_card'), dict) and isinstance(data['reference_card'].get('checks'), list):
        errors += evaluation_errors({**data, 'protocol_version': EVALUATION_PROTOCOL, 'phase': 'evaluate_frozen'},
                                    data['reference_card'], require_uncertain_cause=True)
    return errors
