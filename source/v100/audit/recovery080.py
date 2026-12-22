"""Compare completed HOME review transactions with 0.8.5 (in-memory RTU only).

Run from source/ with a prior source folder: python -B v100/audit/recovery080.py v085 v100
A folder containing the extracted 1.0.0 payload can replace the last argument.
"""
import sys, json, subprocess
from pathlib import Path
if not __debug__:
    raise SystemExit("Run with assertions enabled")
if len(sys.argv)==4 and sys.argv[1]=='--one':
    root,tests=Path(sys.argv[2]).resolve(),Path(sys.argv[3]).resolve()
    sys.path[:0]=[str(root/'payload/app'),str(root/'payload/vendor'),str(tests)]
    import desktop, test_center077, modbus
    from desktop import center074
    assert Path(center074.__file__).resolve()==root/'payload/app/desktop/center074.py'
    c=test_center077.GuidedCard()
    try:
        c.setUp()
        gui=c.read()
        c.switch(gui)
        c.optical_switch()
        c.h.ask.return_value=True
        frames=c.t.rig.frames
        before=len(frames)
        gui.submit_button.invoke()
        assert gui.action=='resolve' and c.h.ask.call_count==1
        last=len(frames)
        c.release(gui,home=True)
        end=len(frames)
        home=('COM4',modbus.write_request(128,4,0xFFFF))
        assert [item for item in frames[before:] if item[1][1]!=3]==[home]
        index=frames.index(home,before)
        print(json.dumps([desktop.VERSION,last-index-1,end-last]))
    finally:
        c.doCleanups()
elif __name__=='__main__':
    def run(root,tests):
        return json.loads(subprocess.check_output([sys.executable,'-B',__file__,'--one',root,tests]))
    old=run(sys.argv[1],Path(sys.argv[1])/'tests')
    new=run(sys.argv[2],Path(__file__).resolve().parents[1]/'tests')
    assert old[0]=='0.8.5' and new[0]=='1.0.0'
    print('Memory-only guided P1 fault, manual P8 routing, successful HOME and immediate on-site review.')
    for ver,b,a in (old,new):
        print(ver,'requests after HOME until user confirmation',b,'after confirmation',a,'total',b+a)
    assert new[1:]==old[1:]
    print('PASS. One HOME, no further device writes. Request counts are scenario-specific, not real timing data.')
