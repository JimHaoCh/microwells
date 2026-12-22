"""Offline V0.7.7 FC03 comparison replay. No connection to field equipment.

python -I -B audit/replay_compare610.py --root . --tests tests --archive path.json

Input: the original V0.6.7 wash archive used by replay_zero069.py, not supplied.
Only the transport timing model and two reference times come from that file.
Single-register latency, trajectories, 26844 triggers and STOP outcomes are
synthetic. A/B mode differences are injected to test attribution, not inferred
from historical data. Test actions use only the in-memory RTU fixture.
"""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

PUMP, VALVE = 'COM4', 'COM5'
FORMAT = {'A': [(3,2), (7,2)], 'B': [(3,1), (4,1), (7,1), (8,1)]}
STOP = (PUMP,8,0)


def require(ok, message):
    if not ok:
        raise AssertionError(message)


def validate_evidence(t, state, observed, failure):
    """Use on-disk, serialized evidence, independently of the Check analyzer."""
    import modbus
    marker = t.root / 'observations' / (state['runId'] + '.observe.json')
    obj = json.loads(marker.read_bytes())
    d = obj['payload']
    raw = json.dumps(d, ensure_ascii=False, allow_nan=False, sort_keys=True,
                     separators=(',',':')).encode('utf-8')
    require(sha256(raw).hexdigest()==obj['sha256'] and not d['captureIssue'], 'Observation seal')
    require(d['version']=='0.7.7' and d['terminal']==state['wireTrace'], 'Wrong terminal trace')
    draw, drain = d['windows']
    require(not draw.get('comparison') and drain['goal']==0, 'Draw must not be marked')
    rows = {r['seq']:r for r in drain['head']+drain['tail']}
    marks = drain['comparison']
    require(2 <= len(marks) <= 32 and marks[0][1]=='A', 'Expected bounded A and B observations')
    require(all(x[0]<y[0] and x[1]!=y[1] for x,y in zip(marks, marks[1:])),
            'Lost A/B alternation')
    require(drain['accepted'] == (None if failure else 0), 'Wrong discharge acceptance')
    last = marks[-1][0]
    for n, mode in marks:
        require(n in observed and observed[n][0]==mode, 'Marker disagrees with actual read')
        require(n in rows, 'Test trajectory should retain all relevant samples')
        missing = failure and n==last and mode=='B'
        expected = FORMAT[mode][:1] if missing else FORMAT[mode]
        for j, (reg, count) in enumerate(expected):
            row = rows[n+j]
            sent, rx = (bytes.fromhex(row[f]) for f in ('txHex', 'rxHex'))
            require(row['port']==PUMP and sent==modbus.read_request(128,reg,count),
                    'Marked sequence must match wire request')
            require(t.rig.frames[n+j-1]==(PUMP, sent), 'Stored request does not match transport')
            if row['result']!='ok':
                require(missing and not j and observed[n][2]!='26844' and modbus.crc16(rx)!=0,
                        'Expected only an injected CRC failure')
                continue
            words = modbus.decode_response(sent, rx)
            if not j:
                require(words[0]==int(observed[n][2]), 'Wrong position word in archive')
    return ''.join(mode for _,mode in marks)


