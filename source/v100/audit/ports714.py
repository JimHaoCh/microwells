"""Full-window tests on validated port roles. Uses matrix714.py and temporary files.
For V1.0.0, run python -B v100/audit/ports714.py v100 from source/.
No hardware. Historical commands from a folder containing v0713/tests and v0714/tests:
    python -B v0714/audit/ports714.py v0713
    python -B v0714/audit/ports714.py v0714
    python -B v0714/audit/ports714.py extracted/v0714
The live application's validator checks the original route before every run.
No changes to the shipping port assignments are made.
"""
import itertools, sys, subprocess, json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import matrix714 as q

assert __debug__
P, V = q.P, q.V
B=26844
DISPENSE = q.modbus.write_request(128,4,0)
POSITION = q.modbus.read_request(128,3,2)
MOTION = q.modbus.read_request(128,7,2)
VALVE = q.modbus.read_request(128,1,2)

def set_protocol(t,destination,phase,speed):
    # Every test has a real source role separate from the discharge role.
    # When the destination changes, permute the entire role/name assignment.
    ports=t.project["ports"]
    original=1 if phase in ("delivery","chip_rinse") else 8
    if destination!=original:
        a,b=ports[original-1],ports[destination-1]
        for key in ("name","role"):
            a[key],b[key]=b[key],a[key]
    get=lambda role:next(p['id'] for p in ports if p['role']==role and (role=='chip' or p['id']!=8))
    if phase in ("wash","chip_rinse"):
        if phase=="chip_rinse":
            src=7
            assert destination==1
            step=q.recipes.wash(40,chip=True)
        else:
            try:src=get("wash")
            except StopIteration:
                # Keep the wash source distinct from starting valve position 8.
                a,b=ports[7],ports[5]
                for key in ("name","role"):a[key],b[key]=b[key],a[key]
                src=get("wash")
            step=dict(q.recipes.wash(40),washPort=src,wastePort=destination)
        rate=2
    elif phase=="delivery":
        src=get("reagent")
        step=dict(q.recipes.infusion(amount=20,line=20),sourcePort=src,chipPort=destination)
        rate=2
    else:
        assert phase=="conditioning"
        src=get("reagent")
        step=dict(q.recipes.infusion(amount=20,line=20,condition=40,cycles=1),
                  sourcePort=src,chipPort=get("chip"),wastePort=destination,aspirateFlowUlMin=speed*60)
        rate=speed
    step['flowUlMin']=speed*60
    # A later scheduled action must also execute. A wait is used here to
    # avoid making the subsequent action a source of additional pump writes.
    t.project['steps']=[step,dict(id="after",type="wait",durationSec=.5)]
    planned=[(V,2,src),(P,7,rate),(P,4,40),(V,2,destination),(P,7,speed),(P,4,0),q.STOP]
    later=[]
    if phase=="conditioning":
        later=[(V,2,src),(P,7,speed),(P,4,40),(V,2,step['chipPort']),(P,7,speed),(P,4,0)]
    q.executor.validate_project(t.project,t.acks)
    return planned,later

