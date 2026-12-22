"""Usage from source/: python -B v100/audit/upgrade081.py v085 v100
The original v080 and v082 fixture trees can also be used as the first argument.
Use previously shipped and current module trees in separate interpreters.
Only synthetic USB sockets, temporary files and recorded tail frames.
"""
from pathlib import Path
import subprocess,sys,tempfile,json
from types import SimpleNamespace
from unittest.mock import patch
import time

if not __debug__:
    raise RuntimeError('Assertions required')
if len(sys.argv)==3:
    with tempfile.TemporaryDirectory() as folder:
        for phase,base in zip(['save','load'],sys.argv[1:]):
            subprocess.run([sys.executable,'-B',__file__,phase,base,folder],check=True)
    raise SystemExit
phase,target,folder=sys.argv[1],Path(sys.argv[2]).resolve(),Path(sys.argv[3])
root=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(target/'payload/app'),str(target/'payload/vendor'),str(root/'tests')]
import desktop,executor,modbus,shutil
from desktop import storage
from test_field080 import TailReplay,NoDelayEvent
from test_auto036 import LinkedFlow
assert Path(executor.__file__).resolve()==target/'payload/app/executor.py'
where=folder/'MicrowellFlow'
if phase=='save':
    assert desktop.VERSION == {'v080':'0.8.0','v082':'0.8.2','v084':'0.8.4','v085':'0.8.5'}[target.name]
    (folder/'saved_version.txt').write_text(desktop.VERSION, encoding='ascii')
    c=TailReplay()
    try:
        p,s,sm=c.replay(120)
        assert s['scheduleOutcome']=='ended_unverified'
        c.rig.runner.shutdown()
        c.cold.shutdown()
        storage.save(c.rig.root/'Desktop/workspace.json',p,dict(lang='zh',wiring='isolated'))
        shutil.copytree(c.rig.root,where)
        print(f'PASS V{desktop.VERSION} 120 uL replay. Original software latch kept.',flush=True)
    finally:c.doCleanups()
elif phase=='load':
    assert desktop.VERSION=='1.0.0'
    from desktop import startup081
    t=LinkedFlow()
    try:
        t.setUp()
        t.addCleanup(t.tearDown)
        p,data,restored=storage.load_workspace(where/'Desktop/workspace.json')
        assert not restored
        t.pump.update({3:0,4:0,7:1,8:0})
        t.valve.update({1:1,2:1})
        runner=executor.Runner(storage=where,app_version=desktop.VERSION)
        t.addCleanup(runner.shutdown)
        rid=runner.snapshot()['runId']
        old=runner.archive(rid)
        saved_version=(folder/'saved_version.txt').read_text(encoding='ascii')
        assert saved_version in ('0.8.0','0.8.2','0.8.4','0.8.5')
        assert old['appVersion']==saved_version and runner.snapshot()['recoveryRequired']
        with patch.object(modbus,'time',SimpleNamespace(monotonic=time.monotonic,sleep=lambda _:None)):
            res=startup081.inspect((p['hardware'],data['wiring'],where,runner,NoDelayEvent(),'zh'),p,lambda:True)
        assert isinstance(res,startup081.Released) and not runner.snapshot()['recoveryRequired']
        new=runner.archive(rid)
        assert old['summary']==new['summary'] and old['events']==new['events']
        assert len(t.rig.frames)==66 and all(tx[1]==3 for _,tx in t.rig.frames)
        assert len(new['recoveryEvents'])==1 and new['recoveryEvents'][0]['automatic'] is True
        print('PASS V1.0.0 fresh process, same workspace, simulated zero. 66 FC03, 0 writes, automatically released, original events and summary unchanged.')
    finally:t.doCleanups()
else:
    raise ValueError('Invalid phase')
