"""Offline interpretation of explicitly labelled zero-return reads only.

Sequences refer to rows in the original observer windows. All relative times
are monotonic microseconds within a stroke. The time of a value is the end of
its response, not a synchronized reading of the motor or controller.
"""
VERSION = '1.0.0'
PER_STROKE = ('0.7.3', '0.7.4', '0.7.5', '0.7.6', '0.7.7', '0.7.8', '0.7.9', '0.7.10', '0.7.11', '0.7.12', '0.7.13', '0.7.14', '0.8.0', '0.8.1', '0.8.2', '0.8.3', '0.8.4', '0.8.5', VERSION)
AUTO_STOP = ('0.7.2', *PER_STROKE)
STATS = ('0.7.0', '0.7.1', *AUTO_STOP)
VERSIONS = ('0.6.10', *STATS)
MAX_GAP = 500000
LAYOUT = {
    'A': ((3, 2), (7, 2)),
    'B': ((3, 1), (4, 1), (7, 1), (8, 1)),
}
FIELDS = {3:'position', 4:'target', 7:'speed', 8:'motion'}
LABEL = {'A':'連讀', 'B':'單讀'}


def validate(w, version):
    """Restrict optional evidence to known fields. No arbitrary text is exported."""
    if 'comparison' not in w:
        return
    tags = w['comparison']
    valid = (version in VERSIONS and type(tags) is list and len(tags) <= 32
             and (not tags or (w['start'] > 0 and w['goal'] == 0)))
    previous = 0
    if valid:
        for tag in tags:
            if not (type(tag) is list and len(tag) == 2 and type(tag[0]) is int
                    and previous < tag[0] < 2**63 and tag[1] in ('A','B')):
                valid = False
                break
            previous = tag[0]
    if not valid:
        raise ValueError('比較標記與版本、行程或序號不符，請保留原始旁錄。')


def _is(f, role, reg, count):
    return bool(f and f['ok'] and f['role']==role and f['fn']==3
                and (f['reg'], f['val'])==(reg, count))


def _end(f):
    return f['start']+f['duration']


def _identity(f, role, links):
    if not _is(f,role,27,5):
        return False
    addr,baud,kind,firmware,alarm=f['words']
    return (addr==links[role]['address'] and links[role]['baudrate']==9600
            and baud==4 and kind==(512 if role=='pump' else 1) and alarm==0)


def _round(n, mode, rows, links):
    """A missing member ends this group. Never fetch a later replacement."""
    out = dict(seq=n, method=mode, position=None, target=None, speed=None, motion=None,
               positionUs=None, motionUs=None, firmwareRaw=None, alarmRaw=None,
               positionValid=False, complete=False, issue=None)
    ident = rows.get(n-1)
    if _is(ident,'pump',27,5):
        out.update(firmwareRaw=ident['words'][3], alarmRaw=ident['words'][4])
    if not _identity(ident,'pump',links):
        out['issue']='identity'
        return out
    last=ident
    for offset,(reg,count) in enumerate(LAYOUT[mode]):
        f=rows.get(n+offset)
        if not _is(f,'pump',reg,count):
            out['issue']='missing_or_invalid_reply'
            break
        if f['start']<_end(last) or _end(f)-ident['start'] >= MAX_GAP:
            out['issue']='overlapping_or_stale'
            break
        for i,word in enumerate(f['words']):
            field=FIELDS[reg+i]
            out[field]=word
            out[field+'Us']=_end(f)
        if reg==3:
            out.update(positionValid=True, positionAt=f['at'], positionTransactionUs=f['duration'],
                       raw26844=f['words'][0]==26844, outOfRange=f['words'][0]>250)
        out['lastSeq']=f['n']
        last=f
    else:
        out['complete']=True
        out['motionAfterPositionUs']=out['motionUs']-out['positionUs']
    return out


