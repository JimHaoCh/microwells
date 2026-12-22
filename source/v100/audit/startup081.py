"""Cold restart fault injection. No real equipment or external logs needed.

python -B v100/audit/startup081.py [optional/path/to/extracted/v100]
"""
from pathlib import Path
import sys
from collections import Counter
if not __debug__:
    raise RuntimeError("Run with assertions enabled")
root=Path(__file__).resolve().parents[1]
target=Path(sys.argv[1]).resolve() if len(sys.argv)>1 else root
sys.path[:0]=[str(target/'payload/app'),str(target/'payload/vendor'),str(root/'tests')]
import desktop
desktop.__path__.append(str(root/'tests/fixtures/desktop'))
from desktop import startup081
from test_startup081 import Startup081
assert desktop.VERSION=='1.0.0' and Path(startup081.__file__).resolve()==target/'payload/app/desktop/startup081.py'

def case(fault, at):
    c=Startup081()
    try:
        c.mount(source="0.8.0")
        seen=[]
        def filter_frame(port,register,tx,rx):
            seen.append((port,tx))
            assert tx[1]==3
            if len(seen)==at:
                if fault=='disconnect':
                    raise OSError("test disconnect")
                if fault=='CRC':
                    return rx[:-1]+bytes([rx[-1]^1])
                if fault=='cancel':
                    c.app.stop()
            return rx
        c.t.rig.filter=filter_frame
        c.inspect()
        if at:
            c.check_lock()
            assert len(seen)==at, (fault,at,len(seen))
        else:
            c.released()
            assert len(seen)==66
        assert seen==c.t.rig.frames[c.before:]
        return seen
    finally:
        c.doCleanups()
normal=case(None,0)
print('PASS recorded tail and simulated 0/0 restart. 6 rounds, 66 FC03 reads, zero writes. No confirmation.',flush=True)
for fault in ('disconnect','CRC','cancel'):
    for i in range(1,67):
        assert case(fault,i)==normal[:i]
    print('PASS',fault,'at each of 66 exchanges. Lock kept, no writes, original run unchanged.',flush=True)
print('PASS all 198 failure injections. In-memory only.')
