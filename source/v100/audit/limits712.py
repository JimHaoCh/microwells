"""Clock edge probes around the 5-second read phase, final decision, and P1 two-group reservation.

Run python -B v0712/audit/limits712.py v0712 with matrix712.py in the same folder.
All serial I/O and time are simulated. Times are intentional edge conditions.
"""
import sys, itertools
import matrix712 as q
P,V=q.P,q.V
B=26844

def run(test,speed,delta):
    route=1 if test=='p1-reserve' else 8
    ok=delta<0
    home=ok and test in ('final-home','late-entry')
    start=None
    pre=post=final=0
    stopped=sent=admitted=entered=delayed=False
    reads=[]
    with q.rig(route,speed,True) as t:
        t.project['steps']=t.project['steps'][1:2] if route==1 else [dict(q.recipes.wash(100),flowUlMin=speed*60)]
        old=t.rig.reply
        marks=q.capture_review(t.runner,reads)
        original=t.runner.event
        def event(*args,**kwargs):
            nonlocal admitted
            if kwargs.get('kind')=='automatic_p8_assessment':
                assert not admitted and start is not None
                admitted=True
                assert 4.999999<t.t-start<5.5
                if test=='final-home':
                    t.t+=3.-.024*28-.12+delta
                if test=='final-clear':
                    t.t+=3.-.024*44-.30+delta
            return original(*args,**kwargs)
        t.runner.event=event
        def wait(sec):
            nonlocal delayed
            if test=='late-entry' and start is not None and not admitted and abs(t.t+sec-start-5)<1e-7:
                sec+=.50+delta
                delayed=True
            t.advance(sec)
        t.runner.wait=wait
        def read(p,r,m):
            nonlocal pre,post,final
            if not entered or p!=P or r!=3: return
            if not stopped:
                pre+=1
                t.pump.update({3:0 if pre<4 else B,4:0,7:speed,8:1})
            elif not sent:
                post+=1
                if admitted:
                    final+=1
                    bad=(test!='final-clear' and final%2==0)
                elif route==8:
                    bad=post%2==1
                else:
                    bad=post<=15
                t.pump.update({3:B if bad else 0,4:0,7:speed,8:0})
            else:
                t.pump.update({3:0,4:0,7:speed,8:0})
        def reply(p,tx):
            nonlocal entered,stopped,sent,start
            if p==P and tx==q.TX_HOME:
                assert admitted and not sent and final==4 and home
                assert t.t-start<8
                if test=='final-home':
                    assert abs(t.t-start-8-delta)<1e-6
                sent=True
                t.rig.frames.append((p,tx))
                rx=tx
            else:
                rx=old(p,tx)
                if p==P and tx==q.modbus.write_request(128,4,0): entered=True
                if p==P and tx==q.TX_STOP:
                    assert not stopped
                    stopped=True
            if entered:
                t.t+=((3.5+delta-15*.06)/(15*7) if route==1 and start is not None and post<=16 else .024)
            if stopped and post and p==P and tx==q.modbus.read_request(128,7,2) and start is None:
                start=t.t
            reads.append((p,tx,rx))
            return rx
        t.rig.reply=reply
        t.rig.on_read=read
        t.runner.start(t.project,t.acks,x1_check=t.check)
        t.runner.thread.join(10)
        s=t.runner.snapshot()
        assert not t.runner.thread.is_alive()
        assert s['state']==('completed' if ok else 'fault'),(s.get('error'),s['state'],final,post,start,t.t)
        assert stopped and sent==home and t.commands.count(q.HOME)==int(home) and t.commands.count(q.STOP)==1
        assert s['recoveryRequired']==(not ok)
        assert len(marks)>0 if ok else not marks
        if ok:
            q.check_six(reads,marks,route,speed,home)
        if test=='late-entry':
            assert delayed
        if route==1 and not ok:
            assert post==16
        return [s['state'],int(home)]
print("Virtual timer probes. No equipment or physical measurements.")
print("p1-reserve: first zero at t=3.5 s +/- 1 ms (5 seconds less two 750 ms groups).")
print("final-home and final-clear: last decision sample at t=8 seconds +/- 1 ms.")
print("late-entry: late wake-up at t=5.5 seconds +/- 1 ms.")
print("Each result gives terminal state and number of HOME writes.")
for name in ('p1-reserve','final-home','final-clear','late-entry'):
    for speed,delta in itertools.product((1,2),(-.001,.001)):
        try:
            print('PASS',name,speed*60,'uL/min',round(delta*1000),'ms',run(name,speed,delta))
        except Exception:
            print('Exception at',name,speed,delta)
            raise