def run(port, case, record):
    import desktop, executor, modbus, test_auto036, test_settled067, wire063
    medians, profiles, threshold, raw_at = record
    t = test_auto036.LinkedFlow()
    t.setUp()
    try:
        if port==8:
            step = test_settled067.wash()
            step['aspirateFlowUlMin'] = 60
        else:
            step = test_settled067.infusion(amount=100, line=0)
        t.project['steps'] = [step]
        t.runner.app_version = desktop.VERSION
        amount, intake, speed = step['volumeUl'], step['aspirateFlowUlMin']//60, step['flowUlMin']//60
        source = 7 if port==8 else 2
        def advance(seconds):
            t.t += seconds
        modbus.time.sleep = advance
        t.enterContext(patch.object(executor, 'time', SimpleNamespace(monotonic=lambda:t.t, sleep=advance)))
        t.enterContext(patch.object(wire063,'perf_counter_ns', lambda:round(t.t*1e9)))
        draw = discharge = zero = stop = injected = None
        positions, motion = {}, []
        # Use the P8 reference only for that model. The P1 model uses a
        # synthetic onset 1 s after first zero at 1 uL/s.
        onset = raw_at if port==8 else 1000000
        failure = case!='normal'

        def age():
            return round((t.t-zero)*1e6) if zero is not None else -1

        def read(p, reg, count):
            nonlocal zero, injected
            key = (p,modbus.read_request(128,reg,count))
            delay = medians.get(key,.026)
            if zero is not None and stop is None:
                delay = profiles[int(age()>=threshold)].get(key,delay)
            # No single-word position samples exist in the archive. Approximate
            # 3/4 and 7/8 singleton durations using their two-word counterparts
            # less the transmission time of the omitted two bytes.
            if p==PUMP and count==1 and reg in (3,4,7,8) and discharge is not None and stop is None:
                twin = (p,modbus.read_request(128, 3 if reg<7 else 7,2))
                base = medians[twin]
                if zero is not None:
                    base = profiles[int(age()>=threshold)].get(twin,base)
                delay = base-2*11/9600
            advance(delay)
            if p!=PUMP or draw is None:
                return
            if stop is not None:
                t.pump.update({3:0,8:0})
                return
            if discharge is None:
                v = (t.t-draw)*intake
                t.pump.update({3:min(amount,int(v)),8:int(v<amount)})
                return
            remaining = amount-speed*(t.t-discharge)
            current = max(0,int(remaining))
            if zero is None and reg==3 and current==0:
                zero = t.t
            moving = int(failure or remaining>0)
            active = t.runner.status.get('motion')=='dispense'
            if active and reg==3:
                mode = {1:'B',2:'A'}[count]
                n = len(t.rig.frames)
                if failure and age()>=onset and (case=='both' or case.startswith(mode)):
                    require(injected is None, 'Unexpected read after first fault')
                    injected = n
                    if case!='B-crc':
                        current = 26844
                positions[n] = mode,age(),str(current)
            if active and reg in (7,8) and reg+count>8:
                motion.append((age(),moving))
            t.pump.update({3:current,8:moving})

        def reply(p, reg, tx, rx):
            nonlocal draw, discharge, stop
            if tx[1]==6:
                if p==PUMP and reg==8:
                    stop = age()
                advance(medians.get((p,tx),.026))
                if p==PUMP and reg==4:
                    if int.from_bytes(tx[4:6],'big')==amount:
                        draw = t.t
                    else:
                        discharge = t.t
            elif case=='B-crc' and injected==len(t.rig.frames):
                return rx[:-1]+bytes([rx[-1]^1])
            return rx

        t.rig.on_read, t.rig.filter = read, reply
        state = t.execute(state='fault' if failure else 'completed')
        summary = t.runner.archive(state['runId'])['summary']
        planned = [(VALVE,2,source), (PUMP,7,intake), (PUMP,4,amount),
                   (VALVE,2,port), (PUMP,7,speed), (PUMP,4,0)]
        require(t.commands == planned+([STOP] if failure else []), 'Unplanned writes or missing STOP')
        require(state['recoveryRequired']==failure and not summary['physicalStopConfirmed'],
                'Incorrect recovery or physical stop claim')
        require(zero is not None, 'Expected zero before endpoint')
        marks = validate_evidence(t, state, positions, failure)
        tail = [x for x in positions.values() if x[1]>=0]
        info = ''
        if failure:
            require(injected is not None and injected==max(positions), 'Wrong position fault')
            mode, detected, _ = positions[injected]
            require(detected>=onset and motion[-1][1]==1, 'Expected fault while moving')
            require(stop is not None and summary['stopAcknowledged'] and 'zeroReview' not in summary,
                    'Moving or malformed response may not initiate zero review')
            if case!='B-crc':
                anomaly = summary.get('positionAnomaly') or {}
                require(anomaly.get('raw')==26844 and anomaly['motion']==(1 if mode=='A' else None)
                        and anomaly['targetRaw']==(0 if mode=='A' else None),
                        'Anomaly omitted or stale motion incorrectly credited')
                require((summary.get('postStopReview') or {}).get('samples')==3,
                        'Moving anomaly must retain separate post-STOP samples')
            else:
                require('positionAnomaly' not in summary,'Invalid CRC must not pass as data')
                require(summary['postStopReadback']['reportedStopped'] is None,
                        'Do not credit ambiguous single-word responses after STOP')
            stop_index = t.rig.frames.index((PUMP,modbus.write_request(128,8,0)))
            follow = ([(7,2)] if mode=='A' else [])+[(27,3)]
            require(t.rig.frames[injected:stop_index]==[(PUMP,modbus.read_request(128,r,c)) for r,c in follow],
                    'Unexpected probe or readback between fault and STOP')
            decision = motion[-1][0] if mode=='A' else detected
            require(0 < stop-decision < 50000, 'Unexpected delay in modeled STOP path')
            info = ' injected=%s onset=%.3f read=%.3f STOP=%.3f after-last-reply=%.3f' % (
                mode,onset/1000,detected/1000,stop/1000,(stop-decision)/1000)
        else:
            require(stop is None and len(motion)>=2 and not any(x[1] for x in motion[-2:]) and
                    motion[-1][0]-motion[-2][0]>=60000 and state.get('matchingPumpSamples',0)>=2,
                    'Missing independent stopped evidence')
            info = ' confirmed=%0.3f STOP=none' % (motion[-1][0]/1000)
        require(all(0<y[1]-x[1]<500000 for x,y in zip(tail,tail[1:])), 'Stale zero position')
        print('P%d %3d uL/min %-7s %s A=%d B=%d%s' % (
            port, speed*60,case,state['state'],marks.count('A'),marks.count('B'),info))
    finally:
        try:
            t.tearDown()
        finally:
            t.doCleanups()


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument('--root', type=Path, required=True)
    p.add_argument('--tests', type=Path)
    p.add_argument('--archive', type=Path, required=True)
    a = p.parse_args()
    root = a.root.resolve()
    app, vendor = root/'payload'/'app', root/'payload'/'vendor'
    tests = a.tests.resolve() if a.tests else root/'tests'
    sys.path[:0] = list(map(str,(app,vendor,tests,Path(__file__).resolve().parent)))
    import desktop, executor, modbus, wire063, test_auto036, replay_zero069
    require(desktop.VERSION=='0.7.7' and all(Path(m.__file__).resolve().is_relative_to(app)
            for m in (desktop,executor,modbus,wire063)) and
            Path(test_auto036.__file__).resolve().parent==tests, 'Unexpected package or fixture')
    record = replay_zero069.capture(a.archive)
    print('Simulated V0.7.7. Time in ms from first zero. Reference medians + RTU guards.')
    print('Single-word timing and trajectories are modeled. No OS/open jitter or actual STOP measurement.')
    print('A-only/B-only/both = injected sustained moving 26844. B-crc = injected frame error.')
    for port in (1,8):
        for case in ('normal','both','A-only','B-only','B-crc'):
            run(port,case,record)
    print('PASS. Ten simulated scenarios. No Windows runtime, firmware, USB or hardware tested.')


if __name__=='__main__':
    main()
