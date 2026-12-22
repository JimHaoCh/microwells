"""Offline interpreter for local Microwell Flow logs. No device or controller imports.
Nothing returned by this module is an authorization to move hardware.
"""
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
from uuid import uuid4
import compare610

UID = r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'
BAD = '紀錄不完整或格式不符，無法判斷。請選擇 Flow 匯出的原始 JSON。'
MAX = 16 * 1024 * 1024


def require(ok, msg=BAD):
    if not ok:
        raise ValueError(msg)


def natural(x, high=2**63-1):
    return type(x) is int and 0 <= x <= high


def encoded(x):
    return json.dumps(x, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(',', ':')).encode('utf-8')


def _unique(items):
    out = dict(items)
    require(len(items) == len(out))
    return out


def parse(raw):
    d = json.loads(raw, object_pairs_hook=_unique)
    require(type(d) is dict)
    return d


def file_bytes(p, limit=MAX):
    require(not p.is_symlink() and p.is_file())
    with p.open('rb') as f:
        b = f.read(limit+1)
    require(0 < len(b) <= limit, '檔案過大或空白，請改選該次行程的 observe.json。')
    return b


def stamp(x):
    require(type(x) is str and len(x) <= 40)
    t = datetime.fromisoformat(x)
    require(t.tzinfo is not None and 2000 <= t.year <= 2100)
    return t


def connections(h):
    result = {}
    for k in ('pump','valve'):
        link = h[k]
        require(re.fullmatch('COM[1-9][0-9]{0,4}',link['port'],flags=re.I)
                and natural(link['address'],247) and link['address'] not in (0,127)
                and natural(link['baudrate'],115200) and link['baudrate'] >= 1200)
        result[k] = {f:link[f] for f in ('port','address','baudrate')}
    require(result['pump']['port'].upper() != result['valve']['port'].upper(),
            '本工具需雙 USB 的獨立 COM 埠紀錄，未判定目標解除。')
    return result


def row_check(r, extended):
    keys = {'seq','txAt','endAt','elapsedUs','port','txHex','rxHex','result'}
    if extended:
        keys.add('us')
        require(natural(r['us']))
    require(r.keys() in (keys, keys|{'requestHex'}))
    for name in ('txHex','rxHex','requestHex'):
        val = r.get(name,'')
        if name == 'txHex' and val is None:
            continue
        require(type(val) is str and len(val) <= (764 if name=='rxHex' else 23)
                and (not val or re.fullmatch(r'[0-9A-F]{2}(?: [0-9A-F]{2})*',val)))
    require(natural(r['seq']) and r['seq'] > 0 and natural(r['elapsedUs'])
            and re.fullmatch('[a-zA-Z_][a-zA-Z0-9_]{0,63}', r['result']))
    stamp(r['txAt'])
    stamp(r['endAt'])


def crc(data):
    x = 65535
    for byte in data:
        x ^= byte
        for _ in range(8):
            x = (x >> 1) ^ (0xA001 if x & 1 else 0)
    return x


def decode(r, links, extended=False):
    row_check(r, extended)
    role = next((k for k,v in links.items() if v['port'].upper()==r['port'].upper()),None)
    require(role is not None)
    tx = bytes.fromhex(r.get('requestHex') or r['txHex'] or '')
    rx = bytes.fromhex(r['rxHex'])
    valid = (len(tx)==8 and tx[0]==links[role]['address'] and tx[1] in (3,6) and crc(tx)==0)
    reg, value = int.from_bytes(tx[2:4],'big'), int.from_bytes(tx[4:6],'big')
    fn = tx[1] if valid else None
    complete = valid and 'requestHex' not in r and r['txHex'] is not None
    ok = (complete and r['result']=='ok' and len(rx)>=5 and crc(rx)==0
          and rx[:2]==tx[:2] and ((fn==6 and rx==tx)
                or (fn==3 and 0 < value <= 125 and rx[2]==value*2 and len(rx)==5+2*value)))
    words = [int.from_bytes(rx[i:i+2],'big') for i in range(3,len(rx)-2,2)] if ok and fn==3 else []
    return dict(n=r['seq'], role=role, reg=reg, val=value, fn=fn, ok=ok, words=words,
                at=r['endAt'], start=r.get('us'), duration=r['elapsedUs'],
                stop=role=='pump' and fn==6 and reg==8 and value==0)


def _is(x, role, reg, count):
    return (x['ok'] and x['role']==role and x['fn']==3 and x['reg']==reg and x['val']==count)


def _identity(x, role, links):
    if not _is(x,role,27,5):
        return False
    addr,baud,kind,firmware,alarm=x['words']
    return (addr==links[role]['address'] and baud==4 and links[role]['baudrate']==9600
            and kind in ((512,) if role=='pump' else (1,8)) and alarm==0)


def samples(frames,links):
    """Pair adjacent reads only. Never bridge a gap, a STOP or a partial reply."""
    out=[]
    for i,f in enumerate(frames):
        if _is(f,'pump',3,2):
            if i+1>=len(frames) or not _is(frames[i+1],'pump',7,2):
                continue
            pos,tgt=f['words']
            sp,mv=frames[i+1]['words']
            j=i+1
        elif _is(f,'pump',3,1):
            if i+3>=len(frames) or not all(_is(frames[i+n],'pump',reg,1)
                     for n,reg in enumerate((4,7,8),1)):
                continue
            pos,tgt,sp,mv=[x['words'][0] for x in frames[i:i+4]]
            j=i+3
        else:
            continue
        if frames[j]['n']-f['n']!=j-i:
            continue
        ident=i>0 and _identity(frames[i-1],'pump',links) and frames[i-1]['n']==f['n']-1
        valve=None
        if (j+2<len(frames) and frames[j+2]['n']==frames[j]['n']+2
                and _identity(frames[j+1],'valve',links) and _is(frames[j+2],'valve',1,2)):
            valve=frames[j+2]['words']
        out.append(dict(seq=f['n'],last=frames[j]['n'],position=pos,target=tgt,speed=sp,
                        motion=mv,time=f['at'],identity=ident,valve=valve))
    return out


def _value(s):
    return f"{s['position']}／{s['target']}"


def zero_interval(w, before, pre, data, comparison=None):
    """One observation per automatic discharge, never splicing gaps or STOP.

    An archive supplies just the retained suffix and wall times. A full
    observer window supplies the monotonic clock. A request width is not
    enough to assign the request to a deliberately tagged A/B comparison.
    """
    if w:
        if w['goal'] or not w['start'] or data['captureIssue'] or w['errors']:
            return
        idx, port, rate = w['index'], w['valve'], w['rate']
        if comparison and comparison['issue']:
            return
        if w['transactions'] > len(w['head'])+len(w['tail']):
            # Never join an initial zero in the header to the retained suffix.
            if any(_is(x,'pump',3,n) and x['words'][0] in (0,26844)
                   for x in (decode(row,data['links'],True) for row in w['head']) for n in (1,2)):
                return
            clipped=True
        else:
            clipped=False
    else:
        if 'discharge' not in data:
            return
        idx, port, rate = data['discharge']
        clipped=True
    reads=[x for x in before if _is(x,'pump',3,1) or _is(x,'pump',3,2)]
    hit=next((f for f in reads if f['words'][0]>250),None)
    if not hit or hit['words'][0]!=26844 or (hit['val']==2 and hit['words'][1]!=0):
        return
    prior=[x for x in reads if x['n']<hit['n']]
    first=next((x for x in prior if x['words'][0]==0),None)
    if not first or clipped and not any(x['n']<first['n'] for x in prior):
        return
    zeros=[f for f in prior if f['n']>=first['n']]
    paired={s['seq']:s for s in pre}
    if any(not (f['n'] in paired and paired[f['n']]['identity']
                and paired[f['n']]['position']==paired[f['n']]['target']==0
                and paired[f['n']]['speed']*60==rate
                and paired[f['n']]['motion'] in (0,1)) for f in zeros):
        return
    segment=[f for f in before if first['n']-1<=f['n']<=hit['n']]
    if len(segment)!=hit['n']-first['n']+2 or any(not x['ok'] or x['fn']!=3 for x in segment):
        return
    # Require a matching device identity, alarm clear and the original route.
    if not _identity(segment[-2],'pump',data['links']):
        return
    for name in ('pump','valve'):
        ids=[x for x in segment if x['role']==name and x['reg']==27]
        if (len({tuple(x['words']) for x in ids})>1 or
                any(not _identity(x,name,data['links']) for x in ids)):
            return
    if any(x['role']=='valve' and not (_identity(x,'valve',data['links']) or
            _is(x,'valve',1,2) and x['words']==[port,port]) for x in segment):
        return
    if w:
        def end(f):
            return f['start']+f['duration']
        if any(end(a)>b['start'] for a,b in zip(segment,segment[1:])):
            return
    else:
        origin=stamp(first['at'])
        def end(f):
            return round((stamp(f['at'])-origin).total_seconds()*1e6)
        if any(end(a)>end(b) for a,b in zip(segment,segment[1:])):
            return
    points=zeros+[hit]
    if not all(0<end(b)-end(a)<500000 for a,b in zip(points,points[1:])):
        return
    tags={r['seq']:r['method'] for r in (comparison or {}).get('rounds',[])
          if r['positionValid']}
    return dict(stroke=idx,port=port,rateUlMin=rate,zeroSeq=first['n'],hitSeq=hit['n'],
                zeroReadings=len(zeros),zeroMethod=tags.get(first['n']),hitMethod=tags.get(hit['n']),
                zeroWords=first['val'],hitWords=hit['val'],retainedSuffixOnly=clipped,
                elapsedUs=end(hit)-end(first),
                timeBasis='monotonic_response_end' if w else 'archive_response_end_utc')


def timing_line(t):
    reading={1:'單讀',2:'連讀'}
    def name(prefix):
        code=t[prefix+'Method']
        return (code+' ' if code else '')+reading[t[prefix+'Words']]
    return (f"第 {t['stroke']} 行程　P{t['port']}　{t['rateUlMin']} µL/min　"
            f"保留紀錄中首次位置 0（{name('zero')}）至首次 26844（{name('hit')}）"
            f"相隔 {t['elapsedUs']/1000:,.3f} ms，連續 {t['zeroReadings']} 輪 0／0。")


