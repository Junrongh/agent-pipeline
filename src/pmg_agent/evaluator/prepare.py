"""Offline classify/extract/evaluate/validate preparation; no API client or network.

Ported from category-prompt-library-v3. Prompts and categories live in
prompts/category-evaluator; schemas and policy remain in ./assets.
"""
import base64
from functools import lru_cache
import io
import json
from pathlib import Path

from jsonschema import Draft202012Validator
from PIL import Image

from .common import digest, dump, read, tile
from ..prompt_templates import PROMPTS, read_prompt, render_prompt

ASSETS = Path(__file__).with_name('assets')
VERSION = 'category-prompt-library-v3'

CONTRACT_FIELDS = {'candidate_id', 'image_role', 'tiling_required', 'exact_layout_required', 'alignment_rule'}
IMAGE_ROLES = ('appearance_preview', 'basecolor', 'controlled_render')
MIME_TYPES = {'PNG': 'image/png', 'JPEG': 'image/jpeg', 'WEBP': 'image/webp'}
TILE_PROVENANCE = '由prepare.py从candidate直接重复生成'


def fresh(out):
    """Creates the output directory; it must be new or empty."""
    out = Path(out)
    if out.exists() and any(out.iterdir()):
        raise ValueError('Output directory must be new or empty: ' + str(out))
    out.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=None)
def read_asset_json(relative):
    """A packaged JSON asset. Cached and shared: callers must not modify the returned object."""
    return read((PROMPTS / 'category-evaluator' if relative == 'categories.json' else ASSETS) / relative)


@lru_cache(maxsize=None)
def validator(schema):
    """The validator of a packaged schema, e.g. 'schemas/route.schema.json'."""
    return Draft202012Validator(read_asset_json(schema))


def categories():
    return read_asset_json('categories.json')


def image(path, role):
    return image_bytes(Path(path).read_bytes(), role)


def image_bytes(raw, role):
    """Returns (metadata, message blocks, RGB pixels) for an encoded PNG/JPEG/WEBP image."""
    with Image.open(io.BytesIO(raw)) as im:
        mime = MIME_TYPES.get(im.format)
        if not mime:
            raise ValueError('Unsupported image format')
        pixels = im.convert('RGB')
        size = list(im.size)
    info = dict(view_id=role, sha256=digest(raw), size=size)
    blocks = [dict(type='text', text='图像角色：' + role),
              dict(type='image_url', image_url={'url': f'data:{mime};base64,' + base64.b64encode(raw).decode()})]
    return info, blocks, pixels


def classify(reference):
    info, blocks, _ = image(reference, 'reference')
    fixed = read_prompt('category-evaluator/classifier.txt')
    user_text = read_prompt('category-evaluator/classify-input.txt') + info['sha256']
    messages = [dict(role='system', content=fixed),
                dict(role='user', content=[dict(type='text', text=user_text)] + blocks)]
    request = dict(kind='classification_input', version=VERSION, reference_sha256=info['sha256'], reference=info,
                   fixed_prompt_sha256=digest(fixed.encode()), model_calls=0)
    return request, messages


def validate_route(route, reference_hash):
    """Returns the route's category definition; raises ValueError unless it is a usable selection."""
    validator('schemas/route.schema.json').validate(route)
    if route['reference_sha256'] != reference_hash:
        raise ValueError('Route/reference hash mismatch')
    if route['status'] != 'selected':
        raise ValueError('Reference needs review or is out of scope; do not evaluate')
    if route['category_id'] is None or route['confidence'] == 'low' or route['alternatives']:
        raise ValueError('Selected route must have one non-low-confidence category')
    return categories()[route['category_id']]


def build_prompt(category):
    return render_prompt('category-evaluator/category-template.txt', **{
        **category, 'version': VERSION,
        'criteria': json.dumps(category['criteria'], ensure_ascii=False, indent=2),
        'schema': json.dumps(read_asset_json('schemas/result.schema.json'), ensure_ascii=False, indent=2)})


