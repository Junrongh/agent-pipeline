"""Generate an offline delivery comparison from manifests.

Example:
 python scripts/compare_deliveries.py --current-root output/compare/dynamic-card-20261202/agent-create-sol --report output/reports/dynamic-card-batch-20261202 --output output/compare/dynamic-card-20261202/index.html
"""
import argparse
from datetime import datetime, timezone, timedelta
from hashlib import sha256
import json
import os
import shutil
from pathlib import Path
from urllib.parse import quote
import numpy as np
from PIL import Image
import material_image_metrics as metrics

ROOT=Path(__file__).resolve().parents[1]
def read(path):
    return json.loads(path.read_bytes()) if path.is_file() else {}
def digest(path): return sha256(path.read_bytes()).hexdigest()
def generate(args):
    output=(ROOT/args.output).resolve();out=output.parent;out.mkdir(parents=True,exist_ok=True)
    current=(ROOT/args.current_root).resolve();baseline=(ROOT/args.baseline_root).resolve()
    report=(ROOT/args.report).resolve() if args.report else None
    audit=read(report/'progress-audit.json') if report else {}
    audits={r['stem']:r for r in audit.get('rows',[])}
    plan=read(report/'plan.json') if report else {}
    sources=read(ROOT/'output/compare/sources.json')
    previous=(ROOT/(args.previous_root or sources.get('sol',{}).get('evaluator_root','output/compare/evaluator/agent-create-sol'))).resolve()
    metric_version=sha256(Path(metrics.__file__).read_bytes()+(ROOT/'src/pmg_agent/color_metrics.py').read_bytes()).hexdigest()[:16]
    def url(path):
        if not path.is_file():
            return None
        # Historical archive ACLs may be unreadable to the local HTTP server.
        # Copy only linked files; copyfile leaves the destination's inherited ACL
        # intact instead of importing source permissions. Never alter the archive.
        if path.is_relative_to(previous):
            published = out / 'assets' / 'previous' / path.relative_to(previous)
            published.parent.mkdir(parents=True, exist_ok=True)
            if not published.is_file() or digest(published) != digest(path):
                temporary = published.with_name(published.name + '.tmp')
                shutil.copyfile(path, temporary)
                temporary.replace(published)
            path = published
        return quote(Path(os.path.relpath(path,out)).as_posix())
    def scores(reference,image):
        pair=Path(metric_version)/digest(reference)/(digest(image)+'.json')
        for cache in [out/'image-metrics'/args.metrics/pair, ROOT/'output/compare/image-metrics'/pair]:
            if cache.is_file():
                found=read(cache)
                if args.metrics=='basic' or 'dists' in found:return found
        a,b=[metrics.load(p)[0] for p in (reference,image)]
        if a.size!=b.size:raise ValueError(f'Image dimensions differ: {reference}, {image}')
        left,right=[np.asarray(im,dtype=float)/255 for im in (a,b)]
        result,_=metrics.basic_metrics(left,right)
        if args.metrics=='full':result.update(metrics.full_metrics(left,right))
        cache=out/'image-metrics'/args.metrics/pair;cache.parent.mkdir(parents=True,exist_ok=True)
        cache.write_text(json.dumps(result,allow_nan=False),encoding='utf-8');return result
    def case_data(case,reference,ref_hash,diagnostic=None):
        m=read(case/'manifest.json')
        if not m:return None
        ref=case/m['images']['reference']
        if m['input']['sha256']!=ref_hash or digest(ref)!=ref_hash:raise ValueError(f'Reference mismatch: {case}')
        run=m['run'];number=run['attempts'];attempt=case/'evidence'/f'attempt-{number}'
        evaluator=run.get('evaluator') or {};snapshot=read(attempt/'config.snapshot.json')
        card_selection=evaluator.get('card_selection') or snapshot.get('card_selection')
        if card_selection is None and (snapshot.get('judged') or evaluator.get('mode')=='open-rubric'):
            card_selection='frozen'
        usage=read(attempt/'usage.json')
        if not usage:
            top=read(case/'usage.json');usage=next((v for v in top.get('attempts',[]) if v['attempt']==number),top)
        image=case/(m['images'].get('render') or 'render.png');package=case/(m.get('pmg',{}).get('path') or f'{case.name}.sbs')
        final=image.is_file() and package.is_file();log=read(attempt/'rounds.json');chosen=m.get('delivered_round',log.get('delivered_round'))
        recorded=chosen is not None;rounds=[]
        for r in log.get('rounds',[]):
            build=r.get('build');folder=attempt/'builds'/str(build)/'evaluation'
            review=r.get('review') or read(folder/'review.json')
            rounds.append(dict(n=r['round'],build=build,img=url(attempt/(r.get('render') or f'builds/{build}/render-rgb.png')),
                               decision=review.get('decision'),stop_reason=review.get('stop_reason'),review=url(folder/'review.json'),
                               feedback=url(folder/'feedback.json')))
        if final and chosen is None:
            with Image.open(image) as im:pixels=im.convert('RGB').tobytes()
            for r in reversed(log.get('rounds',[])):
                p=attempt/(r.get('render') or f"builds/{r['build']}/render-rgb.png")
                if p.is_file():
                    with Image.open(p) as im:
                        if im.convert('RGB').tobytes()==pixels:chosen=r['round'];break
        seconds=None
        if run.get('started_at') and run.get('ended_at'):seconds=(datetime.fromisoformat(run['ended_at'])-datetime.fromisoformat(run['started_at'])).total_seconds()
        diag=dict(diagnostic or {})
        for row in diag.get('failed_calls',[]):row['link']=url(case/row['path'])
        return dict(img=url(image) if final else None,package=url(package),rounds=rounds,chosen=chosen,recorded_choice=recorded,
                    attempt=number,session_strategy=run.get('session_strategy'),card_selection=card_selection,
                    status=m['status'],visual=m['validation']['visual']['status'],
                    seconds=seconds,tokens=usage.get('tokens') or {},money=usage.get('money') or {},manifest=url(case/'manifest.json'),
                    metrics=scores(reference,image) if final else {},diagnostic=diag)
    cases=[]
    expected=[c['stem'] for c in plan.get('cases',[])] or [p.name for p in current.iterdir() if p.is_dir() and (p/'manifest.json').exists()]
    for index,stem in enumerate(sorted(expected),1):
        source=current/stem if (current/stem/'manifest.json').exists() else baseline/stem
        m=read(source/'manifest.json')
        if not m:raise ValueError(f'No reference manifest for {stem}')
        reference=source/m['images']['reference'];ref_hash=digest(reference)
        row=dict(stem=stem,reference=url(reference))
        row['baseline']=case_data(baseline/stem,reference,ref_hash)
        row['previous']=case_data(previous/stem,reference,ref_hash) if args.include_previous else None
        row['evaluator']=case_data(current/stem,reference,ref_hash,audits.get(stem))
        cases.append(row);print(f'{index}/{len(expected)} {stem}',flush=True)
    meta=dict(title=args.title,generated_at=datetime.now(timezone(timedelta(hours=8))).isoformat(),metrics=args.metrics,
              previous_label=args.previous_label,current_label=args.current_label,notes=args.note or plan.get('notes',[]),
              total=len(cases),audit={k:v for k,v in audit.items() if k!='rows'},commit=plan.get('commit'),jobs=plan.get('jobs'),
              max_trial_renders=plan.get('max_trial_renders'),model=plan.get('model'),include_previous=args.include_previous,
              audit_link=url(report/'progress-audit.json') if report else None,plan_link=url(report/'plan.json') if report else None,
              old_page=url(ROOT/'output/compare/index.html'))
    template=Path(__file__).with_suffix('.html').read_text(encoding='utf-8')
    encode=lambda d:json.dumps(d,ensure_ascii=False,allow_nan=False).replace('<',r'\u003c')
    page=template.replace('/*CASE_DATA*/[]',encode(cases)).replace('/*META_DATA*/{}',encode(meta))
    tmp=output.with_suffix('.html.tmp');tmp.write_text(page,encoding='utf-8');tmp.replace(output)
    output.with_suffix('.data.json').write_text(json.dumps(dict(meta=meta,cases=cases),ensure_ascii=False,allow_nan=False,indent=2),encoding='utf-8')
    print(output)
    return output

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--current-root',type=Path,required=True)
    parser.add_argument('--baseline-root',type=Path,default=Path('output/compare/baseline/agent-create-sol'))
    parser.add_argument('--previous-root',type=Path,help='Override the historical comparison root')
    parser.add_argument('--previous-label',default='上一轮 Evaluator')
    parser.add_argument('--current-label',default='本轮结果')
    parser.add_argument('--note',action='append',default=[],help='Experiment-specific note; repeat for multiple notes')
    parser.add_argument('--report',type=Path)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--title',default='材质交付对比')
    parser.add_argument('--metrics',choices=('basic','full'),default='basic')
    parser.add_argument('--include-previous',action=argparse.BooleanOptionalAction,default=True)
    generate(parser.parse_args())
if __name__=='__main__':main()