def _neighbor(left, right, rows, w, links, identities):
    """Adjacent observations only. Never treat moving samples as simultaneous."""
    if not left['complete'] or not right['complete'] or left['method']==right['method']:
        return
    dt=right['positionUs']-left['positionUs']
    if not 0 < dt < MAX_GAP or right['motionUs']-left['positionUs'] >= MAX_GAP:
        return
    # The next poll may be separated by zero or more complete valve checks.
    lo,hi=left['lastSeq']+1,right['seq']-1
    if hi<lo or hi-lo>len(rows) or (hi-lo)%2:
        return
    for i in range(lo,hi,2):
        a,b=rows.get(i),rows.get(i+1)
        if not (_identity(a,'valve',links) and a['words']==identities['valve']
                and _is(b,'valve',1,2) and b['words']==[w['valve']]*2):
            return
    for s in (left,right):
        if (rows[s['seq']-1]['words']!=identities['pump'] or s['target']!=0
                or s['speed']*60!=w['rate'] or s['motion'] not in (0,1)):
            return
    a,b=(left,right) if left['method']=='A' else (right,left)
    if a['outOfRange'] or b['outOfRange']:
        context='out_of_range'
    elif a['motion']!=b['motion']:
        context='motion_transition'
    elif a['motion']==1:
        context='moving'
    elif a['position'] == b['position'] == 0:
        context='two_stopped_zero_reports'
    else:
        context='off_target'
    return dict(firstSeq=left['seq'], secondSeq=right['seq'], order=left['method']+right['method'],
                positionGapUs=dt, positionDeltaBminusA=None if context=='out_of_range'
                else b['position']-a['position'], context=context)