def run(route,phase,speed,opt,test,post=False,initial_zero=False):
    authority=opt and route==8 and phase in ('wash','conditioning')
    assert not post or authority
    assert not initial_zero or post
    target={'4999':4.999,'5000':5.,'5001':5.001,'pass-six':4.999,'fail-six':4.999,'late-flap':4.999}.get(test,4.)
    # The original incident occurs on round 6 at t=5.150 s. Other
    # cases deliberately hit the observation and verification boundaries.
    retry=test.startswith("retry-") or test=="late-flap"
    new=test[6:] if test.startswith("retry-") else ""
    if new.startswith("row"):target=4.999
    relapse_round=int(new[-1]) if new.startswith("row") else 6
    relapse_time={"4999":4.999,"5000":5.0,"5001":5.001}.get(new,5.15)
    # When at least one complete observation budget remains, a fresh
    # probe precedes the six rows. From 4420 ms, the retry starts directly.
    reprobe=new=='4419' or (q.old and new in ('4420','4421'))
    if new in ('4419','4420','4421'):
        target=3.500
        relapse_time=int(new)/1000
    if new in ('initial-limit','initial-over'):
        # Both three-row groups must finish within 750 ms each. The
        # 26844 reply in group two contains just its pump half.
        relapse_time=5.499 if new=='initial-limit' else 5.501
    if test=="late-flap" or new.startswith("row"):relapse_time=None
    fault=new if retry else test
    final_row=relapse_round+6+int(reprobe) if retry else 6
    retried_at=candidate_cut=retry_cut=retry_end=None
    first=False
    active=stopped=homed=False
    before=after=seen=count_pre=0
    origin=home_at=trigger=restored=stop_start=None
    sent=False
    fired=False
    wire=[]
    events=[]
    review_stamps=[]
    with q.rig(route,speed,opt) as t:
        planned,later=set_protocol(t,route,phase,speed)
        orig=t.rig.reply
        marks=q.capture_review(t.runner,wire)
        emit=t.runner.event
        def event(*args,**kwargs):
            if kwargs.get('kind')=='automatic_zero_review':review_stamps.append(t.t)
            if kwargs.get('kind')=='automatic_p8_assessment':events.append((t.t,len(wire)))
            return emit(*args,**kwargs)
        t.runner.event=event
        def setpump(value,motion=0):
            t.pump.update({3:value,4:0,7:speed,8:motion})
        def read(device,reg,count):
            nonlocal before,after,seen,first,count_pre
            if not active or device!=P or reg!=3:return
            assert count==2
            if not stopped:
                before+=1
                setpump((2,1,0,0,B)[min(before,5)-1],1)
                return
            if post and not homed:
                count_pre+=1
                setpump(B)
                return
            after+=1
            if origin is None:
                # On HOME, a first stopped zero may immediately relapse during
                # its six checks. Its clock must not restart on that relapse.
                setpump(0 if initial_zero else B)
                return
            if not first:
                # A 20-ms model exchange takes ~200 ms per complete probe.
                # Trigger the desired response time only on a complete probe.
                if t.t-origin < target-.28:
                    setpump(B)
                    return
                first=True
                setpump(0)
                return
            seen+=1
            bad=(test=='flap' and seen==3 or retry and seen==relapse_round
                 or new=='relapse1' and seen==relapse_round+1
                 or new=='relapse6' and seen==final_row)
            setpump(B if bad else 0)
            if retry and seen==relapse_round:
                if new=='bad-motion':t.pump[8]=1
                if new=='bad-speed':t.pump[7]=3-speed
                if new=='bad-target':t.pump[4]=1
                if new=='bad-position':t.pump[3]=B+1
            if seen==final_row:
                if fault=='speed':t.pump[7]=3-speed
                if fault=='motion':t.pump[8]=1
                if fault=='position':t.pump[3]=1
                if fault=='target':t.pump[4]=1
        def reply(p,tx):
            nonlocal active,stopped,homed,origin,stop_start,trigger,restored,home_at,sent,fired
            nonlocal retried_at,retry_cut,retry_end,candidate_cut
            if p==P and tx==q.TX_HOME:
                assert post and not sent and authority and stopped
                assert q.service_guard.pending(t.root)
                assert t.valve[1]==t.valve[2]==8
                assert [t.pump[i] for i in (3,4,7,8,31)]==[B,0,speed,0,0]
                assert not t.valve[31]
                sent=homed=True
                home_at=t.t
                assert t.t-stop_start>=5
                t.rig.frames.append((p,tx))
                rx=tx
            else:
                rx=orig(p,tx)
                if tx[1]==6:
                    if p==P and tx==DISPENSE and not stopped:
                        active=True
                    elif p==P and tx==q.TX_STOP:
                        assert active and not stopped
                        stopped=True
                        setpump(B)
                    else:
                        active=False
            if active:
                delay=.020
                if trigger is not None and retried_at is None and retry and relapse_time is not None:
                    # 5 complete rows, then the pump portion of row 6.
                    # 28 frames and 4 x 60 ms pauses up to the mismatch.
                    delay=(relapse_time-target-.24)/28
                    if new in ('initial-limit','initial-over'):
                        # Count the 15 FC03 exchanges in the first triplet.
                        if len(wire)-candidate_cut<15:
                            delay=(.7495-.12)/15
                        else:
                            delay=(relapse_time-target-.7495-.12)/13
                if (trigger is not None and fault in ('pass-six','fail-six')
                        and (not retry or retried_at is not None) and not marks):
                    # Complete three rows in 749.5 ms, then take either
                    # 749.5 ms or 751.5 ms for the independent second group.
                    delay=(.7495-.12)/15
                t.t+=delay
                if stopped and p==P and tx==MOTION:
                    if stop_start is None and before>=5 and t.pump[3]==B and (after or count_pre):
                        stop_start=t.t
                    if origin is None and after and t.pump[3]==(0 if initial_zero else B):
                        origin=t.t
                    if first and trigger is None:
                        extra=target-(t.t-origin)
                        assert -.0001<=extra<.31,(extra,t.t-origin,after)
                        t.t=origin+target
                        trigger=t.t
                        candidate_cut=len(wire)+1
                        if test=='probe-timeout':
                            t.t+=.501
                            fired=True
                        assert abs(trigger-origin-target)<1e-6
                    if first and test=='flap' and seen==4:restored=t.t
                    if reprobe and seen==relapse_round+1:restored=t.t
                    if first and retry and seen==relapse_round and retried_at is None:
                        if relapse_time is not None:
                            assert abs(t.t-origin-relapse_time)<1e-6
                            t.t=origin+relapse_time
                        retried_at=t.t
                        retry_cut=len(wire)+1
                        expected_speed=3-speed if new=='bad-speed' else speed
                        assert q.modbus.decode_response(tx,rx)==[expected_speed,int(new=='bad-motion')]
                        assert t.pump[3]==B+int(new=='bad-position') and t.pump[4]==int(new=='bad-target')
                        if new=='bad-crc':rx=rx[:-1]+bytes([rx[-1]^1])
                        if new=='bad-drop':rx=b''
                if first and trigger and seen==final_row-1 and p==V and tx==VALVE:
                    if fault=='valve': t.valve[1]=route%8+1
                    if fault=='goal-valve':t.valve[2]=route%8+1
                    if fault=='pump-alarm':t.pump[31]=1
                    if fault=='valve-alarm':t.valve[31]=1
                    if fault=='cancel':t.runner.stop()
                    if fault in ('valve','goal-valve','valve-alarm','pump-alarm','cancel'):fired=True
                if first and seen==final_row and not marks and p==P and tx==MOTION:
                    if fault in ('speed','motion'):fired=True
                    if fault=='crc':rx=rx[:-1]+bytes([rx[-1]^1]); fired=True
                    if fault=='drop':rx=b''; fired=True
                if first and seen==final_row and not marks and p==P and tx==POSITION and fault in ('position','target'):
                    fired=True
                if first and seen==final_row and not marks and p==V and tx==VALVE and fault=='fail-six':
                    t.t+=.002; fired=True
                if retried_at is not None and not marks and p==V and tx==VALVE and seen==final_row:
                    retry_end=t.t
            wire.append((p,tx,rx))
            return rx
        t.rig.on_read=read
        t.rig.reply=reply
        t.runner.start(t.project,t.acks,x1_check=t.check)
        t.runner.thread.join(12)
        assert not t.runner.thread.is_alive()
        s=t.runner.snapshot()
        outcome=s['state']
        assert stopped and before==5,(before,s.get('error'),outcome,t.commands)
        assert [(p,tx) for p,tx,rx in wire]==t.rig.frames
        assert s['recoveryRequired']==t.runner.record.marker.exists()==(outcome!='completed')
        assert not s['physicalStopConfirmed']
        log=t.runner.record.read(s['runId'])
        passed=[e for e in log['events'] if e.get('kind')=='automatic_zero_review']
        success=test in ('4000','4999','pass-six','flap') or (test in ('5000','5001') and authority and not post)
        if retry:
            success=reprobe or (not q.old and (test=='late-flap' or
                new in ('4420','4421','4999','5000','5001','5150','pass-six','initial-limit') or new.startswith('row')))
        expected='completed' if success else 'stopped' if fault=='cancel' and (not retry or not q.old) else 'fault'
        detail=(outcome,test,s.get('error'),route,phase,speed,opt,post,first,origin,t.t,after,trigger,seen,events)
        assert outcome==expected,detail
        assert first and trigger is not None,detail
        if initial_zero:
            home_slot=next(i for i,(p,tx,rx) in enumerate(wire) if p==P and tx==q.TX_HOME)
            positions=[q.modbus.decode_response(tx,rx) for p,tx,rx in wire[home_slot:] if p==P and tx==POSITION]
            assert positions[:2]==[[0,0],[B,0]],positions[:4]
        if test in FAULTS+('fail-six','probe-timeout'):
            assert fired,detail
        if retry:
            assert retried_at is not None and retry_cut,detail
            assert (retried_at>=origin+4.420)==(new!='4419'),detail
            assert 0<retried_at-trigger and (retried_at-trigger<1.5)==(new!='initial-over')
            if not q.old and fault in FAULTS+('fail-six',):
                assert fired,detail
            before_retry=wire[:retry_cut]
            assert before_retry[-2][0:2]==(P,POSITION) and before_retry[-1][0:2]==(P,MOTION)
            previous=[q.modbus.decode_response(tx,rx) for p,tx,rx in before_retry if p==P and tx==POSITION]
            assert previous[-1-relapse_round:]==[[0,0]]*relapse_round+[[B+int(new=='bad-position'),int(new=='bad-target')]]
            # Exact packet count: extra probes, partial credit or a second
            # retry are all forbidden. No writes may intervene.
            fresh=wire[retry_cut:marks[0] if marks else len(wire)]
            assert all(tx[1]==3 for p,tx,rx in fresh)
            if success:
                assert len(fresh)==(37 if reprobe else 30),(detail,len(fresh))
                if reprobe:
                    assert restored is not None and restored<origin+5
                    assert len([tx for p,tx,rx in fresh if p==P and tx==POSITION])==7
                    assert len([tx for p,tx,rx in fresh if p==P and tx==MOTION])==7
                    assert len([tx for p,tx,rx in fresh if p==V and tx==VALVE])==7
                assert retry_end is not None and abs(retry_end-review_stamps[0])<1e-6
                assert 0<retry_end-retried_at<1.5
            else:
                assert len(fresh)<=30,(detail,len(fresh))
                if q.old or new=='initial-over' or new.startswith('bad-'):
                    assert not fresh,(detail,len(fresh))
                if not q.old and new in ('relapse1','relapse6'):
                    assert len(fresh)==(3 if new=='relapse1' else 28),detail
                    assert q.modbus.decode_response(*fresh[-2][1:])==[B,0]
                    assert q.modbus.decode_response(*fresh[-1][1:])==[speed,0]
                if not q.old and new=='fail-six':
                    assert abs(retry_end-retried_at-1.501)<1e-5
        assert len(passed)==int(success)
        assert t.commands==planned+([q.HOME] if post else [])+(later if success else []),(t.commands,detail)
        assert sent==post
        assert q.service_guard.pending(t.root)==(post and not success)
        if success:
            pairs=q.check_six(wire,marks,route,speed,homed)
            assert passed[0]['portId']==route and passed[0]['volumeConfirmed'] is False
            assert passed[0]['level']==2 and passed[0]['phase']==phase
            assert s['lastCompletedStepId']=='after'
            assert pairs[-7:]==([[B,0]] if retry and not reprobe else [[0,0]])+[[0,0]]*6,detail
            key=('p8Monitoring' if authority else 'p1Monitoring' if phase=='delivery' and route==1 else 'portMonitoring')
            monitor=passed[0]['evidence'][key]
            verify=monitor['verification']
            expected_phase=('postHome' if post else 'finalAssessment' if test in ('5000','5001') else 'preHome') if authority else 'original'
            assert monitor['verificationMs']==1500 and monitor['windowMs']==5000
            assert verify['phase']==expected_phase,(monitor,detail)
            assert 0<=verify['waitMs'] < (3000 if expected_phase=='finalAssessment' else 5000)
            assert 0<=verify['elapsedMs']<1500
            if expected_phase=='finalAssessment':
                assert len(events)==1 and events[0][0]>=origin+5
                # Late zero must be discarded, with both a new stationary
                # zero and six later full checks in the final assessment.
                fresh=wire[events[0][1]:marks[0]]
                assert len([tx for p,tx,rx in fresh if p==P and tx==POSITION])==7
                assert len([tx for p,tx,rx in fresh if p==P and tx==MOTION])==7
                assert len([tx for p,tx,rx in fresh if p==V and tx==VALVE])==7
            else:
                if post:
                    assert len(events)==1 and stop_start+5<=events[0][0]<=home_at
                else:
                    assert not events
                assert abs(verify['waitMs']-1000*((restored or trigger)-origin))<1.01,(monitor,detail)
            if test=='flap':
                assert restored is not None and restored-origin<5
                assert pairs[-8]==[B,0]
            if retry and not reprobe:
                meta=monitor['lateRetry']
                assert meta['count']==1 and meta['windowMs']==1500 and meta['phase']==expected_phase
                assert meta['round']==relapse_round
                assert [meta[k] for k in ('raw','targetRaw','motion','speed')]==[B,0,0,speed]
                assert type(meta['triggerMs']) is int and 4420<=meta['triggerMs']<=6499
                assert type(meta['initialMs']) is int and 0<=meta['initialMs']<=1499
                assert abs(meta['triggerMs']-1000*(retried_at-origin))<1.01
                assert abs(meta['initialMs']-1000*(retried_at-trigger))<1.01
            else:
                assert 'lateRetry' not in monitor
            elapsed=review_stamps[0]-(restored or retried_at or trigger)
            if expected_phase!='finalAssessment':
                assert 0<elapsed<1.5
                assert abs(verify['elapsedMs']-1000*elapsed)<1.01,(monitor,detail)
            if fault=='pass-six':assert abs(elapsed-1.499)<.0001,(elapsed,detail)
        else:
            assert not marks and not review_stamps
        return [route,phase,speed,opt,test,post,outcome,len(wire),int(homed),seen,initial_zero]

