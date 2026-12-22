"""1/0 and 2/0 stopped ordinary discharge controls. Requires matrix714.py.
From a directory containing v0713 and v0714 source trees, run
python -B v0714/audit/still714.py v0714
or supply the extracted Windows payload's parent folder named v0714.
"""
from pathlib import Path
import itertools, json, subprocess, sys
import matrix714 as q
assert __debug__


def test(port,speed,position,transient,opt):
    tlog=[]
    active=False
    discharge=count=0
    with q.rig(port,speed,opt) as t:
        raw=t.rig.reply
        def read(p,r,k):
            nonlocal count
            if active and p==q.P and r==3:
                count+=1
                assert k==2
                if count==1:
                    t.pump.update({3:position+1,4:0,7:speed,8:1})
                else:
                    t.pump.update({3:0 if transient and count>=4 else position,4:0,7:speed,8:0})
        def reply(p,tx):
            nonlocal active,discharge
            assert tx!=q.TX_HOME
            result=raw(p,tx)
            if tx[1]==6:
                if p==q.P and tx==q.modbus.write_request(128,4,0):
                    discharge+=1
                    active=discharge==2
                    if active:
                        assert t.valve[1]==t.valve[2]==port
                else:
                    active=False
            if active:
                t.t+=.024
            tlog.append((p,tx.hex(),result.hex()))
            return result
        def wait(seconds):
            tlog.append(('wait',round(seconds,7)))
            t.advance(seconds)
        t.runner.wait=wait
        t.rig.on_read=read
        t.rig.reply=reply
        status=t.execute(state='completed' if transient else 'fault')
        assert status['recoveryRequired']==(not transient)
        assert count>=3
        assert not q.service_guard.pending(t.root) and not status.get('autoP8HomeCount')
        assert not status.get('zeroReviewCounts') and not status.get('positionAnomaly')
        assert t.commands.count(q.STOP)==int(not transient)
        assert t.commands.count(q.HOME)==0
        if not transient:
            assert t.commands[-1]==q.STOP and discharge==2
        else:
            assert discharge==(5 if port==8 else 3)
        return [len(t.rig.frames),q.sha(tlog)]


if __name__=='__main__':
    rows=[test(*case) for case in itertools.product((8,1),(1,2),(1,2),(False,True),(False,True))]
    if q.old:
        if '--json' in sys.argv:
            print(json.dumps(rows))
            sys.exit()
        print('V0.7.13 baseline: all 32 checks passed,',sum(r[0] for r in rows),'exchanges.')
        print('Result digest',q.sha(rows))
    else:
        ref=json.loads(subprocess.check_output([sys.executable,'-B',str(Path(__file__).resolve()),'v0713','--json']))
        assert ref==rows
        print('Memory transport and virtual clock only. No 26844 injected.')
        print('P1 and P8 x 60 and 120 uL/min x stopped 1/0 and 2/0 x transient and persistent x opt-in/out.')
        print('PASS 16 transient shortfalls reached exact 0/0 and completed without STOP or optical return.')
        print('PASS 16 persistent shortfalls stopped, retained lock and did not issue optical return.')
        print('PASS all 32 scenarios with identical ordered TX/RX, ports and waits to V0.7.13,',sum(r[0] for r in rows),'exchanges.')
        print('Result digest',q.sha(rows))