def build_prompts():
    """Regenerates prompts/category-evaluator/<category>.txt from categories.json and result.schema.json (dev only)."""
    for category_id, category in categories().items():
        # The v3 library wrote these on Windows, so the packaged files use CRLF line ends; keep
        # them byte-identical on any platform (reads translate the line ends back to LF).
        text = build_prompt(category).replace('\n', '\r\n')
        (PROMPTS / 'category-evaluator' / f'{category_id}.txt').write_bytes(text.encode('utf-8'))


def extract(route, reference):
    info, blocks, _ = image(reference, 'reference')
    category = validate_route(route, info['sha256'])
    fixed = read_prompt('category-evaluator/targets.txt')
    items = [{key: c[key] for key in ('id', 'name', 'instruction', 'critical')}
             for c in category['criteria'] if c['id'].startswith('C')]
    data = dict(category_id=category['id'], reference_sha256=info['sha256'], criteria=items,
                allowed_variation=category['allowed_variation'], common_mistake=category['common_mistake'],
                output_schema=read_asset_json('schemas/targets.schema.json'))
    user = read_prompt('category-evaluator/extract-input.txt') + json.dumps(data, ensure_ascii=False, indent=2)
    request = dict(kind='target_extraction_input', version=VERSION, category_id=category['id'],
                   reference_sha256=info['sha256'], route=route, reference=info, system=fixed, user=user,
                   fixed_prompt_sha256=digest(fixed.encode()), model_calls=0)
    messages = [dict(role='system', content=fixed),
                dict(role='user', content=[dict(type='text', text=user)] + blocks)]
    return request, messages


def check_targets(targets, category, reference_hash):
    validator('schemas/targets.schema.json').validate(targets)
    if targets['reference_sha256'] != reference_hash:
        raise ValueError('Targets/reference hash mismatch')
    if targets['category_id'] != category['id']:
        raise ValueError('Targets/category mismatch')
    criteria = [c for c in category['criteria'] if c['id'].startswith('C')]
    if [t['id'] for t in targets['targets']] != [c['id'] for c in criteria]:
        raise ValueError('Target ids must be exactly C1..C6 in category order')
    for target, criterion in zip(targets['targets'], criteria):
        if criterion['critical'] and target['status'] != 'defined':
            raise ValueError(f"Critical criterion {criterion['id']} not visible in reference; re-route, do not evaluate")


def states(category, contract, views, targets):
    """Resolves each criterion to evaluate / not_applicable / criterion_ambiguous / evidence_insufficient."""
    by_id = {t['id']: t for t in targets['targets']}
    result = []
    for criterion in category['criteria']:
        state = 'evaluate'
        reason = None
        required = ['reference', 'candidate']
        if criterion['id'] == 'T1':
            required += ['candidate_tile_2x2']
        if criterion['id'] == 'T2':
            required += ['candidate_tile_4x4']
        if criterion['id'] in by_id and by_id[criterion['id']]['status'] != 'defined':
            state = 'not_applicable'
            reason = '参考中不可辨：' + by_id[criterion['id']]['reason']
        elif criterion['activation'] != 'always':
            value = contract[criterion['activation']]
            if value is None:
                state = 'criterion_ambiguous'
                reason = '交付条件未确认：' + criterion['activation']
            elif value is False:
                state = 'not_applicable'
                reason = '合同明确排除该条件项'
        missing = [view for view in required if view not in views]
        if state == 'evaluate' and missing:
            state = 'evidence_insufficient'
            reason = '缺少图像：' + ','.join(missing)
        result.append(dict(id=criterion['id'], disposition=state, reason=reason,
                           required_views=required, missing_views=missing))
    return result


def check_max_tile_side(max_tile_side):
    if type(max_tile_side) is not int or max_tile_side < 4:
        raise ValueError('max_tile_side must be an integer >= 4')