ALL=tuple(itertools.product(range(1,9),('delivery','wash','conditioning')))+((1,'chip_rinse'),)
TIMES=('4000','4999','5000','5001','flap','late-flap','pass-six','fail-six','probe-timeout')
FAULTS=('motion','position','target','speed','valve','goal-valve','pump-alarm','valve-alarm','crc','cancel','drop')

def scenarios():
    for (port,phase),speed in itertools.product(ALL,(1,2)):
        for test in TIMES:
            yield (port,phase,speed,False,test,False)
    for (port,phase),speed in itertools.product(ALL,(1,2)):
        # The P8 permission cannot grant movement to a different destination
        # or to a chip assigned to port 8.
        for test in TIMES[:4]:
            yield (port,phase,speed,True,test,False)
    for (port,phase),fault in itertools.product(ALL,FAULTS):
        yield (port,phase,1+port%2,True,fault,False)
    for phase,speed in itertools.product(('wash','conditioning'),(1,2)):
        for test in TIMES+FAULTS:
            yield (8,phase,speed,True,test,True)
        for test in TIMES[:4]:
            yield (8,phase,speed,True,test,True,True)
        for test in TIMES[4:]:
            yield(8,phase,speed,True,test,False)

    # Full primary reproduction on every route and both speeds. The old
    # version must hold immediately without even polling for another zero.
    for (port,phase),speed in itertools.product(ALL,(1,2)):
        yield (port,phase,speed,False,"retry-5150",False)
    for phase,speed,post in itertools.product(('wash','conditioning'),(1,2),(False,True)):
        yield (8,phase,speed,True,"retry-5150",post)
    route_set=((1,'delivery',1,False,False),(4,'wash',2,True,False),
               (8,'delivery',2,True,False),(8,'wash',1,True,False),(8,'conditioning',2,True,True))
    for port,phase,speed,opt,post in route_set:
        for test in ('4419','4420','4421','4999','5000','5001','pass-six','fail-six','relapse1','relapse6',*FAULTS):
            yield (port,phase,speed,opt,'retry-'+test,post)
        for test in ('bad-speed','bad-motion','bad-target','bad-position','bad-drop','bad-crc','initial-limit','initial-over'):
            yield (port,phase,speed,opt,'retry-'+test,post)
        for n in range(1,7):
            yield (port,phase,speed,opt,'retry-row'+str(n),post)

