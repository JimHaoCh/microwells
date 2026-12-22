"""Re-open verified records, simulate failed latch deletion and inspect historical labels."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import sys
import json
from unittest.mock import patch

base = Path(__file__).resolve().parents[1]
home = Path(sys.argv[1]) if len(sys.argv)>1 else base
sys.path[:0] = [str(home/'payload/app'), str(home/'payload/vendor'), str(base/'tests')]
from desktop import application, VERSION, history071
import executor
from run_record import encoded
from test_startup081 import Startup081, WidgetRecorder

assert __debug__ and VERSION=='1.0.0'
assert Path(application.__file__).resolve().is_relative_to(home.resolve())

def verify_history():
    c = Startup081()
    try:
        c.mount()
        c.inspect()
        entry = c.released()
        path = c.runner.record.runs / (c.rid + '.recovery.jsonl')
        orig = path.read_bytes()
        row = dict(id=c.rid, origin='disk', mode='hardware', status='fault')
        def receipt():
            return history071.local_review(c.app,row)[2]
        assert receipt()[1:] == (1,'startup')
        assert '6／6' in history071.recovery_text(c.app.T,receipt())[0]
        n = len(c.t.rig.frames)
        malformed = [orig[:-1],orig+orig,b'{}\n',orig.replace(b'"samples": 6',b'"samples": 7')]
        for value in malformed:
            assert value != orig
            path.write_bytes(value)
            assert receipt() is None
        for change in [
                lambda e:e.update(samples=5), lambda e:e['rounds'].pop(),
                lambda e:e.update(operatorConfirmed=True),lambda e:e.update(physicalStopConfirmed=True),
                lambda e:e.update(automatic=False),lambda e:e.update(deviceWrites=1),
                lambda e:e.update(volumeConfirmed=True),lambda e:e.update(resumed=True),
                lambda e:e['rounds'][-1].update(positionRaw=26844), lambda e:e['rounds'][2].update(motion=1),
                lambda e:e['rounds'][0].update(valveTarget=8),lambda e:e['rounds'][1].update(valvePort=8),
                lambda e:e['rounds'][0].update(targetRaw=1), lambda e:e['rounds'][3].update(speedRaw=2),
                lambda e:e['rounds'][-1].update(singles=[0,0,1,1]),
                lambda e:e['rounds'][4]['pump'].__setitem__(4,1),
                lambda e:e['rounds'][0]['valve'].__setitem__(4,1)]:
            e = deepcopy(entry)
            change(e)
            path.write_bytes(encoded({'entry':e,'sha256':sha256(encoded(e)).hexdigest()}))
            assert receipt() is None,change
        path.write_bytes(orig)
        assert receipt()[1:] == (1,'startup')
        assert len(c.t.rig.frames) == n
        print('PASS intact receipt, four malformed or duplicate records and 17 inconsistent records. History caused zero device requests.')
    finally:
        c.doCleanups()

def deny_unlink():
    c = Startup081()
    try:
        c.mount()
        mark = c.runner.record.marker
        unlink = Path.unlink
        tried = []
        def guarded(self,*a,**kw):
            if self==mark:
                tried.append(self)
                raise PermissionError('simulated latch denial')
            return unlink(self,*a,**kw)
        with patch.object(Path,'unlink',guarded):
            c.inspect()
        assert tried == [mark] and mark.is_file()
        assert history071.lock_state(c.app) == 'held'
        assert c.runner.snapshot()['recoveryRequired']
        events = c.runner.archive(c.rid)['recoveryEvents']
        assert len(events)==1 and events[0]['verification']=='startup-readonly-6'
        assert '機台已自動解鎖' not in c.w.labels()
        c.runner.shutdown()
        runner = executor.Runner(storage=c.t.root, app_version=VERSION)
        c.addCleanup(runner.shutdown)
        w = WidgetRecorder()
        c.addCleanup(w.root.destroy)
        a = application.Application(w.root,c.t.root,runner)
        def io(worker,done):
            a.pending=True
            a.indicate()
            value=worker()
            a.pending=False
            done(value)
        with patch.object(a,'io',side_effect=io):
            for j in w.pending[:]:
                if j[0]=='idle' and j[1].endswith('inspect'):
                    w.tcl.call(j[1])
            if a.callback:
                a.callback()
        assert w.errors==[]
        assert runner.snapshot()['recoveryRequired'] and mark.is_file()
        assert history071.lock_state(a) == 'held'
        assert runner.archive(c.rid)['recoveryEvents']==events
        assert runner.archive(c.rid)['summary']==c.original
        assert all(tx[1]==3 for p,tx in c.t.rig.frames[c.before:])
        print('PASS denied latch deletion kept machine locked through restart. No additional receipt or device writes.')
    finally:
        c.doCleanups()

verify_history()
deny_unlink()