def check_contract(contract):
    """Delivery-contract rules: exactly the documented fields, no reference ID, rubric or self-evaluation."""
    if not isinstance(contract, dict) or set(contract) != CONTRACT_FIELDS:
        raise ValueError('Contract must contain exactly the documented fields; no reference ID, rubric or self-evaluation')
    if not isinstance(contract['candidate_id'], str) or not contract['candidate_id'].strip():
        raise ValueError('Anonymous candidate_id required')
    if contract['image_role'] not in IMAGE_ROLES:
        raise ValueError('Invalid image_role')
    for key in ('tiling_required', 'exact_layout_required'):
        if contract[key] is not None and type(contract[key]) is not bool:
            raise ValueError(key + ' must be boolean or null')
    if not isinstance(contract['alignment_rule'], str):
        raise ValueError('alignment_rule must be text')
    if contract['exact_layout_required'] is True and not contract['alignment_rule'].strip():
        raise ValueError('Explicit alignment rule required for exact correspondence')


def evaluate(route, contract, manifest, base_dir, targets_file, allow_incomplete=False, max_tile_side=2048):
    """Returns request, messages and generated assets {relative path: PNG bytes}; write() stores the assets."""
    check_contract(contract)
    check_max_tile_side(max_tile_side)
    if not isinstance(manifest, list):
        raise ValueError('Manifest must be a list')
    for item in manifest:
        if (set(item) != {'view_id', 'path', 'provenance'}
                or not isinstance(item['provenance'], str) or not item['provenance'].strip()):
            raise ValueError('Invalid manifest fields/provenance')
    ids = [item['view_id'] for item in manifest]
    if ids != ['reference', 'candidate']:
        raise ValueError('Manifest must contain exactly reference then candidate; tile views are generated by prepare.py, not supplied')
    info = []
    blocks = []
    pixels = {}
    for item in manifest:
        path = Path(item['path'])
        path = path if path.is_absolute() else Path(base_dir) / path
        metadata, view_blocks, view_pixels = image(path, item['view_id'])
        metadata['provenance'] = item['provenance']
        info.append(metadata)
        blocks += view_blocks
        pixels[item['view_id']] = view_pixels
    category = validate_route(route, info[0]['sha256'])
    raw = Path(targets_file).read_bytes()
    targets = json.loads(raw.decode('utf-8'))
    check_targets(targets, category, info[0]['sha256'])
    assets = {}
    if contract['tiling_required'] is True:
        for n in (2, 4):
            role = f'candidate_tile_{n}x{n}'
            data, scale = tile(pixels['candidate'], n, max_tile_side)
            metadata, tile_blocks, _ = image_bytes(data, role)
            metadata['provenance'] = TILE_PROVENANCE
            if scale is not None:
                metadata['tile_scale'] = scale
            info.append(metadata)
            blocks += tile_blocks
            assets[f'assets/{role}.png'] = data
            ids.append(role)
    resolved = states(category, contract, ids, targets)
    blockers = [s['id'] + ': ' + s['reason'] for s in resolved
                if s['disposition'] in ('criterion_ambiguous', 'evidence_insufficient')]
    if blockers and not allow_incomplete:
        raise ValueError('Incomplete input: ' + '; '.join(blockers))
    fixed = read_prompt(f'category-evaluator/{category["id"]}.txt')
    system = read_prompt('category-evaluator/system.txt')
    frozen = {t['id']: t['target'] for t in targets['targets'] if t['status'] == 'defined'}
    # The route's explanatory prose and image provenance (source paths may name the generating model)
    # stay in audit metadata, not in the evaluation instructions.
    dynamic = dict(category_id=category['id'], reference_sha256=info[0]['sha256'], contract=contract,
                   frozen_reference_targets=frozen, resolved_criteria=resolved,
                   image_manifest=[{k: v for k, v in i.items() if k != 'provenance'} for i in info])
    user = fixed + read_prompt('category-evaluator/evaluate-input.txt') + json.dumps(dynamic, ensure_ascii=False, indent=2)
    request = dict(kind='evaluation_input', version=VERSION, category_id=category['id'],
                   reference_sha256=info[0]['sha256'], contract=contract, route=route, targets=targets,
                   targets_sha256=digest(raw), resolved_criteria=resolved, image_manifest=info,
                   ready_for_evaluation=not blockers, open_blockers=blockers, system=system,
                   fixed_category_prompt=fixed, user=user,
                   fixed_prompt_sha256=digest((system + '\n' + fixed).encode()), model_calls=0)
    messages = [dict(role='system', content=system),
                dict(role='user', content=[dict(type='text', text=user)] + blocks)]
    return request, messages, assets