def _verify(w, frames, pre, data):
    """Evidence of a *register change* on a retained, confirmed automatic draw.
    The three pairs need an immediately preceding near sample, no new write or
    lost frame and the runner's own successful terminal check. No inference
    about mechanical position, firmware internals or subsequent behavior.
    """
    goal=w['goal']
    if (len(pre)<4 or data['captureIssue'] or w['errors'] or w['start']!=0 or not goal
            or w['accepted'] is None or w['accepted']==goal or data['tolerance'] not in (2,3)):
        return False
    a=w['accepted']
    prior=pre[-4]
    if not (0 < a <= 250 and 0 < abs(a-goal)<=data['tolerance'] and prior['target']==goal
            and 0 < prior['position'] <= a and 0 < goal-prior['position']<=3
            and prior['motion'] in (0,1) and prior['identity'] and prior['speed']*60==w['rate']
            and (prior['motion']==1 or prior['position']==a)):
        return False
    if not all(s['position']==s['target']==a and s['motion']==0 and s['identity']
               and s['speed']*60==w['rate'] and s['valve']==[w['valve']]*2 for s in pre[-3:]):
        return False
    writes=[f for f in frames if f['fn']!=3]
    if (not all(f['ok'] for f in frames)
            or [f['n'] for f in writes]!=w['writes'] or len(writes)!=2
            or [(f['role'],f['fn'],f['reg'],f['val']) for f in writes]!=
                  [('pump',6,7,w['rate']//60),('pump',6,4,goal)]
            or writes[-1]['n'] >= prior['seq'] or frames[-1]['n']!=pre[-1]['last']+2):
        return False
    end=[f for f in frames if f['n']>=prior['seq']-1]
    if not end or end[-1]['n']-end[0]['n']+1!=len(end):
        return False
    if any(a['start']+a['duration']>b['start'] for a,b in zip(frames,frames[1:])):
        return False
    if any(f['reg']==27 and not _identity(f,f['role'],data['links']) for f in frames):
        return False
    for role in ('pump','valve'):
        if len({tuple(f['words']) for f in frames if f['role']==role and f['reg']==27})!=1:
            return False
    if any(f['role']=='valve' and f['reg']==1 and f['words']!=[w['valve']]*2 for f in frames):
        return False
    elapsed={f['n']:f['start']+f['duration'] for f in end}
    stamps=[elapsed[x['seq']] for x in pre[-4:]]
    if any(not 0 < b-a <= 500000 for a,b in zip(stamps,stamps[1:])):
        return False
    first=next(f for f in end if f['n']==pre[-3]['seq']-1)
    return end[-1]['start']+end[-1]['duration']-first['start']<=750000


def _home(f):
    return f['role']=='pump' and f['fn']==6 and f['reg']==4 and f['val']==0xffff


def inspect_window(w, rows, data):
    legacy = w is None
    links=data['links']
    frames=[decode(r,links,not legacy) for r in rows]
    require(all(a['n']<b['n'] for a,b in zip(frames,frames[1:])))
    cut=next((i for i,f in enumerate(frames) if f['stop']),len(frames))
    # Do not mix passive STOP checks and observations after a home command.
    # Either command may already have left the bounded observer suffix.
    homes=[i for i,f in enumerate(frames) if _home(f)] if data.get('version') in ('0.7.9','0.7.10','0.7.11','0.7.12','0.7.13','0.7.14','0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0') else []
    first=homes[0] if homes else len(frames)
    post=samples(frames[cut+1:first],links)
    before=frames[:min(cut,first)]
    # Never treat post-command verification of the start point as a stroke.
    targets=[i for i,f in enumerate(before) if f['role']=='pump' and f['fn']==6 and f['reg']==4]
    if targets:
        before=before[targets[-1]+1:]
    elif not legacy:
        before=[]
    if not legacy and w['transactions']>len(rows):
        before=[f for f in before if f['n']>=w['tail'][0]['seq']]
    pre=samples(before,links)
    result=dict(index=w['index'] if w else None, port=w['valve'] if w else None,
                goal=w['goal'] if w else None,rate=w['rate'] if w else None,
                stopSeq=frames[cut]['n'] if cut<len(frames) else None,
                stopEcho=frames[cut]['ok'] if cut<len(frames) else None,
                invalid=[f['n'] for f in frames if not f['ok']],
                preStop=pre[-8:], postStop=post[-8:], code='unknown', message='缺少足夠的成對回讀。')
    # Include actual empty FC03 replies only. A truncated response, delayed
    # frame, malformed CRC or unsent request is not a silent exchange.
    if (data.get('version') in ('0.7.7','0.7.8','0.7.9','0.7.10','0.7.11','0.7.12','0.7.13','0.7.14','0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0')
            and (('discharge' in data) if legacy else (w['start']>0 and w['goal']==0))):
        current={x['n'] for x in before}
        silent=[dict(seq=f['n'],register=f['reg'],count=f['val'],elapsedUs=f['duration'])
                for f,r in zip(frames,rows)
                if f['n'] in current and f['role']=='pump' and f['fn']==3
                and (f['reg'],f['val']) in ((3,1),(4,1),(7,1),(8,1),(3,2),(7,2))
                and r['txHex'] and 'requestHex' not in r and r['rxHex']==''
                and r['result']=='NoResponse']
        if silent:
            result['silentReads']=silent
            # Only associate with a STOP if the sole intervening request
            # is a valid, consecutive three-word pump identity read.
            if (cut>=2 and cut<len(frames) and silent[-1]['seq']==frames[cut]['n']-2
                    and frames[cut-1]['n']==frames[cut]['n']-1
                    and _is(frames[cut-1],'pump',27,3)
                    and frames[cut-1]['words']==[links['pump']['address'],4,512]):
                result['silentBeforeStop']=silent[-1]['seq']
    if pre:
        s=pre[-1]
        anomalies=[x for x in pre if max(x['position'],x['target'])>250]
        goal=w['goal'] if w else data.get('goal')
        near=next((x for x in reversed(pre) if x['target']==goal and
                   0<abs(x['position']-goal)<=3 and x['position']<=250),None)
        if near:
            result['lastNear']=near
        if anomalies:
            x=anomalies[-1]
            result.update(code='out_of_range',anomaly=x,
                message=f"第 {x['seq']} 筆位置／目標原始值 {_value(x)} 越界，運動旗標 {x['motion']}。")
        elif not legacy and _verify(w,frames,pre,data):
            result.update(code='target_changed', evidenceSeq=[s['seq'] for s in pre[-4:]],
                message=f"回讀目標由 {goal} 改為 {s['position']}，連續三組 {_value(s)}、運動旗標 0，期間無其他寫入。")
        elif s['position']==s['target']==goal and s['motion']==0:
            result.update(code='at_goal',message=f"回讀 {_value(s)}、運動旗標 0，已讀到原目標。")
        elif s['position']!=s['target'] and s['target']==goal:
            state={0:'回報停止',1:'仍回報運動'}.get(s['motion'],'運動狀態未知')
            result.update(code='held' if s['motion']==0 else 'still_moving' if s['motion']==1 else 'unknown',
                message=f"最後一組 {_value(s)}，{state}，原目標仍在。")
        else:
            result.update(message=f"最後一組 {_value(s)}、運動旗標 {s['motion']}，無法判定原目標自行解除。")
    # A split position 3/4 can itself trigger a stop before 7/8 is read.
    # Never borrow motion from the previous sample in that case.
    for i,f in enumerate(before):
        if not _is(f,'pump',3,1) and not _is(f,'pump',3,2):
            continue
        if any(s['seq']==f['n'] for s in pre):
            continue
        p=f['words'][0]
        t=f['words'][1] if len(f['words'])==2 else None
        if (t is None and i+1<len(before) and before[i+1]['n']==f['n']+1
                and _is(before[i+1],'pump',4,1)):
            t=before[i+1]['words'][0]
        if p>250 or (t is not None and t>250):
            result.update(code='out_of_range',anomaly=dict(seq=f['n'],position=p,target=t,motion=None),
                message=f"第 {f['n']} 筆原始值 {p}／{t if t is not None else '未知'} 越界，缺少同組運動回讀。")
        elif (not pre or f['n']>pre[-1]['seq']) and result['code']!='out_of_range':
            result.update(code='unknown',message='末筆位置缺少同組運動回讀，無法判定。')
    if result.get('lastNear') and result['code'] in ('at_goal','target_changed'):
        result['message']=f"曾讀到 {_value(result['lastNear'])}。"+result['message']
    if result['stopSeq'] is not None:
        result['message']+=f" 第 {result['stopSeq']} 筆為 STOP 請求。"
        if post:
            s=post[-1]
            result['message']+=f" STOP 後另有 {len(post)} 組，末筆 {_value(s)}、運動旗標 {s['motion']}。"
        else:
            result['message']+=' STOP 後沒有完整的位置與運動配對。'
    if result['stopSeq'] is not None and not result['stopEcho']:
        result['message']+=' STOP 回覆未確認。'
    if homes:
        # Report the raw write separately from Flow's synchronized event.
        result['homeWrites']=[dict(seq=frames[i]['n'],echo=frames[i]['ok']) for i in homes]
        suffix=frames[homes[-1]+1:]
        end=next((j for j,f in enumerate(suffix) if f['fn']==6),len(suffix))
        result['postHome']=samples(suffix[:end],links)[-8:]
        result['message']+=f" 第 {frames[homes[-1]]['n']} 筆為光電復位請求。"
        if result['postHome']:
            s=result['postHome'][-1]
            result['message']+=f" 復位請求後末筆 {_value(s)}、運動旗標 {s['motion']}。"
        result['message']+=' 指令或片段回讀無法確認復位成功或實際排液量。'
    if result['invalid']:
        result['message']+=f" 失敗或不完整的通訊共 {len(result['invalid'])} 筆。"
    if result.get('silentReads'):
        missed=result['silentReads'][-1]
        result['message']+=(f" 幫浦唯讀查詢逾時無回覆共 {len(result['silentReads'])} 筆，"
                           f"末筆 #{missed['seq']}，起始 0x{missed['register']:04X}，"
                           f"{missed['count']} 字，耗時 {missed['elapsedUs']/1000:.1f} ms。")
    if w and w.get('comparison'):
        result['comparison']=compare610.inspect(w,frames,data)
    timing=zero_interval(w,before,pre,data,result.get('comparison'))
    if timing:
        result['zeroTiming']=timing
    return result


def base_check(d):
    require(re.fullmatch(UID,d['runId']) and
            (d['version'] in compare610.STATS or re.fullmatch(r'0\.6\.\d{1,2}',d['version'])))
    require(d['state'] in ('stopped','fault','completed'))
    stamp(d['startedAt'])
    require(d['links']==connections(d['links']))


def archive_findings(data):
    """A retained terminal suffix can span multiple STOPs and later commands.
    Only the very last group can use the terminal port, rate and stroke number.
    Earlier groups remain unlabelled, with their own pre/post-STOP boundary.
    """
    rows=data['terminal']
    if data['version'] not in compare610.PER_STROKE:
        return [inspect_window(None,rows,data)]
    results=[]
    start,stopped,prev=0,False,0
    for i,row in enumerate(rows):
        frame=decode(row,data['links'])
        require(frame['n']>prev)
        prev=frame['n']
        home=data['version'] in ('0.7.9','0.7.10','0.7.11','0.7.12','0.7.13','0.7.14','0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0') and _home(frame)
        if stopped and frame['fn']==6 and not home:
            results.append(inspect_window(None,rows[start:i],{'links':data['links'],'version':data['version']}))
            start,stopped=i,False
        stopped=stopped or frame['stop'] or home
    results.append(inspect_window(None,rows[start:],data))
    return results


def observation(doc):
    require(doc['schema']==1)
    d=doc['payload']
    require(sha256(encoded(d)).hexdigest()==doc['sha256'],
            '旁錄檔核對失敗。請保留原檔，可另選 Flow 的匯出 JSON。')
    require(set(d)=={'runId','version','startedAt','savedAt','state','links','strokes',
                     'captureIssue','windows','tolerance','terminal'})
    base_check(d)
    stamp(d['savedAt'])
    require(type(d['captureIssue']) is bool and natural(d['strokes'],1000000)
            and type(d['tolerance']) is int and d['tolerance'] in (0,2,3)
            and 0<len(d['windows'])==min(48,d['strokes']) and len(d['terminal'])<=128)
    terminal={}
    for r in d['terminal']:
        decode(r,d['links'])
        require(not terminal or r['seq']==max(terminal)+1)
        terminal[r['seq']]=r
    out=[]
    last=0
    for idx,w in enumerate(d['windows'], d['strokes']-len(d['windows'])+1):
        keys={'index','start','goal','rate','valve','accepted','writes','errors',
              'transactions','head','tail'}
        require(set(w) in (keys,keys|{'comparison'}))
        require(natural(w['index']) and w['index']==idx and natural(w['start'],250)
                and natural(w['goal'],250) and natural(w['valve'],8) and w['valve']>0
                and natural(w['rate']) and w['rate'] in (60,120)
                and (w['accepted'] is None or natural(w['accepted'],250))
                and natural(w['errors']) and natural(w['transactions'])
                and type(w['writes']) is list and len(w['writes'])<=16 and all(map(natural,w['writes'])))
        tx=w['transactions']
        compare610.validate(w,d['version'])
        require(len(w['head'])==min(tx,16) and len(w['tail'])==min(max(tx-16,0),224))
        rows=w['head']+w['tail']
        for r in rows:
            if r['seq'] in terminal:
                require({k:v for k,v in r.items() if k!='us'}==terminal[r['seq']],
                        '旁錄與結尾通訊不符，無法判斷。')
        if rows:
            require(rows[0]['seq']>last)
            last=rows[-1]['seq']
        for part in (w['head'],w['tail']):
            require(all(b['seq']==a['seq']+1 for a,b in zip(part,part[1:])))
        if rows and not d['captureIssue']:
            require(last-rows[0]['seq']+1==tx)
        out.append(inspect_window(w,rows,d))
    return d,out


def extract_archive(doc):
    # Strict allow-list. Do not forward experiment, profile, sample or USB metadata.
    s=doc.get('summary')
    require(type(s) is dict and s.get('state') in ('completed','stopped','fault'),
            '這次執行尚無結尾紀錄。若流程還在進行，請等它結束後再按「讀取最新」。')
    d=dict(runId=doc['runId'],version=doc['appVersion'],startedAt=doc['startedAt'],state=s['state'],
           links=connections(doc['projectSnapshot']['hardware']),terminal=s.get('wireTrace',[]),
           goal=s.get('requestedTargetUl'), retry=None)
    base_check(d)
    require(d['goal'] is None or natural(d['goal'],250))
    port,idx,rate=s.get('interruptedPort'),s.get('strokeIndex'),s.get('requestedRateUlMin')
    if (s.get('interruptedMotion')=='dispense' and d['goal']==0
            and natural(port,8) and port and natural(idx,10000) and idx
            and type(rate) in (int,float) and rate in (60,120)):
        d['discharge']=[idx,port,int(rate)]
    require(type(d['terminal']) is list and 0<len(d['terminal'])<=128,
            '這份舊紀錄沒有通訊末段。請改選該次旁錄檔或完整的 Flow JSON。')
    retry=s.get('lastPumpReadRetry') or {}
    check=s.get('pumpEndpointCheck') or {}
    if (retry and retry.get('strokeIndex')==check.get('strokeIndex')
            and retry.get('targetUl')==check.get('targetUl') and retry.get('port')==check.get('port')
            and retry.get('reason')==check.get('reason')=='verified_after_retry' and retry.get('freshRead') is True
            and check.get('motion')==0 and check.get('positionUl')==check.get('targetUl')):
        fields = [retry['port'],retry['positionUl'],retry['targetUl'],check['positionUl'],check['motion']]
        require(all(natural(v,250) for v in fields) and 1<=fields[0]<=8)
        d['retry']=fields
    return d


def _startup_review(doc, r):
    """Check the historical, read-only receipt without authorizing any motion."""
    s,port=doc['summary'],r['valvePort']
    require(doc['appVersion'] in ('0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0') and s['state']=='fault'
            and len(doc['recoveryEvents'])==1 and r['appVersion'] in ('0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0')
            and r['appVersion']>=doc['appVersion']
            and r['wiring']=='isolated' and r['resumed'] is False
            and r['originalAvailable'] is True and r['connectionChanged'] is False
            and r['changeConfirmed'] is False
            and s.get('scheduleOutcome')=='ended_unverified'
            and r['kind']=='recovery_verified' and r['runId']==doc['runId']
            and r['verification']=='startup-readonly-6' and natural(port,8) and port
            and natural(s['interruptedPort'],8) and port==s['interruptedPort']
            and r['automatic'] is True and r['operatorConfirmed'] is False
            and r['physicalStopConfirmed'] is False and r['volumeConfirmed'] is False
            and natural(r['pumpPositionUl'],0) and natural(r['deviceWrites'],0)
            and natural(r['samples'],6) and r['samples']==6
            and type(r['rounds']) is list and len(r['rounds'])==6)
    when=stamp(r['time'])
    last=stamp(s['endedAt'])
    require(last>=stamp(doc['startedAt']))
    ids=doc['deviceIdentities']
    require(encoded(ids['pump'])==b'[128,4,512,256,0]' and encoded(ids['valve'])==b'[128,4,1,256,0]')
    speed=r['rounds'][0]['speedRaw']
    require(natural(speed,2) and speed and speed*60==s['requestedRateUlMin'])
    for row in r['rounds']:
        t=stamp(row['at'])
        require(last<=t<=when and encoded(row['pump'])==encoded(ids['pump'])
                and encoded(row['valve'])==encoded(ids['valve'])
                and natural(row['valvePort'],8) and row['valvePort']==port
                and natural(row['valveTarget'],8) and row['valveTarget']==port
                and natural(row['positionRaw'],0) and natural(row['targetRaw'],0)
                and natural(row['motion'],0) and natural(row['speedRaw'],2) and row['speedRaw']==speed
                and encoded(row['singles'])==encoded([0,0,speed,0]))
        last=t
    return dict(time=when.isoformat(),port=port,automatic=True,samples=6,deviceWrites=0,
                verification='startup-readonly-6',physicalStopConfirmed=False,volumeConfirmed=False)


def _guided_home(doc, rows):
    """Only a complete, ordered P8 service history is labelled as guided homing."""
    try:
        s=doc['summary']
        port=s['interruptedPort']
        require(doc['appVersion'] in ('0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0')
                and s['state']=='fault' and s['interruptedMotion']=='dispense'
                and s['positionAnomaly']['raw']==26844 and natural(port,7) and port
                and s['stopAcknowledged'] is True and not s.get('stopWritePrevented')
                and len(rows)==6 and rows[-1]['valvePort']==8)
        route,selected,intent,readback,review,final=rows
        require([e['kind'] for e in rows]==['p8_selection_intent','p8_selection_verified',
            'service_intent','service_readback','service_operator_review','recovery_verified'])
        last=stamp(s['endedAt'])
        for e in rows:
            require(e['runId']==doc['runId'] and stamp(e['time'])>=last)
            last=stamp(e['time'])
        require(re.fullmatch('[0-9a-f]{64}',route['intentSHA256'])
                and re.fullmatch(UID,intent['serviceId']))
        for e in (route,selected):
            require(e['mode']=='home' and e['intentSHA256']==route['intentSHA256']
                    and natural(e['fromPort'],7) and e['fromPort']==port and e['toPort']==8
                    and e['positionRaw']==26844 and natural(e['targetUl'],0)
                    and e['recoveryMode']=='p8_optical075' and e['resumed'] is False)
        for e in (intent,readback,review):
            require(e['action']=='home' and e['valvePort']==8 and e['serviceId']==intent['serviceId'])
        sample=readback['lastSample']
        require(intent['fromRaw']==26844 and intent['operatorConfirmed'] is True
                and intent['recoveryMode']=='p8_optical075' and readback['acknowledged'] is True
                and not readback.get('errorClass') and natural(readback['verifiedSamples'])
                and natural(readback['samplesRead']) and natural(readback['matchingSamples'])
                and readback['samplesRead']>=readback['matchingSamples']>=readback['verifiedSamples']>=2
                and all(natural(sample[k],0) for k in ('motion','positionUl','targetUl'))
                and stamp(intent['time'])<=stamp(sample['timeUtc'])<=stamp(readback['time'])
                and review['physicalStop'] is True and review['referenceConfirmed'] is True
                and natural(review['positionUl'],0) and natural(review['targetUl'],0))
        return dict(fromPort=port,toPort=8,acknowledged=True,verifiedSamples=readback['verifiedSamples'])
    except (AttributeError,TypeError,ValueError,KeyError,OverflowError):
        return


def _blocked(s):
    return (s.get('state')=='fault' and s.get('stopAttempted') is True
            and s.get('stopWritePrevented') is True and s.get('stopAcknowledged') is False
            and 'postStopReadback' not in s and 'postStopPosition' not in s)


def verified_review(doc):
    """A historical review entry is separate from both the present lock
    and the run's outcome. Never report that the hardware is unlocked."""
    try:
        rows=doc.get('recoveryEvents')
        if not (type(rows) is list and rows and not doc.get('recoveryEventsDamaged')):
            return
        r=rows[-1]
        if r.get('automatic') is True or r.get('verification')=='startup-readonly-6':
            return _startup_review(doc,r)
        if (r.get('runId')==doc['runId'] and r.get('kind')=='recovery_verified'
                and r.get('operatorConfirmed') is True and natural(r.get('pumpPositionUl'),0)
                and natural(r.get('valvePort'),8)
                and doc['summary']['state'] in ('fault','stopped')
                and stamp(r['time'])>=stamp(doc['summary']['endedAt'])>=stamp(doc['startedAt'])):
            out=dict(time=stamp(r['time']).isoformat(), port=r['valvePort'])
            if ('stopWritePrevented' in r or 'inspectionRounds' in r or 'preflightRounds' in r
                    or r.get('verification')=='timeout-paired' and _blocked(doc['summary'])):
                s=doc['summary']
                require(_blocked(s) and r.get('stopWritePrevented') is True
                        and r.get('verification')=='timeout-paired'
                        and natural(r['inspectionRounds']) and r['inspectionRounds']==6
                        and natural(r['preflightRounds']) and r['preflightRounds']==6 and r.get('automatic') is not True
                        and not r.get('connectionChanged') and not r.get('resumed') and not r.get('volumeConfirmed')
                        and natural(s['interruptedPort'],8) and s['interruptedPort']==r['valvePort']>0)
                out.update(stopWritePrevented=True,inspectionRounds=6,preflightRounds=6)
            home=_guided_home(doc,rows)
            if home:
                out['guidedP8Home']=home
            return out
    except (AttributeError,TypeError,ValueError,KeyError,OverflowError):
        return


def p8_zero_review(doc):
    """Read a historical zero check, independently of any final release receipt."""
    try:
        rows=doc.get('recoveryEvents')
        s=doc['summary']
        if (not rows or type(rows) is not list or doc.get('recoveryEventsDamaged')
                or s.get('state') not in ('fault','stopped')
                or s.get('interruptedMotion')!='dispense' or not natural(s.get('requestedTargetUl'),0)):
            return
        reviews=[r for r in rows if r.get('kind')=='p8_zero_review']
        if not reviews:
            return
        r=reviews[-1]
        port=r['fromPort']
        when=stamp(r['time'])
        token=r['intentSHA256']
        if not (r['appVersion'] in ('0.7.6','0.7.7','0.7.8','0.7.9','0.7.10','0.7.11','0.7.12','0.7.13','0.7.14','0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0') and r['runId']==doc['runId']
                and natural(port,7) and port and natural(s.get('interruptedPort'),7)
                and port==s['interruptedPort'] and when>=stamp(s['endedAt'])>=stamp(doc['startedAt'])
                and re.fullmatch('[0-9a-f]{64}',token)):
            return
        expected=dict(toPort=8,positionRaw=0,targetRaw=0,motion=0,samples=3,
                      confirmedZero=True,physicalStop=True,referenceConfirmed=True,
                      powerContinuous=True,deviceWrites=0,pumpWrites=0,
                      resumed=False,volumeConfirmed=False)
        if not all(type(r[k]) is type(v) and r[k]==v for k,v in expected.items()):
            return
        # If the export also includes the diversion, it must identify this
        # same route. Only the subsequent zero check has zero device writes.
        for entry in rows:
            if entry.get('kind') in ('p8_selection_intent','p8_selection_verified'):
                if not (entry['runId']==doc['runId'] and entry['intentSHA256']==token
                        and natural(entry['fromPort'],7) and entry['fromPort']==port
                        and natural(entry['toPort'],8) and entry['toPort']==8
                        and stamp(s['endedAt'])<=stamp(entry['time'])<=when):
                    return
        return dict(time=when.isoformat(),appVersion=r['appVersion'],fromPort=port,
                    intentSHA256=token,**expected)
    except (AttributeError,TypeError,ValueError,KeyError,OverflowError):
        return


def recovery_note(result,recovery,p8=None):
    if recovery and recovery.get('automatic') and result.get('scheduleOutcome')!='ended_unverified':
        recovery=None
    if recovery:
        when=stamp(recovery['time']).astimezone().strftime('%Y-%m-%d %H:%M:%S')
        result['pastReview']=recovery
        status=('末次排液量仍待核實' if result.get('scheduleOutcome')=='ended_unverified' else '原流程仍列中斷')
        if recovery.get('automatic'):
            result['notes'].insert(0,f"{when} 啟動唯讀核對 6／6，P{recovery['port']} 回報 0／0 µL。"
                                   "自動解鎖前六輪核對通過，未寫入設備。這項紀錄無法核實機械零點。"
                                   f'{status}，目前鎖定狀態請看 Flow。')
        else:
            result['notes'].insert(0,f"本次紀錄另載 {when} 復原核對通過，P{recovery['port']}、0 µL。"
                                   f'{status}，目前鎖定狀態請看 Flow。')
        # The recovery port can differ from the port of the interrupted
        # dispense. Never copy it into the stroke, counters or wire evidence.
        if recovery['port']==8 and result['findings']:
            fault=result['findings'][-1].get('anomaly',{})
            if fault.get('position')==26844 and fault.get('target')==0:
                result['notes'].insert(1,'P8 的零位僅供復原核對。26844 是原始讀值，'
                                        '無法據此判定剩餘量、排廢量或原行程的實際輸送量。')
        if recovery.get('guidedP8Home'):
            g=recovery['guidedP8Home']
            result['notes'].insert(1,f"中斷後由 P{g['fromPort']} 切至 P8。經人工確認執行光電復位，"
                                     f"收到指令回覆，通過 {g['verifiedSamples']} 筆核對。此紀錄不計入排廢行程自動復位。")
        if recovery.get('stopWritePrevented'):
            result['notes'].insert(1,'原 STOP 未送出。事後兩輪唯讀檢查各取得六組回讀，經人工確認完成機台復原。')
    elif result['state']!='completed':
        result['notes'].insert(0,'這是過去的流程結果。目前是否鎖定請看 Flow 的機台狀態。')
    if p8 and result['state'] in ('fault','stopped'):
        result['p8ZeroReview']=p8
        when=stamp(p8['time']).astimezone().strftime('%Y-%m-%d %H:%M:%S')
        result['notes'].insert(1 if recovery else 0,
            f"由 P{p8['fromPort']} 切至 P8 後，{when} 的三組唯讀核對均回報 0／0、運動旗標 0。"
            '這次核對未寫入設備，僅供後續唯讀驗證。此紀錄無法證明已解鎖或確認輸送量，原流程未續跑。')
    return result


def review_counts(doc, strokes=None):
    """Read only the historic run totals. The final 48 observer windows
    cannot stand in for the entire execution or indicate present lock state."""
    if doc.get('format')!='microwell-run-archive' or doc.get('appVersion') not in compare610.PER_STROKE:
        return
    summary=doc.get('summary')
    if type(summary) is not dict:
        return
    n=summary.get('strokeIndex')
    counts=summary.get('zeroReviewCounts')
    if (not natural(n,10000) or (strokes is not None and strokes!=n)
            or type(counts) is not dict or set(counts)!={'level1','level2'}
            or not all(natural(v,n) for v in counts.values()) or sum(counts.values())>n):
        return
    return dict(level1=counts['level1'],level2=counts['level2'])


_ASSESS_EVENT='automatic_p8_assessment'
_HOME_EVENTS=('automatic_p8_home_intent','automatic_p8_home',
              'automatic_p8_home_skipped','automatic_p8_home_unconfirmed')


def _zero_groups(flow, speed, event=None, *, port=8):
    """Only the final two complete groups count, including after a reset."""
    stamps=[]
    for key,other in (('after','postStopReview'),('finalReview','finalReview')):
        group=flow[other]
        require((event is None or encoded(group)==encoded(event[key])) and group['state']=='verified'
                and type(group['port']) is int and group['port']==port and group['speed']==speed and group['samples']==3
                and type(group['readings']) is list and len(group['readings'])==3)
        for row in group['readings']:
            require(all(natural(row[k],0) for k in ('raw','targetRaw','motion'))
                    and type(row['speed']) is int and row['speed']==speed
                    and type(row['valvePort']) is type(row['valveTarget']) is int
                    and row['valvePort']==row['valveTarget']==port)
            stamps.append(stamp(row['pumpAt']))
            stamp(row['valveAt'])
    require(len(set(stamps))==6)


def _route713(doc, step_id, phase, port, channel):
    """Check the archived routing. A port number alone does not identify waste."""
    require(natural(port,8) and port>0 and type(step_id) is str and step_id)
    kind,field,role={
        'delivery':('infuse','chipPort','chip'),
        'chip_rinse':('chip_rinse','chipPort','chip'),
        'wash':('wash','wastePort','waste'),
        'conditioning':('infuse','wastePort','waste'),
    }[phase]
    project=doc['projectSnapshot']
    step,=[s for s in project['steps'] if s['id']==step_id]
    target,=[p for p in project['ports'] if p['id']==port]
    require(step['type']==kind and type(step[field]) in (int,float) and step[field]==port
            and type(target['id']) is int and target['role']==role)
    if phase=='conditioning':
        require(step['conditioningUl']>0 and step['conditioningCycles']>0)
    if phase=='chip_rinse':
        require(port==1 and step['washPort']==7)
    opted=doc['acknowledgements'].get('autoP8Home',False)
    require(type(opted) is bool)
    expected=('p1' if port==1 and phase=='delivery' else
              'p8' if port==8 and role=='waste' and opted else 'port')
    require(channel is None or channel==expected)


def _timing713(monitor, phase, speed, allow_retry):
    """Only export bounded monotonic durations for the final six checks."""
    v=monitor['verification']
    limit=3000 if phase=='finalAssessment' else 5000
    require(natural(monitor['verificationMs']) and monitor['verificationMs']==1500
            and v['phase']==phase and natural(v['waitMs'],limit-1)
            and natural(v['elapsedMs'],1499))
    result=dict(verificationMs=1500,verification=dict(phase=phase,
                waitMs=v['waitMs'],elapsedMs=v['elapsedMs']))
    if 'lateRetry' in monitor:
        # The extra group begins at the *single* stationary relapse, not
        # at a later probe. The three times are independently truncated.
        r=monitor['lateRetry']
        require(allow_retry and phase in ('original','preHome','postHome')
                and r['phase']==phase and natural(r['count'],1) and r['count']==1
                and natural(r['windowMs']) and r['windowMs']==1500
                and natural(r['triggerMs'],6499) and r['triggerMs']>=4420
                and natural(r['initialMs'],1499)
                and r['triggerMs']-v['waitMs']-r['initialMs'] in (0,1)
                and natural(r['round'],6) and r['round']>0
                and natural(r['raw']) and r['raw']==26844
                and natural(r['targetRaw'],0) and natural(r['motion'],0)
                and type(r['speed']) is int and r['speed']==speed)
        result['lateRetry']={k:r[k] for k in ('count','phase','windowMs','triggerMs','initialMs',
                                              'round','raw','targetRaw','motion','speed')}
    return result


def _home_0710(intent, event, review, *, rechecking, bounded=False, split=False):
    """Verify both three-pair reads and the same pre-hit evidence in the three receipts."""
    proof=event['p8Endpoint']
    flow=review['evidence']
    speed=proof['speed']
    require(type(speed) is int and speed in (1,2)
            and natural(proof['positionUl'],2) and natural(proof['fromUl'],250)
            and proof['fromUl']>proof['positionUl'] and natural(proof['targetUl'],0)
            and natural(proof['motion'],1) and natural(proof['strokeIndex'],10000)
            and proof['strokeIndex']==event['strokeIndex']
            and all(type(proof[k]) in (int,float) and 0<=proof[k]<=500
                    for k in ('ageMs','valveAgeMs')))
    stamp(proof['sampleAt'])
    hit=intent['anomaly']
    require(encoded(proof)==encoded(hit['p8Endpoint'])==encoded(flow['anomaly']['p8Endpoint'])
            and hit['raw']==26844 and natural(hit['targetRaw'],0) and hit['speed']==speed
            and natural(hit['motion'],1) and hit['port']==8 and hit['strokeIndex']==event['strokeIndex']
            and flow['stopAcknowledged'] is True and flow['postStopReadback']['reportedStopped'] is True
            and flow['postStopReadback']['samples']==2 and flow['interruptedPort']==8)
    before=event['before']
    require(type(before) is list and len(before)==4 and encoded(before[:3])==encoded(intent['samples']))
    previous=flow['preHomeReview']
    partial=previous['samples']
    last=previous['last']
    require(encoded(previous)==encoded(intent['before']['preHomeReview'])
            and natural(partial,2 if rechecking else 0)
            and previous['state']=='mismatch' and previous['errorClass']=='ZeroMismatch'
            and previous['port']==8 and previous['speed']==speed
            and type(previous['readings']) is list and len(previous['readings'])==partial
            and last['raw']==26844 and natural(last['targetRaw'],0)
            and last['speed']==speed and natural(last['motion'],0))
    for row in previous['readings']:
        require(all(natural(row[k],0) for k in ('raw','targetRaw','motion'))
                and row['speed']==speed and row['valvePort']==row['valveTarget']==8)
    assessment=bounded and 'finalAssessment' in flow['p8Monitoring']
    checks=before
    if rechecking:
        # A cleared fourth reading can invalidate the first three. Verify
        # the actual last four receipts, not just the original intent.
        latest=event['atWrite']
        require(type(latest) is list and len(latest)==4 and encoded(latest[-1])==encoded(before[-1])
                and encoded(event['p8Monitoring'])==encoded(flow['p8Monitoring'])
                and len({stamp(row['time']) for row in latest})==4)
        checks=before+latest
        if assessment:
            # A late assessment may contain exact zeroes among the four
            # checks. Neither an old intent nor a last zero allows a write.
            require(any(row['raw']==26844 for row in before[:3])
                    and sum(row['raw']==26844 for row in latest)>=2
                    and latest[-1]['raw']==26844)
    if split:
        require(assessment)
    mixed=assessment and (not split or flow['p8Monitoring']['finalAssessment']['mode']=='oscillation')
    allowed=(0,26844) if mixed else (26844,)
    for row in checks:
        require(type(row['raw']) is int and row['raw'] in allowed
                and type(row['speed']) is int and row['speed']==speed and row['valvePort']==row['valveTarget']==8
                and all(natural(row[k],0) for k in ('targetRaw','motion','pumpAlarm','valveAlarm')))
    _zero_groups(flow,speed,event)
    return dict(strokeIndex=event['strokeIndex'],positionUl=proof['positionUl'],
                targetUl=0,motion=proof['motion'],speedUlSec=speed,zeroChecks=6)


def _monitor_0711(run_id, review, homed, *, bounded=False, split=False, retry=False):
    """Export bounded counters only, never arbitrary metadata from a log."""
    flow=review['evidence']
    monitor=flow['p8Monitoring']
    require(retry or 'lateRetry' not in monitor)
    speed=flow['anomaly']['speed']
    require(review['runId']==run_id and review['portId']==8 and review['raw']==26844
            and review['phase'] in ('wash','conditioning') and review['volumeConfirmed'] is False
            and flow['interruptedPort']==8 and flow['stopAcknowledged'] is True
            and flow['postStopReadback']['reportedStopped'] is True and flow['postStopReadback']['samples']==2
            and type(speed) is int and speed in (1,2)
            and natural(monitor['windowMs']) and monitor['windowMs']==5000)
    item=dict(strokeIndex=review['strokeIndex'],windowMs=monitor['windowMs'])
    for key in ('preHome','postHome'):
        stage=monitor[key]
        require(natural(stage['resets']) and natural(stage['observations'],64))
        item[key]=dict(resets=stage['resets'],observations=stage['observations'])
    pre,post=item['preHome'],item['postHome']
    assessment='finalAssessment' in monitor
    if assessment:
        require(bounded and 0<pre['observations'] and 0<pre['resets']<=65)
        a=monitor['finalAssessment']
        require(natural(a['windowMs']) and a['windowMs']==3000
                and natural(a['observations'],16) and a['observations']>0
                and natural(a['relapses']) and (split or a['relapses']>=2)
                and a['relapses']+1==pre['resets']
                and natural(a['elapsedBeforeMs']) and 5000<=a['elapsedBeforeMs']<=5500)
        item['finalAssessment']={k:a[k] for k in ('windowMs','observations','relapses','elapsedBeforeMs')}
        if split:
            require(a['mode']==('oscillation' if a['relapses']>=2 else 'persistent'))
            item['finalAssessment']['mode']=a['mode']
    else:
        require(0<pre['resets']<=pre['observations'] and (split or pre['observations']<=4*pre['resets']))
    if split:
        phase='postHome' if homed else 'finalAssessment' if assessment else 'preHome'
        item.update(_timing713(monitor,phase,speed,retry))
        require(not homed or assessment)
    if homed:
        require((assessment or pre['observations']>=pre['resets']+3)
                and post['observations']==post['resets']+1)
    else:
        require(post==dict(resets=0,observations=0))
        _zero_groups(flow,speed)
    return item


def auto_home_review(doc, strokes=None):
    """Match Flow's per-run opt-in, successful receipts and level 2 count.
    Never infer automatic homing from STOP, a zero reading or service logs.
    Return only sanitized stroke numbers, never a copy of the events.
    """
    if doc.get('appVersion') not in ('0.7.9','0.7.10','0.7.11','0.7.12','0.7.13','0.7.14','0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0') or doc.get('format')!='microwell-run-archive':
        return
    s=doc.get('summary')
    if type(s) is not dict:
        return
    n=s.get('autoP8HomeCount',0)
    unknown=False if _p1_pending(doc) else s.get('autoP8HomeUnconfirmed',False)
    events=doc.get('events')
    kinds=(*_HOME_EVENTS,_ASSESS_EVENT) if doc['appVersion'] in ('0.7.12','0.7.13','0.7.14','0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0') else _HOME_EVENTS
    current=doc['appVersion'] in ('0.7.11','0.7.12','0.7.13','0.7.14','0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0')
    bounded=doc['appVersion'] in ('0.7.12','0.7.13','0.7.14','0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0')
    split=doc['appVersion'] in ('0.7.13','0.7.14','0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0')
    def monitored(e):
        return (current and e.get('kind')=='automatic_zero_review'
                and type(e.get('evidence')) is dict and 'p8Monitoring' in e['evidence'])
    if (type(n) is int and n==0 and unknown is False and
            not (type(events) is list and any(type(e) is dict and (e.get('kind') in kinds or monitored(e)) for e in events))):
        return
    try:
        require(doc['acknowledgements']['autoP8Home'] is True and type(events) is list)
        total=s['strokeIndex']
        require(natural(total,10000) and total and (strokes is None or strokes==total))
        require(natural(n,total) and type(unknown) is bool)
        counts=review_counts(doc,strokes)
        require(not n or (counts and n<=counts['level2']))
        done=[]
        pending=None
        last=0
        reviewed={}
        intents={}
        assessments={}
        skipped={}
        endpoints=[]
        for e in events:
            kind=e.get('kind')
            if kind=='automatic_zero_review' and e.get('level')==2:
                i=e['strokeIndex']
                require(natural(i,total) and i and i not in reviewed)
                reviewed[i]=e
            if kind not in kinds:
                continue
            i=e['strokeIndex']
            require(natural(i,total) and i and e['runId']==doc['runId']
                    and type(e['stepId']) is str and e['stepId'] and e['portId']==e['port']==8
                    and e['phase'] in ('wash','conditioning') and e['volumeConfirmed'] is False
                    and e['raw']==26844 and re.fullmatch(UID,e['serviceId']))
            if split:
                _route713(doc,e['stepId'],e['phase'],e['portId'],'p8')
            key=(i,e['stepId'],e['phase'],e['serviceId'])
            if kind==_ASSESS_EVENT:
                require(i not in assessments and i not in reviewed and
                        (pending==key or (pending is None and i>last)))
                a=e['assessment']
                require(natural(a['observations'],0) and a['windowMs']==3000 and natural(a['relapses'])
                        and (split or a['relapses']>=2) and natural(a['elapsedBeforeMs']) and a['elapsedBeforeMs']>=5000)
                if split:
                    require(pending is None and a['elapsedBeforeMs']<=5500 and natural(a['relapses'],64)
                            and a['mode']==('oscillation' if a['relapses']>=2 else 'persistent'))
                assessments[i]=e
            elif kind=='automatic_p8_home_intent':
                require(pending is None and i>last and i not in reviewed)
                if split:
                    require(i in assessments)
                if i in assessments:
                    require(all(assessments[i][k]==e[k] for k in ('serviceId','phase','stepId')))
                pending=key
                intents[i]=e
                last=i
            elif kind=='automatic_p8_home_unconfirmed':
                # If the later journal commit failed, the success event
                # alone never establishes a completed recovery.
                if done and done[-1]['serviceId']==e['serviceId'] and e['strokeIndex']==last:
                    done.pop()
                    pending=key
                if current and i in skipped and i==last and skipped[i]['serviceId']==e['serviceId']:
                    skipped.pop(i)
                    pending=key
                require(pending==key and unknown)
            else:
                require(pending==key and i not in reviewed)
                if kind=='automatic_p8_home':
                    cmd=e['command']
                    after=e['after']
                    link=doc['projectSnapshot']['hardware']['pump']
                    require(e['verified'] is True and after['state']=='verified' and after['samples']==3
                            and cmd['function']==6 and cmd['register']==4 and cmd['requestedValue']==65535
                            and cmd['port'].upper()==link['port'].upper() and cmd['address']==link['address']
                            and cmd['reply']=='echo' and cmd['txBytes']==cmd['rxBytes']==8)
                    done.append(e)
                elif current:
                    skipped[i]=e
                pending=None
        require(len(done)==n and (pending is not None)==unknown)
        if pending:
            require(s.get('state') in ('fault','stopped') and pending[0]==total)
        for e in done:
            r=reviewed[e['strokeIndex']]
            require(r['runId']==doc['runId'] and r['portId']==8 and r['stepId']==e['stepId']
                    and r['phase']==e['phase'] and r['raw']==26844 and r['volumeConfirmed'] is False)
            if doc['appVersion'] in ('0.7.10','0.7.11','0.7.12','0.7.13','0.7.14','0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0'):
                endpoints.append(_home_0710(intents[e['strokeIndex']],e,r,rechecking=current,bounded=bounded,split=split))
        homed={e['strokeIndex'] for e in done}
        for i,e in skipped.items():
            r=reviewed[i]
            require(r['stepId']==e['stepId'] and r['phase']==e['phase']
                    and encoded(e['p8Monitoring'])==encoded(r['evidence']['p8Monitoring']))
        monitoring=[_monitor_0711(doc['runId'],r,i in homed,bounded=bounded,split=split,
                                  retry=doc['appVersion'] in ('0.7.14','0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0')) for i,r in reviewed.items()
                    if monitored(r) and not (pending and i==pending[0])]
        require(not monitoring or (counts and len(monitoring)<=counts['level2']))
        verified=set()
        for item in monitoring:
            i=item['strokeIndex']
            if split:
                row=reviewed[i]
                _route713(doc,row['stepId'],row['phase'],row['portId'],'p8')
                require(not any(k in row['evidence'] for k in ('p1Monitoring','portMonitoring')))
            if 'finalAssessment' not in item:
                require(i not in assessments)
                continue
            origin=assessments[i]
            assessment=item['finalAssessment']
            require(origin['phase']==reviewed[i]['phase'] and origin['stepId']==reviewed[i]['stepId']
                    and all(origin['assessment'][k]==assessment[k]
                            for k in ('windowMs','relapses','elapsedBeforeMs')))
            if split:
                require(origin['assessment']['mode']==assessment['mode'])
            require(i not in homed or assessment['observations']>=4)
            verified.add(i)
        # Detection before a later fault is not itself a HOME intent.
        if set(assessments)-verified:
            require(set(assessments)-verified=={total} and s['state'] in ('fault','stopped'))
        return dict(count=n,strokes=[e['strokeIndex'] for e in done],unconfirmed=unknown,
                    endpoints=endpoints,monitoring=monitoring)
    except (AttributeError,TypeError,ValueError,KeyError,OverflowError,IndexError):
        return {'inconsistent':True,'unconfirmed':unknown is True}


def _local_end_seal(path,doc,raw,last):
    """The original run seal is independent of later recovery operations."""
    try:
        w=parse(file_bytes(path.with_suffix('.progress.json'),2048))
        progress=w['progress']
        payload=(json.dumps(progress,allow_nan=False,ensure_ascii=False)+'\n').encode('utf-8')
        return (set(w)=={'progress','sha256'} and sha256(payload).hexdigest()==w['sha256']
                and progress['runId']==doc['runId'] and last['interrupted'] is True
                and progress['eventsSHA256']==sha256(raw).hexdigest()
                and progress['snapshotSHA256']==sha256(file_bytes(path.with_suffix('.snapshot.json'))).hexdigest()
                and progress['eventCount']==raw.count(b'\n') and type(progress['eventCount']) is int
                and not path.with_suffix('.manifest.json').exists())
    except (KeyError,TypeError,OSError,ValueError,OverflowError,RecursionError):
        return False


def _ended_notice(doc,proof):
    """Echo a Flow end label only. Never upgrade a fault or certify volume."""
    try:
        s=doc['summary']
        if doc['appVersion'] not in ('0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0') or s.get('scheduleOutcome')!='ended_unverified':
            return False
        if proof is None:
            last=doc['events'][-1]
            proof=(doc['archiveState']=='incomplete' and last['interrupted'] is True
                   and encoded(last['summary'])==encoded(s))
        stop=s['postStopReadback']
        check=s['postStopReview']
        hit=check['last']
        return (proof is True and doc['mode']=='hardware-position-derived'
                and s['state']=='fault' and s['faultDevice']=='pump'
                and s['stepId']==doc['projectSnapshot']['steps'][-1]['id']
                and s['phase'] in ('delivery','wash','chip_rinse')
                and s['stopAttempted'] is True and stop['reportedStopped'] is True
                and natural(stop['samples'],2) and stop['samples']==2 and natural(stop['pumpMotion'],0)
                and check['state']=='mismatch' and check['errorClass']=='ZeroMismatch'
                and check['port']==s['interruptedPort']==s['valvePort']
                and hit['raw']==26844 and natural(hit['targetRaw'],0) and natural(hit['motion'],0)
                and not any(s.get(k) for k in ('postStopWarning','stopError','stopWritePrevented',
                             'storageError','powerWarning','autoP8HomeUnconfirmed','faultTransaction')))
    except (AttributeError,KeyError,IndexError,ValueError,TypeError,OverflowError,RecursionError):
        return False


def _check_stop_trace(ev, links, window, end):
    """A retained wire trace may contradict a receipt. A rolled-off row
    cannot on its own rule out an earlier write or prove a release."""
    kind=ev['stopDisposition']
    start, result=stamp(ev['stopRequestedAt']),stamp(ev['stopResultAt'])
    if not window:
        return
    rows=[r for t,r in window if start<=t<=end]
    writes=[]
    for row in rows:
        frame=decode(row,links)
        if frame['fn']==6:
            require(frame['stop'] and stamp(row['endAt'])<=result and 'requestHex' not in row)
            writes.append((frame,row))
    if not writes and window[0][0]>start:
        return
    require(len(writes)==ev['stopWriteAttempts'])
    if writes:
        f,row=writes[0]
        if kind=='acknowledged':
            require(f['ok'])
        else:
            require(kind=='sent_no_echo' and row['result']=='NoResponse' and row['rxHex']=='')


def _comm084(ev, links, window, end, *, split=False):
    """Only zero bytes returned after a full, single FC06 write qualify.
    Delayed echoes cannot stand in for a new complete FC03 monitoring round."""
    k=ev['stopDisposition']
    attempts=ev['stopWriteAttempts']
    require(natural(attempts,1) and attempts==int(k!='prevented'))
    if k=='sent_no_echo':
        c=ev['stopCommand']
        expected=dict(function=6,register=8,value=0,txBytes=8,rxBytes=0,errorClass='NoResponse')
        require(type(c) is dict and encoded(c)==encoded(expected)
                and ev['stopIsolated'] is True and type(ev['stopLateEcho']) is bool)
    else:
        require(ev.get('stopIsolated',False) is False and ev.get('stopLateEcho',False) is False
                and not ev.get('stopCommand'))
    _check_stop_trace(ev,links,window,end)
    last,out=_review_sequence(ev,stamp(ev['stopResultAt']),ev['endpoint']['speed'],split,k)
    if k=='acknowledged' and 'postStopReadback' not in ev:
        require(any(x['stage']=='post_stop' for x in out['reviewResets']))
    out.update(stopWriteAttempts=attempts)
    if k=='sent_no_echo':
        out.update(stopIsolated=True,stopLateEcho=ev['stopLateEcho'])
    return last,out


def _review_sequence(ev,last,speed,split,k=None):
    count,resets=ev['reviewResetCount'],ev['reviewResets']
    elapsed=ev['reviewElapsedMs']
    if split:
        def micros(value):
            require(type(value) in (int,float) and 0<=value<6500)
            usec=round(value*1000)
            require(value==usec/1000)
            return usec
        first=micros(ev['firstRoundMs'])
        require(first<5000000 and first<=micros(elapsed)<max(5000000,first+1500000))
    else:
        require(type(elapsed) in (int,float) and 0<=elapsed<=5000)
    require(natural(count,64)
            and type(resets) is list and count==len(resets))
    after_stop=rounds=False
    info=[]
    for x in resets:
        at=stamp(x['at'])
        stage,device=x['stage'],x['device']
        reg,n=x['register'],x['count']
        eligible={'pump':((27,5),(29,1),(3,2),(7,2),(8,1)),
                  'valve':((27,5),(29,1),(1,2))}
        require(at>=last and x['isolated'] is True and stage in ('post_stop','rounds')
                and x['errorClass'] in ('NoResponse','ReadBudgetError','LateRead','PositionExcursion')
                and natural(reg,65535) and natural(n,125) and (reg,n) in eligible[device]
                and natural(x['discarded'],5))
        if stage=='post_stop':
            require(k=='acknowledged' and not rounds and not after_stop)
            after_stop=True
        else:
            rounds=True
        last=at
        row={name:x[name] for name in ('stage','device','register','count','errorClass','discarded')}
        if x['errorClass']=='PositionExcursion':
            require(stage=='rounds' and device=='pump' and (reg,n)==(3,2)
                    and natural(x['raw']) and x['raw']==26844 and natural(x['targetRaw'],0)
                    and natural(x['motion'],0) and natural(x['speed'],2) and x['speed']==speed)
            row.update(rawPosition=26844)
        else:
            late=x.get('lateBytes',0)
            require(natural(late) and late in (0,5+2*n)
                    and (x['errorClass']!='LateRead' or late)
                    and (x['errorClass']!='ReadBudgetError' or not late))
            row.update(lateBytes=late)
        info.append(row)
    out=dict(reviewElapsedMs=elapsed,reviewResetCount=count,
             reviewResets=info)
    if split:
        out.update(firstRoundMs=ev['firstRoundMs'],confirmationMs=(micros(elapsed)-first)/1000)
    return last,out


def _excursion084(ev, x, links, stroke, role, pair):
    anomaly=ev['anomaly']
    require(role=='pump' and pair==(3,2) and x['port']==links['pump']['port']
            and x.get('operation','exchange')=='exchange' and x.get('address',128)==128
            and (x['register'],x['count'],x['function'],x['txBytes'],x['rxBytes'])==(3,2,3,8,9)
            and encoded(x['reply'])==encoded([26844,0]) and natural(anomaly['raw']) and anomaly['raw']==26844
            and natural(anomaly['targetRaw'],0) and natural(anomaly['motion'],1)
            and natural(anomaly['speed'],2) and anomaly['speed']*60==stroke['flowUlMin'])
    for field, wanted in [('strokeIndex',ev['strokeIndex']),('stepId',ev['stepId']),('port',ev['portId'])]:
        require(field not in anomaly or encoded(anomaly[field])==encoded(wanted))


def _comm_review(doc,strokes):
    """A communication review and a stroke completion are separate receipts.

    Only report an automatic continuation when both are present and agree
    with the original route, six fresh rounds and the final summary.
    """
    if doc.get('appVersion') not in ('0.8.3','0.8.4','0.8.5','1.0.0') or doc.get('format')!='microwell-run-archive':
        return {}
    try:
        summary=doc['summary']
        events=doc.get('events',[])
        opted=doc.get('acknowledgements',{}).get('autoCommResume',False)
        require(type(events) is list and all(type(e) is dict for e in events))
        proofs=[(n,e) for n,e in enumerate(events) if e.get('kind')=='automatic_comm_review']
        markers=[(n,e) for n,e in enumerate(events)
                 if e.get('kind')=='stroke_verified' and e.get('commReviewed') is True]
        count=summary.get('autoCommResumeCount',0)
        if not (proofs or markers or count or 'lastCommReview' in summary):
            return {}
        current=doc['appVersion'] in ('0.8.4','0.8.5','1.0.0')
        total=summary['strokeIndex']
        require(opted is True and doc['mode']=='hardware-position-derived'
                and natural(total,10000) and total and (strokes is None or strokes==total)
                and natural(count,total) and count==len(proofs)==len(markers) and count
                and encoded(summary['lastCommReview'])==encoded(proofs[-1][1]['evidence']))
        if 'archiveState' in doc:
            require(encoded(events[-1]['summary'])==encoded(summary)
                    and (summary['state']!='completed' or doc['archiveState']=='complete'))
        links=connections(doc['projectSnapshot']['hardware'])
        ids=doc['deviceIdentities']
        for role,device in (('pump',512),('valve',1)):
            sig=ids[role]
            require(encoded(sig)==encoded([128,4,device,256,0]) and links[role]['address']==128
                    and links[role]['baudrate']==9600)
        window=[(stamp(row['txAt']),row) for row in summary.get('wireTrace',[])] if current else []
        verified={}
        excluded=set()
        for e in events:
            idx=e.get('strokeIndex')
            if e.get('kind')=='stroke_verified':
                require(natural(idx,total) and idx and idx not in verified)
                verified[idx]=e
            elif e.get('kind') in (*_HOME_EVENTS,_ASSESS_EVENT,'automatic_zero_review'):
                excluded.add(idx)
        if current:
            require(list(verified)==list(range(1,len(verified)+1)))
            if summary['state']=='completed':
                require(len(verified)==total and 'lastCommFailure' not in summary)
        receipts=[]
        last=0
        prior=stamp(doc['startedAt'])
        for (a,event),(b,stroke) in zip(proofs,markers):
            i,port=event['strokeIndex'],event['portId']
            phase=event['phase']
            require(natural(i,total) and i>last and i not in excluded and a<b
                    and (summary.get('lastCommFailure') or {}).get('strokeIndex')!=i
                    and verified[i] is stroke and event['runId']==doc['runId']
                    and all(event[k]==stroke[k] for k in ('stepId','phase','portId'))
                    and event['volumeConfirmed'] is stroke['volumeConfirmed'] is False
                    and stroke['reviewedZero'] is False and stroke['direction']=='dispense'
                    and natural(stroke['fromUl'],250) and stroke['fromUl']
                    and natural(stroke['requestedUl'],0) and natural(stroke['positionUl'],0)
                    and stroke['flowUlMin'] in (60,120))
            _route713(doc,event['stepId'],phase,port,None)
            ev=event['evidence']
            kind=ev['stopDisposition']
            ack=kind=='acknowledged'
            require(all(encoded(ev[k])==encoded(event[k]) for k in
                        ('runId','stepId','strokeIndex','portId','phase','volumeConfirmed'))
                    and (kind in ('acknowledged','prevented') or current and kind=='sent_no_echo')
                    and ev['stopAttempted'] is True and ev['stopAcknowledged'] is ack
                    and ev['stopWritePrevented'] is (kind=='prevented')
                    and prior<=stamp(ev['stopRequestedAt'])<=stamp(ev['stopResultAt']))
            prior,stats=(_comm084(ev,links,window,stamp(event['time']),split=doc['appVersion'] in ('0.8.5','1.0.0')) if current
                         else (stamp(ev['stopResultAt']),{}))
            if ack:
                require(not ev.get('stopError'))
                if not current or 'postStopReadback' in ev:
                    post=ev['postStopReadback']
                    require(post['reportedStopped'] is True and post['samples']==2
                            and natural(post['pumpMotion'],0))
            else:
                require('postStopReadback' not in ev and type(ev['stopError']) is str and ev['stopError'])
            endpoint=ev['endpoint']
            require(natural(endpoint['positionUl'],2) and natural(endpoint['targetUl'],0)
                    and natural(endpoint['motion'],1) and (not endpoint['positionUl'] or endpoint['motion'])
                    and natural(endpoint['speed'],2) and endpoint['speed']*60==stroke['flowUlMin']
                    and endpoint['fromUl']==stroke['fromUl']>endpoint['positionUl']
                    and stamp(endpoint['sampleAt'])<=stamp(ev['stopRequestedAt']))
            fault=ev['faultTransaction']
            role=ev['faultDevice']
            pair=fault['register'],fault['count']
            eligible={'pump':((27,5),(3,2),(7,2),(3,1),(4,1),(7,1),(8,1)),
                      'valve':((27,5),(1,2))}
            x=ev['exchange']
            cause=fault['errorClass']
            require(role in ('pump','valve') and fault['function']==3
                    and natural(fault['register'],65535) and natural(fault['count'],125)
                    and pair in eligible[role] and 'mayHaveExecuted' not in fault)
            if current and cause=='PositionExcursion':
                require(fault['noReply'] is False)
                _excursion084(ev,x,links,stroke,role,pair)
                stats['rawPosition']=26844
            else:
                require(not ev.get('anomaly') and x['operation']=='exchange' and x['port']==links[role]['port'] and x['address']==128
                    and all(encoded(x[k])==encoded(fault[k]) for k in ('function','register','count','errorClass'))
                    and fault['noReply'] is (cause=='NoResponse') and natural(x['txBytes']) and natural(x['rxBytes'])
                    and ((cause=='ReadBudgetError' and x['txBytes']==x['rxBytes']==0)
                         or (cause=='NoResponse' and pair[1]>1 and (x['txBytes'],x['rxBytes'])==(8,0))
                         or (cause=='ProtocolError' and role=='pump' and pair==(7,2)
                             and (x['txBytes'],x['rxBytes'])==(8,3))))
            rounds=ev['rounds']
            require(type(rounds) is list and len(rounds)==6)
            for r in rounds:
                t=stamp(r['at'])
                require(t>prior and all(r[k]==ids[k] and all(natural(v,65535) for v in r[k])
                                       for k in ('pump','valve'))
                        and all(natural(r[k],8) and r[k]==port for k in ('valvePort','valveTarget'))
                        and all(natural(r[k],0) for k in ('positionRaw','targetRaw','motion'))
                        and natural(r['speedRaw'],2) and r['speedRaw']*60==stroke['flowUlMin'])
                prior=t
            require(prior<=stamp(event['time'])<=stamp(stroke['time'])<=stamp(summary['endedAt']))
            prior=stamp(stroke['time'])
            receipts.append(dict(strokeIndex=i,port=port,phase=phase,stopDisposition=kind,
                                faultDevice=role,errorClass=fault['errorClass'],register=fault['register'],
                                zeroChecks=6,volumeConfirmed=False,**stats))
            last=i
        return dict(commResumes=receipts)
    except (AttributeError,TypeError,ValueError,KeyError,OverflowError,IndexError):
        return dict(commIssue=True)


def _boundary084(doc,diverted=()):
    """An idle read retry is independent of a six-round discharge review."""
    if doc.get('appVersion') not in ('0.8.4','0.8.5','1.0.0') or doc.get('format')!='microwell-run-archive':
        return {}
    try:
        summary=doc['summary']
        if 'boundaryReadRetries' not in summary:
            return {}
        rows=summary['boundaryReadRetries']
        events=doc['events']
        total=summary['strokeIndex']
        require(type(rows) is list and rows and natural(total,10000) and len(rows)<=total
                and doc['acknowledgements']['autoCommResume'] is True and doc['mode']=='hardware-position-derived')
        if 'archiveState' in doc:
            require(encoded(events[-1]['summary'])==encoded(summary)
                    and (summary['state']!='completed' or doc['archiveState']=='complete'))
        verified=[e for e in events if e.get('kind')=='stroke_verified']
        require(len(verified)<=total and (summary['state']!='completed' or len(verified)==total)
                and all(natural(e['strokeIndex']) and e['strokeIndex']==i for i,e in enumerate(verified,1)))
        pairs={'pump':((27,5),(3,2),(7,2)),'valve':((27,5),(1,2))}
        result=[]
        last=0
        for x in rows:
            idx,port,device=x['strokeIndex'],x['portId'],x['device']
            reg,n,late=x['register'],x['count'],x['lateBytes']
            require(natural(idx,len(verified)) and idx>last and natural(reg) and natural(n)
                    and (reg,n) in pairs[device] and x['isolated'] is True and x['result']=='verified'
                    and natural(late) and late in (0,5+2*n))
            e=verified[idx-1]
            origin=port
            if idx in diverted:
                require(e.get('p1WasteReviewed') is True and e['endPort']==port==8)
                origin=1
            _route713(doc,x['stepId'],e['phase'],origin,None)
            until=verified[idx]['time'] if idx<len(verified) else summary['endedAt']
            require(e['stepId']==x['stepId'] and e['portId']==origin and e['direction']=='dispense'
                    and natural(e['requestedUl'],0) and natural(e['positionUl'],0)
                    and stamp(e['time'])<=stamp(x['at'])<=stamp(until))
            result.append(dict(strokeIndex=idx,port=port,device=device,register=reg,count=n,
                               lateBytes=late,result='verified'))
            last=idx
        return dict(boundaryReadRetries=result)
    except (AttributeError,TypeError,ValueError,KeyError,OverflowError,IndexError):
        return dict(boundaryIssue=True)


_P1_EVENTS=('automatic_p1_waste_intent','automatic_p1_waste_selected','automatic_p1_home_intent')


def _p1_pending(doc):
    """Do not assign an unresolved P1 diversion to the original P8 option."""
    s=doc.get('summary') or {}
    return (doc.get('appVersion') in ('0.8.5','1.0.0') and type(s) is dict
            and s.get('state') in ('fault','stopped') and s.get('autoP8HomeUnconfirmed') is True
            and type(doc.get('events')) is list and type(doc.get('acknowledgements')) is dict
            and doc['acknowledgements'].get('autoP1WasteRecovery') is True
            and any(type(e) is dict and e.get('kind')==_P1_EVENTS[-1]
                    and e.get('strokeIndex')==s.get('strokeIndex') for e in doc['events']))


def _p1_commands(w,links,trace,begin,end):
    """Match one acknowledged valve write and at most one optical return.
    Compare all retained writes within the diversion. Missing leading RTU
    history may roll off the 128-frame suffix during a long recovery.
    """
    writes=[('valve',2,8)]
    commands=[w['valveCommand']]
    if w['homeSent']:
        writes.append(('pump',4,65535))
        commands.append(w['homeCommand'])
    else:
        require(w.get('homeCommand') is None)
    for (role,reg,val),cmd in zip(writes,commands):
        expected=dict(operation='exchange',port=links[role]['port'],address=128,function=6,
                      register=reg,requestedValue=val,reply='echo',txBytes=8,rxBytes=8)
        require(encoded({k:cmd[k] for k in expected})==encoded(expected) and 'errorClass' not in cmd)
    partial=[]
    for t,r in trace:
        if begin<=t<=end:
            f=decode(r,links)
            if f['fn']==6:
                require(f['ok'])
                partial.append((f['role'],f['reg'],f['val']))
    if trace:
        require(partial==writes if trace[0][0]<=begin else not partial or partial==writes[-len(partial):])


def _p1_receipt(doc,group,links,trace):
    reviewed,stroke=group[-2:]
    ev=reviewed['evidence']
    w=ev['p1Waste']
    home=w['homeSent']
    i=reviewed['strokeIndex']
    phase=reviewed['phase']
    intent=len(group)==5
    observed=w['arrivalZeroObserved']
    require(type(observed) is bool and (not observed or (not intent and len(w['p8Checks'])==1)))
    require(type(home) is bool and phase in ('delivery','chip_rinse') and (not home or intent)
            and tuple(e['kind'] for e in group)==(*_P1_EVENTS[:2+int(intent)],'automatic_zero_review','stroke_verified'))
    _route713(doc,reviewed['stepId'],phase,1,None)
    times=[stamp(e['time']) for e in group]
    require(stamp(doc['startedAt'])<=times[0] and times==sorted(times) and times[-1]<=stamp(doc['summary']['endedAt']))
    for e in group:
        require(e['volumeConfirmed'] is False and natural(e['portId']) and e['portId']==1
                and e['phase']==phase and e['stepId']==reviewed['stepId'] and e['strokeIndex']==i)
        if e is not stroke:
            require(e['runId']==doc['runId'])
        if e['kind'] in _P1_EVENTS:
            require(e['toPort']==8 and e['serviceId']==w['serviceId'] and re.fullmatch(UID,e['serviceId']))
    a=ev['anomaly']
    rate=a['speed']
    post=ev['postStopReadback']
    require(reviewed['level']==2 and reviewed['raw']==a['raw']==26844 and natural(a['targetRaw'],0)
            and natural(a['motion'],1) and natural(a['port']) and natural(ev['interruptedPort'])
            and not ev.get('stopWritePrevented') and not ev.get('stopError')
            and a['port']==ev['interruptedPort']==1 and ev['interruptedMotion']=='dispense'
            and a['strokeIndex']==i and a['stepId']==reviewed['stepId']
            and natural(a['movingAtTargetSamples']) and a['movingAtTargetSamples']>=2
            and ev['volumeConfirmed'] is False and ev['stopAcknowledged'] is ev['stopAttempted'] is True
            and post['reportedStopped'] is True and post['samples']==2 and natural(post['pumpMotion'],0)
            and not any(k in ev for k in ('p1Monitoring','portMonitoring','p8Monitoring'))
            and natural(rate,2) and rate*60==stroke['flowUlMin'] and rate
            and natural(stroke['fromUl'],250) and stroke['fromUl'] and stroke['direction']=='dispense'
            and natural(stroke['positionUl'],0) and natural(stroke['requestedUl'],0)
            and stroke['reviewedZero'] is stroke['p1WasteReviewed'] is True and not stroke.get('commReviewed')
            and stroke['endPort']==8 and w['toPort']==8 and natural(w['fromPort']) and w['fromPort']==1)
    original=a['p1Endpoint' if phase=='delivery' else 'portEndpoint']
    require(natural(original['positionUl'],0) and natural(original['targetUl'],0)
            and original['strokeIndex']==i and original['fromUl']==stroke['fromUl']
            and natural(original['motion']) and original['motion']==1 and original['speed']==rate
            and all(type(original[k]) in (int,float) and 0<=original[k]<=500 for k in ('ageMs','valveAgeMs')))
    m=w['monitor']
    require(m['windowMs']==5000 and m['verificationMs']==1500 and natural(m['observations'],64)
            and m['observations']>=4 and natural(m['resets'],65)
            and m['resets']-m['observations'] in (0,1))
    require(encoded(group[0]['anomaly'])==encoded(a)
            and encoded(group[0]['original'])==encoded(w['original']) and len(w['original'])==4
            and encoded(group[0]['before'])==encoded(w['before'][:2]) and len(w['before'])==3
            and encoded(group[1]['valveCommand'])==encoded(w['valveCommand'])
            and encoded(group[1]['arrival'])==encoded(w['arrival'])==encoded(w['p8Checks'][0])
            and 1<=len(w['p8Checks'])<=3)
    def reading(row,port,raw,prior):
        when=stamp(row['time'])
        require(prior<when<=times[-2] and all(natural(row[k],0) for k in
                ('targetRaw','motion','pumpAlarm','valveAlarm')) and natural(row['raw']) and row['raw']==raw
                and natural(row['speed']) and row['speed']==rate and row['valvePort']==row['valveTarget']==port)
        return when
    def retries(key,role,prior,limit):
        gaps=w.get(key,[])
        require(type(gaps) is list and len(gaps)<limit)
        for x in gaps:
            at=stamp(x['at'])
            reg,n=x['register'],x['count']
            pairs=((27,5),(29,1),(1,2)) if role=='valve' else ((27,5),(29,1),(3,2),(7,2))
            require(natural(reg) and natural(n) and (reg,n) in pairs and prior<=at
                    and x['device']==role and x['errorClass'] in ('NoResponse','LateRead')
                    and x['isolated'] is True and natural(x['lateBytes'])
                    and x['lateBytes'] in (0,5+2*n) and (x['errorClass']!='LateRead' or x['lateBytes']))
            prior=at
        return prior
    prior=stamp(post['time'])
    require(stamp(a['time'])<=stamp(ev['stopRequestedAt'])<=stamp(ev['stopResultAt'])<=prior)
    for row in w['original']+w['before'][:2]:
        prior=reading(row,1,26844,prior)
    require(prior<=times[0])
    prior=reading(w['before'][2],1,26844,times[0])
    prior=retries('selectionGaps','valve',prior,32)
    for j,row in enumerate(w['p8Checks']):
        raw=26844 if intent or j+1<len(w['p8Checks']) else 0
        if observed:
            require(row['raw'] in (0,26844))
            raw=row['raw']
        prior=reading(row,8,raw,prior)
        if not j:
            require(prior<=times[1])
            prior=times[1]
    if intent:
        require(len(w['p8Checks'])==3 and prior<=times[2]
                and encoded(group[2]['samples'])==encoded(w['p8Checks']))
        prior=reading(w['atWrite'],8,26844 if home else 0,times[2])
    else:
        require('atWrite' not in w)
    if home:
        require(w['afterHome']['raw'] in (0,26844))
        prior=retries('homeGaps','pump',prior,550)
        prior=reading(w['afterHome'],8,w['afterHome']['raw'],prior)
    else:
        require('afterHome' not in w and not w.get('homeGaps'))
    require(type(w['rounds']) is list and len(w['rounds'])==6)
    prior,timing=_review_sequence(w,prior,rate,True)
    for row in w['rounds']:
        prior=reading(row,8,0,prior)
        require(row['time']==row['at'] and natural(row['positionRaw'],0)
                and natural(row['speedRaw']) and row['speedRaw']==rate
                and all(encoded(row[k])==encoded(doc['deviceIdentities'][k]) for k in ('pump','valve')))
    _p1_commands(w,links,trace,times[0],times[-2])
    return dict(strokeIndex=i,phase=phase,fromPort=1,toPort=8,homeSent=home,
                originalObservations=m['observations'],arrivalZeroObserved=observed,
                selectionGaps=len(w.get('selectionGaps',[])),homeGaps=len(w.get('homeGaps',[])),
                zeroChecks=6,volumeConfirmed=False,**timing)


def _p1_waste085(doc,strokes):
    """Require the whole live transition. Service actions after interruption
    and recoveries performed at an original P8 destination are independent.
    """
    if doc.get('appVersion') not in ('0.8.5','1.0.0') or doc.get('format')!='microwell-run-archive':
        return {}
    try:
        s,events=doc['summary'],doc.get('events',[])
        count=s.get('autoP1WasteCount',0)
        if not (count or any(e.get('kind') in (*_P1_EVENTS,'automatic_p1_waste_unconfirmed') or e.get('p1WasteReviewed') or
                      'p1Waste' in (e.get('evidence') or {}) for e in events)):
            return {}
        total=s['strokeIndex']
        require(doc['acknowledgements']['autoP1WasteRecovery'] is True
                and doc['mode']=='hardware-position-derived'
                and natural(total,10000) and total and (strokes is None or strokes==total)
                and natural(count,total))
        if 'archiveState' in doc:
            require(encoded(events[-1]['summary'])==encoded(s)
                    and (s['state']!='completed' or doc['archiveState']=='complete'))
        ports=doc['projectSnapshot']['ports']
        require(type(ports) is list and all(natural(p['id']) for p in ports)
                and sorted(p['id'] for p in ports)==list(range(1,9)))
        p8,=[p for p in ports if p['id']==8]
        require(p8['role']=='waste')
        links=connections(doc['projectSnapshot']['hardware'])
        for role,kind in (('pump',512),('valve',1)):
            require(encoded(doc['deviceIdentities'][role])==encoded([128,4,kind,256,0])
                    and links[role]['address']==128 and links[role]['baudrate']==9600)
        trace=[(stamp(row['txAt']),row) for row in s.get('wireTrace',())]
        buckets={}
        seen=set()
        verified=0
        for e in events:
            k=e.get('kind')
            if k not in (*_P1_EVENTS,'automatic_p1_waste_unconfirmed',*_HOME_EVENTS,_ASSESS_EVENT,'automatic_zero_review',
                         'automatic_comm_review','stroke_verified'):
                continue
            i=e['strokeIndex']
            require(natural(i,total) and i)
            if k in (*_P1_EVENTS,'automatic_p1_waste_unconfirmed') or e.get('p1WasteReviewed') or 'p1Waste' in (e.get('evidence') or {}):
                require(i==verified+1)
                seen.add(i)
            buckets.setdefault(i,[]).append(e)
            if k=='stroke_verified':
                verified+=1
                require(i==verified)
        complete=s['state']=='completed'
        require(not complete or verified==total and not s.get('p1WasteUnconfirmed') and not s.get('autoP8HomeUnconfirmed'))
        pending=total in seen and total>verified
        if pending:
            require(s['state'] in ('fault','stopped'))
            seen.remove(total)
        # The last pre-switch probe can return to zero while still at P1.
        # A reservation in that case must not be counted as a P8 switch.
        for i in tuple(seen):
            records=buckets[i]
            if tuple(e['kind'] for e in records)==(_P1_EVENTS[0],'automatic_zero_review','stroke_verified'):
                ev=records[1]['evidence']
                require('p1RecoveredBeforeSwitch' in ev and 'p1Waste' not in ev
                        and not records[2].get('p1WasteReviewed') and records[2]['portId']==1)
                seen.remove(i)
        require(count==len(seen))
        rows=[_p1_receipt(doc,buckets[i],links,trace) for i in sorted(seen)]
        if rows:
            levels=review_counts(doc,strokes)
            require(levels and count<=levels['level2'])
        return dict(p1Waste=rows,p1WastePending=pending,p1HomePending=_p1_pending(doc))
    except (AttributeError,TypeError,ValueError,KeyError,OverflowError,IndexError):
        return dict(p1WasteIssue=True,p1HomePending=_p1_pending(doc))


def _combined_review(doc, strokes=None, *, end_seal=None):
    home=_endpoint_review(doc,strokes,end_seal=end_seal)
    comm=_comm_review(doc,strokes)
    comm.update(_p1_waste085(doc,strokes))
    comm.update(_boundary084(doc,{r['strokeIndex'] for r in comm.get('p1Waste',())}))
    return dict(home or {},**comm) if comm else home


def _endpoint_review(doc, strokes=None, *, end_seal=None):
    """Read-only receipts are independent of P8 optical return requests."""
    out=auto_home_review(doc,strokes)
    if doc.get('appVersion') not in ('0.7.12','0.7.13','0.7.14','0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0') or doc.get('format')!='microwell-run-archive':
        return out
    events=doc.get('events')
    if type(events) is not list:
        return out
    split=doc['appVersion'] in ('0.7.13','0.7.14','0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0')
    channels=('p1','port') if split else ('p1',)
    checks={}
    numbers=set()
    terminal_index=None
    try:
        terminal=doc.get('summary') or {}
        pending=[k for k in channels if k+'Monitoring' in terminal]
        if (terminal.get('state') in ('stopped','fault') and terminal.get('level2Blocked') is True
                and terminal.get('interruptedMotion')=='dispense' and terminal.get('stopAcknowledged') is True
                and terminal.get('requestedTargetUl')==0 and pending):
            channel,=pending
            port=terminal['interruptedPort']
            phase=terminal['phase']
            if split:
                _route713(doc,terminal['stepId'],phase,port,channel)
            else:
                require(port==1 and phase=='delivery')
            first=terminal['positionAnomaly']
            info=terminal[channel+'Monitoring']
            i=terminal_index=terminal['strokeIndex']
            require(natural(i,10000) and i and first['port']==port and first['strokeIndex']==i
                    and first['raw']==26844 and natural(first['targetRaw'],0)
                    and natural(info['windowMs']) and info['windowMs']==5000
                    and natural(info['resets'],65) and info['resets']>0 and natural(info['observations'],64))
            # A limited observer may have rolled past the STOP. Retain
            # this warning from the summary, separate from successful checks.
            item=dict(strokeIndex=i,windowMs=info['windowMs'],
                      observations=info['observations'],resets=info['resets'])
            if split:
                require(natural(info['verificationMs']) and info['verificationMs']==1500)
                item.update(port=port,phase=phase,verificationMs=1500)
            checks[channel+'Unconfirmed']=item
        last=0
        for e in events:
            if not (type(e) is dict and e.get('kind')=='automatic_zero_review'
                    and type(e.get('evidence')) is dict):
                continue
            flow=e['evidence']
            found=[k for k in channels if k+'Monitoring' in flow]
            if not found:
                continue
            channel,=found
            anomaly=flow['anomaly']
            i=e['strokeIndex']
            speed=anomaly['speed']
            port=e['portId']
            phase=e['phase']
            if split:
                _route713(doc,e['stepId'],phase,port,channel)
            else:
                require(type(port) is int and port==1 and phase=='delivery')
            require(natural(i,terminal['strokeIndex']) and i>last and e['runId']==doc['runId']
                    and e['level']==2 and type(e['stepId']) is str and e['stepId']==anomaly['stepId']
                    and e['volumeConfirmed'] is False and flow['volumeConfirmed'] is False
                    and flow['interruptedMotion']=='dispense' and type(flow['interruptedPort']) is int
                    and flow['interruptedPort']==port and flow['stopAcknowledged'] is True
                    and flow['stopAttempted'] is True and flow['postStopReadback']['reportedStopped'] is True
                    and flow['postStopReadback']['samples']==2 and natural(flow['postStopReadback']['pumpMotion'],0)
                    and 'p8Monitoring' not in flow and anomaly['strokeIndex']==i
                    and type(anomaly['port']) is int and anomaly['port']==port and anomaly['raw']==e['raw']==26844
                    and natural(anomaly['targetRaw'],0) and natural(anomaly['motion'],1)
                    and natural(anomaly['movingAtTargetSamples']) and anomaly['movingAtTargetSamples']>=2
                    and type(speed) is int and speed in (1,2))
            proof=anomaly[channel+'Endpoint']
            require(proof['strokeIndex']==i and natural(proof['positionUl'],0)
                    and natural(proof['targetUl'],0) and proof['speed']==speed
                    and natural(proof['fromUl'],250) and proof['fromUl']>0
                    and natural(proof['motion'],1) and proof['motion']==1
                    and all(type(proof[k]) in (int,float) and 0<=proof[k]<=500
                            for k in ('ageMs','valveAgeMs')))
            stamp(proof['sampleAt'])
            first=flow['firstChipMismatch' if channel=='p1' else 'firstPortMismatch']
            require(first['state']=='mismatch' and first['errorClass']=='ZeroMismatch'
                    and type(first['port']) is int and first['port']==port and first['speed']==speed
                    and natural(first['samples'],2) and first['samples']==len(first['readings'])
                    and first['last']['raw']==26844 and natural(first['last']['targetRaw'],0)
                    and natural(first['last']['motion'],0) and first['last']['speed']==speed)
            monitor=flow[channel+'Monitoring']
            require(doc['appVersion'] in ('0.7.14','0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0') or 'lateRetry' not in monitor)
            require(monitor['observations']==monitor['resets'] and natural(monitor['windowMs']) and monitor['windowMs']==5000
                    and all(natural(monitor[k],64) and monitor[k]>0 for k in ('resets','observations')))
            _zero_groups(flow,speed,port=port)
            item=dict(strokeIndex=i,windowMs=monitor['windowMs'],resets=monitor['resets'],
                      observations=monitor['observations'],zeroChecks=6)
            if split:
                item.update(port=port,phase=phase,**_timing713(monitor,'original',speed,doc['appVersion'] in ('0.7.14','0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0')))
            checks.setdefault(channel,[]).append(item)
            numbers.add(i)
            last=i
        if numbers:
            counts=review_counts(doc,strokes)
            require(counts and len(numbers)+len((out or {}).get('monitoring',[]))<=counts['level2'])
            require(terminal_index not in numbers)
        if terminal_index is not None:
            numbers.add(terminal_index)
        if numbers:
            require(not any(e['kind'] in (*_HOME_EVENTS,_ASSESS_EVENT) and e.get('strokeIndex') in numbers
                            for e in events if type(e) is dict and 'kind' in e))
        if terminal_index is not None and _ended_notice(doc,end_seal):
            checks['scheduleOutcome']='ended_unverified'
        return dict(out or {},**checks) if checks else out
    except (AttributeError,TypeError,ValueError,KeyError,OverflowError,IndexError):
        return dict(out or {},readIssue=True)


def local_home_review(path,doc,strokes):
    # V0.7.12+ runs can carry read-only receipts, independently of
    # P8 consent. A truncated tail cannot certify a complete run history.
    if doc.get('appVersion') not in ('0.7.9','0.7.10','0.7.11','0.7.12','0.7.13','0.7.14','0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0'):
        return
    ack=doc.get('acknowledgements')
    if (doc['appVersion'] not in ('0.7.12','0.7.13','0.7.14','0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0')
            and (type(ack) is not dict or ack.get('autoP8Home') is not True)):
        return auto_home_review(doc,strokes)
    try:
        raw=file_bytes(path)
        require(raw.endswith(b'\n'))
        events=[]
        event={}
        for line in raw.splitlines():
            event=parse(line)
            if (event.get('kind') in (*_HOME_EVENTS,*_P1_EVENTS,'automatic_p1_waste_unconfirmed',_ASSESS_EVENT,'automatic_zero_review')
                    or doc['appVersion'] in ('0.8.3','0.8.4','0.8.5','1.0.0') and event.get('kind') in ('automatic_comm_review','stroke_verified')):
                events.append(event)
        require(event.get('summary')==doc['summary'])
        sealed=False
        if doc.get('appVersion') in ('0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0') and doc['summary'].get('scheduleOutcome')=='ended_unverified':
            sealed=_local_end_seal(path,doc,raw,event)
        checks=_combined_review(dict(doc,events=events),strokes,end_seal=sealed)
        if doc['appVersion'] in ('0.8.4','0.8.5','1.0.0') and checks and (checks.get('commResumes') or checks.get('boundaryReadRetries') or checks.get('p1Waste')):
            if doc['summary']['state']=='completed':
                seal=parse(file_bytes(path.with_suffix('.manifest.json'),2048))
                require(seal.get('runId')==doc['runId'] and seal.get('eventsSHA256')==sha256(raw).hexdigest()
                        and seal.get('snapshotSHA256')==sha256(file_bytes(path.with_suffix('.snapshot.json'))).hexdigest()
                        and natural(seal.get('eventCount')) and seal['eventCount']==raw.count(b'\n'))
            else:
                require(_local_end_seal(path,doc,raw,event))
        return checks
    except (ValueError,TypeError,RecursionError,OSError,OverflowError,KeyError,AttributeError):
        if doc.get('appVersion') in ('0.8.4','0.8.5','1.0.0') and type(doc.get('summary')) is dict:
            comm=bool(doc['summary'].get('autoCommResumeCount'))
            boundary='boundaryReadRetries' in doc['summary']
            diverted=bool(doc['summary'].get('autoP1WasteCount'))
            if comm or boundary or diverted:
                return dict(commIssue=comm,boundaryIssue=boundary,p1WasteIssue=diverted)
        if type(ack) is not dict or ack.get('autoP8Home') is not True:
            return {'readIssue':True}
        return {'inconsistent':True,'unconfirmed':doc['summary'].get('autoP8HomeUnconfirmed') is True}


def _interframe_review(result,s):
    """Summarize the retained software trace. Never append isolated bytes to a sample."""
    trace=s.get('transactionTrace')
    if type(trace) is not list or not trace or len(trace)>1024:
        return
    links=result['evidence']['links']
    blocked=drained=0
    for tx in trace:
        if type(tx) is not dict or tx.get('operation') not in ('exchange','verify_and_stop'):
            continue
        role=next((k for k,v in links.items() if v['port']==tx.get('port')),None)
        if role is None:
            continue
        if (tx.get('operation')=='exchange' and tx.get('function')==3
                and tx.get('errorClass')=='ReadBudgetError' and tx.get('address')==links[role]['address']
                and natural(tx.get('txBytes'),0) and natural(tx.get('rxBytes'),0)):
            blocked+=1
        info=tx.get('isolation')
        if (role!='pump' or tx.get('operation')!='verify_and_stop' or type(info) is not dict
                or info.get('port')!=tx['port']):
            continue
        req,fragment=info.get('failedRequestHex'),info.get('drainedHex')
        if not (isinstance(req,str) and re.fullmatch('[A-F0-9]{2}( [A-F0-9]{2}){7}',req)
                and isinstance(fragment,str) and len(fragment)<=764
                and re.fullmatch('[A-F0-9]{2}( [A-F0-9]{2})*',fragment)):
            continue
        raw=bytes.fromhex(req)
        if raw[0]==links[role]['address'] and raw[1]==3 and crc(raw)==0:
            drained+=len(bytes.fromhex(fragment))
    lines=result['notes']
    if blocked:
        result.setdefault('transportReview',{})['withheldReads']=blocked
        lines.insert(0,f"保留的通訊末段有 {blocked} 筆唯讀查詢因剩餘時間不足而未送出，未列入無回覆次數。")
    if drained:
        result.setdefault('transportReview',{})['isolatedBytes']=drained
        lines.insert(0,f"STOP 前核對另隔離 {drained} 個位元組，未將它們用於判定馬達狀態或 STOP 結果。")


def _valve_budget_review(result,s,terminal):
    """Correlate a withheld valve query with the actual pump retry and STOP.

    A withheld read has no wire row. Align the two traces on the matched
    STOP instead of treating the previous valve response as its answer.
    """
    try:
        d=result['evidence']
        links=d['links']
        tx=s['faultTransaction']
        require(s['state']=='fault' and s['interruptedMotion']=='dispense'
                and s['faultDevice']=='valve' and s['stopAttempted'] is True
                and s['stopAcknowledged'] is True and not s.get('stopWritePrevented')
                and not s.get('stopError') and not s.get('positionAnomaly')
                and natural(s['requestedTargetUl'],0) and natural(s['pumpPositionUl'],0)
                and natural(s['pumpTargetUl'],0) and natural(s['pumpMotion'],0)
                and tx['noReply'] is False and result.get('transportReview',{}).get('withheldReads'))
        trace=s['transactionTrace']
        boundary=max(i for i,x in enumerate(trace) if x['operation']=='verify_and_stop')
        require(trace[boundary]['acknowledged'] is True and trace[boundary]['port']==links['pump']['port'])
        exchanges=[x for x in trace[:boundary] if x['operation']=='exchange']
        missed=exchanges[-8]
        withheld=exchanges[-1]
        budget=withheld['timeoutMs']
        require(all((x['function'],x['register'],x['count'],x['errorClass'])==(3,1,2,'ReadBudgetError')
                    for x in (tx,withheld)) and withheld['port']==links['valve']['port']
                and withheld['address']==links['valve']['address']
                and natural(withheld['txBytes'],0) and natural(withheld['rxBytes'],0)
                and 'sendOffsetMs' not in withheld and 'reply' not in withheld
                and type(budget) in (int,float) and 0<=budget<60000)
        retry=s['lastPumpReadRetry']
        require(retry['strokeIndex']==s['strokeIndex'] and retry['port']==s['interruptedPort']
                and retry['stepId']==s['stepId'] and retry['missedExchange']==missed
                and retry['transaction']['noReply'] is True and missed['errorClass']=='NoResponse')
        start,end=stamp(s['stopRequestedAt']),stamp(s['stopResultAt'])
        i,=[j for j,f in enumerate(terminal) if f['stop'] and stamp(f['at'])>=start]
        require(i>=9 and terminal[i]['ok'] and stamp(terminal[i]['at'])<=end<=stamp(s['endedAt']))
        before=terminal[i-9:i-1]
        zero,timeout,identity,pos,goal,speed,motion,valve=before
        row=d['terminal'][i-8]
        require(_is(terminal[i-1],'pump',27,3) and stamp(valve['at'])<=start
                and _is(zero,'pump',3,2) and zero['words']==[0,0]
                and (timeout['role'],timeout['fn'],timeout['reg'],timeout['val'])==('pump',3,7,2)
                and row['result']=='NoResponse' and row['txHex'] and not row['rxHex']
                and 'requestHex' not in row and _identity(identity,'pump',links)
                and _identity(valve,'valve',links)
                and all(_is(f,'pump',reg,1) for f,reg in zip((pos,goal,speed,motion),(3,4,7,8)))
                and pos['words']==goal['words']==motion['words']==[0]
                and speed['words'][0] in (1,2) and speed['words'][0]==s['pumpSpeedUlSec'])
        for j,(f,x) in enumerate(zip(before,exchanges[-9:-1])):
            link=links[f['role']]
            require(f['n']==terminal[i]['n']-9+j and x['port']==link['port']
                    and x['address']==link['address'] and x['txBytes']==8
                    and (x['function'],x['register'],x['count'])==(3,f['reg'],f['val'])
                    and (x['rxBytes']==5+2*f['val'] and x.get('reply')==f['words']
                         if f['ok'] else natural(x['rxBytes'],0) and 'reply' not in x))
    except (AttributeError,TypeError,ValueError,KeyError,OverflowError,IndexError):
        return
    result['transportReview']['valveBudget']=dict(
        zeroSeq=zero['n'],motionTimeoutSeq=timeout['n'],splitMotionSeq=motion['n'],
        valveIdentitySeq=valve['n'],timeoutMs=budget,txBytes=0,stopEchoSeq=terminal[i]['n'])
    result['headline']='閥位查詢時間不足，未送出查詢。已收到 STOP 回覆'
    result['notes'][:0]=[
        f"第 {zero['n']} 筆已讀到 0／0，下一筆幫浦速度與運動查詢逾時。拆開重讀後，位置與目標均為 0，運動旗標為 0。",
        f"閥門已回覆身分查詢。接著的閥位查詢剩 {budget:.3f} ms，程式未送出封包（0 位元組），不能判為閥門無回覆。",
        "這輪沒有新閥位讀值。幫浦回讀與 STOP 回覆均無法證明實際到液量。"]


def _lost_stop084(result,summary,terminal):
    """Diagnose a final STOP failure without inferring physical state."""
    d=result['evidence']
    if d['version'] not in ('0.8.4','0.8.5','1.0.0') or summary.get('state')!='fault':
        return False
    try:
        start,stop=stamp(summary['stopRequestedAt']),stamp(summary['stopResultAt'])
        require(start<=stop<=stamp(summary['endedAt'])
                and summary['interruptedMotion']=='dispense'
                and summary['stopAttempted'] is True and summary['stopAcknowledged'] is False
                and summary['stopWritePrevented'] is False and summary['stopError'])
        rows=d['terminal']
        require(rows and stamp(rows[0]['txAt'])<=start)
        frame,row=next((f,x) for f,x in zip(terminal,rows)
                       if f['stop'] and stamp(x['txAt'])>=start)
        require(not frame['ok'] and 'requestHex' not in row
                and row['result']=='NoResponse' and row['rxHex']==''
                and stamp(row['endAt'])<=stop
                and [f['n'] for f in terminal if f['fn']==6 and stamp(f['at'])>=start]==[frame['n']])
    except (TypeError,ValueError,AttributeError,KeyError,OverflowError,IndexError,StopIteration):
        return False
    result.setdefault('transportReview',{}).update(stopDisposition='sent_no_echo',
                                                    stopSeq=frame['n'],stopWriteAttempts=1)
    result['headline']='排液中斷，已送出 STOP，未在時限內收到回覆'
    result['notes'].insert(0,f"第 {frame['n']} 筆 STOP 已送出一次。未取得完整續跑證據，無法確認實際停機或排液量。")
    return True


def transport_review(result,summary,terminal):
    """Use trace-consistent facts only. Never pair an incomplete reply with another request."""
    d=result['evidence']
    if type(summary) is not dict or d['version'] not in ('0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0'):
        return
    s=summary
    if d['version'] in ('0.8.2','0.8.3','0.8.4','0.8.5','1.0.0'):
        _interframe_review(result,s)
        if _lost_stop084(result,s,terminal):
            return
        if s.get('faultDevice')=='valve':
            _valve_budget_review(result,s,terminal)
    if s.get('state')!='fault' or s.get('faultDevice')!='pump' or s.get('interruptedMotion')!='dispense':
        return
    try:
        start,stop=stamp(s['stopRequestedAt']),stamp(s['stopResultAt'])
        require(start<=stop<=stamp(s['endedAt']))
        rows=d['terminal']
        attempts=[f for f in terminal if f['stop'] and stamp(f['at'])>=start]
        if not _blocked(s):
            # Only pair a positive STOP result with an actual, matching echo.
            tx=s.get('faultTransaction')
            require(d['version'] in ('0.8.2','0.8.3','0.8.4','0.8.5','1.0.0') and type(tx) is dict and tx['function']==3
                    and not s.get('positionAnomaly') and not s.get('stopWritePrevented')
                    and s.get('stopAttempted') is True and s.get('stopAcknowledged') is True
                    and not s.get('stopError') and len(attempts)==1 and attempts[0]['ok']
                    and stamp(attempts[0]['at'])<=stop)
            if tx.get('errorClass')=='ReadBudgetError':
                require(result.get('transportReview',{}).get('withheldReads'))
                reason='唯讀查詢時間不足'
            elif tx.get('errorClass') in ('ProtocolError','ModbusError','LineNotQuiet'):
                reason='幫浦通訊異常'
            else:
                return
            result['headline']=reason+'，已收到 STOP 回覆'
            result['notes'].insert(0,'排液已中斷。STOP 回覆僅代表指令核對相符，無法證明機械停穩或實際輸送量。')
            return
        require(not attempts)
        review=dict(stopWritePrevented=True)
        if terminal and rows:
            frame,row=terminal[-1],rows[-1]
            if (frame['role']=='pump' and frame['fn']==3 and frame['reg']==27 and frame['val']==3
                    and not frame['ok'] and 'requestHex' not in row and row['txHex']
                    and start<=stamp(row['txAt'])<=stamp(row['endAt'])<=stop):
                size=len(bytes.fromhex(row['rxHex']))
                review.update(precheckSeq=frame['n'],receivedBytes=size)
    except (TypeError,ValueError,KeyError,OverflowError):
        return
    review.update(result.get('transportReview',{}))
    result['transportReview']=review
    result['headline']='排液中斷，未送出 STOP'
    lines=result['notes']
    lines.insert(0,'STOP 寫入前核對未通過。請依 Flow 畫面確認機台現況，無法由該次紀錄判定停穩。')
    if 0<review.get('receivedBytes',0)<11:
        lines.insert(1,f"第 {review['precheckSeq']} 筆身分查詢只收到 {review['receivedBytes']} 個位元組。"
                       '片段無法確認來源或判斷馬達狀態。')
    try:
        # Correlate the last actual pump query before STOP to its logged
        # timeout. Do not infer packet provenance or use the partial data.
        miss=s['faultTransaction']
        tx=next(x for x in reversed(s['transactionTrace']) if x.get('operation')=='exchange')
        f=terminal[-2]
        row=d['terminal'][-2]
        budget=tx['timeoutMs']
        link=d['links']['pump']
        require(f['n']+1==review['precheckSeq'] and f['role']=='pump' and f['fn']==3
                and (f['reg'],f['val']) in ((3,2),(7,2),(27,5)) and not f['ok']
                and row['txHex'] and 'requestHex' not in row and not row['rxHex']
                and stamp(row['endAt'])<=start and link['baudrate']==9600
                and tx['port']==link['port'] and tx['address']==link['address']
                and tx['txBytes']==8 and natural(tx['rxBytes'],0)
                and miss['noReply'] is True and row['result']=='NoResponse'
                and all((x['function'],x['register'],x['count'],x['errorClass'])==
                        (3,f['reg'],f['val'],'NoResponse') for x in (tx,miss))
                and type(budget) in (int,float) and 0<budget<(8+5+2*f['val'])*10000/9600)
        review.update(readSeq=f['n'],timeoutMs=budget)
        lines.insert(1,f"第 {f['n']} 筆查詢的時限僅 {budget:.3f} ms，短於 9600 Bd 下收發完整封包所需時間。")
    except (AttributeError,TypeError,ValueError,KeyError,OverflowError,StopIteration,IndexError):
        return


def analyze(doc, *, local_review=None, local_counts=None, local_p8=None, local_home=None, local_summary=None):
    is_current=doc['format']=='microwell-observation'
    require(is_current or doc['format']=='microwell-run-archive')
    lines=[]
    if is_current:
        d,results=observation(doc)
        if d['captureIssue']:
            lines.append('旁錄曾遺失資料，無法判定目標自行解除。')
        if d['strokes']>len(results):
            lines.append(f"全程 {d['strokes']} 個行程，只保留最後 {len(results)} 個。")
        source='逐行程旁錄'
    else:
        d=extract_archive(doc)
        results=archive_findings(d)
        source='既有紀錄末段'
        if d['version'] in ('0.6.8','0.6.9',*compare610.VERSIONS):
            lines.append('尚未讀到本次旁錄，請稍後再按「讀取最新」。若只有匯出檔，仍可使用以下末段資訊。')
        lines.append('僅有原紀錄的通訊末段，沒有完整的逐行程旁錄。')
        if d['retry']:
            port,p,t,a,m=d['retry']
            lines.append(f"摘要另記 P{port} 的 {p}／{t} 在重讀後到達 {a}／{t}、運動旗標 {m}。這是到達原目標。")
    codes={r['code'] for r in results}
    if 'target_changed' in codes and 'out_of_range' in codes:
        headline='曾觀察到目標變更，另有位置回讀越界'
    elif 'target_changed' in codes:
        headline='有抽液行程在未送 STOP 時讀到目標改為目前位置'
    elif 'held' in codes:
        headline='回報停止時，原目標仍在'
    elif 'out_of_range' in codes:
        headline='回讀越界，未證實目標自行解除'
    elif codes=={'at_goal'} and not d.get('captureIssue'):
        headline='讀到原目標，未觀察到提前解除'
    else:
        headline='現有紀錄不足以確認目標自行解除'
    for r in results:
        prefix=(f"#{r['index']}   P{r['port']}  {'抽液' if r['goal'] else '排液'}  "
                f"{r['rate']} µL/min   " if r['index'] else '')
        lines.append(prefix+r['message'])
    seen={r['stopSeq'] for r in results}
    terminal=[decode(r,d['links']) for r in d['terminal']]
    extra=[]
    for i,x in enumerate(terminal):
        if x['stop'] and x['n'] not in seen:
            end=next((j for j in range(i+1,len(terminal)) if terminal[j]['fn']==6),len(terminal))
            post=samples(terminal[i+1:end],d['links'])
            extra.append(dict(stopSeq=x['n'],stopEcho=x['ok'],postStop=post[-8:]))
            lines.append(f"行程視窗外另有第 {x['n']} 筆 STOP 請求，後續完整位置與運動配對共 {len(post)} 組。")
    counts = sum(r['code']=='target_changed' for r in results)
    if counts:
        lines.append('本次觀察到暫存器變化，無法推論每次都會發生，也無法確認韌體內部狀態。')
    if any(f['stop'] for f in terminal) or any(r.get('stopSeq') for r in results):
        lines.append('STOP 之後的回讀另列。這份報告無法確認實際停機或輸液量。')
    else:
        lines.append('這份報告無法確認實際停機或輸液量。')
    extra_fields={}
    if d['version'] in compare610.VERSIONS:
        cmp=compare610.summary(d,results)
        extra_fields['registerComparison']=cmp
        if d['version'] in ('0.7.8','0.7.9','0.7.10','0.7.11','0.7.12','0.7.13','0.7.14','0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0') and not cmp['byMethod']['B']['marked']:
            # Paired readback is the production mode. No B group is expected.
            if cmp['hits'] or cmp['outsideComparison']:
                headline='排液位置曾回傳 26844' if is_current or d.get('discharge') else '位置曾回傳 26844'
        elif not is_current and cmp['outsideComparison']:
            lines.insert(0,'匯出紀錄末段未附 A、B 標記，此筆不列入兩種讀法的比較。')
            headline='排液位置曾回傳 26844' if d.get('discharge') else '位置曾回傳 26844'
        elif cmp['evidenceWindows'] or any(not r['goal'] for r in results):
            title,notes=compare610.describe(cmp)
            # Keep existing warnings and positive draw findings visible.
            if cmp['hits'] or (codes=={'at_goal'} and not d.get('captureIssue')):
                notes.append(headline)
                headline=title
            else:
                notes.insert(0,title)
            lines=notes+lines
    timings=[r['zeroTiming'] for r in results if 'zeroTiming' in r]
    if timings:
        lines=[timing_line(t) for t in timings]+[
            '間隔以兩筆位置回覆的結束時間計算。未標 A、B 者僅辨識請求寬度。時間差不能用來認定柱塞位移、到液量或鎖定狀態。']+lines
    elif any(r.get('anomaly',{}).get('position')==26844 for r in results):
        lines.insert(0,'缺少連續有效的回零資料，無法計算首次位置 0 至 26844 的間隔。')
    result=dict(format='microwell-check-report', schema=1, analyzer=compare610.VERSION,
                createdAt=datetime.now(timezone.utc).isoformat(), source=source,
                runId=d['runId'],startedAt=d['startedAt'],flow=d['version'],state=d['state'],
                headline=headline,notes=lines,findings=results,additionalStops=extra,evidence=d,
                evidenceSHA256=sha256(encoded(d)).hexdigest(),**extra_fields)
    totals=local_counts if is_current else review_counts(doc)
    if d['version'] in compare610.PER_STROKE and totals is not None:
        result['zeroReviewCounts']=totals
        if totals['level1'] or totals['level2']:
            lines.insert(0,f"整次流程的回零核對通過次數為第一級 {totals['level1']} 次、第二級 {totals['level2']} 次。"
                            '這是流程摘要的累計值，與下方保留的通訊片段分開計算，不能用來確認實際到液量。')
    home=local_home if is_current or local_home is not None else _combined_review(doc)
    if d['version'] in ('0.7.9','0.7.10','0.7.11','0.7.12','0.7.13','0.7.14','0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0') and home:
        # A successful operator review is separate. For this label only,
        # require a consistent last pump pair, even if STOP itself rolled
        # out of the 128-record suffix.
        retained=samples(terminal,d['links']) if home.get('scheduleOutcome') else []
        if (home.get('scheduleOutcome')=='ended_unverified' and d['state']=='fault' and d['version'] in ('0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0')
                and not (d.get('captureIssue') or home.get('inconsistent') or home.get('readIssue')
                         or home.get('unconfirmed')) and terminal and all(x['ok'] for x in terminal)
                and retained and retained[-1]['position']==26844 and retained[-1]['target']==0
                and retained[-1]['motion']==0 and retained[-1]['last']==terminal[-1]['n']
                and any(home.get(k) for k in ('p1Unconfirmed','portUnconfirmed'))):
            result['scheduleOutcome']='ended_unverified'
            result['headline']='排程已結束，末次排液量待核實'
        pending_suffix='' if result.get('scheduleOutcome') else '該行程仍列中斷，請依 Flow 畫面核對。'
        if home.get('p1'):
            result['autoP1Monitoring']=home['p1']
            lines.insert(0,f"本次有 {len(home['p1'])} 個 P1 行程在 STOP 後以唯讀重查完成六輪核對。"
                           '已計入第二級，無法由零點確認實際到液量。')
        if home.get('p1Unconfirmed'):
            result['p1MonitoringUnconfirmed']=home['p1Unconfirmed']
            lines.insert(0,'P1 在 STOP 後進行唯讀重查，未完成自動核對。'+pending_suffix)
        if home.get('port'):
            result['autoPortMonitoring']=home['port']
            ports='、'.join(f'P{p}' for p in sorted({row['port'] for row in home['port']}))
            lines.insert(0,f"另有 {len(home['port'])} 個排液行程在原孔位（{ports}）以唯讀重查通過六輪核對。"
                           '已計入第二級，無法由零點確認實際到液量。')
        if home.get('portUnconfirmed'):
            result['portMonitoringUnconfirmed']=home['portUnconfirmed']
            port=home['portUnconfirmed']['port']
            lines.insert(0,f'P{port} 在 STOP 後進行唯讀重查，未完成自動核對。'+pending_suffix)
        if home.get('readIssue'):
            lines.insert(0,'排液唯讀重查的事件或回讀紀錄不完整，無法確認核對次數。')
        if home.get('inconsistent'):
            lines.insert(0,'P8 自動光電復位的授權、事件或摘要資料不完整或不一致，無法確認核對次數。')
        else:
            if home.get('monitoring'):
                result['autoP8Monitoring']=home['monitoring']
                assessed=sum('finalAssessment' in item for item in home['monitoring'])
                if assessed:
                    lines.insert(0,f"有 {assessed} 個 P8 排廢行程進入最終核對，後續已通過回零核對。"
                                   '請分開查看實際復位次數。')
            if home.get('count'):
                result['autoP8HomeCount']=home['count']
                result['autoP8HomeStrokes']=home['strokes']
                if home.get('endpoints'):
                    result['autoP8HomeEndpoints']=home['endpoints']
                lines.insert(0,f"本次流程有 {home['count']} 次在 P8 自動光電復位後通過回零核對，已計入第二級。"
                               '復位前的餘量與實際排液量未知。')
        repeated=sum('lateRetry' in row for k in ('autoP1Monitoring','autoPortMonitoring','autoP8Monitoring')
                     for row in result.get(k,()))
        if repeated:
            lines.insert(0,f'其中 {repeated} 個排液行程在第 4.420 秒或之後再次出現 26844／0，'
                           '隨即以全新六輪唯讀核對通過。這些行程各計一次，未重送排液。')
        if home.get('unconfirmed'):
            result['autoP8HomeUnconfirmed']=True
            lines.insert(0,'P8 自動光電復位有一筆未核實。請依 Flow 畫面核對，勿重送復位。')
    if d['state']=='fault' and results:
        last=results[-1]
        if (last.get('silentBeforeStop') and 'out_of_range' not in codes and
                not d.get('captureIssue') and last['stopSeq']==max(
                    (x['n'] for x in terminal if x['stop']),default=None)):
            result['headline']='排液中斷，STOP 前幫浦讀取逾時'
            lines.insert(0,'讀取逾時的原因尚未確定。請在 Flow 依畫面引導重新核對，勿以單次回覆判定停穩或輸送量。')
        if (last.get('anomaly',{}).get('position')==26844 and last.get('postStop')
                and not last.get('homeWrites')):
            after=last['postStop'][-1]
            if result.get('scheduleOutcome'):
                lines.insert(0,'STOP 後位置讀值越界，無法換算液量。')
            elif after['position']==26844:
                lines.insert(0,'STOP 後最後一組位置原始值仍為 26844，無法換算液量。'
                               '若 Flow 仍鎖定，依畫面引導核對，或開啟「嚴重異常復原中心」。'
                               '後續復原不計入原行程的完成次數。')
    if result.get('scheduleOutcome')=='ended_unverified':
        lines.insert(0,'Flow 已結束排程，保留末次行程異常紀錄。機台復原與排液結果分開處理，請勿依進度補液。')
    if d['version'] in ('0.8.3','0.8.4','0.8.5','1.0.0') and home:
        if home.get('boundaryIssue'):
            result['boundaryEvidenceIncomplete']=True
            lines.insert(0,'行程結束後的唯讀重查紀錄不完整或互不相符，未列入統計。')
        elif home.get('boundaryReadRetries'):
            retries=result['boundaryReadRetries']=home['boundaryReadRetries']
            lines.insert(0,f'已核對排液終點後有 {len(retries)} 次通訊異常，原孔位唯讀重查通過。這些重查不列入六輪續跑或光電復位次數。')
        if home.get('commIssue'):
            result['commReviewIncomplete']=True
            lines.insert(0,'通訊異常續跑的核對紀錄不完整或互不相符，未列入自動續跑次數。')
        elif home.get('commResumes'):
            checks=home['commResumes']
            prevented=sum(x['stopDisposition']=='prevented' for x in checks)
            noecho=sum(x['stopDisposition']=='sent_no_echo' for x in checks)
            result.update(autoCommResumeCount=len(checks),commResumes=checks)
            receipt=f"其中 {prevented} 次未送出 STOP，{len(checks)-prevented-noecho} 次收到 STOP 回覆"
            if noecho:
                late=sum(x.get('stopLateEcho',False) for x in checks)
                receipt+=f"，{noecho} 次已送出但未在時限內收到回覆。這些 STOP 均未重送"
                if late:
                    receipt+=f"，其中 {late} 次另有遲到回覆，已隔離"
            overview=[f"通訊異常後有 {len(checks)} 個排液行程通過原孔位六輪唯讀核對並自動續跑。"+receipt+"。"]
            resets=sum(x.get('reviewResetCount',0) for x in checks)
            if d['version'] in ('0.8.4','0.8.5','1.0.0'):
                result['commStopCounts']=dict(sent_no_echo=noecho,prevented=prevented,
                                               acknowledged=len(checks)-prevented-noecho)
                result['commReviewResets']=resets
            if d['version'] in ('0.8.5','1.0.0'):
                extended=sum(x['reviewElapsedMs']>=5000 for x in checks)
                if extended:
                    overview.append(f"其中 {extended} 個行程在 5 秒內取得第 1 輪合格回讀，並在接下來 1.5 秒內完成剩下五輪。")
            if resets:
                overview.append(f"限時核對期間共重新計數 {resets} 次。只有最後連續六輪新回讀列入判定。")
            outliers=sum(x.get('rawPosition')==26844 or
                         any(r.get('rawPosition')==26844 for r in x.get('reviewResets',())) for x in checks)
            if outliers:
                overview.append(f"其中 {outliers} 個行程曾出現 26844，後續以原孔位六輪新回讀完成核對，沒有新增光電復位。")
            overview.append("這些行程的讀值為 0／0、運動旗標 0、閥位相符且無警報。實際到液量仍未核實。")
            lines[:0]=overview
            if d['state']=='completed' and '26844' not in result['headline']:
                result['headline']='通訊異常後自動續跑，排程已完成'
    if d['version'] in ('0.8.5','1.0.0') and home:
        if home.get('p1WasteIssue'):
            result['p1WasteEvidenceIncomplete']=True
            lines.insert(0,'P1 轉 P8 的授權、回讀或行程紀錄不完整或不相符，未計入自動復原次數。')
        if home.get('p1Waste'):
            rows=result['p1WasteRecoveries']=home['p1Waste']
            n=result['autoP1WasteCount']=len(rows)
            homes=result['p1WasteHomeCount']=sum(x['homeSent'] for x in rows)
            lines.insert(0,f'本次有 {n} 個行程在 P1 排液末端轉到 P8。其中 {homes} 次執行光電復位，'
                         f'{n-homes} 次只做回零核對。每次均通過六輪核對，已計入第二級。晶片實際到液量待核實，請勿自行補打。')
            if d['state']=='completed':
                result['headline']='P1 轉 P8 復原後完成排程，到液量待核實'
        if home.get('p1HomePending'):
            result['p1WasteHomeUnconfirmed']=True
            lines.insert(0,'P1 轉 P8 後光電復位尚未核實，請依 Flow 畫面處理，勿重送復位。')
        elif home.get('p1WastePending'):
            result['p1WasteUnconfirmed']=True
            lines.insert(0,'P1 轉 P8 的行程尚未核實，未計入自動復原次數。')
    transport_review(result,local_summary if is_current else doc.get('summary'),terminal)
    summary=local_summary if is_current else doc.get('summary')
    if d['version'] in ('0.8.3','0.8.4','0.8.5','1.0.0') and d['state'] in ('fault','stopped') and type(summary) is dict:
        issue=summary.get('lastCommFailure')
        if (type(issue) is dict and issue.get('runId')==d['runId']
                and natural(issue.get('strokeIndex'),10000) and issue['strokeIndex']==summary.get('strokeIndex')
                and issue.get('volumeConfirmed') is False and type(issue.get('rounds')) is list
                and len(issue['rounds'])<=6 and issue.get('reviewError')):
            result['commReviewFailed']=True
            if d['state']=='stopped':
                result['headline']='使用者中止流程，未自動續跑'
            elif 'STOP' not in result['headline'] and '26844' not in result['headline']:
                result['headline']='通訊異常後未通過續跑核對，排液中斷'
            lines.insert(0,'本行程的自動續跑程序未完成。即使曾讀到 0／0，也無法確認實際到液量。')
    return recovery_note(result,local_review or (None if is_current else verified_review(doc)),
                         local_p8 or (None if is_current else p8_zero_review(doc)))


def latest(base):
    folder=base/'MicrowellFlow'/'runs'
    files=[p for p in folder.glob('*.jsonl') if re.fullmatch(UID,p.stem)]
    if not files:
        raise FileNotFoundError('尚未找到本機自動流程。也可直接選擇匯出的 JSON。')
    return max(files,key=lambda p:p.stat().st_mtime_ns)


def local_recovery(path,doc,*,include_p8=False):
    """Use the local run's separate append-only review log, never the
    presence/absence of a marker. Do not propagate personal metadata."""
    try:
        if doc['summary']['state']=='completed':
            return
        raw=file_bytes(path.with_suffix('.recovery.jsonl'),1024*1024)
        require(raw.endswith(b'\n'))
        events=[]
        for line in raw.splitlines(keepends=True):
            row=parse(line)
            event=row['entry']
            payload=(json.dumps(event,allow_nan=False,ensure_ascii=False)+'\n').encode('utf-8')
            require(set(row)=={'entry','sha256'} and event['runId']==doc['runId']
                    and sha256(payload).hexdigest()==row['sha256'])
            events.append(event)
        saved=dict(doc,recoveryEvents=events)
        if include_p8:
            return verified_review(saved),p8_zero_review(saved)
        return verified_review(saved)
    except (AttributeError,OSError,TypeError,ValueError,OverflowError,KeyError,RecursionError):
        return


def _load(path, include_review):
    p=Path(path)
    if p.suffix.lower()!='.jsonl':
        return parse(file_bytes(p)),None,None,None,None,None
    uid=p.stem
    require(re.fullmatch(UID,uid))
    raw=file_bytes(p.with_suffix('.snapshot.json'))
    require(sha256(raw).hexdigest().encode()==file_bytes(p.with_suffix('.snapshot.sha256'),80),
            '流程快照核對失敗。請保留原始檔案。')
    doc=parse(raw)
    require(doc.get('runId')==uid and doc['format']=='microwell-run-archive')
    # Require a complete terminal event. Do not silently fall back to an older run.
    require(not p.is_symlink() and p.is_file())
    with p.open('rb') as log:
        log.seek(0,2)
        length=log.tell()
        log.seek(max(0,length-2*1024*1024))
        tail=log.read(2*1024*1024)
    require(tail.endswith(b'\n'),'尚未取得完整的結尾紀錄。請稍後再按「讀取最新」。')
    doc['summary']=parse(tail.splitlines()[-1]).get('summary')
    require(doc['summary'] and doc['summary'].get('state') in ('fault','stopped','completed'),
            '這次執行尚無結尾紀錄。若流程還在進行，請等它結束後再按「讀取最新」。')
    side=p.parent.parent/'observations'/(uid+'.observe.json')
    counts=None
    if side.exists():
        item=parse(file_bytes(side))
        d=item['payload']
        require(item['format']=='microwell-observation' and d['runId']==uid
                and d['state']==doc['summary']['state'] and d['startedAt']==doc['startedAt']
                and d['links']==connections(doc['projectSnapshot']['hardware'])
                and d['version']==doc['appVersion'] and d['terminal']==doc['summary'].get('wireTrace',[]),
                '旁錄與同次流程不符，未合併兩份紀錄。請保留原檔。')
        counts=review_counts(doc,d['strokes'])
    else:
        item=doc
    reviews=local_recovery(p,doc,include_p8=True) if include_review else None
    review,p8=reviews or (None,None)
    home=local_home_review(p,doc,item['payload']['strokes'] if item is not doc else None) if include_review else None
    return item,review,counts,p8,home,doc['summary']


def read_source(path, *, include_review=False):
    doc,review,_,_,_,_=_load(path,include_review)
    return (doc,review) if include_review else doc


def make_report(base,path=None):
    base=Path(base)
    selected=Path(path) if path else latest(base)
    doc,review,counts,p8,home,summary=_load(selected,True)
    result=analyze(doc,local_review=review,local_counts=counts,local_p8=p8,local_home=home,local_summary=summary)
    dest=base/'MicrowellCheck'/'Reports'
    for p in (dest.parent,dest):
        require(not (p.is_symlink() or p.is_junction()),'報告目錄包含連結，無法寫入。')
        p.mkdir(exist_ok=True)
    name='Microwell_Check_'+datetime.now().strftime('%Y%m%d_%H%M%S')+'_'+result['runId'][:8]+'_'+uuid4().hex[:4]+'.json'
    saved=dest/name
    blob=encoded(result)+b'\n'
    with saved.open('xb') as f:
        f.write(blob)
    require(file_bytes(saved)==blob,'報告寫入核對失敗，請檢查磁碟空間。')
    return result,saved
