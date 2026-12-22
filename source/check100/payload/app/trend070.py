"""Local, read-only 0.7.x statistics. Not attached to the single-run report."""
from datetime import datetime
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from uuid import uuid4
import compare610
from evidence068 import UID, encoded, file_bytes, natural, parse, require, stamp


def finite(value):
    return type(value) in (int, float) and 0 <= value < 1e12 and math.isfinite(value)


def read_stats(path, uid):
    doc = parse(file_bytes(path, 5*1024*1024))
    d = doc['payload']
    require(doc['format']=='microwell-stats' and doc['schema']==1
            and set(d)=={'runId','version','startedAt','state','strokes','duty','captureIssue'}
            and sha256(encoded(d)).hexdigest()==doc['sha256']
            and d['runId']==uid and re.fullmatch(UID,uid)
            and type(d['captureIssue']) is bool and not d['captureIssue']
            and d['version'] in compare610.STATS and d['state'] in ('completed','fault','stopped'))
    when=stamp(d['startedAt'])
    require(when.isoformat()==d['startedAt'] or when.isoformat(timespec='microseconds')==d['startedAt'])
    duty = d['duty']
    require(set(duty)=={'longestSec','totalSec','unconfirmed'})
    require(all(x is None for x in duty.values()) or (
            finite(duty['longestSec']) and finite(duty['totalSec'])
            and duty['longestSec']<=duty['totalSec'] and type(duty['unconfirmed']) is bool))
    rows=d['strokes']
    require(type(rows) is list and 1<=len(rows)<=10000)
    for i,s in enumerate(rows,1):
        require(set(s)=={'index','valve','start','goal','rate','accepted','sent','echo','gap','valid',
                         'raw26844','A','B','stopEcho','postStopZero','spanMs'})
        require(all(type(s[k]) is int for k in ('index','valve','start','goal','rate','valid','raw26844'))
                and s['index']==i and s['rate'] in (60,120) and 1<=s['valve']<=8
                and 0<=s['start']<=250 and 0<=s['goal']<=250 and s['start']!=s['goal']
                and (s['accepted'] is None or natural(s['accepted'],250))
                and all(type(s[k]) is bool for k in ('sent','echo','gap'))
                and all(type(s[k]) is bool or s[k] is None for k in ('stopEcho','postStopZero'))
                and (s['spanMs'] is None or finite(s['spanMs']))
                and 0<=s['raw26844']<=min(1,s['valid']) and s['valid']<=10**7
                and (not s['echo'] or s['sent']) and (not s['valid'] or s['echo'])
                and (s['postStopZero'] is None or s['stopEcho'] is True and s['goal']==0)
                and (s['stopEcho'] is None or i==len(rows) or
                     (d['version'] in compare610.AUTO_STOP and s['postStopZero'] is True and s['raw26844']==1
                      and s['accepted']==0 and s['echo'])))
        for key in ('A','B'):
            m=s[key]
            require(type(m) is list and len(m)==3 and all(type(n) is int for n in m)
                    and 0<=m[1]<=m[2]<=m[0]<=32 and (not m[0] or s['goal']==0))
        require(s['A'][0]+s['B'][0]<=min(32,s['valid']) and s['A'][1]+s['B'][1]<=s['raw26844'])
    return d


def bucket():
    return dict(targetEchoes=0, confirmed=0, incidenceDenominator=0,
                hitStrokes=0, incomplete=0, percent=None)


def totals():
    return dict(runs=0, attempts=0, targetEchoes=0, confirmed=0, hitStrokes=0,
                draw=bucket(), discharge=bucket(), toZero=bucket(),
                toZeroByRate={'60':bucket(),'120':bucket()},
                byMethod={k:dict(validPositions=0,raw26844=0,outOfRange=0,percent=None)
                          for k in ('A','B')},
                after26844=dict(stops=0,verifiedZero=0,mismatch=0,unknown=0,
                               noStop=0,known=0,percent=None),
                duty=dict(knownRuns=0,uncertainRuns=0,totalSec=None,longestSec=None))


