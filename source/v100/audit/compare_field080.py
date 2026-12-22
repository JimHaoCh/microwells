"""Check 0.8.5 vs 1.0.0 transmissions for the two synthetic-prefix/recorded-tail tests."""
from pathlib import Path
import sys, subprocess, json, hashlib

root=Path(__file__).resolve().parents[1]
if not __debug__:
    raise RuntimeError('Run without -O')
if len(sys.argv)==3:
    payload=Path(sys.argv[1]).resolve()
    sys.path[:0]=[str(payload/'app'),str(payload/'vendor'),str(root/'tests')]
    import executor,test_field080,desktop,modbus
    assert desktop.VERSION==sys.argv[2]
    for m in (executor,modbus,desktop,test_field080.service_guard,test_field080.outcome080):
        assert Path(m.__file__).resolve().is_relative_to(payload)
    out=[]
    for vol,prior,extra in [(25,False,False),(120,False,False),(120,True,False),(120,False,True)]:
        sim=test_field080.TailReplay()
        try:
            p,s,a=sim.replay(vol,prior_l2=prior,extra_step=extra)
            rows=[(port,frame.hex()) for port,frame in sim.rig.rig.frames]
            out.append(dict(volume=vol,prior=prior,extra=extra,state=s['state'],
                            writes=sim.rig.commands,frames=rows,display=s.get('scheduleOutcome')))
        finally:
            sim.doCleanups()
    print(json.dumps(out))
else:
    def result(payload,version):
        return json.loads(subprocess.check_output([sys.executable,'-B',__file__,payload,version]))
    print('Full simulated request stream comparison, including both recorded 128-frame tails.')
    print('Setup simulated from recipe and endpoint observations. Extra L2 and trailing hold are counterfactuals.')
    old=result(root.parent/'v085/payload','0.8.5')
    new=result(sys.argv[1] if len(sys.argv)>1 else root/'payload','1.0.0')
    for a,b in zip(old,new,strict=True):
        assert a.pop('display')==b['display']
        display=b.pop('display')
        assert display==('ended_unverified' if a['volume']==120 and not a['extra'] else None)
        assert a==b
        digest=hashlib.sha256(json.dumps(a['frames']).encode()).hexdigest()
        print(a['volume'],'uL priorL2',a['prior'],'trailingHold',a['extra'],len(a['frames']),'requests,',
              len(a['writes']),'writes. Identical port + TX bytes (including CRC). SHA256',digest)
    print('PASS 0.8.5 and 1.0.0. No hardware communication.')