def execute(case):
    try:return run(*case)
    except Exception:
        print('Test context',case,file=sys.stderr,flush=True)
        raise

if __name__=='__main__':
    cases=list(scenarios())
    if len(sys.argv)==3:
        print(json.dumps([execute(row) for row in cases[int(sys.argv[2])::4]]))
        sys.exit(0)
    def worker(i):
        return json.loads(subprocess.check_output([sys.executable,'-B',__file__,sys.argv[1],str(i)]))
    with ThreadPoolExecutor(max_workers=4) as ex:
        rows=[row for part in ex.map(worker,range(4)) for row in part]
    assert len(rows)==len(cases)==len(set(cases))
    print('Offline serial simulation V'+q.VERSION+'. No devices or real-time measurements.')
    print('Full Runner validation and RTU exchanges. P1-P8 as chip (delivery), waste (wash/conditioning); P1 only for chip rinse.')
    print('Times measured from first stopped mismatch to first complete stationary zero reply. Six entirely new pairs required.')
    def show(label,selection):
        n=Counter(row[6] for row in selection)
        print('PASS',label, 'runs',len(selection),'completed',n['completed'],'fault',n['fault'],'cancelled',n['stopped'],'HOME writes',sum(row[8] for row in selection))
    for port in range(1,9):
        show('P'+str(port),[row for row in rows if row[0]==port])
    for test in TIMES:
        subset=[row for row in rows if row[4]==test and not row[3]]
        if subset:show('no opt-in '+test,subset)
    print('pass-six and fail-six finish 6th check at +1499 and +1501 ms; flap before original deadline; late-flap after original deadline.')
    show('opt-in ordinary destinations',[r for r in rows if r[3] and not (r[0]==8 and r[1] in ("wash","conditioning"))])
    show('opt-in P8 before HOME',[r for r in rows if r[3] and not r[5] and r[0]==8 and r[1] in ("wash","conditioning")])
    show('opt-in P8 after HOME',[r for r in rows if r[5]])
    show('incl. initial HOME zero then relapse',[r for r in rows if r[10]])
    show('final-row negative controls',[r for r in rows if r[4] in FAULTS])
    show('V0.7.13 cases',[r for r in rows if not r[4].startswith('retry-')])
    show('4.000 s zero, 5.150 s relapse',[r for r in rows if r[4]=='retry-5150'])
    show('retry each of rounds 1 to 6',[r for r in rows if r[4].startswith('retry-row')])
    show('retry final-row faults',[r for r in rows if r[4].startswith('retry-') and r[4][6:] in FAULTS])
    show('invalid relapse',[r for r in rows if r[4].startswith('retry-bad-')])
    print('Retry boundaries 4419, 4420, 4421 ms: full new probe and six rows before cutoff, direct six at/after cutoff since V0.7.14.')
    for test in ('4419','4420','4421','4999','5000','5001','pass-six','fail-six','relapse1','relapse6','initial-limit','initial-over'):
        show('retry '+test,[r for r in rows if r[4]=='retry-'+test])
    show('ALL',rows)
    print('Result digest',q.sha(sorted(rows)))