def inspect(w, frames, data):
    """Only the retained, pre-STOP portion after the verified discharge write."""
    links=data['links']
    result=dict(rounds=[], neighbors=[], excluded=[], issue=None)
    tags=w['comparison']
    cut=next((i for i,f in enumerate(frames) if f['stop']),len(frames))
    before=frames[:cut]
    writes=[f for f in before if f['fn']==6]
    if (data['captureIssue'] or len(writes)!=2
            or [f['n'] for f in writes] != [s for s in w['writes']
                                           if cut==len(frames) or s<frames[cut]['n']]
            or any(not f['ok'] or f['role']!='pump' for f in writes)
            or [(f['reg'],f['val']) for f in writes] != [(7,w['rate']//60),(4,0)]):
        result['issue']='capture_or_command_mismatch'
        return result
    identities={}
    for role in ('pump','valve'):
        f=next((f for f in before if _identity(f,role,links)),None)
        if f is None:
            result['issue']='missing_identity'
            return result
        identities[role]=f['words']
    # Use only the suffix if part of the stroke was discarded. A hidden
    # command was already ruled out using the complete observer write index.
    head_end=writes[-1]['n']
    if w['transactions']>len(frames):
        head_end=max(head_end,w['tail'][0]['seq']-1)
    kept=[f for f in before if f['n']>head_end]
    rows={f['n']:f for f in kept}
    rounds=result['rounds']
    prev=None
    for seq,mode in tags:
        if seq not in rows:
            result['excluded'].append(seq)
            prev=None
            continue
        group=_round(seq,mode,rows,links)
        rounds.append(group)
        if prev:
            pair=_neighbor(prev,group,rows,w,links,identities)
            if pair:
                result['neighbors'].append(pair)
        prev=group
    if result['excluded']:
        result['issue']='markers_outside_retained_pre_stop'
    # A late/failed reply cannot seed a new comparison, even if a later
    # retry uses exactly the singleton request layout used in method B.
    invalid=next((f['n'] for f in before if (not f['ok']
        or (f['reg']==27 and f['val']==5 and f['words']!=identities[f['role']])
        or (_is(f,'valve',1,2) and f['words']!=[w['valve']]*2))),None)
    if invalid is not None:
        result['neighbors']=[p for p in result['neighbors'] if p['secondSeq']<invalid]
        for g in rounds:
            if g['seq']>=invalid:
                g.update(positionValid=False,complete=False,issue='reply_failure_or_recheck')
        result['issue']='failed_transaction_or_changed_device'
    if w['errors']>sum(not f['ok'] for f in frames):
        result.update(neighbors=[], issue='missing_error_record')
        for g in rounds:
            g.update(positionValid=False,complete=False,issue='missing_error_record')
    if any(a['start']+a['duration']>b['start'] for a,b in zip(before,before[1:])):
        result['neighbors']=[]
        result['issue']='nonmonotonic_timing'
    elif cut<len(frames):
        stop=frames[cut]
        for g in rounds:
            if (g['positionValid'] and g['outOfRange']
                    and stop['start']>=_end(rows[g['lastSeq']])):
                g['positionToStopRequestUs']=stop['start']-g['positionUs']
                if g['complete']:
                    g['motionToStopRequestUs']=stop['start']-g['motionUs']
    return result


def summary(data, findings):
    by_mode={k:dict(marked=0,validPositions=0,complete=0,outOfRange=0,raw26844=0)
             for k in LAYOUT}
    out=dict(schema=1, labels=LABEL, byMethod=by_mode, hits=[], neighborCount=0,
             stoppedZeroNeighborCount=0, status='insufficient', hitMethods=[],
             evidenceWindows=0, timeBasis='response_end_us_within_stroke',
             simultaneous=False, maxPositionGapUsExclusive=MAX_GAP)
    for f in findings:
        c=f.get('comparison')
        if not c:
            continue
        out['evidenceWindows']+=1
        out['neighborCount']+=len(c['neighbors'])
        out['stoppedZeroNeighborCount']+=sum(
                p['context']=='two_stopped_zero_reports' for p in c['neighbors'])
        for r in c['rounds']:
            counter=by_mode[r['method']]
            counter['marked']+=1
            if not r['positionValid']:
                continue
            counter['validPositions']+=1
            counter['complete']+=int(r['complete'])
            counter['outOfRange']+=int(r['outOfRange'])
            if r['raw26844']:
                counter['raw26844']+=1
                out['hits'].append(dict(stroke=f['index'],port=f['port'],rate=f['rate'],
                    seq=r['seq'],method=r['method'],positionUs=r['positionUs'],
                    target=r['target'],speed=r['speed'],firmwareRaw=r['firmwareRaw'],
                    complete=r['complete'],motion=r['motion'],stopSeq=f['stopSeq'],
                    stopEcho=f['stopEcho']))
    methods=out['hitMethods']=[k for k in LAYOUT if by_mode[k]['raw26844']]
    classified={h['seq'] for h in out['hits']}
    out['outsideComparison']=[dict(seq=f['anomaly']['seq'],stroke=f['index'])
            for f in findings if f.get('anomaly',{}).get('position')==26844
            and f['anomaly']['seq'] not in classified]
    if methods:
        out['status']='observed'
    elif out['neighborCount']:
        out['status']='not_observed_in_marked_reads'
    return out


def describe(comparison):
    c=comparison
    methods=c['hitMethods']
    if methods:
        title='26844 越界回報出現在'+'、'.join(LABEL[k] for k in methods)
    elif c['outsideComparison']:
        title='在比較範圍外讀到 26844，未歸入單讀或連讀'
    elif c['neighborCount']:
        title='本次標記的回讀中未見 26844'
    else:
        title='單讀與連讀的比較資料不足'
    a,b=c['byMethod']['A'],c['byMethod']['B']
    lines=[f"排液回零有 {a['validPositions']} 筆連讀、{b['validPositions']} 筆單讀位置回覆，"
           f"同行程內相鄰且完整的組合共 {c['neighborCount']} 組。"]
    if methods:
        detail=f"26844 出現次數為連讀 {a['raw26844']} 次、單讀 {b['raw26844']} 次。"
        if any(not hit['complete'] for hit in c['hits']):
            detail+='部分越界回覆缺少同輪資料，未套用前後輪的運動旗標。'
        lines.append(detail)
        if c['outsideComparison']:
            lines.append('另在比較範圍外讀到 26844，未計入以上次數。')
    if not c['neighborCount']:
        lines.append('缺少同一次排液的相鄰完整讀值，無法比較兩種讀法。')
    lines.append('只統計有標記且在 STOP 前的回覆。取樣時間不同，無法單憑差異判定原因或排除異常。')
    return title,lines
