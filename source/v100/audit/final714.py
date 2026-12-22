"""P8 final assessment limits, 7.999/8.001 s and fresh group deadlines.
Offline only. Run with matrix714.py in the same directory:
    python -B v0714/audit/final714.py v0714
    python -B v0714/audit/final714.py unpacked/v0714

Uses a virtual RTU, no I/O to any physical port. The original delivery,
STOP, final review and continuations all run through production Runner.
Only the virtual response data and clock are controlled by the test.
"""
import itertools
import matrix714 as q
P,V=q.P,q.V
B=26844
MOTION=q.modbus.read_request(128,7,2)
VALVE=q.modbus.read_request(128,1,2)
ACTION=q.modbus.write_request(128,4,0)
assert __debug__

def run(mixed,speed,test,delta):
    check_only=test not in ('home','wake')
    good=test in ('clear','home','wake','verify') and delta<0
    expect_home=good and not check_only
    count=pre=after=final=0
    trigger=2 if mixed else 1
    started=assessment=candidate=home_time=reviewed=None
    stopped=homed=delayed=fired=False
    wire=[]
    with q.rig(8,speed,True) as t:
        t.project['steps']=[dict(q.recipes.wash(100),flowUlMin=speed*60),
                            dict(id='after',type='wait',durationSec=.5)]
        old=t.rig.reply
        marks=q.capture_review(t.runner,wire)
        original=t.runner.event
        def event(*args,**kwargs):
            nonlocal assessment,reviewed
            if kwargs.get('kind')=='automatic_zero_review':
                reviewed=t.t
            if kwargs.get('kind')=='automatic_p8_assessment':
                assert started is not None and assessment is None
                assert 5<=t.t-started<5.5
                assessment=t.t
                data=kwargs['assessment']
                assert data['mode']==('oscillation' if mixed else 'persistent')
                assert (data['relapses']>=2)==mixed
                if test=='wake':
                    assert abs(t.t-started-5.5-delta)<1e-6
                else:
                    # Charge journal/scheduling overhead here. All FC03
                    # reads retain a real deadline and their full identity,
                    # alarm, route, position and motion checks.
                    latency=(.024*7*trigger+.06*(trigger-1) if check_only else .024*28+.12)
                    target=started+8+(delta if test in ('home','clear') else -.001)
                    assert target-latency>t.t
                    t.t=target-latency
            return original(*args,**kwargs)
        t.runner.event=event
        def wait(sec):
            nonlocal delayed
            if test=='wake' and started is not None and not delayed and not assessment:
                if abs(t.t+sec-started-5)<1e-7:
                    sec+=.5+delta
                    delayed=True
            t.advance(sec)
        t.runner.wait=wait
        def set_pump(raw,motion=0):
            t.pump.update({3:raw,4:0,7:speed,8:motion})
        def read(p,r,m):
            nonlocal pre,after,final,fired
            if not count or p!=P or r!=3:return
            assert m==2
            if not stopped:
                pre+=1
                set_pump(1 if pre==1 else B,1)
            elif homed:
                set_pump(0)
            elif assessment is None:
                after+=1
                set_pump(0 if mixed and after%2==0 and t.t-started<4 else B)
            else:
                final+=1
                if not check_only:
                    set_pump(0 if mixed and final%2 else B)
                else:
                    set_pump(0)
                    if final-trigger==6 and test in ('relapse','valve','cancel'):
                        fired=True
                        if test=='relapse':set_pump(B)
                        if test=='valve':t.valve[2]=1
                        if test=='cancel':t.runner.stop()
        def reply(p,tx):
            nonlocal count,stopped,homed,started,home_time,candidate,fired
            if p==P and tx==q.TX_HOME:
                assert expect_home and not homed and stopped and final==4
                assert started+5<=t.t<started+8 and assessment is not None
                assert q.service_guard.pending(t.root)
                assert [t.pump[i] for i in (3,4,7,8,31)]==[B,0,speed,0,0]
                assert [t.valve[i] for i in (1,2,31)]==[8,8,0]
                home_time=t.t
                homed=True
                t.rig.frames.append((p,tx))
                rx=tx
            else:
                rx=old(p,tx)
                if p==P and tx==ACTION:
                    count+=1
                if p==P and tx==q.TX_STOP:
                    assert not stopped and count==1
                    stopped=True
                    set_pump(B)
            if count:
                if candidate and not marks and test=='verify':
                    # 15 exchanges + 2 gaps in each 3-sample group.
                    t.t+=(.7495-.12)/15
                    if final-trigger==6 and p==V and tx==VALVE:
                        fired=True
                        t.t+=.001+delta
                else:
                    t.t+=.024
            if stopped and after and p==P and tx==MOTION:
                if started is None:
                    started=t.t
                elif test=='wake' and not assessment and not delayed and 4.70<t.t-started<4.97:
                    t.t=started+4.97
                if assessment is not None and check_only and final==trigger and not candidate:
                    candidate=t.t
            wire.append((p,tx,rx))
            return rx
        t.rig.reply=reply
        t.rig.on_read=read
        t.runner.start(t.project,t.acks,x1_check=t.check)
        t.runner.thread.join(15)
        s=t.runner.snapshot()
        assert not t.runner.thread.is_alive()
        expected='completed' if good else 'stopped' if test=='cancel' else 'fault'
        detail=(s['state'],s.get('error'),after,final,started,assessment,t.t,candidate,reviewed)
        assert s['state']==expected,detail
        assert stopped and homed==expect_home and count==1 and started is not None,detail
        if test=='wake':
            assert delayed and (assessment is not None)==good,detail
        elif test=='home':
            assert final==4,detail
            if good:assert abs(home_time-started-8-delta)<1e-6,detail
        else:
            offset=delta if test=='clear' else -.001
            assert candidate and abs(candidate-started-8-offset)<1e-6,detail
            if test!='clear':assert fired,detail
            if test=='verify' and good:assert abs(reviewed-candidate-1.499)<1e-6,detail
        assert [(p,tx) for p,tx,rx in wire]==t.rig.frames
        assert s['recoveryRequired']==t.runner.record.marker.exists()==(not good)
        assert t.commands==[(V,2,7),(P,7,2),(P,4,100),(V,2,8),(P,7,speed),(P,4,0),q.STOP]+[q.HOME]*int(homed)
        if good:
            assert not q.service_guard.pending(t.root)
            assert s['lastCompletedStepId']=='after'
            q.check_six(wire,marks,8,speed,homed)
            if check_only:
                assert reviewed>started+8 and 0<reviewed-candidate<1.5,detail
        else:
            assert not marks and reviewed is None
        return [s['state'],int(homed),len(wire),q.sha([(p,tx.hex(),rx.hex()) for p,tx,rx in wire])]

if __name__=='__main__':
    rows=[]
    print(q.VERSION,'P8 opted-in final assessment. Virtual RTU and clock. No hardware.')
    print('wake 5.500 s, home and clear 8.000 s, verify 1.500 s after the last qualifying reply. All +/-1 ms.')
    print('Extra controls inject a fault in round six following an eligible 7.999 s zero.')
    for mixed,speed,test in itertools.product((False,True),(1,2),('wake','home','clear','verify','relapse','valve','cancel')):
        for dt in ((-.001,.001) if test in ('wake','home','clear','verify') else (0,)):
            try:row=run(mixed,speed,test,dt)
            except Exception:
                print('Failure in',mixed,speed,test,dt)
                raise
            print('PASS','oscillation' if mixed else 'persistent',speed*60,'uL/min',test,round(dt*1000),'ms',row[0],'HOME',row[1])
            rows.append(row)
    assert len(rows)==44
    print('PASS 44 cases,',sum(r[0]=='completed' for r in rows),'completed,',sum(r[1] for r in rows),'single HOME writes.')
    print('Result digest',q.sha(rows))