def count(group, d):
    group['runs']+=1
    duty, measured=group['duty'],d['duty']
    if measured['unconfirmed'] is False:
        duty['knownRuns']+=1
        duty['longestSec']=max(duty['longestSec'] or 0.,measured['longestSec'])
        duty['totalSec']=round((duty['totalSec'] or 0.)+measured['totalSec'],3)
    else:
        duty['uncertainRuns']+=1
    for w in d['strokes']:
        group['attempts']+=1
        group['targetEchoes']+=int(w['echo'])
        group['confirmed']+=int(w['accepted'] is not None)
        group['hitStrokes']+=w['raw26844']
        parts=[group['draw' if w['start']<w['goal'] else 'discharge']]
        if w['goal']==0:
            parts.extend((group['toZero'],group['toZeroByRate'][str(w['rate'])]))
            if w['raw26844']:
                k=group['after26844']
                if w['stopEcho'] is None:
                    k['noStop']+=1
                else:
                    k['stops']+=1
                    reason={True:'verifiedZero',False:'mismatch',None:'unknown'}[w['postStopZero']]
                    k[reason]+=1
                    k['known']+=int(w['postStopZero'] is not None)
        # A confirmed miss requires an uninterrupted, observable stroke. A
        # positive hit is counted once even if the process subsequently aborted.
        for part in parts:
            part['targetEchoes']+=int(w['echo'])
            part['confirmed']+=int(w['accepted'] is not None)
            if w['raw26844'] or (w['accepted'] is not None and w['valid'] and not w['gap']):
                part['incidenceDenominator']+=1
                part['hitStrokes']+=w['raw26844']
            else:
                part['incomplete']+=1
        for k in ('A','B'):
            v=group['byMethod'][k]
            for name,n in zip(('validPositions','raw26844','outOfRange'),w[k]):
                v[name]+=n


def rates(group):
    def calc(part,a,b):
        part['percent']=round(100*part[a]/part[b],5) if part[b] else None
    for part in [group['draw'],group['discharge'],group['toZero'],*group['toZeroByRate'].values()]:
        calc(part,'hitStrokes','incidenceDenominator')
    for part in group['byMethod'].values():
        calc(part,'raw26844','validPositions')
    calc(group['after26844'],'verifiedZero','known')


def describe(report):
    t=report['total']
    def fraction(p,a='hitStrokes',b='incidenceDenominator'):
        return (f"{p[a]} / {p[b]}（{p['percent']:.3g}%）" if p[b] else '無有效分母')
    z=t['toZero']
    a=t['after26844']
    u=t['duty']
    lines=[f"本機 {t['runs']} 次自動流程，記錄 {t['attempts']} 次抽排嘗試，"
           f"{t['targetEchoes']} 次目標寫入有回覆，{t['confirmed']} 次核對完成。",
           f"抽液 {t['draw']['targetEchoes']} 次，排液 {t['discharge']['targetEchoes']} 次，"
           f"其中排液回零 {z['targetEchoes']} 次。以上按目標寫入有回覆計。",
           f"26844 共 {t['hitStrokes']} 個行程。回零時出現 26844 的行程占 {fraction(z)}，"
           f"另有 {z['incomplete']} 次資料不足。",
           '只納入可確認的命中或無缺漏且完成核對的行程。抽液及非回零排液另計。']
    for key,part in t['toZeroByRate'].items():
        lines.append(f"回零 {key} µL/min　{fraction(part)}，另有 {part['incomplete']} 次資料不足。")
    for key,p in t['byMethod'].items():
        name='連讀' if key=='A' else '單讀'
        lines.append(f"{key} {name}　26844 / 有效位置回覆　{fraction(p,'raw26844','validPositions')}，"
                     f"所有越界回覆共 {p['outOfRange']} 筆。")
    lines.extend(['讀法以標記的回覆為分母。排除 STOP 後、失敗後重查和零點複核。時點不同，不能據此判定原因。',
        f"回零出現 26844 後記錄到 STOP 共 {a['stops']} 次。"
        f"三輪零點核對相符占 {fraction(a,'verifiedZero','known')}，不符 {a['mismatch']} 次，"
        f"結果不明 {a['unknown']} 次。另有 {a['noStop']} 次未記錄到 STOP。",
        'V0.7.9 至 V1.0.0 的 STOP 後核對相符次數可能包含 P8 自動光電復位。請從單次報告區分，無法據此推算自行回零比例。',
        (f"幫浦單次行程最長估計 {u['longestSec']:.3f} 秒，累計 {u['totalSec']:.3f} 秒。"
         if u['knownRuns'] else '沒有可統計的幫浦運轉時間。')+f"另有 {u['uncertainRuns']} 次流程時長待核實。",
        f"統計檔損壞、缺資料或無法配對 {report['invalid']} 份。"
        f"V0.7.0 至 V{compare610.VERSION} 尚未取得統計 {report['missing']} 次（含執行中、未啟動行程或缺檔）。",
        f"舊版或其他版本 {report['otherVersions']} 次，未納入統計。"
        '本頁僅涵蓋同一帳號保留的紀錄，不代表所有實驗。'])
    if report['months']:
        lines.append('每月回零行程出現 26844 的比例（依本機時間）')
        lines.extend(f"{month}　{fraction(report['months'][month]['toZero'])}"
                     for month in sorted(report['months'], reverse=True))
    lines.append('統計無法確認物理停機、馬達溫度或實際液量，不會改變操作鎖定。')
    return lines