def validate_result(request, result):
    """Checks a model result against its prepared request and returns the policy decision report."""
    if request.get('kind') != 'evaluation_input':
        raise ValueError('Evaluation input required')
    validator('schemas/result.schema.json').validate(result)
    for key in ('category_id', 'reference_sha256'):
        if result[key] != request[key]:
            raise ValueError('Identity mismatch: ' + key)
    if result['candidate_id'] != request['contract']['candidate_id']:
        raise ValueError('Candidate identity mismatch')
    category = categories()[request['category_id']]
    check_targets(request['targets'], category, request['reference_sha256'])
    expected = states(category, request['contract'], [i['view_id'] for i in request['image_manifest']],
                      request['targets'])
    if expected != request['resolved_criteria']:
        raise ValueError('Tampered resolved criteria')
    if [x['id'] for x in result['criteria']] != [x['id'] for x in expected]:
        raise ValueError('Criterion order/set mismatch')
    views = {v['view_id'] for v in request['image_manifest']}
    for row, state in zip(result['criteria'], expected):
        if state['disposition'] != 'evaluate' and row['status'] != state['disposition']:
            raise ValueError('Cannot override resolved state')
        if state['disposition'] == 'evaluate' and row['status'] == 'not_applicable':
            raise ValueError('Cannot invent non-applicability')
        cited = {e['view_id'] for e in row['evidence']}
        if not cited.issubset(views):
            raise ValueError('Unknown evidence view')
        if row['status'] == 'rated' and not set(state['required_views']).issubset(cited):
            raise ValueError('Missing evidence for scored criterion')
        if (result['category_fit'] == 'mismatch' and state['disposition'] == 'evaluate'
                and row['status'] != 'criterion_ambiguous'):
            raise ValueError('Category mismatch requires abstention')
    by_id = {row['id']: row for row in result['criteria']}
    for improvement in result['priority_improvements']:
        if any(i not in by_id or by_id[i]['status'] != 'rated' or by_id[i]['score'] >= 4
               for i in improvement['criterion_ids']):
            raise ValueError('Improvement must cite assessed defect')
    policy = read_asset_json('policy.json')
    rated = [row for row in result['criteria'] if row['status'] == 'rated']
    fail = [row['id'] for row in rated
            if row['id'] in policy['critical_ids'] and row['score'] <= policy['critical_failure_max']]
    revision = [row['id'] for row in rated if row['score'] < policy['acceptance_min']]
    incomplete = [row['id'] for row in result['criteria']
                  if row['status'] in ('criterion_ambiguous', 'evidence_insufficient')]
    blocked = (result['category_fit'] != 'consistent' or bool(result['input_issues'])
               or not request['ready_for_evaluation'])
    if result['category_fit'] == 'mismatch':
        decision = 'needs_reference_review'
    elif fail:
        decision = 'core_requirements_failed'
    elif revision:
        decision = 'needs_revision'
    elif incomplete or blocked:
        decision = 'needs_evidence'
    else:
        decision = 'provisional_visual_accept'
    frozen = {t['id']: t['target'] for t in request['targets']['targets']}
    return dict(policy_version=policy['version'], calibrated=False, decision=decision,
                critical_failures=fail, revision_criteria=revision, incomplete_criteria=incomplete,
                technical_delivery='not_assessed', overall_score=None,
                reference_targets={s['id']: frozen.get(s['id']) for s in expected},
                targets_sha256=request['targets_sha256'])


def write(out, request, messages, assets=None):
    """Stores a prepared package; the directory must be new or empty."""
    out = Path(out)
    fresh(out)
    dump(out / 'request.json', request)
    dump(out / 'messages.json', messages)
    for name, data in (assets or {}).items():
        (out / name).parent.mkdir(parents=True, exist_ok=True)
        (out / name).write_bytes(data)
    (out / 'complete-prompt.txt').write_text(
        '=== SYSTEM ===\n' + messages[0]['content'] + '\n\n=== USER ===\n' + messages[1]['content'][0]['text'],
        encoding='utf-8')
