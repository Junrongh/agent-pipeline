"""Audit completed or active dynamic batches from their owning artifacts."""
import argparse
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
def read(p):
    return json.loads(p.read_text(encoding='utf-8')) if p.is_file() else {}
def audit(report):
    plan=read(report/'plan.json')
    source=Path(plan.get('source_root') or (Path(plan['worktree'])/'output/versions'/plan['version']/plan.get('agent','codex')/plan.get('model','gpt-6.1-sol').split('/')[-1]))
    export=Path(plan['export']); rows=[]
    for item in plan['cases']:
        case=source/item['stem']; dest=export/item['stem']; m=read(case/'manifest.json')
        attempt=case/'evidence'/f"attempt-{m.get('run',{}).get('attempts',1)}"
        state=read(attempt/'state.json'); snap=read(attempt/'config.snapshot.json'); rounds=read(attempt/'rounds.json').get('rounds',[])
        evaluator=m.get('run',{}).get('evaluator') or {}
        card_selection=snap.get('card_selection') or evaluator.get('card_selection')
        if card_selection is None and (snap.get('judged') or evaluator.get('mode')=='open-rubric'):
            card_selection='frozen'
        calls=[{**read(p), 'id':p.parent.name, 'path':p.relative_to(case).as_posix()} for p in sorted((attempt/'calls').glob('*/call.json'))]
        builds=[read(p) for p in sorted((attempt/'builds').glob('*/build.json'))]
        raw=[read(p) for p in (attempt/'builds').glob('*/evaluation/judge/result.json')]
        feedback=[read(p) for p in (attempt/'builds').glob('*/evaluation/feedback.json')]
        missing=[]; changed=[]
        for name in ['manifest.json','render.png',f"{item['stem']}.sbs",str(attempt.relative_to(case)/'state.json'),str(attempt.relative_to(case)/'rounds.json')]:
            a,b=case/name,dest/name
            if not a.is_file() or not b.is_file():missing.append(name)
            elif sha256(a.read_bytes()).digest()!=sha256(b.read_bytes()).digest():changed.append(name)
        evaluations=[e for d in raw for e in d.get('evaluations',[])]
        final=next((r for r in rounds if r.get('build')==m.get('delivered_build')), {})
        validation={k:v.get('status') for k,v in m.get('validation',{}).items()}
        rows.append(dict(stem=item['stem'],phase=state.get('phase'),status=m.get('status'),exit_code=state.get('exit_code'),
            card_selection=card_selection,
            visual=validation.get('visual'),validation=validation,delivered_build=m.get('delivered_build'),
            final_round=m.get('final_round'),delivered_round=m.get('delivered_round'),stop_reason=(state.get('unchanged_revision',{}).get('stop_reason') or state.get('fallback',{}).get('reason') or (rounds[-1].get('stop_reason') if rounds else None)),
            delivered_review_status=final.get('review',{}).get('status'),ended_at=m.get('run',{}).get('ended_at'),errors=m.get('errors',[]),
            failed_calls=[{k:c.get(k) for k in ['id','role','action','status','exit_code','duration_seconds','error','path']} for c in calls if c.get('status') not in ('ok','reused','running')],
            failed_builds=[{k:b.get(k) for k in ['build','status','failed_step','error']} for b in builds if b.get('status') not in ('passed','running')],
            unavailable_reviews=[r['round'] for r in rounds if r.get('review',{}).get('status')!='ok'],
            dynamic_rounds=sum(f.get('selection_mode')=='dynamic' for f in feedback),
            non_dynamic_feedback=sum(f.get('selection_mode')!='dynamic' for f in feedback) if card_selection!='frozen' else 0,
            uncertain=sum(e.get('status')=='uncertain' for e in evaluations),
            missing_uncertain_cause=sum(e.get('status')=='uncertain' and e.get('uncertain_cause') not in ('dependency_blocked','evidence_insufficient') for e in evaluations),
            max_trial_renders=snap.get('max_trial_renders'),commit=snap.get('git_commit'),missing_export=missing,changed_export=changed))
    processes=[]
    try:
        import psutil
        watched={str((report/n).resolve()).lower() for n in ['batch.py','run_case.py','recover_and_summarize.py']}
        for proc in psutil.process_iter(['pid','name','cmdline','create_time']):
            try:
                args=proc.info['cmdline'] or []
                if any(str(Path(arg).resolve()).lower() in watched for arg in args if arg.endswith('.py')):
                    processes.append({k:proc.info[k] for k in ['pid','name','create_time']})
            except (psutil.Error,OSError,ValueError):pass
        process_check='ok'
    except ImportError:process_check='psutil_unavailable'
    summary=dict(checked_at=datetime.now(timezone.utc).isoformat(),total=len(rows),terminal=sum(r['phase']=='done' for r in rows),
        delivered=sum(bool(r['delivered_build']) for r in rows),visual=dict(Counter(r['visual'] for r in rows)),
        stop_reasons=dict(Counter(r['stop_reason'] for r in rows)),
        technical_delivery_failures=[r['stem'] for r in rows if r['phase']=='done' and any(r['validation'].get(k)!='passed' for k in ['files','compile','render'])],
        final_errors=[r['stem'] for r in rows if r['errors']],active_processes=processes,process_check=process_check,
        failed_calls=sum(len(r['failed_calls']) for r in rows),failed_builds=sum(len(r['failed_builds']) for r in rows),
        unavailable_reviews=sum(len(r['unavailable_reviews']) for r in rows),dynamic_rounds=sum(r['dynamic_rounds'] for r in rows),
        missing_uncertain_cause=sum(r['missing_uncertain_cause'] for r in rows),
        non_dynamic_feedback=sum(r['non_dynamic_feedback'] for r in rows),
        export_issues=[r['stem'] for r in rows if r['missing_export'] or r['changed_export']],
        wrong_trial_budget=[r['stem'] for r in rows if r['max_trial_renders'] is not None and r['max_trial_renders']!=plan.get('max_trial_renders',3)],
        wrong_commit=[r['stem'] for r in rows if r['commit'] is not None and r['commit']!=plan['commit']],rows=rows)
    out=report/'progress-audit.json';out.write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in summary.items() if k!='rows'},ensure_ascii=False,indent=2))
    return summary
if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--report',type=Path,required=True)
    audit((ROOT/parser.parse_args().report).resolve())