def export(base):
    """One bounded run at a time, no writes under the Flow workspace."""
    base=Path(base)
    root=base/'MicrowellFlow'
    runs=root/'runs'
    folder=root/'statistics'
    dest=base/'MicrowellCheck'/'Statistics'
    for p in (root,runs,folder,dest.parent,dest):
        require(not (p.is_symlink() or p.is_junction()), '統計路徑包含連結，未進行讀寫。')
    dest.mkdir(exist_ok=True,parents=True)
    report=dict(format='microwell-trends',schema=1,createdAt=datetime.now().astimezone().isoformat(),
                invalid=0, missing=0, otherVersions=0,total=totals(),months={},
                methodFields=['validPositions','raw26844','outOfRange'],
                spanMsBasis='target_echo_to_last_counted_pump_reply_before_stop')
    ids={p.name[:-11] for p in folder.glob('*.stats.json')}
    ids.update(p.name[:-14] for p in runs.glob('*.snapshot.json'))
    path=dest/('Microwell_Stats_'+datetime.now().strftime('%Y%m%d_%H%M%S')+'_'+uuid4().hex[:8]+'.json')
    tmp=path.with_suffix('.tmp')
    with tmp.open('xb') as out:
        n=0
        out.write(b'{"history":[')
        for uid in sorted(ids):
            try:
                require(re.fullmatch(UID,uid))
                origin=runs/(uid+'.snapshot.json')
                raw=file_bytes(origin,4*1024*1024)
                require(sha256(raw).hexdigest().encode('ascii')==file_bytes(origin.with_suffix('.sha256'),80))
                src=parse(raw)
                require(src['format']=='microwell-run-archive' and src['runId']==uid)
                if src['appVersion'] not in compare610.STATS:
                    report['otherVersions']+=1
                    continue
                fp=folder/(uid+'.stats.json')
                if not fp.exists():
                    report['missing']+=1
                    continue
                d=read_stats(fp,uid)
                require(d['startedAt']==src['startedAt'] and d['version']==src['appVersion'])
                month=stamp(d['startedAt']).astimezone().strftime('%Y-%m')
            except (OSError,ValueError,OverflowError,TypeError,KeyError,AttributeError,RecursionError):
                report['invalid']+=1
                continue
            if month not in report['months']:
                report['months'][month]=totals()
            count(report['months'][month],d)
            count(report['total'],d)
            if n:
                out.write(b',')
            out.write(encoded(d))
            n+=1
        for g in (report['total'],*report['months'].values()):
            rates(g)
        report['notes']=describe(report)
        out.write(b'],'+encoded(report)[1:]+b'\n')
    tmp.replace(path)
    return report,path
